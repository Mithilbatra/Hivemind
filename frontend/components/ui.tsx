import type { CSSProperties, KeyboardEvent } from "react";

const TONE: Record<string, string> = {
  completed: "ok", succeeded: "ok", approved: "ok", passed: "ok",
  failed: "bad", cancelled: "bad", rejected: "bad", timeout: "bad",
  blocked: "warn", waiting_for_review: "warn", pending: "warn", changes_requested: "warn", forced: "warn",
  running: "info", validation: "info", planning: "info", assigned: "info",
};

// The words a person would use for statuses, audit events and approval kinds.
const WORDS: Record<string, string> = {
  waiting_for_review: "Needs review", validation: "Validating", timeout: "Timed out",
  task_created: "Task created", plan_created: "Plan ready", plan_fallback: "Used the template plan",
  approval_required: "Approval needed", approval_decision: "Review decision", status_changed: "Status changed",
  worktree_created: "Branch created", session_started: "Agent started", session_finished: "Agent finished",
  session_abandoned: "Agent session abandoned", command: "Check started", command_blocked: "Check blocked",
  validation_result: "Check result", no_validation_configured: "No checks configured", policy_violation: "Policy violation",
  conflict_warning: "Overlapping edits", retry: "Retrying", review_stale: "Changed after review", committed: "Committed",
  commit_skipped: "Nothing to commit", force_commit: "Force-committed", cancel_requested: "Cancel requested",
  dead_letter: "Failed for good", pre_run: "Before run", pre_commit: "Before commit",
};
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
export const humanize = (s: string) => WORDS[s] ?? cap(s.replace(/_/g, " "));

export function StatusBadge({ status }: { status: string }) {
  return <span className={`status ${TONE[status] ?? ""}`}>{humanize(status)}</span>;
}

export function RiskBadge({ score }: { score: number }) {
  const tone = score >= 60 ? "bad" : score >= 35 ? "warn" : "";
  return <span className={`status ${tone}`} title="Risk score, 0 to 100">Risk {Math.round(score)}</span>;
}

/** An agent role: a small dot in the role's colour, then its name. */
export function Role({ role }: { role: string }) {
  return <span className="role" style={{ "--role": `var(--r-${role}, var(--muted))` } as CSSProperties}>{role}</span>;
}

export function Tabs<T extends string>({ tabs, value, onChange }: { tabs: T[]; value: T; onChange: (t: T) => void }) {
  // The ARIA tabs pattern: arrow keys move between tabs, Tab moves on to the content.
  function onKey(e: KeyboardEvent<HTMLButtonElement>, i: number) {
    const d = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
    if (!d) return;
    const j = (i + d + tabs.length) % tabs.length;
    onChange(tabs[j]);
    (e.currentTarget.parentElement?.children[j] as HTMLElement | undefined)?.focus();
  }
  return (
    <div className="tabs" role="tablist">
      {tabs.map((t, i) => (
        <button key={t} role="tab" aria-selected={t === value} tabIndex={t === value ? 0 : -1}
          onClick={() => onChange(t)} onKeyDown={(e) => onKey(e, i)}>{cap(t)}</button>
      ))}
    </div>
  );
}
