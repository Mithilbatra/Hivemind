"use client";
import { useMemo, useState } from "react";
import { Diff } from "@/lib/api";
import { DiffFile, splitDiff } from "@/lib/parse";

const STATUS: Record<DiffFile["status"], string> = { added: "Added", deleted: "Deleted", renamed: "Renamed", modified: "Modified" };

export default function DiffViewer({ diff }: { diff: Diff }) {
  // diff.files lists every changed file; the stored patch text can stop early, so later files may have no lines here
  const parsed = useMemo(() => new Map((diff ? splitDiff(diff.patch) : []).map((f) => [f.path, f])), [diff]);
  const [sel, setSel] = useState(0);
  if (!diff || !diff.files.length) return <p className="muted">No changes captured yet.</p>;
  const cur = diff.files[Math.min(sel, diff.files.length - 1)];
  const file = parsed.get(cur.path);
  const cutOff = diff.truncated ? [...parsed.keys()].pop() : undefined;  // the cut lands inside this file
  const state = (p: string) => {
    const f = parsed.get(p);
    return f ? `${STATUS[f.status]}${p === cutOff ? ", cut off" : ""}` : "Not shown";
  };
  return (
    <>
      <p className="muted">{diff.files.length} files changed · <span className="add-text">+{diff.additions}</span> <span className="bad-text">−{diff.deletions}</span></p>
      {diff.truncated && (
        <div className="banner warn">This diff is too large to show in full. Files marked “Not shown” or “cut off” are still part of the commit: read them in the task’s checkout before you approve.</div>
      )}
      <div className="diff-view">
        <div className="diff-files">
          {diff.files.map((f, i) => (
            <button key={f.path} aria-current={f === cur || undefined} onClick={() => setSel(i)}>
              <span className="path">{f.path}</span>
              <span className="muted">{state(f.path)} · +{f.additions} −{f.deletions}</span>
            </button>
          ))}
        </div>
        <div className="diff">
          <div className="diff-head"><b>{cur.path}</b> <span className="muted">{state(cur.path)}</span></div>
          <div className="diff-body">
            {!file ? <p className="muted">Not shown: the diff was cut off before this file.</p>
              : !file.rows.length ? <p className="muted">No line changes to show.</p>
              : (
                <table>
                  <tbody>{file.rows.map((r, i) => (
                    <tr key={i} className={r.kind}><td className="ln">{r.old}</td><td className="ln">{r.new}</td><td>{r.text}</td></tr>
                  ))}</tbody>
                </table>
              )}
          </div>
        </div>
      </div>
    </>
  );
}
