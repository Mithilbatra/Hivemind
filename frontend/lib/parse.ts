import type { ValidationCommand } from "./api";

export type DiffRow = { kind: "hunk" | "add" | "del" | "ctx" | "note"; old?: number; new?: number; text: string };
export type DiffFile = { path: string; status: "added" | "deleted" | "renamed" | "modified"; rows: DiffRow[] };

/** Split a unified diff into one entry per file, keyed by the path after "b/". Git's header lines
 *  (index, mode, ---/+++) are dropped; what they say survives as the file's status. */
export function splitDiff(patch: string): DiffFile[] {
  return patch.split(/^diff --git /m).filter(Boolean).map((chunk) => {
    const [head, ...lines] = chunk.split("\n");
    const m = head.match(/ b\/(.+)$/);
    let status: DiffFile["status"] = "modified";
    let [o, n, inHunk] = [0, 0, false];
    const rows: DiffRow[] = [];
    for (const l of lines) {
      const h = l.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
      if (h) { [o, n, inHunk] = [Number(h[1]), Number(h[2]), true]; rows.push({ kind: "hunk", text: l }); }
      else if (!inHunk) {  // header: a "--- x" line here is a file name, inside a hunk it is a deleted line
        if (l.startsWith("new file")) status = "added";
        else if (l.startsWith("deleted file")) status = "deleted";
        else if (l.startsWith("rename from")) status = "renamed";
        else if (l.startsWith("Binary files")) rows.push({ kind: "note", text: "Binary file, not shown" });
      }
      else if (l[0] === "+") rows.push({ kind: "add", new: n++, text: l });
      else if (l[0] === "-") rows.push({ kind: "del", old: o++, text: l });
      else if (l[0] === " ") rows.push({ kind: "ctx", old: o++, new: n++, text: l });
      else if (l[0] === "\\") rows.push({ kind: "note", text: l.slice(2) });  // "\ No newline at end of file"
    }
    return { path: m ? m[1] : head, status, rows };
  });
}

/** Validation commands as editable text: one "kind: command" per line. */
export const checksToText = (v: ValidationCommand[]) => v.map((c) => `${c.kind}: ${c.command}`).join("\n");

export const checksFromText = (s: string): ValidationCommand[] =>
  s.split("\n").map((l) => l.trim()).filter(Boolean).map((l) => {
    const i = l.indexOf(":");
    return i > 0 && !l.slice(0, i).includes(" ") ? { kind: l.slice(0, i), command: l.slice(i + 1).trim(), required: true } : { kind: "test", command: l, required: true };
  });
