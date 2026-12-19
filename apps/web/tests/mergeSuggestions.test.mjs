// Run with `npm test` (Node's own test runner; nothing to install).
//
// "Possibly the same person" and "Undo merge": a pair says which kind it
// is and why it is offered, Merge says what it will move before it moves
// it, and an undo says what it left alone.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  agoText,
  evidenceText,
  mergeRecordText,
  mergeWillText,
  pairText,
  splitPairs,
  undoneText,
} from "../src/lib/mergeSuggestions.ts";

const side = (name, faces, named = !!name) => ({
  id: name || "g",
  name: name || "Unnamed person",
  named,
  faces,
  cover: null,
});
const pair = (keep, other, more = {}) => ({
  id: "s",
  keep,
  other,
  kind: 1,
  score: 0.83,
  agreeing: 3,
  compared: 3,
  later: false,
  ...more,
});

test("a pair says which kind it is", () => {
  assert.equal(pairText(pair(side("Stef Grick", 40), side("", 3))), "This unnamed group may be Stef Grick");
  assert.equal(
    pairText(pair(side("", 9), side("", 3))),
    "These two unnamed groups may be one person",
  );
  assert.equal(
    pairText(pair(side("Stef Grick", 40), side("Stef", 3))),
    "Stef Grick and Stef may be one person",
  );
});

test("the reason is how alike they are and how many faces agree", () => {
  assert.equal(evidenceText(pair(side("A", 1), side("", 3))), "83% alike · all 3 faces compared match");
  assert.equal(
    evidenceText(pair(side("A", 1), side("", 5), { agreeing: 3, compared: 5 })),
    "83% alike · 3 of 5 faces compared match",
  );
  assert.equal(
    evidenceText(pair(side("A", 1), side("", 1), { agreeing: 1, compared: 1 })),
    "83% alike · the one face compared matches",
  );
});

test("Merge says what it will move, and that a group's faces stay guesses", () => {
  assert.equal(
    mergeWillText(pair(side("Stef Grick", 40), side("", 3))),
    "Moves 3 faces from the unnamed group into Stef Grick. They stay unreviewed guesses. It can be undone from that person's page.",
  );
  assert.equal(
    mergeWillText(pair(side("Stef Grick", 40), side("Stef", 1))),
    "Moves 1 face from Stef into Stef Grick. It can be undone from that person's page.",
  );
  assert.match(mergeWillText(pair(side("", 9), side("", 3))), /into the larger group/);
});

test("pairs put off come after the ones not looked at", () => {
  const a = pair(side("A", 1), side("", 1), { id: "a" });
  const b = pair(side("B", 1), side("", 1), { id: "b", later: true });
  const split = splitPairs([b, a]);
  assert.deepEqual(split.fresh.map((p) => p.id), ["a"]);
  assert.deepEqual(split.later.map((p) => p.id), ["b"]);
});

test("a merge on a person's page says who, how many and when", () => {
  const now = new Date("2026-12-18T12:00:00Z");
  assert.equal(
    mergeRecordText({ id: "m", name: "Stef", faces: 2, merged_at: "2026-12-18T11:57:00Z" }, now),
    "Stef (2 faces) was merged in 3 minutes ago.",
  );
  assert.equal(
    mergeRecordText({ id: "m", name: "", faces: 1, merged_at: "2026-12-16T12:00:00Z" }, now),
    "An unnamed group (1 face) was merged in 2 days ago.",
  );
  assert.equal(agoText("2026-12-18T12:00:00Z", now), "just now");
  assert.equal(agoText("2026-12-18T10:00:00Z", now), "2 hours ago");
  assert.equal(agoText("2026-12-17T12:00:00Z", now), "yesterday");
});

test("an undo says what it left alone", () => {
  const merge = { id: "m", name: "Stef", faces: 4, merged_at: "2026-12-18T11:57:00Z" };
  assert.equal(
    undoneText(merge, { person_id: "p", faces_moved: 4, faces_left: 0 }),
    "Stef is back with 4 faces.",
  );
  assert.equal(
    undoneText({ ...merge, name: "" }, { person_id: "p", faces_moved: 2, faces_left: 2 }),
    "The unnamed group is back with 2 faces. 2 faces stayed where they are because they were answered or moved since the merge.",
  );
});
