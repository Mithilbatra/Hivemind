"use client";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, LogLine, Logs, request } from "@/lib/api";

const PAGE = 1000;

export default function LogViewer({ taskId, live }: { taskId: number; live: boolean }) {
  const [session, setSession] = useState<number | "">("");
  const [lines, setLines] = useState<LogLine[]>([]);
  const [sessions, setSessions] = useState<Logs["sessions"]>([]);
  const offset = useRef(0);
  const follow = useRef(true);  // keep the newest line in view, unless the reader scrolled up
  const box = useRef<HTMLDivElement>(null);
  const [err, setErr] = useState("");

  async function downloadFull(id: number) {  // the page shows the first part; the whole log is a file on the server
    setErr("");
    try {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(await (await request(`/tasks/${taskId}/sessions/${id}/log`)).blob());
      a.download = `session-${id}.log`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 10_000);  // revoking at once can cancel the download
    } catch (e) { setErr((e as Error).message); }
  }

  useEffect(() => { offset.current = 0; setLines([]); }, [session, taskId]);
  useEffect(() => {
    let stop = false, busy = false;
    async function pull() {
      if (busy) return;  // a second request from the same offset would add the same lines again
      busy = true;
      try {
        let more = true;
        while (more) {
          const q = new URLSearchParams({ offset: String(offset.current), limit: String(PAGE) });
          if (session !== "") q.set("session_id", String(session));
          const r = await api<Logs>(`/tasks/${taskId}/logs?${q}`);
          if (stop) return;
          setSessions(r.sessions);
          if (r.lines.length) {
            const b = box.current!;
            follow.current = b.scrollHeight - b.scrollTop - b.clientHeight < 20;
            offset.current = r.next_offset;
            setLines((l) => [...l, ...r.lines]);
          }
          more = r.lines.length === PAGE;
        }
      } catch { /* shown as empty log */ } finally { busy = false; }
    }
    pull();
    const id = live ? setInterval(pull, 2000) : undefined;
    return () => { stop = true; if (id) clearInterval(id); };
  }, [taskId, session, live]);
  // A layout effect, so the view is at the end again before the next page arrives and measures it
  useLayoutEffect(() => { if (follow.current) box.current?.scrollTo(0, box.current.scrollHeight); }, [lines.length]);

  return (
    <>
      <div className="toolbar">
        <select aria-label="Session" value={session} onChange={(e) => setSession(e.target.value ? Number(e.target.value) : "")}>
          <option value="">All sessions</option>
          {sessions.map((s) => <option key={s.id} value={s.id}>#{s.id} {s.role} ({s.status})</option>)}
        </select>
        <span className="muted small">{lines.length} lines{live ? " · live" : ""}</span>
        {session !== "" && <button onClick={() => downloadFull(session)}>Full log</button>}
      </div>
      {err && <div className="banner bad">{err}</div>}
      <div className="log mono" ref={box}>
        {lines.length ? lines.map((l, i) => (
          <div key={i} className={l.stream === "stderr" ? "err" : l.stream === "system" ? "sys" : ""}>
            {session === "" && <span className="dim">[{l.session_id}] </span>}{l.text}
          </div>
        )) : <span className="muted">No output captured.</span>}
      </div>
    </>
  );
}
