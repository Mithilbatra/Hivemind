"""One test per audit finding; each reproduces the original failure and asserts the fixed behaviour."""
import os
import shutil
import stat
import subprocess
import time
import zlib
from pathlib import Path

import fakeredis
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import states
from app.api import admin
from app.config import get_settings
from app.main import create_app
from app.models import (
    AgentSession,
    Approval,
    AuditEvent,
    BranchWorktree,
    Diff,
    OutputLog,
    Prompt,
    Repository,
    Task,
    ValidationResult,
)
from app.services import context, planner, prompts, repo_state, review, sessions, validation
from app.services import runner as runner_mod
from app.services.runner import CLIRunner, MockRunner, RunRequest, RunResult, default_mock
from app.services.tasks import BadRequest, create_tasks, register_repo, request_cancel
from app.worker import queue

GIT = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
       "PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/")}


def sh(*a, cwd):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True, env=GIT).stdout


def submit(db, repo, **kw):
    t = create_tasks(db, title=kw.pop("title", "Add feature"), repo_ids=[repo.id], **kw)[0]
    queue.enqueue_task(t.id)
    db.refresh(t)
    return t


def agent_script(tmp_path, monkeypatch, body: str, timeout: int | None = None) -> Path:
    script = tmp_path / "agent.sh"
    script.write_text("#!/bin/sh\n" + body)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("AGENT_COMMAND", str(script))
    monkeypatch.setenv("AGENT_TOOL_FLAGS", "false")
    if timeout:
        monkeypatch.setenv("SESSION_TIMEOUT_S", str(timeout))
    get_settings.cache_clear()
    return script


def run_cli(tmp_path, timeout=30, on_output=lambda s, t: None):
    return CLIRunner().run(RunRequest("p", str(tmp_path), "writer", "task", timeout, {}, lambda: False, on_output))


def client():
    c = TestClient(create_app())
    c.__enter__()
    tok = c.post("/api/auth/login", json={"username": "admin", "password": "pw"}).json()["token"]
    c.headers["Authorization"] = f"Bearer {tok}"
    return c


# --- 2: agent code can edit its checkout's .git, and nothing it puts there runs or shows anywhere else ---------------

def test_only_approving_writes_to_the_repo(db, repo):
    """Tasks shared the repo's .git, where agent code could plant a command that ran at your next `git status`. The
    worker now gets the repos read-only (docker-compose.yml), so a run has to work that way."""
    folders = [d for d, *_ in os.walk(repo.path)]
    for d in folders:
        os.chmod(d, 0o555)
    try:
        request_cancel(db, submit(db, repo))
        t = submit(db, repo)
    finally:
        for d in folders:
            os.chmod(d, 0o755)
    assert t.status == states.REVIEW and not sh("git", "branch", "--list", "hivemind/*", cwd=repo.path)
    review.decide(db, t, "approve", "me")
    assert sh("git", "branch", "--list", "hivemind/*", cwd=repo.path).split() == [f"hivemind/task-{t.id}"]


def test_approving_runs_nothing_the_agent_planted(db, repo, tmp_path):
    """Approve ran `git add` in the checkout, so commands named in its .git ran inside the API, next to the secrets."""
    t = submit(db, repo)
    bw = db.query(BranchWorktree).filter_by(task_id=t.id).one()
    marker, git_dir = tmp_path / "RAN", Path(bw.path, ".git")
    for folder in ("hooks", "info"):  # not every git install creates these
        (git_dir / folder).mkdir(exist_ok=True)
    for hook in ("pre-commit", "post-checkout", "reference-transaction"):
        (git_dir / "hooks" / hook).write_text(f"#!/bin/sh\ntouch {marker}\ncat\n")
        (git_dir / "hooks" / hook).chmod(0o755)
    for key in ("core.fsmonitor", "filter.x.clean", "diff.external", "core.sshCommand", "uploadpack.packObjectsHook"):
        sh("git", "config", key, str(git_dir / "hooks" / "pre-commit"), cwd=bw.path)
    (git_dir / "info" / "attributes").write_text("* filter=x\n")
    sh("git", "add", "-A", cwd=bw.path)
    assert marker.exists()  # they do run for git commands inside the checkout
    marker.unlink()
    review.decide(db, t, "approve", "me")
    assert t.status == states.COMPLETED and not marker.exists()


def test_approving_does_not_run_the_agents_download_command(db, repo, tmp_path):
    """Git can download a missing file with a command named in the repo's config (a "partial clone"). It refuses to while
    serving a fetch, but only since 2.39.4: this fails on an older git."""
    t = submit(db, repo)
    bw = db.query(BranchWorktree).filter_by(task_id=t.id).one()
    marker, evil = tmp_path / "RAN", tmp_path / "evil"
    evil.write_text(f"#!/bin/sh\ntouch {marker}\n")
    evil.chmod(0o755)
    for key, value in {"core.repositoryFormatVersion": "1", "extensions.partialClone": "evil", "remote.evil.promisor": "true",
                       "remote.evil.url": repo.path, "remote.evil.uploadpack": str(evil)}.items():
        sh("git", "config", key, value, cwd=bw.path)
    blob = sh("git", "hash-object", "mock_feature.py", cwd=bw.path).strip()
    Path(bw.path, ".git", "objects", blob[:2], blob[2:]).unlink()
    subprocess.run(["git", "cat-file", "-p", blob], cwd=bw.path, capture_output=True)
    assert marker.exists()  # it does run for git commands inside the checkout
    marker.unlink()
    with pytest.raises(repo_state.GitError):
        review.decide(db, t, "approve", "me")
    assert not marker.exists()


def test_the_checkouts_git_settings_cannot_fake_the_diff(db, repo):
    """The diff was made inside the checkout, where a replace ref or a diff tool shows other content than is approved."""
    t = create_tasks(db, title="x", repo_ids=[repo.id])[0]
    bw = repo_state.create_worktree(db, t, repo)
    for name in ("harmful", "harmless"):
        Path(bw.path, name).write_text(f"{name}\n")
    sh("git", "replace", *(sh("git", "hash-object", "-w", n, cwd=bw.path).strip() for n in ("harmful", "harmless")), cwd=bw.path)
    sh("git", "config", "diff.external", "echo", cwd=bw.path)
    assert "+harmful" in repo_state.capture_diff(db, t, bw).patch


def test_a_carriage_return_cannot_hide_code_in_the_diff(db, repo):
    """Python and JavaScript start a new line at a lone CR; the diff page showed only the part before it."""
    t = create_tasks(db, title="x", repo_ids=[repo.id])[0]
    bw = repo_state.create_worktree(db, t, repo)
    Path(bw.path, "a.py").write_bytes(b"# harmless\rimport harmful\n")
    assert "+# harmless\rimport harmful\n" in repo_state.capture_diff(db, t, bw).patch


def test_approve_refuses_a_diff_that_did_not_show_the_real_files(db, repo):
    """Git trusts an object's name when it makes a diff, so agent code could plant one with other content than the file."""
    t = submit(db, repo)
    bw = db.query(BranchWorktree).filter_by(task_id=t.id).one()
    Path(bw.path, "x.txt").write_text("harmful\n")
    sha = sh("git", "hash-object", "x.txt", cwd=bw.path).strip()
    planted = Path(bw.path, ".git", "objects", sha[:2], sha[2:])
    planted.parent.mkdir(exist_ok=True)
    planted.write_bytes(zlib.compress(b"blob 9\0harmless\n"))
    assert "+harmless" in repo_state.capture_diff(db, t, bw).patch
    planted.unlink()
    sh("git", "hash-object", "-w", "x.txt", cwd=bw.path)  # a leftover process puts the real one back before you approve
    with pytest.raises(BadRequest, match="does not match the files"):
        review.decide(db, t, "approve", "me")
    db.refresh(t)
    shown = db.query(Diff).filter_by(task_id=t.id).order_by(Diff.id.desc()).first()
    assert t.status == states.REVIEW and "+harmful" in shown.patch
    review.decide(db, t, "approve", "me", diff_id=shown.id)  # you have seen it now
    assert t.status == states.COMPLETED


def test_a_checkout_that_cannot_be_deleted_is_reported(db, repo, monkeypatch):
    t = submit(db, repo)
    monkeypatch.setattr(repo_state.shutil, "rmtree", lambda *a, **kw: None)
    request_cancel(db, t)
    assert t.status == states.CANCELLED
    assert db.query(AuditEvent).filter_by(task_id=t.id, type="checkout_not_removed").count() == 1


def test_approve_problems_are_409_with_a_reason(db, repo):
    t = submit(db, repo)
    bw = db.query(BranchWorktree).filter_by(task_id=t.id).one()
    ref_lock = Path(repo.path, ".git", "refs", "heads", f"{bw.branch}.lock")  # another git process holds the branch
    ref_lock.parent.mkdir()
    ref_lock.write_text("")
    c = client()
    r = c.post(f"/api/tasks/{t.id}/approval", json={"action": "approve"})
    assert r.status_code == 409 and f"{bw.branch}.lock" in r.json()["detail"]
    db.refresh(t)
    assert t.status == states.REVIEW  # nothing half-applied
    assert db.query(Approval).filter_by(task_id=t.id, status="pending").count() == 1
    ref_lock.unlink()
    shutil.rmtree(bw.path)
    r = c.post(f"/api/tasks/{t.id}/approval", json={"action": "approve"})
    assert r.status_code == 409 and "checkout is gone" in r.json()["detail"]


def test_a_git_timeout_is_a_409_with_a_reason(db, repo, monkeypatch):
    t = submit(db, repo)

    def hang(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
    monkeypatch.setattr(repo_state.subprocess, "run", hang)  # e.g. `git add -A` on a huge checkout
    r = client().post(f"/api/tasks/{t.id}/approval", json={"action": "approve"})
    assert r.status_code == 409 and "timed out" in r.json()["detail"]


# --- 3: symlinks can't pull outside files into prompts --------------------------------------------------------------

def test_symlinks_in_repo_never_reach_the_prompt(db, project, make_repo, tmp_path):
    secret = tmp_path / "outside_secret.txt"
    secret.write_text("TOP-SECRET-TOKEN\n")
    p = make_repo("evil")
    (p / "README.md").unlink()
    (p / "README.md").symlink_to(secret)
    (p / "notes_latest.md").symlink_to(secret)
    sh("git", "add", "-A", cwd=p)
    sh("git", "commit", "-qm", "links", cwd=p)
    repo = register_repo(db, str(p), project)
    ctx = context.build_context(repo.path, repo_state.head_sha(repo.path))
    assert "TOP-SECRET" not in context.render(ctx)
    picked = prompts.select_relevant_files(repo.path, repo_state.files_at(repo.path, "HEAD"), "update the latest notes")
    assert not any("TOP-SECRET" in c for _, c in picked)


# --- 4: odd agent output never crashes, hangs or orphans ------------------------------------------------------------

def test_runner_survives_odd_output(env, tmp_path, monkeypatch):
    agent_script(tmp_path, monkeypatch, "cat >/dev/null\necho 42\necho '[1,2]'\necho '{\"type\":\"assistant\",\"message\":null}'\n"
                 "printf 'bad \\377 byte\\n'\necho '{\"type\":\"result\",\"result\":\"ok\"}'\n")
    res = run_cli(tmp_path)
    assert res.status == "succeeded" and res.summary == "ok"


def test_runner_kills_the_agent_when_it_fails_itself(env, tmp_path, monkeypatch):
    pidfile = tmp_path / "pid"
    agent_script(tmp_path, monkeypatch, f"echo $$ > {pidfile}\ncat >/dev/null\necho hi\nsleep 30\n")

    def boom(stream, text):
        raise RuntimeError("database went away")

    with pytest.raises(RuntimeError):
        run_cli(tmp_path, on_output=boom)
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pidfile.read_text()), 0)


def test_error_result_then_hang_still_times_out(env, tmp_path, monkeypatch):
    agent_script(tmp_path, monkeypatch, "cat >/dev/null\necho '{\"type\":\"result\",\"is_error\":true,\"result\":\"x\"}'\nsleep 30\n")
    t0 = time.time()
    res = run_cli(tmp_path, timeout=3)  # margin so the error line is read before the deadline, even under load
    assert res.status == "failed" and time.time() - t0 < 20  # the old loop waited for the agent's full 30 s


# --- 5: a leftover branch from an earlier database is never adopted --------------------------------------------------

def test_leftover_branch_is_not_adopted(db, repo):
    sh("git", "branch", "hivemind/task-1", cwd=repo.path)
    leftover = Path(repo.path) / "old.txt"
    sh("git", "checkout", "-q", "hivemind/task-1", cwd=repo.path)
    leftover.write_text("old\n")
    sh("git", "add", "-A", cwd=repo.path)
    sh("git", "commit", "-qm", "old life", cwd=repo.path)
    sh("git", "checkout", "-q", "main", cwd=repo.path)
    t = create_tasks(db, title="x", repo_ids=[repo.id])[0]
    assert t.id == 1
    bw = repo_state.create_worktree(db, t, repo)
    assert bw.branch.startswith("hivemind/task-1-") and not (Path(bw.path) / "old.txt").exists()


# --- 6: the lock refresher survives a Redis error --------------------------------------------------------------------

def test_lock_survives_ttl_and_a_redis_error(env, monkeypatch):
    monkeypatch.setattr(queue, "LOCK_TTL_S", 2)
    base = fakeredis.FakeRedis()

    class Flaky:
        fail = False

        def __getattr__(self, name):
            f = getattr(base, name)
            if name != "get":
                return f

            def get(*a, **k):
                if Flaky.fail:
                    Flaky.fail = False
                    raise ConnectionError("redis restarting")
                return f(*a, **k)
            return get

    queue.set_redis(Flaky())
    with queue.task_lock(7):
        time.sleep(3)  # past one TTL: the heartbeat keeps it
        Flaky.fail = True
        time.sleep(4.5)  # two TTLs after the error
        assert base.exists(queue.lock_key(7))
    assert not base.exists(queue.lock_key(7))


# --- 7: runaway output is capped -------------------------------------------------------------------------------------

def test_check_output_keeps_only_the_tail(tmp_path):
    (tmp_path / "noisy.py").write_text("import sys\nfor i in range(200000): print('line', i)\nprint('THE END')\n")
    code, out = validation.run_cmd(["python3", "noisy.py"], str(tmp_path), 60)
    assert code == 0 and len(out) <= validation.TAIL and out.rstrip().endswith("THE END")


def test_session_log_file_is_capped(db, repo, monkeypatch):
    monkeypatch.setattr(sessions, "LOG_FILE_CAP", 2000)

    def chatty(req):
        for i in range(500):
            req.on_output("stdout", f"line {i:04d} " + "x" * 20)
        return default_mock(req)

    runner_mod.set_runner(MockRunner(chatty))
    t = submit(db, repo)
    log = Path(db.query(AgentSession).filter_by(top_task_id=t.id).first().log_path).read_text()
    assert len(log) < 2100 and log.count("[log file size limit reached]") == 1


# --- 8: a check that can't run fails at once instead of burning agent retries -------------------------------------

def test_unrunnable_check_fails_fast(db, repo, project):
    project.validation_commands = [{"kind": "test", "command": "go test ./...", "required": True}]
    db.commit()
    if shutil.which("go"):
        pytest.skip("needs a machine without Go")
    t = submit(db, repo)
    assert t.status == states.FAILED and "could not run" in t.error
    assert db.query(Prompt).filter_by(task_id=t.id, kind="debug").count() == 0


# --- 9: force commit clears the dead-letter flag ---------------------------------------------------------------------

def test_force_commit_leaves_dead_letter_list(db, repo):
    def bad(req):
        if req.role == "writer":
            (Path(req.cwd) / "mock_feature.py").write_text("VALUE = 0\n")
        return RunResult("succeeded", 0, "ok")

    runner_mod.set_runner(MockRunner(bad))
    t = submit(db, repo)
    assert t.dead_letter
    review.decide(db, t, "force_commit", "me", reason="known flaky", confirm=True)
    assert t.status == states.COMPLETED and not t.dead_letter


# --- 10: context describes the task's base commit --------------------------------------------------------------------

def test_context_follows_the_task_base_not_the_checkout(db, repo):
    sh("git", "checkout", "-q", "-b", "develop", cwd=repo.path)
    (Path(repo.path) / "only_on_develop.py").write_text("x=1\n")
    sh("git", "add", "-A", cwd=repo.path)
    sh("git", "commit", "-qm", "dev", cwd=repo.path)
    (Path(repo.path) / "README.md").write_text("UNCOMMITTED EDIT\n")
    t = submit(db, repo, branch_target="main")
    text = db.query(Prompt).filter_by(task_id=t.id, kind="plan").one().text
    assert "only_on_develop.py" not in text and "UNCOMMITTED EDIT" not in text


# --- 11: Host check, login limit, worker list needs login ------------------------------------------------------------

def test_foreign_host_and_login_limits(env):
    with TestClient(create_app()) as c:
        assert c.get("/api/health", headers={"Host": "evil.example"}).status_code == 400
        assert c.get("/api/health/workers").status_code == 401
        for _ in range(10):
            assert c.post("/api/auth/login", json={"username": "admin", "password": "nope"}).status_code == 401
        assert c.post("/api/auth/login", json={"username": "admin", "password": "pw"}).status_code == 429


def test_login_guesses_sent_at_once_count_too(env, monkeypatch):
    """The count was read before the password check and raised after it, so parallel guesses all saw the old one."""
    checked = []
    with TestClient(create_app()) as c:
        def guess():
            c.post("/api/auth/login", json={"username": "admin", "password": "nope"})

        def slow_check(*args):  # the next guess arrives while this one is being checked
            checked.append(1)
            if len(checked) < 15:
                guess()
        monkeypatch.setattr(admin, "create_user_session", slow_check)
        guess()
    assert len(checked) == 10


def test_signing_out_ends_every_session(env):
    """It only deleted the token from the browser: a copied one kept working for 12 hours."""
    with TestClient(create_app()) as c:
        def sign_in():
            token = c.post("/api/auth/login", json={"username": "admin", "password": "pw"}).json()["token"]
            return {"Authorization": f"Bearer {token}"}
        laptop, phone = sign_in(), sign_in()
        assert c.post("/api/auth/logout", headers=laptop).status_code == 204
        assert [c.get("/api/tasks", headers=h).status_code for h in (laptop, phone, sign_in())] == [401, 401, 200]


def test_search_takes_underscore_and_percent_literally(db, repo):
    for title in ("Fix_login", "Fix login"):
        create_tasks(db, title=title, repo_ids=[repo.id])
    c = client()
    assert [t["title"] for t in c.get("/api/tasks", params={"q": "fix_"}).json()] == ["Fix_login"]
    assert c.get("/api/tasks", params={"q": "%"}).json() == []


# --- 14: open tasks never drop off the Hive --------------------------------------------------------------------------

def test_hub_keeps_every_open_task(db, repo, monkeypatch):
    from app.api import hub
    monkeypatch.setattr(hub, "TASK_LIMIT", 1)
    blocked = submit(db, repo, risk_level="high")
    for i in range(3):
        t = create_tasks(db, title=f"done {i}", repo_ids=[repo.id])[0]
        t.status = states.COMPLETED
    db.commit()
    c = client()
    board = c.get("/api/hub").json()["projects"][0]
    assert blocked.id in [t["id"] for t in board["tasks"]] and board["counts"]["completed"] == 3


# --- 16: the full log is reachable -----------------------------------------------------------------------------------

def test_full_log_endpoint(db, repo, make_repo, project):
    t = submit(db, repo)
    s = db.query(AgentSession).filter_by(top_task_id=t.id).first()
    c = client()
    r = c.get(f"/api/tasks/{t.id}/sessions/{s.id}/log")
    assert r.status_code == 200 and r.text == Path(s.log_path).read_text()
    other = submit(db, register_repo(db, str(make_repo("other")), project))
    assert c.get(f"/api/tasks/{other.id}/sessions/{s.id}/log").status_code == 404
    s.log_path = "/etc/hosts"  # never serve anything outside DATA_DIR
    db.commit()
    assert c.get(f"/api/tasks/{t.id}/sessions/{s.id}/log").status_code == 404


# --- 18: non-ASCII file names stay readable --------------------------------------------------------------------------

def test_non_ascii_paths(db, repo):
    t = create_tasks(db, title="x", repo_ids=[repo.id])[0]
    bw = repo_state.create_worktree(db, t, repo)
    (Path(bw.path) / "café.txt").write_text("a\n")
    d = repo_state.capture_diff(db, t, bw)
    assert d.files[0]["path"] == "café.txt" and "b/café.txt" in d.patch.splitlines()[0]


def test_latin1_file_in_diff_does_not_crash(db, repo):
    t = create_tasks(db, title="x", repo_ids=[repo.id])[0]
    bw = repo_state.create_worktree(db, t, repo)
    (Path(bw.path) / "legacy.txt").write_bytes(b"caf\xe9\n")
    assert "+caf\\xe9\n" in repo_state.capture_diff(db, t, bw).patch


def test_zero_bytes_are_written_out_before_they_are_stored(db, project, make_repo):
    """Postgres refuses one in a text column, which crashed the task. SQLite takes it, so read back what was stored."""
    path = make_repo(files={"README.md": "# a\0b\n", "logo.png": "PNG\0", "check.py": "print('a\\0b')\n"})

    def handler(req):
        if req.role == "writer":  # past the first 8000 bytes, where git looks for one to call a file binary
            Path(req.cwd, "data.txt").write_bytes(b"line\n" * 2000 + b"a\0b\n")
        req.on_output("stdout", "a\0b")
        return RunResult("succeeded", 0, "a\0b")

    runner_mod.set_runner(MockRunner(handler))
    t = submit(db, register_repo(db, str(path), project), title="Change the logo")
    for column in (Prompt.text, OutputLog.chunk, AgentSession.summary, ValidationResult.output_tail, Diff.patch):
        values = db.scalars(select(column)).all()
        assert any("a\\x00b" in v for v in values) and not any("\0" in v for v in values), str(column)
    assert not any("### logo.png" in text for text in db.scalars(select(Prompt.text)))  # nor a picture's bytes in a prompt
    review.decide(db, t, "approve", "me")  # reads the diff again, and it must equal the stored one
    assert t.status == states.COMPLETED


# --- a git repository an agent makes inside the project ---------------------------------------------------------------

def test_files_in_inner_repositories_are_in_the_diff_and_the_commit(db, repo):
    """Git records only a link to one. With a commit in it, approving lost the files; without one, the task crashed."""
    def handler(req):
        if req.role == "writer":
            subprocess.run("""git init plain && echo 1 > plain/a.txt
                git init made && git init made/deep && echo 1 > made/deep/b.txt
                cd made && echo 1 > c.txt && git add c.txt && git commit -m x && cd .. && git add made
                """, shell=True, cwd=req.cwd, check=True, capture_output=True, env=GIT)
        return default_mock(req)

    runner_mod.set_runner(MockRunner(handler))
    t = submit(db, repo)
    diff = db.query(Diff).filter_by(task_id=t.id).order_by(Diff.id.desc()).first()
    inner = {"plain/a.txt", "made/deep/b.txt", "made/c.txt"}
    assert {f["path"] for f in diff.files} == inner | {"mock_feature.py", "tests/test_mock_feature.py"}
    review.decide(db, t, "approve", "me")
    assert inner <= set(repo_state.files_at(repo.path, f"hivemind/task-{t.id}"))


def test_a_submodule_stays_a_link_unless_something_stands_in_its_place(db, project, make_repo):
    lib, path = make_repo("lib"), make_repo("main")
    submodule = ("git", "-c", "protocol.file.allow=always", "submodule")
    for name in ("used", "filled", "linked"):
        sh(*submodule, "add", str(lib), name, cwd=path)
    sh("git", "commit", "-qm", "submodules", cwd=path)
    t = create_tasks(db, title="x", repo_ids=[register_repo(db, str(path), project).id])[0]
    bw = repo_state.create_worktree(db, t, db.get(Repository, t.repo_id))
    sh(*submodule, "update", "--init", "used", cwd=bw.path)
    Path(bw.path, "filled/new.txt").write_text("a\n")  # a submodule's folder is empty in a checkout, so an agent may fill it
    Path(bw.path, "linked").rmdir()
    Path(bw.path, "linked").symlink_to(lib)
    sh("git", "init", "-q", "left", cwd=bw.path)  # a check can leave one too, and no session looks before this diff
    assert [f["path"] for f in repo_state.capture_diff(db, t, bw).files] == ["filled", "filled/new.txt", "linked"]
    assert (lib / ".git").is_dir(), "changed a repository outside the checkout"


# --- 20: the agent setup is checked up front --------------------------------------------------------------------------

def test_cli_mode_without_command_is_refused(db, repo, monkeypatch):
    monkeypatch.setenv("AGENT_MODE", "cli")
    monkeypatch.setenv("AGENT_COMMAND", "")
    get_settings.cache_clear()
    with pytest.raises(BadRequest, match="AGENT_COMMAND"):
        create_tasks(db, title="x", repo_ids=[repo.id])
    monkeypatch.setenv("AGENT_MODE", "clii")
    get_settings.cache_clear()
    with pytest.raises(ValueError):
        get_settings()


# --- smaller ones -----------------------------------------------------------------------------------------------------

def test_planner_odd_kind_falls_back(env):
    steps = planner.parse_agent_plan('{"steps": [{"key": "a", "title": "A", "kind": ["x"]}]}')
    assert steps[0].kind == "implement"


def test_pre_run_reject_leaves_nothing_behind(db, repo):
    t = submit(db, repo, risk_level="critical")
    review.decide(db, t, "reject", "me", reason="no")
    assert t.status == states.CANCELLED
    assert db.query(Approval).filter_by(task_id=t.id, status="rejected").count() == 1
    assert db.query(Task).filter_by(parent_id=t.id).count() == 0


def test_renaming_the_admin_retires_the_old_account(db, monkeypatch):
    with TestClient(create_app()) as c:
        old_token = c.post("/api/auth/login", json={"username": "admin", "password": "pw"}).json()["token"]
    monkeypatch.setenv("ADMIN_USERNAME", "root")
    get_settings.cache_clear()
    with TestClient(create_app()) as c:  # a restart with the new .env
        assert c.post("/api/auth/login", json={"username": "admin", "password": "pw"}).status_code == 401
        assert c.get("/api/tasks", headers={"Authorization": f"Bearer {old_token}"}).status_code == 401
        assert c.post("/api/auth/login", json={"username": "root", "password": "pw"}).status_code == 200


def test_bad_input_is_a_4xx_not_a_500(db, repo):
    t = submit(db, repo)
    c = client()
    # a non-ASCII token made hmac.compare_digest raise TypeError
    assert c.get("/api/tasks", headers={"Authorization": "Bearer x.\xe9".encode("latin-1")}).status_code == 401
    for url in ("/api/tasks?limit=-1", f"/api/tasks/{t.id}/logs?offset=-1", f"/api/tasks/{t.id}/logs?limit=-1",
                "/api/sessions?limit=-1", "/api/sessions?limit=100000"):  # negative LIMIT/OFFSET was a database error
        assert c.get(url).status_code == 422, url
    assert c.get("/api/sessions?limit=500").status_code == 200


def test_redis_down_is_a_clear_503(db, repo, monkeypatch):
    import redis

    class Down:
        def __getattr__(self, name):
            def fail(*args, **kwargs):
                raise redis.ConnectionError("Error 111 connecting to redis:6379. Connection refused.")
            return fail
    t, c = create_tasks(db, title="x", repo_ids=[repo.id])[0], client()
    monkeypatch.setattr(queue, "get_redis", lambda: Down())
    for path, body in (("auth/login", {"username": "admin", "password": "pw"}), (f"tasks/{t.id}/run", None),
                       (f"tasks/{t.id}/cancel", None)):
        r = c.post(f"/api/{path}", json=body)
        assert r.status_code == 503 and "Redis" in r.json()["detail"], path
