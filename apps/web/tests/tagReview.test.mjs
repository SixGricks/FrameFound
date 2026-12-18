// Run with `npm test` (Node's own test runner; nothing to install).
//
// Next tag and Previous tag on the Tags page's review (src/lib/tagReview.ts):
// which tag comes next, and what an emptied queue says.

import assert from "node:assert/strict";
import { test } from "node:test";

import * as tagReview from "../src/lib/tagReview.ts";

const { elsewhere, movedOn, neighbour, restLine, stepTitle } = tagReview;

const tag = (id, pending_count) => ({ id, name: id.toUpperCase(), pending_count });
const TABLE = [tag("a", 2), tag("b", 0), tag("c", 5), tag("d", 0), tag("e", 1)];

test("next is the nearest tag below with something waiting", () => {
  assert.equal(neighbour(TABLE, "a", 1)?.id, "c");
  assert.equal(neighbour(TABLE, "c", 1)?.id, "e");
});

test("previous is the nearest tag above with something waiting", () => {
  assert.equal(neighbour(TABLE, "e", -1)?.id, "c");
  assert.equal(neighbour(TABLE, "c", -1)?.id, "a");
});

test("both wrap round the ends of the table", () => {
  assert.equal(neighbour(TABLE, "e", 1)?.id, "a");
  assert.equal(neighbour(TABLE, "a", -1)?.id, "e");
});

test("an emptied tag still has a next and a previous", () => {
  assert.equal(neighbour(TABLE, "b", 1)?.id, "c");
  assert.equal(neighbour(TABLE, "b", -1)?.id, "a");
  assert.equal(neighbour(TABLE, "d", 1)?.id, "e");
});

test("the open tag is never its own neighbour", () => {
  const alone = [tag("a", 4), tag("b", 0)];
  assert.equal(neighbour(alone, "a", 1), null);
  assert.equal(neighbour(alone, "a", -1), null);
  assert.equal(neighbour([tag("a", 4)], "a", 1), null);
});

test("nothing waiting anywhere is no neighbour", () => {
  assert.equal(neighbour([tag("a", 0), tag("b", 0)], "a", 1), null);
  assert.equal(neighbour([], "a", 1), null);
});

test("a tag that has left the list starts from the ends", () => {
  assert.equal(neighbour(TABLE, "gone", 1)?.id, "a");
  assert.equal(neighbour(TABLE, "gone", -1)?.id, "e");
});

test("the rest is counted without the open tag", () => {
  assert.deepEqual(elsewhere(TABLE, "a"), { tags: 2, waiting: 6 });
  assert.deepEqual(elsewhere(TABLE, "b"), { tags: 3, waiting: 8 });
  assert.deepEqual(elsewhere([tag("a", 3)], "a"), { tags: 0, waiting: 0 });
});

test("an emptied queue says what is left elsewhere", () => {
  assert.equal(restLine(TABLE, "b"), "8 waiting on 3 other tags.");
  assert.equal(restLine([tag("a", 0), tag("b", 1)], "a"), "1 waiting on 1 other tag.");
  assert.equal(restLine([tag("a", 0)], "a"), "No other tag has anything waiting.");
});

test("the buttons say where they go and which key does it", () => {
  assert.equal(stepTitle(tag("c", 5), 1), "Review C (5 waiting) — press ]");
  assert.equal(stepTitle(tag("c", 5), -1), "Review C (5 waiting) — press [");
  assert.equal(stepTitle(null, 1), "No other tag has anything waiting");
});

test("moving on by itself is said in words", () => {
  assert.equal(
    movedOn("Power Broom", tag("c", 5)),
    "Nothing left for Power Broom, so this is C (5 waiting).",
  );
});
