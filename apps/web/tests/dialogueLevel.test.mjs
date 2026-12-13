// Run with `npm test` (Node's own test runner; nothing to install).
//
// The library page's Dialogue level section: what is typed becomes the
// level a save sends, an empty box turns levelling off, and a number
// nobody mixes to is refused before anything is sent.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  boxOf,
  levelChanged,
  levelFrom,
  levelSummary,
  savedNote,
} from "../src/lib/dialogueLevel.ts";

test("a typed loudness is read as a number, however the minus was typed", () => {
  assert.deepEqual(levelFrom("-22"), { level: -22 });
  assert.deepEqual(levelFrom(" −18.24 LUFS "), { level: -18.2 });
});

test("an empty box turns levelling off", () => {
  assert.deepEqual(levelFrom("  "), { level: null });
  assert.equal(boxOf(null), "");
  assert.match(levelSummary(null), /off/);
  assert.match(savedNote(null), /as it was recorded/);
});

test("a loudness outside what the server takes is refused with the range", () => {
  for (const typed of ["22", "-50", "loud", "-3"]) {
    const read = levelFrom(typed);
    assert.ok("problem" in read, typed);
    assert.match(read.problem, /-40 to -8/);
  }
});

test("the Save button knows whether the box differs from what is stored", () => {
  assert.equal(levelChanged(-22, "-22"), false);
  assert.equal(levelChanged(-22, "-22.0"), false);
  assert.equal(levelChanged(-22, "-20"), true);
  assert.equal(levelChanged(-22, ""), true);
  assert.equal(levelChanged(null, ""), false);
  assert.equal(levelChanged(-22, "nonsense"), true);
});

test("the heading and the saved note name the level", () => {
  assert.equal(levelSummary(-22), "Dialogue level: -22 LUFS");
  assert.match(savedNote(-20), /-20 LUFS/);
});
