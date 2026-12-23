"""Human approval decisions."""
from datetime import UTC, datetime
from pathlib import Path

from .. import states
from ..models import Approval, BranchWorktree, Diff, Repository, Task
from ..states import transition
from . import orchestrator, repo_state
from .audit import emit
from .tasks import BadRequest

ACTIONS = ("approve", "reject", "request_changes", "force_commit")


def _pending(db, task, kind):
    return db.query(Approval).filter_by(task_id=task.id, kind=kind, status="pending").order_by(Approval.id.desc()).first()


def _decide(a: Approval, status: str, user: str, reason: str):
    a.status, a.decided_by, a.reason, a.decided_at = status, user, reason, datetime.now(UTC)


def decide(db, task: Task, action: str, user: str, reason: str = "", confirm: bool = False,
           diff_id: int | None = None) -> bool:
    """Apply a decision. Returns True if the task should be handed back to a worker."""
    if action not in ACTIONS:
        raise BadRequest(f"action must be one of {ACTIONS}")
    if task.parent_id is not None:
        raise BadRequest("decide on the top-level task")
    actor = f"user:{user}"
    if task.status == states.BLOCKED:
        a = _pending(db, task, "pre_run")
        if a is None or action not in ("approve", "reject"):
            raise BadRequest("a blocked task accepts approve or reject")
        _decide(a, "approved" if action == "approve" else "rejected", user, reason)
        emit(db, task.id, "approval_decision", f"pre_run {action}", {"reason": reason}, actor)
        if action == "reject":
            orchestrator.cancel_now(db, task, f"pre-run approval rejected: {reason}", actor)
            return False
        transition(db, task, states.QUEUED, "pre-run approved", actor)  # planning starts only now
        return True
    if action == "force_commit":
        if task.status not in (states.FAILED, states.REVIEW):
            raise BadRequest("force_commit applies to failed or in-review tasks")
        if not (confirm and reason.strip()):
            raise BadRequest("force_commit needs confirm=true and a reason")
        bw = _worktree(db, task)
        tree = _reviewed_tree(db, task, bw, diff_id)
        a = _pending(db, task, "pre_commit") or Approval(task_id=task.id, kind="pre_commit")
        db.add(a)
        _decide(a, "forced", user, reason)
        emit(db, task.id, "force_commit", reason, {"validation_bypassed": task.status == states.FAILED}, actor)
        _finish(db, task, bw, actor, tree)
        return False
    if task.status != states.REVIEW:
        raise BadRequest(f"task is {task.status}, not waiting_for_review")
    a = _pending(db, task, "pre_commit")
    if a is None:
        raise BadRequest("no pending approval")
    if action == "approve":
        bw = _worktree(db, task)
        tree = _reviewed_tree(db, task, bw, diff_id)
        _decide(a, "approved", user, reason)
        emit(db, task.id, "approval_decision", "approved", {"reason": reason}, actor)
        _finish(db, task, bw, actor, tree)
        return False
    if action == "reject":
        _decide(a, "rejected", user, reason)
        emit(db, task.id, "approval_decision", "rejected", {"reason": reason}, actor)
        orchestrator.cancel_now(db, task, f"rejected: {reason}", actor)
        return False
    if not reason.strip():
        raise BadRequest("request_changes needs feedback in reason")
    _decide(a, "changes_requested", user, reason)
    task.pending_kind, task.pending_prompt, task.retry_count = "feedback", reason, 0
    emit(db, task.id, "approval_decision", "changes requested", {"reason": reason}, actor)
    transition(db, task, states.RUNNING, "changes requested", actor)
    return True


def _worktree(db, task) -> BranchWorktree:
    bw = db.query(BranchWorktree).filter_by(task_id=task.id).one_or_none()
    if bw is None or not bw.active or not Path(bw.path, ".git").exists():
        raise BadRequest("the task's checkout is gone or broken, so there is nothing to commit; retry the task")
    return bw


def _reviewed_tree(db, task, bw, diff_id: int | None) -> str:
    """The tree stored with the latest diff, now in the repo. Files written to the checkout since are left out, and if the
    diff did not show the tree's real content (an agent can plant git objects), show that instead and refuse."""
    shown = db.query(Diff).filter_by(task_id=task.id).order_by(Diff.id.desc()).first()
    if shown is None or shown.tree_sha is None:
        raise BadRequest("the task has no diff that can be committed; request changes or retry it to get one")
    if diff_id is not None and shown.id != diff_id:
        raise BadRequest("there is a newer diff than the one you reviewed: review it and decide again")
    repo_state.fetch_tree(db, bw, shown.tree_sha)
    real = repo_state.read_diff(db, bw, shown.tree_sha)
    if (real["patch"], real["files"]) != (shown.patch, shown.files):
        emit(db, task.id, "review_stale", "the reviewed diff did not match the files; nothing was committed")
        db.add(Diff(task_id=task.id, **real))
        db.commit()
        raise BadRequest("The diff you reviewed does not match the files, so nothing was committed. "
                         "The diff now shows their real content: review it and decide again.")
    return shown.tree_sha


def _finish(db, task, bw, actor, tree):
    bw.branch = repo_state.free_branch(db.get(Repository, task.repo_id).path, bw.branch)  # may be taken by now
    repo_state.commit(db, task, bw, f"{task.title}\n\nTask #{task.id} (Hivemind branch {bw.branch})", tree)
    task.error, task.dead_letter = None, False  # a force-committed task is done, not dead
    transition(db, task, states.COMPLETED, "committed after approval", actor)
    repo_state.release_worktree(db, bw)
