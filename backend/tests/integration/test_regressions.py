"""One test per bug found in review (each fails on the old code), plus the shared project context."""
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from app import states
from app.agents import get_agent
from app.config import get_settings
from app.db import session_scope
from app.models import (
    AgentSession,
    BranchWorktree,
    Diff,
    Prompt,
    RepoContext,
    Task,
    ValidationResult,
)
from app.services import context, planner, repo_state, review, validation
from app.services import runner as runner_mod
from app.services.runner import MockRunner, RunResult, default_mock
from app.services.sessions import policy_violation
from app.services.tasks import BadRequest, create_tasks, request_cancel, reset_for_retry
from app.worker import queue
from app.worker.queue import _on_failure


def submit(db, repo, **kw):
    t = create_tasks(db, title=kw.pop("title", "Add feature"), repo_ids=[repo.id], **kw)[0]
    queue.enqueue_task(t.id)
    db.refresh(t)
    return t


def test_a_crashed_job_is_retried_after_a_pause_not_at_once(db, repo, monkeypatch):
    """Retries at once burned both attempts during a short outage (Postgres restarting); the pool runs RQ's
    scheduler (checked live: a failing job came back after its interval), so a retry can wait."""
    monkeypatch.setenv("QUEUE_INLINE", "false")
    get_settings.cache_clear()
    t = create_tasks(db, title="x", repo_ids=[repo.id])[0]
    queue.enqueue_task(t.id)
    [job] = queue.get_queue().jobs
    assert (job.retries_left, job.retry_intervals) == (2, [10, 60])


def test_rq_failure_callback_waits_for_last_retry(db, repo):
    t = create_tasks(db, title="x", repo_ids=[repo.id])[0]
    err = RuntimeError("db blip")
    _on_failure(NS(retries_left=1, args=[t.id]), None, RuntimeError, err, None)
    db.refresh(t)
    assert t.status == states.QUEUED and not t.dead_letter  # the retry will still run
    with queue.task_lock(t.id):  # someone resumed it before the last failure was reported: that run decides
        _on_failure(NS(retries_left=0, args=[t.id]), None, RuntimeError, err, None)
    db.refresh(t)
    assert t.status == states.QUEUED and not t.dead_letter
    _on_failure(NS(retries_left=0, args=[t.id]), None, RuntimeError, err, None)
    db.refresh(t)
    assert t.status == states.FAILED and t.dead_letter


def test_saved_check_with_null_timeout_still_times_out(db, repo, env, monkeypatch):
    monkeypatch.setenv("VALIDATION_TIMEOUT_S", "1")
    get_settings.cache_clear()
    t = create_tasks(db, title="x", repo_ids=[repo.id])[0]
    (env / "slow.py").write_text("import time\ntime.sleep(30)\n")
    [r] = validation.run_validation(db, t, NS(path=str(env)), [{"command": "python3 slow.py", "timeout": None}], 1)
    assert r.exit_code is None and "timed out" in r.output_tail


def test_tester_glob_matches_file_names_not_substrings(db):
    tester = get_agent(db, "tester")
    assert policy_violation(tester, ["src/latest_utils.py"])  # contains "test_" but is production code
    assert policy_violation(tester, ["tests/a.py", "pkg/test_b.py", "conftest.py", "web/x.spec.ts",
                                     "pkg/tests/c.py", "go/thing_test.go"]) is None


def test_unknown_branch_and_empty_repo_rejected_up_front(db, repo, project, env):
    with pytest.raises(BadRequest, match="mian"):
        create_tasks(db, title="x", repo_ids=[repo.id], branch_target="mian")
    empty = env / "repos" / "empty"
    empty.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=empty, check=True)
    from app.services.tasks import register_repo
    with pytest.raises(BadRequest, match="no commits"):
        register_repo(db, str(empty), project)


def test_worktree_never_falls_back_to_head(db, repo):
    t = create_tasks(db, title="x", repo_ids=[repo.id])[0]
    t.branch_target = "gone"  # branch deleted after the task was created
    db.commit()
    with pytest.raises(repo_state.GitError, match="not found"):
        repo_state.create_worktree(db, t, repo)


def test_context_race_uses_the_other_workers_row(db, repo, monkeypatch):
    real = context.build_context

    def build_while_other_worker_inserts(path, sha):
        ctx = real(path, sha)
        with session_scope() as other:  # the second worker commits first
            other.add(RepoContext(repo_id=repo.id, head_sha=ctx["head_sha"], summary={"by": "other"}))
            other.commit()
        return ctx

    monkeypatch.setattr(context, "build_context", build_while_other_worker_inserts)
    assert context.get_or_create_context(db, repo).summary == {"by": "other"}


def test_validation_attempts_stay_unique_after_request_changes(db, repo):
    t = submit(db, repo)
    review.decide(db, t, "request_changes", "me", reason="again")
    queue.enqueue_task(t.id)
    attempts = [r.attempt for r in db.query(ValidationResult).filter_by(task_id=t.id).order_by(ValidationResult.id)]
    assert attempts == [1, 2]


def test_planner_writing_files_fails_the_task(db, repo):
    def handler(req):
        if req.kind == "plan":
            (Path(req.cwd) / "notes.md").write_text("plan")
        return default_mock(req)

    runner_mod.set_runner(MockRunner(handler))
    t = submit(db, repo)
    assert t.status == states.FAILED and "read-only role 'planner'" in t.error
    assert db.query(Task).filter_by(parent_id=t.id).count() == 0  # no subtask ran on top of the stray file


def test_sessions_left_running_by_a_dead_worker_are_closed(db, repo):
    t = create_tasks(db, title="x", repo_ids=[repo.id])[0]
    ghost = AgentSession(task_id=t.id, top_task_id=t.id, repo_id=repo.id, agent_role="writer", status="running")
    db.add(ghost)
    db.commit()
    queue.enqueue_task(t.id)
    db.refresh(ghost)
    assert ghost.status == "abandoned" and ghost.ended_at is not None


def test_cancel_while_worker_holds_lock_only_flags(db, repo):
    t = create_tasks(db, title="x", repo_ids=[repo.id])[0]
    with queue.task_lock(t.id):
        request_cancel(db, t)
        assert t.status == states.QUEUED and t.cancel_requested
        with pytest.raises(queue.TaskBusy):
            with queue.task_lock(t.id):
                pass
    assert not queue.get_redis().exists(queue.lock_key(t.id))  # released
    queue.enqueue_task(t.id)  # the next worker to pick it up honours the flag
    db.refresh(t)
    assert t.status == states.CANCELLED


def test_lock_is_not_released_by_someone_else(env):
    conn = queue.get_redis()
    with queue.task_lock(99):
        conn.set(queue.lock_key(99), "intruder")  # e.g. our TTL lapsed and another holder took over
    assert conn.get(queue.lock_key(99)) == b"intruder"


def test_plan_json_followed_by_prose_with_braces():
    text = 'Plan: {"steps": [{"key": "a", "title": "A", "kind": "implement"}]} Ping me if {x} needs work.'
    assert [s.key for s in planner.parse_agent_plan(text)] == ["a"]


def test_placeholder_secret_is_replaced(env, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "change-me-to-a-long-random-string")
    get_settings.cache_clear()
    assert get_settings().secret_key != "change-me-to-a-long-random-string" and len(get_settings().secret_key) == 64


def test_rename_shows_real_paths(db, repo):
    t = create_tasks(db, title="x", repo_ids=[repo.id])[0]
    bw = repo_state.create_worktree(db, t, repo)
    os.rename(Path(bw.path) / "src/app.py", Path(bw.path) / "src/main.py")
    d = repo_state.capture_diff(db, t, bw)
    assert {f["path"] for f in d.files} == {"src/app.py", "src/main.py"}


def test_agents_see_project_goal_and_each_other(db, repo, project):
    project.description = "Ship a booking app"
    db.commit()
    first = create_tasks(db, title="Build calendar", repo_ids=[repo.id])[0]
    first.status = states.RUNNING  # another agent is mid-task
    db.commit()
    t = submit(db, repo, title="Build payments")
    text = db.query(Prompt).filter_by(task_id=t.id, kind="plan").one().text
    assert "Ship a booking app" in text and f"#{first.id} Build calendar" in text


def test_runner_cancelled_plan_is_not_replaced_by_template(db, repo):
    def handler(req):
        if req.kind == "plan":
            with session_scope() as other:
                other.query(Task).filter_by(parent_id=None).update({"cancel_requested": True})
                other.commit()
            return RunResult("cancelled", None, "stopped")
        return default_mock(req)

    runner_mod.set_runner(MockRunner(handler))
    t = submit(db, repo)
    assert t.status == states.CANCELLED and db.query(Task).filter_by(parent_id=t.id).count() == 0


def test_approve_commits_only_the_reviewed_diff(db, repo):
    """Approval ran `git add -A`, so a file written after the reviewed diff was committed unseen."""
    t = submit(db, repo)
    assert t.status == states.REVIEW
    bw = db.query(BranchWorktree).filter_by(task_id=t.id).one()
    *_, old, shown = db.query(Diff).filter_by(task_id=t.id).order_by(Diff.id)
    Path(bw.path, "unseen.txt").write_text("not in the reviewed diff\n")
    with pytest.raises(BadRequest, match="newer diff"):  # a page still showing an old diff
        review.decide(db, t, "approve", "me", diff_id=old.id)
    assert t.status == states.REVIEW and repo_state.resolve_ref(repo.path, bw.branch) is None  # nothing was committed
    review.decide(db, t, "approve", "me", diff_id=shown.id)
    assert t.status == states.COMPLETED
    assert repo_state.git(repo.path, "rev-parse", f"{bw.branch}^{{tree}}").strip() == shown.tree_sha


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(stat) and not stat.startswith("Z")  # a killed process waiting to be reaped counts as gone


def test_check_output_survives_a_leftover_process_which_is_then_killed(tmp_path):
    """read(65536) waited for EOF, so a server a test left running swallowed the output, and kept running."""
    import time
    pidfile = tmp_path / "pid"
    t0 = time.time()
    code, out = validation.run_cmd(["sh", "-c", f"echo before; sleep 60 & echo $! > {pidfile}; echo after; exit 1"],
                                   str(tmp_path), 30)
    assert (code, out) == (1, "before\nafter\n") and time.time() - t0 < 4
    pid = int(pidfile.read_text())
    for _ in range(50):
        if not _alive(pid):
            break
        time.sleep(0.05)
    assert not _alive(pid)


def test_a_worker_that_lost_its_lock_stops_writing(db, repo):
    """A worker frozen past the lock TTL (a sleeping laptop pauses Docker) woke up and kept writing over the worker
    that had taken the task over: it moved the task to review, and the other worker's next step dead-lettered it."""
    t = create_tasks(db, title="Add feature", repo_ids=[repo.id])[0]
    conn, key = queue.get_redis(), queue.lock_key(t.id)

    def taken_over(req):
        if req.role == "writer":
            conn.set(key, "another-worker")  # the lock lapsed while this worker was frozen; another one took it
        return default_mock(req)
    runner_mod.set_runner(MockRunner(taken_over))
    queue.enqueue_task(t.id)  # stops at its first write after the takeover; the fresh job finds the task busy
    db.refresh(t)
    writer = db.query(AgentSession).filter_by(top_task_id=t.id, agent_role="writer").one()
    assert (t.status, writer.status) == (states.RUNNING, "running")  # nothing written after the loss
    conn.delete(key)  # the other worker is done with it
    runner_mod.set_runner(MockRunner(default_mock))
    queue.enqueue_task(t.id)
    db.refresh(t)
    assert t.status == states.REVIEW  # and the task resumes from what was saved


def test_tasks_from_before_the_clones_can_be_approved_or_retried(db, repo):
    """Older versions made the checkout a linked worktree, on a branch in the repo itself. The worker can't write to the
    repo any more, so such a task needs a new checkout to run again, but one waiting for review keeps its work."""
    def linked(task):
        bw = db.query(BranchWorktree).filter_by(task_id=task.id).one()
        shutil.rmtree(bw.path)
        repo_state.git(repo.path, "worktree", "add", "-b", bw.branch, bw.path, bw.base_sha)
        default_mock(NS(cwd=bw.path, role="writer", kind="task", prompt="", on_output=print, should_cancel=bool))
        repo_state.capture_diff(db, task, bw)
        return bw
    t = submit(db, repo)
    old_name = linked(t).branch
    review.decide(db, t, "approve", "me")
    bw = db.query(BranchWorktree).filter_by(task_id=t.id).one()
    assert t.status == states.COMPLETED and bw.branch.startswith(f"{old_name}-")  # the old branch was left as it is
    assert "mock_feature.py" in repo_state.files_at(repo.path, bw.branch)

    t = submit(db, repo)
    bw = linked(t)
    t.status = states.RUNNING
    db.commit()
    queue.enqueue_task(t.id)
    db.refresh(t)
    assert t.status == states.FAILED and "Retry" in t.error
    reset_for_retry(db, t)
    queue.enqueue_task(t.id)
    db.refresh(t)
    assert t.status == states.REVIEW and repo_state.has_checkout(bw)


def test_cancel_clicked_during_the_checks_is_not_lost(db, repo, monkeypatch):
    """The worker stopped at review before it looked at the flag. The task stayed open, and the old flag then deleted
    the checkout as soon as someone asked for changes."""
    real = validation.run_validation

    def cancel_meanwhile(db_, top, *args):
        with session_scope() as other:  # the worker holds the task's lock, so the click can only set the flag
            request_cancel(other, other.get(Task, top.id))
        return real(db_, top, *args)
    monkeypatch.setattr(validation, "run_validation", cancel_meanwhile)
    t = submit(db, repo)
    assert t.status == states.CANCELLED


def test_relevant_files_come_from_the_whole_repo(db, project, make_repo):
    """Only the first 5000 paths were considered, so in a bigger repo later directories were never picked."""
    from app.services.tasks import register_repo
    files = {f"aaa/filler_{i:04d}.txt": "x\n" for i in range(5001)}
    files["zzz/billing_report.py"] = "def billing_report():\n    return 0\n"
    big = register_repo(db, str(make_repo("big", files)), project)
    t = create_tasks(db, title="Fix the billing report", repo_ids=[big.id])[0]
    queue.enqueue_task(t.id)
    writer = db.query(Task).filter_by(parent_id=t.id, role="writer").one()
    assert "zzz/billing_report.py" in db.query(Prompt).filter_by(task_id=writer.id).one().text
