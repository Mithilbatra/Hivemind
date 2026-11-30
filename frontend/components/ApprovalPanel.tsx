"use client";
import { useState } from "react";
import { api, TaskDetail, Validation } from "@/lib/api";
import { RiskBadge } from "./ui";

export default function ApprovalPanel({ task, validation, filesChanged, diffId, diffTruncated, onDone }: { task: TaskDetail; validation: Validation[]; filesChanged: number; diffId?: number; diffTruncated?: boolean; onDone: () => void }) {
  const [reason, setReason] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const preRun = task.status === "blocked";
  const failed = task.status === "failed";
  const conflicts = task.worktree?.conflict_with ?? [];
  const last = Math.max(0, ...validation.map((v) => v.attempt));
  const lastRes = validation.filter((v) => v.attempt === last);
  const passed = lastRes.every((r) => r.passed || !r.required);
  // Force commit is a way out of a failure, so it shows only after one.
  const canForce = !!task.worktree?.active && (failed || (task.status === "waiting_for_review" && !passed));
  const needsReason = [!preRun && !failed && "request changes", canForce && "force a commit"].filter(Boolean).join(" or to ");

  async function act(action: string) {
    setBusy(true); setErr("");
    // diff_id: the server refuses to commit if the diff on screen is no longer the latest
    try { await api(`/tasks/${task.id}/approval`, { method: "POST", json: { action, reason, confirm, diff_id: diffId } }); setReason(""); setConfirm(false); onDone(); }
    catch (e) { setErr((e as Error).message); onDone(); } finally { setBusy(false); }  // reload: a refusal may come with a new diff
  }

  return (
    <div className="card needs">
      <h2>{preRun ? "Approval needed before this task runs" : failed ? "This task failed" : "Review before commit"}</h2>
      <div className="row">
        <RiskBadge score={task.risk_score} />
        {!preRun && <span className="muted">{filesChanged} file{filesChanged === 1 ? "" : "s"} changed</span>}
        {!preRun && lastRes.length > 0 && <span className={`status ${passed ? "ok" : "bad"}`}>Checks {passed ? "passed" : "failed"}</span>}
      </div>
      {task.risk_reasons.length > 0 && <ul className="small">{task.risk_reasons.map((r) => <li key={r}>{r}</li>)}</ul>}
      {conflicts.length > 0 && (
        <div className="banner warn">
          Merge conflict risk: overlapping edits with {conflicts.map((c) => `task #${c.task_id} (${c.files.join(", ")})`).join("; ")}
        </div>
      )}
      {!preRun && diffTruncated && (
        <div className="banner warn">The diff is too large to show in full. Approving commits every changed file, including the ones the Diff tab cannot show.</div>
      )}
      <div className="field mt-3">
        <label htmlFor="feedback">Feedback</label>
        <textarea id="feedback" rows={2} value={reason} onChange={(e) => setReason(e.target.value)} />
        {needsReason && <div className="hint">Needed to {needsReason}.</div>}
      </div>
      {err && <div className="banner bad">{err}</div>}
      {!failed && (
        <div className="row">
          <button className="primary" disabled={busy} onClick={() => act("approve")}>{preRun ? "Approve & run" : "Approve & commit"}</button>
          {!preRun && <button disabled={busy || !reason.trim()} onClick={() => act("request_changes")}>Request changes</button>}
          <button className="danger push" disabled={busy} onClick={() => (preRun || window.confirm(
            `Reject task #${task.id}? Branch ${task.worktree?.branch} and its checkout will be deleted. This can't be undone.`)) && act("reject")}>Reject</button>
        </div>
      )}
      {canForce && (
        <div className="row mt-3">
          <label className="check"><input type="checkbox" checked={confirm} onChange={(e) => setConfirm(e.target.checked)} />I understand this skips the failed checks</label>
          <button className="danger" disabled={busy || !confirm || !reason.trim()} onClick={() => act("force_commit")}>Force commit</button>
        </div>
      )}
    </div>
  );
}
