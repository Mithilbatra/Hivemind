"use client";
import { useMemo, useState } from "react";
import { Diff } from "@/lib/api";
import { splitDiff } from "@/lib/parse";

export default function DiffViewer({ diff }: { diff: Diff }) {
  // diff.files lists every changed file; the stored patch text can stop early, so later files may have no lines here
  const patches = useMemo(() => new Map((diff ? splitDiff(diff.patch) : []).map((f) => [f.path, f.lines])), [diff]);
  const [sel, setSel] = useState(0);
  if (!diff || !diff.files.length) return <p className="muted">No changes captured yet.</p>;
  const cur = diff.files[Math.min(sel, diff.files.length - 1)];
  const lines = patches.get(cur.path);
  const cutOff = diff.truncated ? [...patches.keys()].pop() : undefined;  // the cut lands inside this file
  const note = (p: string) => (!patches.has(p) ? " · not shown" : p === cutOff ? " · cut off" : "");
  return (
    <>
      <p className="small muted">{diff.files.length} files · <span style={{ color: "var(--ok)" }}>+{diff.additions}</span> <span style={{ color: "var(--bad)" }}>−{diff.deletions}</span></p>
      {diff.truncated && (
        <div className="banner warn">This diff is too large to show in full. Files marked “not shown” or “cut off” are still part of the commit: read them in the task’s checkout before you approve.</div>
      )}
      <div className="row" style={{ alignItems: "flex-start", flexWrap: "nowrap" }}>
        <div className="diff-files">
          {diff.files.map((f, i) => (
            <div key={f.path} className={i === sel ? "on" : ""} onClick={() => setSel(i)}>
              {f.path} <span className="muted">+{f.additions} −{f.deletions}{note(f.path)}</span>
            </div>
          ))}
        </div>
        <div className="diff">
          {lines ? lines.map((l, i) => (
            <div key={i} className={l.startsWith("@@") ? "hunk" : l.startsWith("+") && !l.startsWith("+++") ? "add" : l.startsWith("-") && !l.startsWith("---") ? "del" : ""}>{l || " "}</div>
          )) : <div className="muted">Not shown: the diff was cut off before this file.</div>}
        </div>
      </div>
    </>
  );
}
