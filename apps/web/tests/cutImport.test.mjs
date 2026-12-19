// Run with `npm test` (Node's own test runner; nothing to install).
//
// A finished timeline read for cut history: what would be recorded is
// said in a sentence, clips left out are named, and Record is offered
// only when there is something new to record.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  looksLikeTimeline,
  readingLine,
  recordedLine,
  unmatchedLine,
  whyNotRecord,
} from "../src/lib/cutImport.ts";

const reading = (over = {}) => ({
  title: "Pete Rev 2",
  pieces: 12,
  matched: 12,
  duration_s: 61.4,
  unmatched: [],
  lines: [],
  already_id: null,
  recorded_id: null,
  ...over,
});

test("a timeline whose clips are all found says so with its length", () => {
  assert.equal(readingLine(reading()), "“Pete Rev 2”: 12 pieces found in this library, 1 min 01 s.");
  assert.equal(unmatchedLine(reading()), "");
  assert.equal(whyNotRecord(reading()), null);
  assert.equal(recordedLine(reading()), "Recorded “Pete Rev 2”: 12 pieces. Its shots now count as used.");
});

test("clips that are not in the library are counted out and named", () => {
  const some = reading({ matched: 9, unmatched: ["a.mp4", "b.mp4", "c.mp4"], duration_s: 40 });
  assert.equal(readingLine(some), "“Pete Rev 2”: 9 of 12 pieces found in this library, 40 s.");
  assert.equal(unmatchedLine(some), "Not in this library, left out: a.mp4, b.mp4, c.mp4.");
  assert.equal(unmatchedLine(some, 2), "Not in this library, left out: a.mp4, b.mp4 and 1 more.");
  assert.equal(whyNotRecord(some), null);
});

test("a timeline from another library cannot be recorded and asks the obvious question", () => {
  const none = reading({ matched: 0, pieces: 1, unmatched: ["a.mp4"], duration_s: 0 });
  assert.match(readingLine(none), /has 1 piece, and none of the clips is in this library\..*right library\?$/);
  assert.equal(unmatchedLine(none), "");
  assert.equal(whyNotRecord(none), "None of its clips is in this library.");
});

test("a timeline already in history is not offered again", () => {
  assert.equal(whyNotRecord(reading({ already_id: "x" })), "This timeline is already in cut history.");
  assert.equal(whyNotRecord(null), "Choose a timeline file first.");
});

test("only Premiere's .xml export is read", () => {
  assert.equal(looksLikeTimeline("Rev 2.xml", 40_000), null);
  assert.equal(looksLikeTimeline("Rev 2.XML", 40_000), null);
  assert.match(looksLikeTimeline("Rev 2.prproj", 40_000), /^Choose the \.xml file/);
  assert.match(looksLikeTimeline("Rev 2.fcpxml", 40_000), /Final Cut Pro X file/);
  assert.match(looksLikeTimeline("Rev 2.xml", 30_000_000), /too large/);
});
