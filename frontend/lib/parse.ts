import type { ValidationCommand } from "./api";

export type DiffRow = { kind: "hunk" | "add" | "del" | "ctx" | "note"; old?: number; new?: number; text: string };
export type DiffFile = { path: string; status: "added" | "deleted" | "modified"; rows: DiffRow[] };

const CONTROL: Record<string, string> = { a: "\x07", b: "\b", t: "\t", n: "\n", v: "\v", f: "\f", r: "\r" };
/** Undo git's quoting of a file name with a quote, a backslash or a control character in it. "\x" is not git's: the API
 *  writes a byte that isn't UTF-8 that way. */
const unquote = (s: string) =>
  s.replace(/\\([0-7]{3}|[^x])/g, (_, c) => CONTROL[c] ?? (c.length > 1 ? String.fromCharCode(parseInt(c, 8)) : c));

/** Write out what a browser draws as nothing: a lone CR, after which code looks like part of the comment before it, and
 *  the characters that show a line in another order than it runs. A CR at the end is just a Windows line end. */
const visible = (s: string) =>
  s.replace(/(?!\t)[\p{Cc}\p{Bidi_Control}\p{Zl}\p{Zp}](?!$)/gu, (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`);

/** Split a unified diff into one entry per file, keyed by the path after "b/". Git's header lines
 *  (index, mode, ---/+++) are dropped; what they say survives as the file's status. */
export function splitDiff(patch: string): DiffFile[] {
  // Split at \n only: a regex ^ also matches after a CR or U+2028, where a file's own text could fake a header
  return `\n${patch}`.split("\ndiff --git ").slice(1).map((chunk) => {
    const [head, ...lines] = chunk.split("\n");
    const m = head.match(/^"?a\/(.+?)"? "?b\/\1"?$/s);  // the name twice, so a " b/" inside it can't split it
    let status: DiffFile["status"] = "modified";
    let [o, n, inHunk] = [0, 0, false];
    const rows: DiffRow[] = [];
    for (const l of lines.map(visible)) {
      const h = l.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
      if (h) { [o, n, inHunk] = [Number(h[1]), Number(h[2]), true]; rows.push({ kind: "hunk", text: l }); }
      else if (!inHunk) {  // header: a "--- x" line here is a file name, inside a hunk it is a deleted line
        if (l.startsWith("new file")) status = "added";
        else if (l.startsWith("deleted file")) status = "deleted";
        else if (l.startsWith("Binary files")) rows.push({ kind: "note", text: "Binary file, not shown" });
      }
      else if (l[0] === "+") rows.push({ kind: "add", new: n++, text: l });
      else if (l[0] === "-") rows.push({ kind: "del", old: o++, text: l });
      else if (l[0] === " ") rows.push({ kind: "ctx", old: o++, new: n++, text: l });
      else if (l[0] === "\\") rows.push({ kind: "note", text: l.slice(2) });  // "\ No newline at end of file"
    }
    return { path: m ? unquote(m[1]) : head, status, rows };
  });
}

/** Validation commands as editable text: one "kind: command" per line. */
export const checksToText = (v: ValidationCommand[]) => v.map((c) => `${c.kind}: ${c.command}`).join("\n");

export const checksFromText = (s: string): ValidationCommand[] =>
  s.split("\n").map((l) => l.trim()).filter(Boolean).map((l) => {
    const i = l.indexOf(":");
    return i > 0 && !l.slice(0, i).includes(" ") ? { kind: l.slice(0, i), command: l.slice(i + 1).trim(), required: true } : { kind: "test", command: l, required: true };
  });
