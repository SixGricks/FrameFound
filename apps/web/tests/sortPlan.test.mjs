// Run with `npm test` (Node's own test runner; nothing to install).
//
// The sort plan: files are grouped by the folder suggested, a group says
// what to check before acting on it, and the files with no suggestion
// are kept apart.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  groupTitle,
  groups,
  marks,
  namesText,
  sortSummary,
  unplaced,
} from "../src/lib/sortPlan.ts";

const move = (filename, to_folder, over = {}) => ({
  asset_id: filename,
  filename,
  from_folder: "To Sort",
  to_folder,
  basis: to_folder ? "place" : "none",
  why: to_folder ? `why ${to_folder}` : "Nothing to go on.",
  new_folder: false,
  sure: true,
  ...over,
});

const plan = (moves) => ({
  hot_folders: ["To Sort"],
  waiting: moves.length,
  placed: moves.filter((m) => m.to_folder).length,
  sorted_files: 100,
  moves,
});

test("the closed section says what is waiting", () => {
  assert.equal(sortSummary(null), "Sort plan for new footage");
  assert.equal(sortSummary(plan([])), "Sort plan: nothing is waiting in To Sort");
  assert.equal(
    sortSummary(plan([move("a", "X"), move("b", null)])),
    "Sort plan: 2 files waiting in To Sort, a folder suggested for 1",
  );
});

test("files are grouped by the folder suggested", () => {
  const found = groups(plan([move("a", "X"), move("b", "Y"), move("c", "X"), move("d", null)]));
  assert.deepEqual(
    found.map((g) => [g.to_folder, g.moves.length]),
    [
      ["X", 2],
      ["Y", 1],
    ],
  );
  assert.equal(groupTitle(found[0]), "2 files to X");
  assert.equal(groupTitle(found[1]), "1 file to Y");
});

test("one unsure file makes its group unsure", () => {
  const [group] = groups(plan([move("a", "X"), move("b", "X", { sure: false })]));
  assert.equal(group.sure, false);
  assert.equal(marks(group), "not sure");
});

test("a new folder is marked", () => {
  const [group] = groups(plan([move("a", "X", { new_folder: true })]));
  assert.equal(marks(group), "new folder");
  assert.equal(marks(groups(plan([move("a", "X")]))[0]), "");
});

test("files with no suggestion are kept apart", () => {
  assert.deepEqual(
    unplaced(plan([move("a", "X"), move("d", null)])).map((m) => m.filename),
    ["d"],
  );
});

test("a long list of names is cut short and says how many more", () => {
  const moves = ["a", "b", "c", "d", "e", "f"].map((n) => move(n, "X"));
  assert.equal(namesText(moves), "a, b, c, d, and 2 more");
  assert.equal(namesText(moves.slice(0, 2)), "a, b");
});
