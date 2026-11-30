import { AuditEvent } from "@/lib/api";
import { humanize } from "./ui";

const TONE = (e: AuditEvent) =>
  /fail|dead_letter|violation|blocked|cancel/.test(e.type) ? "bad"
  : /conflict|retry|approval_required|no_validation|fallback/.test(e.type) ? "warn"
  : /committed|approval_decision|plan_created/.test(e.type) ? "ok" : "";

const when = (ts: string) => new Date(ts).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "medium" });

export default function Timeline({ events }: { events: AuditEvent[] }) {
  if (!events.length) return <p className="muted">No events yet.</p>;
  return (
    <ul className="timeline">
      {events.map((e) => (
        <li key={e.id} className={TONE(e)}>
          <div><b>{humanize(e.type)}</b> <span className="muted small">{when(e.ts)} · {e.actor.replace(/^\w+:/, "")}{e.task_id ? ` · #${e.task_id}` : ""}</span></div>
          {e.message && <div className="small">{e.message}</div>}
        </li>
      ))}
    </ul>
  );
}
