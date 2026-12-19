// Run with `npm test` (Node's own test runner; nothing to install).
//
// The Tags table (src/lib/tagTable.ts): its order, its search box and
// switch, and what the row menu asks before it renames, merges or deletes.

import assert from "node:assert/strict";
import { test } from "node:test";

import * as tagTable from "../src/lib/tagTable.ts";

const {
  OPENING_SORT,
  ariaSort,
  deleteQuestion,
  filterTags,
  mergeQuestion,
  mergeTargets,
  mergedLine,
  nextSort,
  shownLine,
  sortTags,
} = tagTable;

const tag = (name, asset_count, pending_count, learned_at = null) => ({
  id: name.toLowerCase().replace(/\s+/g, "-"),
  name,
  asset_count,
  pending_count,
  learned_at,
});

const TAGS = [
  tag("Mower", 40, 0, "2026-12-01T10:00:00Z"),
  tag("power broom", 12, 7, "2026-12-10T10:00:00Z"),
  tag("Aerial", 3, 7),
  tag("Tee 10", 9, 2, "2026-11-01T10:00:00Z"),
  tag("Tee 9", 9, 0, "2026-12-15T10:00:00Z"),
];
const names = (rows) => rows.map((row) => row.name);

test("the table opens on most waiting first, ties by name", () => {
  assert.deepEqual(names(sortTags(TAGS, OPENING_SORT)), [
    "Aerial",
    "power broom",
    "Tee 10",
    "Mower",
    "Tee 9",
  ]);
});

test("names sort without regard to capitals, and Tee 9 comes before Tee 10", () => {
  assert.deepEqual(names(sortTags(TAGS, { key: "name", dir: "asc" })), [
    "Aerial",
    "Mower",
    "power broom",
    "Tee 9",
    "Tee 10",
  ]);
  assert.deepEqual(names(sortTags(TAGS, { key: "name", dir: "desc" }))[0], "Tee 10");
});

test("a tag never learned sorts as the oldest", () => {
  const newest = sortTags(TAGS, { key: "learned", dir: "desc" });
  assert.equal(newest[0].name, "Tee 9");
  assert.equal(newest.at(-1).name, "Aerial");
  assert.equal(sortTags(TAGS, { key: "learned", dir: "asc" })[0].name, "Aerial");
});

test("sorting leaves the array it was given alone", () => {
  const before = names(TAGS);
  sortTags(TAGS, { key: "tagged", dir: "desc" });
  assert.deepEqual(names(TAGS), before);
});

test("a new column starts at its natural end, and the same column turns round", () => {
  assert.deepEqual(nextSort(OPENING_SORT, "name"), { key: "name", dir: "asc" });
  assert.deepEqual(nextSort(OPENING_SORT, "tagged"), { key: "tagged", dir: "desc" });
  assert.deepEqual(nextSort(OPENING_SORT, "waiting"), { key: "waiting", dir: "asc" });
  assert.equal(ariaSort(OPENING_SORT, "waiting"), "descending");
  assert.equal(ariaSort(OPENING_SORT, "name"), "none");
  assert.equal(ariaSort({ key: "name", dir: "asc" }, "name"), "ascending");
});

test("the search box wants every word, in any order, whatever the capitals", () => {
  assert.deepEqual(names(filterTags(TAGS, "BROOM power", false)), ["power broom"]);
  assert.deepEqual(names(filterTags(TAGS, "tee", false)), ["Tee 10", "Tee 9"]);
  assert.equal(filterTags(TAGS, "   ", false).length, TAGS.length);
  assert.equal(filterTags(TAGS, "zamboni", false).length, 0);
});

test("the switch keeps only tags with something to review", () => {
  assert.deepEqual(names(filterTags(TAGS, "", true)), ["power broom", "Aerial", "Tee 10"]);
  assert.deepEqual(names(filterTags(TAGS, "tee", true)), ["Tee 10"]);
});

test("a hidden row is said to be hidden", () => {
  assert.equal(shownLine(5, 5), "");
  assert.equal(shownLine(2, 5), "Showing 2 of 5 tags.");
  assert.equal(shownLine(0, 5), "None of the 5 tags match.");
});

test("deleting says how many pictures lose the tag", () => {
  assert.equal(
    deleteQuestion(tag("Mower", 40, 0)),
    "Delete Mower? 40 pictures will lose this tag. The pictures themselves are not touched. This cannot be undone.",
  );
  assert.match(deleteQuestion(tag("Aerial", 1, 1)), /1 picture will lose this tag, and 1 suggestion waiting/);
  assert.match(deleteQuestion(tag("Empty", 0, 0)), /Nothing is tagged with it\./);
});

test("merging says which tag goes away, and what moved", () => {
  const [mower, broom] = TAGS;
  assert.match(mergeQuestion(mower, broom), /Mower becomes power broom, and Mower goes away/);
  assert.equal(
    mergedLine("Mower", { name: "power broom", moved: 38, already: 2 }),
    "Merged Mower. 38 pictures moved to power broom; 2 already had it.",
  );
  assert.equal(
    mergedLine("Mower", { name: "power broom", moved: 0, already: 0 }),
    "Merged Mower. Nothing needed moving to power broom.",
  );
});

test("a tag cannot be merged into itself", () => {
  const targets = mergeTargets(TAGS, TAGS[0]);
  assert.equal(targets.length, TAGS.length - 1);
  assert.ok(!targets.some((row) => row.id === TAGS[0].id));
  assert.equal(targets[0].name, "Aerial");
});
