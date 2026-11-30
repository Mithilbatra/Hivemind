"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import TaskForm from "@/components/TaskForm";
import { Role, StatusBadge, humanize } from "@/components/ui";
import { Hub, HubAgent, HubEvent, HubSession, HubTask, Project, Repo, api } from "@/lib/api";
import { ago, usePoll, useTitle } from "@/lib/hooks";

// "Needs you" comes first: it is the one column that waits on a person.
const COLUMNS: { title: string; statuses: string[]; cap?: number; needs?: boolean }[] = [
  { title: "Needs you", statuses: ["blocked", "waiting_for_review"], needs: true },
  { title: "Working", statuses: ["running", "validation"] },
  { title: "Queued", statuses: ["queued", "planning", "assigned"] },
  { title: "Done", statuses: ["completed"], cap: 8 },
  { title: "Stopped", statuses: ["failed", "cancelled"], cap: 8 },
];

function useNow(ms = 1000) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), ms); return () => clearInterval(id); }, [ms]);
  return now;
}

function elapsed(from: string, now: number) {
  const s = Math.max(0, Math.floor((now - new Date(from).getTime()) / 1000));
  return s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

function Job({ s, now }: { s: HubSession; now: number }) {
  return (
    <div className="job">
      <Link href={`/tasks/${s.top_task_id}`}>#{s.top_task_id} {s.top_title}</Link>
      {s.task_title && s.task_title !== s.top_title && <span className="muted"> → {s.task_title}</span>}
      <div className="muted">
        {s.kind && s.kind !== "task" ? `${s.kind} · ` : ""}{s.attempt > 1 ? `attempt ${s.attempt} · ` : ""}{s.repo} · {elapsed(s.started_at, now)}
      </div>
      <div className="doing" title={s.doing}>{s.doing || "starting…"}</div>
    </div>
  );
}

function AgentCard({ a, now }: { a: HubAgent; now: number }) {
  const n = a.active.length;
  const done = a.stats.succeeded ?? 0;
  const failed = (a.stats.failed ?? 0) + (a.stats.timeout ?? 0) + (a.stats.abandoned ?? 0);
  const last = a.recent[0];
  return (
    <div className="agent">
      <div className="agent-head">
        <h3><Role role={a.role} /></h3>
        <span className="muted">{a.can_write ? (a.test_files_only ? "Test files only" : "Can edit") : "Read-only"}</span>
      </div>
      <div className="muted">{a.description}</div>
      {n ? <b>Working on {n} task{n > 1 ? "s" : ""}</b> : <span className="muted">Idle</span>}
      {a.active.map((s) => <Job key={s.id} s={s} now={now} />)}
      {!n && last && (
        <div className="muted">
          Last: <Link href={`/tasks/${last.top_task_id}`}>#{last.top_task_id} {last.task_title || last.top_title}</Link>{" "}
          <StatusBadge status={last.status} /> · {ago(last.ended_at)}
        </div>
      )}
      <div className="muted">{done} sessions done · {failed} failed</div>
    </div>
  );
}

function TaskCard({ t }: { t: HubTask }) {
  const pct = t.progress.total ? Math.round((100 * t.progress.done) / t.progress.total) : 0;
  return (
    <Link href={`/tasks/${t.id}`} className="tcard">
      <div className="tcard-title">{t.title}</div>
      <div className="muted">#{t.id} · {t.repo}</div>
      {t.progress.total > 0
        ? <><div className="bar" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}><i style={{ width: `${pct}%` }} /></div>
          <div className="muted">{t.progress.done} of {t.progress.total} steps</div></>
        : <div className="muted">Not planned yet</div>}
      <div className="tcard-meta">
        {t.agent ? <><Role role={t.agent.role} /><span className="muted">{t.agent.subtask}</span></> : <StatusBadge status={t.status} />}
        {t.conflict && <span className="muted" title="Another task edits the same files">Overlaps another task</span>}
        {t.dead_letter && <span className="muted">Needs attention</span>}
      </div>
    </Link>
  );
}

function ProjectBoard({ p, repos, projects, onCreated }: {
  p: Hub["projects"][number]; repos: Repo[]; projects: Project[]; onCreated: () => void;
}) {
  const [adding, setAdding] = useState(false);
  const total = Object.values(p.counts).reduce((a, b) => a + b, 0);  // counts cover tasks beyond the ones loaded
  return (
    <section className="card">
      <div className="card-head">
        <h2>{p.name}</h2>
        <span className="muted">{p.counts.completed ?? 0} of {total} done</span>
        <button className="push" onClick={() => setAdding(!adding)}>{adding ? "Close" : "New task"}</button>
      </div>
      {p.description && <p className="goal"><span className="muted">Goal:</span> {p.description}</p>}
      {adding && <TaskForm repos={repos} projects={projects} projectId={p.id} onCreated={() => { setAdding(false); onCreated(); }} />}
      {p.tasks.length === 0
        ? <p className="muted mt-3">No tasks yet.</p>
        : (
          <div className="board">
            {COLUMNS.map((c) => {
              const ts = p.tasks.filter((t) => c.statuses.includes(t.status));
              const shown = c.cap ? ts.slice(0, c.cap) : ts;
              const n = c.statuses.reduce((sum, s) => sum + (p.counts[s] ?? 0), 0);
              return (
                <div key={c.title} className="col">
                  <h3 className={c.needs && n ? "needs" : undefined}>{c.title} · {n}</h3>
                  {shown.map((t) => <TaskCard key={t.id} t={t} />)}
                  {n > shown.length && <Link className="small" href="/tasks">{n - shown.length} more</Link>}
                </div>
              );
            })}
          </div>
        )}
    </section>
  );
}

function Feed({ events }: { events: HubEvent[] }) {
  return (
    <ul className="feed">
      {events.map((e) => {
        const [kind, who] = e.actor.includes(":") ? e.actor.split(":", 2) : ["system", "System"];
        return (
          <li key={e.id}>
            <div className="feed-head"><b>{humanize(e.type)}</b><span className="muted">{ago(e.ts)}</span></div>
            {e.message && <div>{e.message}</div>}
            <div className="muted">
              {kind === "agent" ? <Role role={who} /> : who}
              {e.top_task_id && <> · <Link href={`/tasks/${e.top_task_id}`}>#{e.top_task_id} {e.task_title}</Link></>}
            </div>
          </li>
        );
      })}
      {!events.length && <li className="muted">Nothing has happened yet.</li>}
    </ul>
  );
}

function NewProject({ onDone }: { onDone: () => void }) {
  const [name, setName] = useState("");
  const [goal, setGoal] = useState("");
  const [err, setErr] = useState("");
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    try { await api("/projects", { method: "POST", json: { name, description: goal } }); onDone(); }
    catch (e) { setErr((e as Error).message); }
  }
  return (
    <form className="card" onSubmit={submit}>
      <h2>New project</h2>
      <p className="muted">A project is one goal, split into tasks. Every agent working on one of them sees the goal and what the other agents are editing.</p>
      <div className="field"><label>Name</label><input required value={name} onChange={(e) => setName(e.target.value)} placeholder="Booking app" /></div>
      <div className="field"><label>Goal</label><textarea rows={3} value={goal} onChange={(e) => setGoal(e.target.value)} placeholder="A booking app with accounts, a calendar view and payments; all tests pass." /></div>
      {err && <div className="banner bad">{err}</div>}
      <button className="primary">Create project</button>
    </form>
  );
}

export default function Overview() {
  useTitle("Overview");
  const now = useNow();
  const [creating, setCreating] = useState(false);
  const { data: hub, error, reload } = usePoll(() => api<Hub>("/hub"), 2000);
  const { data: repos, reload: reloadRepos } = usePoll(() => api<Repo[]>("/repos"), 0);
  const { data: projects, reload: reloadProjects } = usePoll(() => api<Project[]>("/projects"), 0);
  if (error && !hub) return <div className="banner bad">{error}</div>;
  if (!hub) return <p className="muted">Loading…</p>;

  const count = (...statuses: string[]) => hub.projects.reduce((n, p) => n + statuses.reduce((m, s) => m + (p.counts[s] ?? 0), 0), 0);
  const needsYou = count("blocked", "waiting_for_review");
  return (
    <>
      {error && <div className="banner warn">Live updates paused: {error}</div>}
      <div className="page-head">
        <h1>Overview</h1>
        <span className="muted">
          <span className={needsYou ? "needs-text" : undefined}>{needsYou} {needsYou === 1 ? "needs" : "need"} you</span>
          {" · "}{count("running", "validation")} running · {count("queued", "planning", "assigned")} queued
        </span>
        <button className="push" onClick={() => setCreating(!creating)}>{creating ? "Close" : "New project"}</button>
      </div>
      {creating && <NewProject onDone={() => { setCreating(false); reload(); reloadProjects(); }} />}
      <div className="hub">
        <div>
          {hub.projects.map((p) => (
            <ProjectBoard key={p.id} p={p} repos={repos ?? []} projects={projects ?? []} onCreated={() => { reload(); reloadRepos(); }} />
          ))}
          <h2 className="section-title">Agents</h2>
          <div className="agents">{hub.agents.map((a) => <AgentCard key={a.role} a={a} now={now} />)}</div>
        </div>
        <aside className="card">
          <h2>Activity</h2>
          <Feed events={hub.events} />
        </aside>
      </div>
    </>
  );
}
