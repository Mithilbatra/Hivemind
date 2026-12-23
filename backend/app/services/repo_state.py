"""Git plumbing: checkouts, diff capture, file tracking, conflict detection, commit.

Each task's checkout is its own clone. Agent code can edit all of it, `.git` included, and git runs commands named in a
repo's config. So only the worker runs git inside a checkout; the API just fetches from it, which git makes safe."""
import os
import shutil
import subprocess
import tempfile
import uuid
from functools import cache
from pathlib import Path

from ..config import get_settings
from ..models import BranchWorktree, Diff, Repository
from . import safety
from .audit import emit

JUNK = ["__pycache__/", "*.pyc", ".pytest_cache/", ".mypy_cache/", ".ruff_cache/", "node_modules/", ".venv/", ".next/",
        "*.egg-info/"]


class GitError(RuntimeError):
    pass


@cache
def _excludes(data_dir: Path) -> str:
    """Written once per process, atomically: other workers may be running git against it."""
    f = data_dir / "hivemind.gitignore"
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text("\n".join(JUNK) + "\n")
    os.replace(tmp, f)
    return str(f.resolve())


def git(cwd, *args: str, check: bool = True, env: dict | None = None) -> str:
    s = get_settings()
    # Hooks off: a relative core.hooksPath (husky) would run hook files the agent can edit in the worktree.
    # quotePath off: non-ASCII file names come back as real paths, not "caf\303\251.txt".
    cmd = ["git", "-c", f"core.excludesFile={_excludes(s.data_dir)}", "-c", f"user.name={s.git_author_name}",
           "-c", f"user.email={s.git_author_email}", "-c", f"core.hooksPath={os.devnull}", "-c", "core.quotePath=false",
           *args]
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=120, env=safety.child_env(env))
    except subprocess.TimeoutExpired:  # a GitError, so the API answers 409 with a reason instead of a bare 500
        raise GitError(f"git {' '.join(args)} timed out after 120 s") from None
    # Not text=True: that makes a lone CR a line break, and the diff page leaves out what follows it (no + in front).
    # backslashreplace: Latin-1 bytes must not crash the session, nor make two different file names look the same
    out, err = (b.decode(errors="backslashreplace") for b in (r.stdout, r.stderr))
    if check and r.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {err.strip() or out.strip()}")
    return out


def head_sha(path) -> str:
    return git(path, "rev-parse", "HEAD").strip()


def files_at(path, sha: str) -> list[str]:
    """Every file path in commit `sha`."""
    return [f for f in git(path, "ls-tree", "-r", "--name-only", "-z", sha).split("\0") if f]


def resolve_ref(path, ref: str) -> str | None:
    """Commit sha for a branch/tag/sha, or None. `--end-of-options` stops a ref like '--foo' being read as a flag."""
    out = git(path, "rev-parse", "--verify", "-q", "--end-of-options", ref + "^{commit}", check=False).strip()
    return out or None


def free_branch(path, branch: str) -> str:
    """`branch`, with a suffix if the repo has one already (ids restart at 1 with a new database): never adopt its commits."""
    return f"{branch}-{uuid.uuid4().hex[:6]}" if resolve_ref(path, f"refs/heads/{branch}") else branch


def has_checkout(bw: BranchWorktree | None) -> bool:
    """A clone the worker can use. A `.git` file is a linked worktree of an older version: it needs to write to the repo."""
    return bw is not None and bw.active and Path(bw.path, ".git").is_dir()


def create_worktree(db, task, repo) -> BranchWorktree:
    """Idempotently give a top-level task its own clone, on its own branch. The repo itself only changes in `commit`."""
    bw = db.query(BranchWorktree).filter_by(task_id=task.id).one_or_none()
    if has_checkout(bw):
        return bw
    base_ref = task.branch_target or repo.default_branch
    base_sha = resolve_ref(repo.path, base_ref)
    if base_sha is None:  # never fall back to whatever is checked out: the diff would be against the wrong base
        raise GitError(f"base branch '{base_ref}' not found in {repo.path}")
    branch = bw.branch if bw else free_branch(repo.path, f"hivemind/task-{task.id}")
    path = (get_settings().worktrees_dir / f"task-{task.id}").resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.rmtree(path)
    # shortcut: --shared borrows the repo's objects, so a base commit you rewrite away and `git gc` drops (after 30 days)
    # breaks the checkout; drop the flag to copy the history if tasks ever wait that long.
    git(path.parent, "clone", "--shared", "--no-checkout", repo.path, str(path))
    git(path, "symbolic-ref", "HEAD", f"refs/heads/{branch}")
    git(path, "reset", "--hard", base_sha)  # not `checkout`: that exits 0 even if it could not write every file
    if bw is None:
        bw = BranchWorktree(task_id=task.id, repo_id=repo.id, branch=branch)
        db.add(bw)
    bw.base_branch, bw.base_sha, bw.path, bw.active = base_ref, base_sha, str(path), True
    emit(db, task.id, "worktree_created", f"{branch} at {base_sha[:8]}", {"path": str(path)})
    db.commit()
    return bw


def snapshot(bw: BranchWorktree) -> set[str]:
    """Every file, as "mode type hash<TAB>path". Not what differs from HEAD: an agent moves that by committing its edits."""
    return set(git(bw.path, "ls-tree", "-r", "-z", worktree_tree(bw)).split("\0"))


def changed_between(before: set[str], after: set[str]) -> list[str]:
    return sorted({entry.split("\t", 1)[1] for entry in before ^ after})


def _flatten_inner_repos(path: str, git_dir: Path) -> None:
    """Make plain folders of repositories inside the checkout (an agent's `git init` or `git clone`). Git records only a
    link to one, so its files were in no diff, and lost on approval. A submodule stays a link."""
    submodules = git(path, "config", "-f", ".gitmodules", "-z", "--get-regexp", r"^submodule\..*\.path$", check=False)
    no_index = {"GIT_INDEX_FILE": str(git_dir / uuid.uuid4().hex)}  # git then lists every file, and "name/" for a repository
    on_disk = [f for f in git(path, "ls-files", "-o", "--exclude-standard", "-z", env=no_index).split("\0")
               if not (f.endswith("/") and f"\n{f[:-1]}\0" in submodules)]
    repos = [f[:-1] for f in on_disk if f.endswith("/")]
    for name in repos:  # moved, not deleted: it goes when the checkout does
        os.replace(Path(path, name, ".git"), git_dir / f"inner-{uuid.uuid4().hex}")
    links = [e.split("\t", 1)[1] for e in git(path, "ls-files", "-s", "-z").split("\0") if e.startswith("160000 ")]
    hiding = [name for name in links if any(f.startswith(f"{name}/") for f in on_disk)]
    if hiding:  # git does not look for files where its index has a link
        git(path, "update-index", "--force-remove", "--", *hiding)
    if repos:
        _flatten_inner_repos(path, git_dir)  # one may hold another


def worktree_tree(bw: BranchWorktree) -> str:
    """Tree id of the checkout as a commit would record it. Staged in a scratch copy of the index, so the real
    index (the one an agent's `git status` reads) is left alone."""
    index = Path(bw.path) / git(bw.path, "rev-parse", "--git-path", "index").strip()
    _flatten_inner_repos(bw.path, index.parent)
    with tempfile.TemporaryDirectory() as d:
        env = {"GIT_INDEX_FILE": str(Path(d) / "index")}
        if index.exists():
            shutil.copyfile(index, env["GIT_INDEX_FILE"])  # keeps git's stat cache, so files are not all re-hashed
        else:  # no HEAD either if an agent started git over: `add` then fills an empty index
            git(bw.path, "read-tree", "HEAD", env=env, check=False)
        git(bw.path, "add", "-A", env=env)
        return git(bw.path, "write-tree", env=env).strip()


def read_diff(db, bw: BranchWorktree, tree: str, env: dict | None = None) -> dict:
    """What `tree` changes against the base, as Diff columns. Read in the repo: the checkout's own config and refs, which
    agent code can edit, could make git show something else."""
    # --no-renames: a rename shows as delete + add, so every path is a real file path (numstat, conflicts, UI)
    args = ["diff", "--no-renames", "--no-ext-diff", "--no-textconv", bw.base_sha, tree]
    repo_path, cap = db.get(Repository, bw.repo_id).path, get_settings().max_diff_chars
    patch = git(repo_path, *args, env=env).replace("\0", "\\x00")  # as the database stores it: approving compares them
    files = []
    for line in filter(None, git(repo_path, *args, "--numstat", "-z", env=env).split("\0")):  # -z: names unquoted
        a, d, name = line.split("\t", 2)
        files.append({"path": name, "additions": int(a) if a.isdigit() else 0, "deletions": int(d) if d.isdigit() else 0})
    return {"tree_sha": tree, "patch": patch[:cap], "truncated": len(patch) > cap, "files": files,
            "additions": sum(f["additions"] for f in files), "deletions": sum(f["deletions"] for f in files)}


def capture_diff(db, task, bw: BranchWorktree, session_id: int | None = None) -> Diff:
    """Store the cumulative diff of the worktree against its base, and update touched files."""
    tree = worktree_tree(bw)  # the diff shows exactly this tree, and approval commits exactly this tree
    git(bw.path, "add", "-N", ".")  # intent-to-add: an agent's own `git diff` shows its new files too
    objects = {"GIT_ALTERNATE_OBJECT_DIRECTORIES": f"{bw.path}/.git/objects"}
    d = Diff(task_id=task.id, session_id=session_id, **read_diff(db, bw, tree, objects))
    db.add(d)
    bw.touched_files = [f["path"] for f in d.files]
    db.commit()
    detect_conflicts(db, task, bw)
    return d


def find_conflicts(db, bw: BranchWorktree) -> list[dict]:
    """Files this worktree shares with other active worktrees of the same repo. Read-only; call it to display."""
    mine = set(bw.touched_files or [])
    if not mine:
        return []
    others = db.query(BranchWorktree).filter(BranchWorktree.repo_id == bw.repo_id, BranchWorktree.active.is_(True),
                                             BranchWorktree.task_id != bw.task_id).order_by(BranchWorktree.task_id)
    return [{"task_id": o.task_id, "files": sorted(mine & set(o.touched_files or []))}
            for o in others if mine & set(o.touched_files or [])]


def detect_conflicts(db, task, bw: BranchWorktree) -> list[dict]:
    """Record overlaps on this task's own row only. Writing the other task's row too made parallel workers
    lock each other's rows in opposite order and deadlock; readers call find_conflicts for a live view."""
    found = find_conflicts(db, bw)
    known = {c["task_id"] for c in bw.conflict_with or []}
    new = [c["task_id"] for c in found if c["task_id"] not in known]
    if new:
        emit(db, task.id, "conflict_warning", f"overlapping edits with task(s) {new}", {"conflicts": found})
    bw.conflict_with = found
    db.commit()
    return found


def fetch_tree(db, bw: BranchWorktree, tree: str) -> None:
    """Copy `tree` from the checkout into the repo. Unlike a diff, a fetch checks that every file matches its hash."""
    # No maintenance: from inside the container, a gc prunes the linked worktrees whose folders are not mounted there.
    git(db.get(Repository, bw.repo_id).path, "fetch", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
        "--no-auto-maintenance", bw.path, tree)


def commit(db, task, bw: BranchWorktree, message: str, tree: str) -> str:
    """Put exactly `tree` (what the reviewer saw) on the task's branch in the repo: a file written since cannot slip in."""
    repo_path = db.get(Repository, bw.repo_id).path
    bw.commit_sha = bw.base_sha
    if tree == git(repo_path, "rev-parse", f"{bw.base_sha}^{{tree}}").strip():
        emit(db, task.id, "commit_skipped", "nothing to commit")
    else:
        bw.commit_sha = git(repo_path, "commit-tree", tree, "-p", bw.base_sha, "-m", message).strip()
    git(repo_path, "branch", bw.branch, bw.commit_sha)
    emit(db, task.id, "committed", f"{bw.branch} @ {bw.commit_sha[:8]}", {"sha": bw.commit_sha})
    db.commit()
    return bw.commit_sha


def release_worktree(db, bw: BranchWorktree) -> None:
    """Delete the checkout, and say so on the timeline if part of it stays (e.g. a folder an agent made read-only)."""
    shutil.rmtree(bw.path, ignore_errors=True)
    if Path(bw.path).exists():
        emit(db, bw.task_id, "checkout_not_removed", f"could not delete {bw.path}, so it still uses disk space")
    bw.active = False
    db.commit()
