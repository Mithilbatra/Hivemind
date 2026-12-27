# Hivemind

<p><img src="frontend/app/icon.svg" width="64" alt="Hivemind logo: a honeycomb cell holding a small network"></p>

**Many agents, one mind.** Hivemind is a self-hosted hive for coding agents, built around a coding-agent CLI. Submit a task in plain language; the system plans it as a DAG of subtasks, gathers repo context, runs agent sessions in an isolated clone of your repo, validates with your tests/lint/typecheck/build, retries on failure, gates risky work behind human approval, and keeps a full audit trail.

* Backend: Python 3.12, FastAPI, SQLAlchemy 2 + Alembic, Postgres 16, Redis + RQ
* Frontend: Next.js 16 (App Router), React 19, TypeScript
* Runtime: Docker Compose (`db`, `redis`, `api`, `worker`, `web`)

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the design and [samples/workflows.md](samples/workflows.md) for walkthroughs.

## Screenshots

**Overview**: what needs you comes first, then what the agents are working on, each project's board and a live activity feed.

![Overview: four tasks waiting for review or approval, two being planned by agents, finished and stopped tasks, and the activity feed](docs/screenshots/overview.png)

**Review before commit**: risk score, validation result, overlap warnings with other tasks, and the diff. Nothing is committed until you approve.

![A task waiting for review: approval panel with risk reasons, a merge-conflict warning and the diff with line numbers](docs/screenshots/task-review.png)

**Validation and retry**: the first attempt failed its tests, the failure went back to the agent as a debug prompt, and the second attempt passed.

![Validation tab: attempt 1 failed with an assertion error, attempt 2 passed](docs/screenshots/task-validation.png)

| Tasks | Sign in |
|---|---|
| ![Task list with status, risk and priority for each task](docs/screenshots/tasks.png) | ![Hivemind sign-in page](docs/screenshots/login.png) |

Screenshots use the built-in demo agent (`AGENT_MODE=mock`), which is why every task edits the same placeholder file.

## Run it

Requires Docker with Compose v2. Keep the project out of a synced folder (iCloud Desktop & Documents, Dropbox): sync makes "name 2.ext" copies of files, which pytest collects and `git add` picks up, and it can damage `.git`. Moving the folder is safe; the Docker volumes keep their names.

```bash
make up          # first run writes .env (random secrets and admin password, your user id), creates samples/repos/demo-app, starts everything
```

Open http://localhost:47213 and sign in as `admin` with the password `make setup` printed (it is `ADMIN_PASSWORD` in `.env`; change it there and restart the API to rotate it). API docs: http://localhost:8000/docs. Both ports listen on 127.0.0.1 only, and both refuse requests whose `Host` is not localhost (a guard against DNS rebinding; set `ALLOWED_HOSTS` for the API if you put it behind another name). Ten failed logins for a user from one address lock that address out for 15 minutes (counted per address, so code an agent runs in the worker cannot lock you out of the UI).

The home page is the **Overview**: a board per project (needs you, working, queued, done, stopped), one card per agent role (planner, researcher, writer, tester, reviewer) showing what each is working on right now and what its last output line says, and a live activity feed. A dot in the header turns red when no worker is running; the queue numbers are under Settings. Up to `WORKER_CONCURRENCY` tasks (default 4) run at the same time, so several agents work in parallel.

**Projects** group tasks under one big goal. Create one on the Overview ("New project"), give it a goal, and add tasks to it. Every agent prompt includes the project goal and a list of the other in-flight tasks in the project with the files they are editing, so agents working in parallel stay out of each other's way.

The default `.env` uses `AGENT_MODE=mock`, a scripted fake agent, so the whole pipeline (plan, session, validation, retry, review, commit) runs without any credentials. A banner under the header says so while it is on. `MOCK_FAIL_FIRST=true` makes the first implementation attempt fail validation so you can watch the retry loop.

Try it from the CLI (needs `jq`):

```bash
samples/submit.sh 0     # "Add a farewell function" against samples/repos/demo-app
```

### Using a real agent

Set in `.env`:

```
AGENT_MODE=cli
AGENT_COMMAND=<your agent CLI and flags>   # reads the prompt on stdin, runs headless in the task's checkout
```

With `AGENT_MODE=cli` and no `AGENT_COMMAND`, new tasks are refused with an error instead of failing one session at a time.

The worker container needs that CLI installed and logged in, which the stock image does not do. Extend `backend/Dockerfile` (or build a derived image) to install it and pass its credentials to the `worker` service. The runner understands stream-json output (tool calls and a final result event); anything else is captured as plain text. With `AGENT_TOOL_FLAGS=true` each role's tool policy is appended as `--allowedTools` / `--disallowedTools`; set it to `false` if your CLI uses other flags (read-only is then enforced only by the post-session check below).

### Your own repositories

Put repos under `REPOS_DIR` (mounted at `/repos` in the containers), or point `REPOS_DIR` at the directory that holds them. Register one in **Settings → Repositories** or by typing its path in the task form. Anything outside `ALLOWED_REPO_ROOTS` is refused.

### Development without rebuilding images

```bash
cd backend && python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/pytest tests                           # no Docker needed (SQLite + fakeredis)
.venv/bin/ruff check .
cd ../frontend && npm install && npm test && npm run typecheck && npm run build
```

The same checks (plus a migration drift check, and the frontend on Node 20, 22 and 24) run in GitHub Actions on every pull request: `.github/workflows/ci.yml`.

## Key API endpoints (all under `/api`, bearer token from `POST /auth/login`)

| Method | Path | Purpose |
|---|---|---|
| POST | `/auth/logout` | Sign out: ends all of your sessions, on every device |
| POST | `/tasks` | Create task(s) (one per repo when several are given) |
| GET | `/tasks`, `/tasks/{id}` | List (filters: `status`, `repo_id`, `q`) / detail with subtask DAG, approvals, branch |
| PATCH | `/tasks/{id}/status` | Manual change: `cancelled`, `queued` (retry), `blocked` (hold) |
| POST | `/tasks/{id}/run`, `/retry`, `/cancel` | Lifecycle controls; `run` also resumes a task whose worker died |
| POST | `/tasks/{id}/approval` | `approve`, `reject`, `request_changes`, `force_commit` (needs `reason` and `confirm`) |
| GET | `/tasks/{id}/logs` `/diff` `/validation` `/events` | Output (paged, first 200k chars per session), latest diff, validation report, audit timeline |
| GET | `/tasks/{id}/sessions/{sid}/log` | A session's whole log file ("Full log" in the Logs tab) |
| GET | `/sessions?task_id=` | Agent sessions with their tool calls |
| POST/GET | `/repos`, `/repos/{id}/context` | Register repos; build / read cached repo context |
| GET | `/hub` | Hive snapshot: active sessions per role with a readable "doing now" line, per-project boards, event feed, workers |
| GET/POST/PUT | `/projects`, GET `/agents`, `/settings`, `/dead-letter` | Projects (name, goal, checks), configuration, dead-letter list |
| GET | `/health`, `/health/ready` (no login), `/health/workers` | Liveness, readiness (DB + Redis), queue depth and workers |

## How Hivemind works

1. **Create.** The API checks the repo is a git repo with commits under the allowed roots, that the target branch exists, and that any validation commands pass the allowlist, stores the task as `queued` and enqueues one job. One worker at a time owns a task through a Redis lock with a 60 s TTL that a heartbeat keeps alive; API actions (approve, retry, cancel) take the same lock, so they never race a worker mid-step.
2. **Risk gate** (`blocked`). Declared risk `high`/`critical` requires a human *pre-run* approval (risky words in the description raise the risk score shown at review, but do not gate the run). A blocked task has no checkout and no agent session yet; approving starts planning, rejecting leaves nothing behind.
3. **Plan** (`planning`). The task gets its own clone of the repo, on a branch `hivemind/task-<id>` that starts at the target branch (if your repo has a branch with that name from an earlier database, a suffix is added instead of reusing it). Repo context (tree, manifests, tests, git log, module summary) is read from the base commit's git objects, so it matches the task's branch, ignores uncommitted edits in your checkout and never follows symlinks; it is cached per commit. The read-only planner agent is asked for a JSON DAG; if it is missing or invalid (cycle, unknown dependency) a deterministic template for feature/bugfix is used and the fallback is logged. If the planner edits files, the task fails. Every prompt also carries the project goal and the other agents' in-flight tasks. Subtasks are routed to roles: researcher, planner, writer, tester, reviewer.
4. **Run** (`assigned` → `running`). Subtasks execute in dependency order inside that one checkout. Each gets a session with a structured prompt (task, acceptance criteria, constraints, validation commands, repo summary, relevant files, earlier steps), within a character budget. stdout/stderr, tool calls and a cumulative diff are captured. After each session the changed files are compared with the role's policy: a read-only role that touches files, or the tester editing non-test files, fails the session. Crashed or failed sessions retry with exponential backoff.
5. **Validate** (`validation`). The project's checks run (or are auto-detected from manifests). Commands are parsed to argv and must pass the allowlist; no shell; only the last 8000 characters of output are kept. On a failure the output tail is sent back to the writer as a focused debug prompt, up to `max_retries`. A check that cannot start at all (missing executable, blocked by the allowlist) fails the task at once, since no code change can fix it. Exhausted retries fail the task closed and put it in the dead-letter list.
6. **Review** (`waiting_for_review`). Diff, summary, validation status, risk score and conflict warnings are shown. Approve puts exactly the diff you reviewed on the task's branch in your repo, as one commit, and removes the checkout. Files written after that diff are left out, and if the diff did not show the files' real content, nothing is committed and the right diff is shown instead. Reject deletes the checkout; request changes sends feedback to the writer and loops back through validation; force commit bypasses a failed validation (reason + confirmation, audit-logged).
7. **Audit.** Every status change, command, session, retry, decision and warning is an `audit_events` row, shown as the task timeline.

## Known tradeoffs and caveats

* **Nothing is merged or pushed.** Approval adds the branch `hivemind/task-<id>` to your repo, the only thing Hivemind writes there; merging or opening a PR is yours. GitHub/GitLab integration is not built.
* **Subtasks run serially inside one checkout.** Parallelism is across tasks and repos, not within a task's DAG. Concurrent tasks on one repo each have their own checkout, and overlapping edited files raise a warning, but nothing is auto-merged.
* **Tool restriction depends on the agent CLI.** The allowed/denied tool lists are only enforced if the CLI honours the flags. The post-session file check is the backstop, and it detects a violation after it happened (the task fails; the file is not reverted).
* **Agent-written code runs next to the control plane.** Validation (`npm test`, `pytest`) and the agent CLI run as the worker's user inside the worker container, which can reach Postgres, Redis and the API. They hold none of their credentials: child processes get an environment without Hivemind's secrets, the worker's own processes are non-dumpable (so `/proc/<pid>/environ` and their memory are closed to those children), Redis needs a password, no secret is on a command line, and the stack refuses to start with a missing or example password. Your repos are mounted read-only there, so agent code can't leave a hook or setting in a repo's `.git` that git would later run on your machine. A real boundary (agents and checks in a separate container with no route to these services) is not built; until then, review diffs before approving and don't point Hivemind at repos you don't trust.
* **Single tenant.** One admin user from the environment, signed bearer token (signing out ends every session), no per-user permissions. `make setup` writes a random `SECRET_KEY` and admin password; a placeholder key is replaced by a random one at startup (logins then reset on restart).
* **A worker that dies mid-task** (container restart, OOM) frees the task within 60 s, and RQ notices the dead job within about two minutes and retries it (twice at most): the task resumes from its last finished step, otherwise it lands in the dead-letter list. If even that could not be saved (the database was down), the task keeps its status: press **Resume** on its page. A worker that only froze (a sleeping laptop pauses Docker) and wakes up after another one took over stops before writing anything. Sessions it left running are marked `abandoned`. All services restart automatically (`restart: unless-stopped`). Session log files stop at 50M characters.
* **The worker image ships Python and git only.** Validation runs inside it, so `npm test` or `python -m pytest` fail until you add your toolchain (Node, pytest, …) to `backend/Dockerfile`. Such tasks fail at once with "check could not run". The image installs the exact versions in `backend/requirements.lock`.
* **Checkouts live in the `orch-data` volume, not next to your repo.** Each is a clone that borrows your repo's git objects: it breaks if you move the repo, or rewrite its history and prune the old commits, while the task is open. Your private git settings and `.git/info/exclude` don't apply in it, so put ignore rules in `.gitignore`. A git repository that an agent creates inside the project is saved as a plain folder, without its own history; a submodule stays a link, so edits inside one are not saved. The checkout holds a full copy of the repo's files: a task waiting for review keeps its checkout until you decide, and a failed one keeps it for Retry and Force commit until you click **Discard checkout**. Settings shows how many checkouts are on disk and the free space.
* **No live streaming.** The UI polls every 2–3 s; agent output reaches the database about once a second.
* **Not verified against a real agent CLI** in this build (no credentials in the build environment). The CLI runner is tested against a stand-in script covering stdin prompt, stream-json parsing, timeout, cancellation and tool flags.

Not built: PR/branch management beyond local branches, cost/SLA tracking, OpenTelemetry, pgvector memory, metrics dashboard, task templates beyond the planner defaults.

## Assumptions

Git repos are local directories; the default branch is whatever is checked out when the repo is registered; commits are authored as `GIT_AUTHOR_NAME`/`GIT_AUTHOR_EMAIL`; an empty `validation_commands` means auto-detect, and if nothing is detected the task still requires review and its risk score goes up.

## Licence

[MIT](LICENSE). Built by [Mithil Batra](https://github.com/Mithilbatra).
