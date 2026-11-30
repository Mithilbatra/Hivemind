"use client";
import { useState } from "react";
import { AgentDef, Project, Repo, Runtime, Task, Workers, api } from "@/lib/api";
import { Role, StatusBadge } from "@/components/ui";
import { usePoll, useTitle } from "@/lib/hooks";
import { checksFromText, checksToText } from "@/lib/parse";

function ProjectEditor({ p, onSaved }: { p: Project; onSaved: () => void }) {
  const [cmds, setCmds] = useState(checksToText(p.validation_commands));
  const [goal, setGoal] = useState(p.description);
  const [roots, setRoots] = useState(p.allowed_roots.join("\n"));
  const [retries, setRetries] = useState(p.max_retries);
  const [msg, setMsg] = useState("");
  async function save() {
    // Keep flags the text form can't show (required, timeout) for commands that were already there.
    const prev = new Map(p.validation_commands.map((c) => [c.command, c]));
    const validation_commands = checksFromText(cmds).map((c) => ({ ...c, ...prev.get(c.command), kind: c.kind }));
    try {
      await api(`/projects/${p.id}`, { method: "PUT", json: { name: p.name, description: goal, allowed_roots: roots.split("\n").map((s) => s.trim()).filter(Boolean), validation_commands, max_retries: retries } });
      setMsg("Saved"); onSaved();
    } catch (e) { setMsg((e as Error).message); }
  }
  return (
    <div className="card">
      <h2>Project: {p.name}</h2>
      <div className="field"><label>Goal</label>
        <textarea rows={2} value={goal} onChange={(e) => setGoal(e.target.value)} />
        <div className="hint">Every agent working on this project sees it.</div></div>
      <div className="grid2">
        <div className="field"><label>Validation commands</label>
          <textarea rows={5} className="mono" value={cmds} onChange={(e) => setCmds(e.target.value)} placeholder={"test: python -m pytest -q\nlint: ruff check ."} />
          <div className="hint">One per line, as “kind: command”. Leave empty to detect them from the repo’s manifests.</div></div>
        <div>
          <div className="field"><label>Extra repo roots</label>
            <textarea rows={2} className="mono" value={roots} onChange={(e) => setRoots(e.target.value)} />
            <div className="hint">Optional. Each must be inside the server’s allowed roots.</div></div>
          <div className="field"><label>Max retries</label>
            <input type="number" min={0} max={10} value={retries} onChange={(e) => setRetries(Number(e.target.value))} />
            <div className="hint">How many times failed checks go back to the agent.</div></div>
        </div>
      </div>
      <div className="row"><button className="primary" onClick={save}>Save</button><span className="muted small">{msg}</span></div>
    </div>
  );
}

export default function Settings() {
  useTitle("Settings");
  const { data: projects, reload } = usePoll(() => api<Project[]>("/projects"), 0);
  const { data: repos, reload: reloadRepos } = usePoll(() => api<Repo[]>("/repos"), 0);
  const { data: agents } = usePoll(() => api<AgentDef[]>("/agents"), 0);
  const { data: dead, reload: reloadDead } = usePoll(() => api<Task[]>("/dead-letter"), 5000);
  const { data: rt } = usePoll(() => api<Runtime>("/settings"), 0);
  const { data: w, error: wErr } = usePoll(() => api<Workers>("/health/workers"), 10000);
  const [path, setPath] = useState("");
  const [err, setErr] = useState("");
  const [deadErr, setDeadErr] = useState("");
  async function addRepo() {
    setErr("");
    try { await api("/repos", { method: "POST", json: { path } }); setPath(""); reloadRepos(); } catch (e) { setErr((e as Error).message); }
  }
  async function retry(id: number) {
    setDeadErr("");
    try { await api(`/tasks/${id}/retry`, { method: "POST" }); } catch (e) { setDeadErr(`#${id}: ${(e as Error).message}`); }
    reloadDead();
  }
  const runtime: [string, string][] = rt ? [
    ["Agent mode", rt.agent_mode],
    ["Agent command", rt.agent_command],
    ["Allowed repo roots", (rt.allowed_repo_roots ?? []).join(", ")],
    ["Session timeout", `${rt.session_timeout_s} s`],
    ["Check timeout", `${rt.validation_timeout_s} s`],
    ["Default max retries", String(rt.default_max_retries)],
    ["Retry backoff", `${rt.retry_backoff_s} s`],
    ["Checkouts on disk", `${rt.checkouts.on_disk}${rt.checkouts.disk_free_gb == null ? "" : `, ${rt.checkouts.disk_free_gb} GB free`}`],
    ["Allowed commands", rt.command_allowlist.join(", ")],
  ] : [];
  return (
    <>
      <div className="page-head"><h1>Settings</h1></div>
      <div className="card">
        <h2>Workers</h2>
        {wErr ? <div className="banner bad">Queue unavailable: {wErr}</div> : (
          <table className="kv"><tbody>
            <tr><th>Online</th><td>{!w ? "…" : w.workers.length ? `${w.workers.length} (${w.workers.map((x) => x.state).join(", ")})`
              : <span className="bad-text">None. Tasks wait in the queue until a worker starts.</span>}</td></tr>
            <tr><th>Queued jobs</th><td>{w?.queued ?? "…"}</td></tr>
            <tr><th>Failed jobs</th><td>{w?.failed ?? "…"}</td></tr>
          </tbody></table>
        )}
      </div>
      {(projects ?? []).map((p) => <ProjectEditor key={p.id} p={p} onSaved={reload} />)}
      <div className="card">
        <h2>Repositories</h2>
        <table><tbody>{(repos ?? []).map((r) => <tr key={r.id}><td><b>{r.name}</b></td><td className="mono">{r.path}</td><td className="muted">{r.default_branch}</td></tr>)}</tbody></table>
        <div className="row mt-3">
          <input className="grow" aria-label="Repository path" value={path} onChange={(e) => setPath(e.target.value)} placeholder="/repos/my-app" />
          <button onClick={addRepo} disabled={!path}>Add repository</button>
        </div>
        <div className="hint">Must be a git repository inside the allowed roots.</div>
        {err && <div className="banner bad mt-2">{err}</div>}
      </div>
      <div className="card">
        <h2>Needs attention</h2>
        <p className="muted">Tasks that failed for good, after a worker crash or too many failed checks. Fix the cause, then retry.</p>
        {deadErr && <div className="banner bad">{deadErr}</div>}
        {dead && !dead.length && <p className="muted">None.</p>}
        <table><tbody>{(dead ?? []).map((t) => (
          <tr key={t.id}><td>#{t.id}</td><td>{t.title}</td><td><StatusBadge status={t.status} /></td><td className="small">{t.error}</td><td><button onClick={() => retry(t.id)}>Retry</button></td></tr>
        ))}</tbody></table>
      </div>
      <div className="card">
        <h2>Agents</h2>
        <table><thead><tr><th>Role</th><th>Access</th><th>Description</th></tr></thead>
          <tbody>{(agents ?? []).map((a) => <tr key={a.role}><td><Role role={a.role} /></td><td>{a.can_write ? (a.writable_globs.length ? "Test files only" : "Can edit") : "Read-only"}</td><td>{a.description}</td></tr>)}</tbody></table>
      </div>
      <div className="card">
        <h2>Runtime</h2>
        <p className="muted">Set with environment variables on the server.</p>
        <table className="kv"><tbody>{runtime.map(([k, v]) => <tr key={k}><th>{k}</th><td>{v || "–"}</td></tr>)}</tbody></table>
      </div>
    </>
  );
}
