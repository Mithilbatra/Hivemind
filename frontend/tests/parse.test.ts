import assert from "node:assert/strict";
import { test } from "node:test";
import { checksFromText, checksToText, splitDiff } from "../lib/parse";

test("splitDiff numbers lines, reads each file's status and drops git's header lines", () => {
  const patch = [
    "diff --git a/café.txt b/café.txt", "new file mode 100644", "index 0000000..b15b1b0", "--- /dev/null", "+++ b/café.txt",
    "@@ -0,0 +1,2 @@", "+a\r", "+b\rdiff --git a/fake b/fake",
    "diff --git a/my notes.md b/my notes.md", "index 1111111..2222222 100644", "--- a/my notes.md", "+++ b/my notes.md",
    "@@ -3,3 +3,2 @@ intro", " same", "-old", "--- a deleted line, not a header", "+new", "\\ No newline at end of file",
    "diff --git a/gone.png b/gone.png", "deleted file mode 100644", "Binary files a/gone.png and /dev/null differ",
    'diff --git "a/say \\"hi\\"\\t\\033.txt" "b/say \\"hi\\"\\t\\033.txt"', "new file mode 100644",
    "diff --git a/dir b/in.txt b/dir b/in.txt", "new file mode 100644", "",
  ].join("\n");
  const files = splitDiff(patch);
  assert.deepEqual(files.map((f) => [f.path, f.status]), [["café.txt", "added"], ["my notes.md", "modified"], ["gone.png", "deleted"],
    ['say "hi"\t\x1b.txt', "added"], ["dir b/in.txt", "added"]]);
  assert.deepEqual(files[0].rows.slice(1).map((r) => r.text), ["+a\r", "+b\\u000ddiff --git a/fake b/fake"]);
  const rows = (i: number) => files[i].rows.map((r) => [r.kind, r.old ?? null, r.new ?? null]);
  assert.deepEqual(rows(0), [["hunk", null, null], ["add", null, 1], ["add", null, 2]]);
  assert.deepEqual(rows(1), [["hunk", null, null], ["ctx", 3, 3], ["del", 4, null], ["del", 5, null], ["add", null, 4], ["note", null, null]]);
  assert.deepEqual(rows(2), [["note", null, null]]);
  assert.deepEqual(splitDiff(""), []);
});

test("checks round-trip through the settings text box", () => {
  const text = "test: python -m pytest -q\nlint: ruff check .\npytest -k \"a: b\"";
  const parsed = checksFromText(text);
  assert.deepEqual(parsed.map((c) => [c.kind, c.command]), [
    ["test", "python -m pytest -q"], ["lint", "ruff check ."], ["test", "pytest -k \"a: b\""],
  ]);
  assert.equal(checksToText(parsed.slice(0, 2)), "test: python -m pytest -q\nlint: ruff check .");
  assert.deepEqual(checksFromText("\n  \n"), []);
});
