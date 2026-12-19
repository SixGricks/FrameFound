// Run with `npm test` (Node's own test runner; nothing to install).
//
// The People page's order: named people, then unnamed groups from the
// largest down a page at a time, then "Possibly the same person", which
// shows a few pairs until it is asked for all of them.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  PAIRS_FIRST,
  UNNAMED_PAGE,
  addPage,
  mayHaveMore,
  pairsShown,
  unnamedReload,
  unnamedText,
} from "../src/lib/peoplePage.ts";

test("the unnamed heading says how many wait and how many are shown", () => {
  assert.equal(unnamedText(1, 1), "1 group waiting for a name · largest first");
  assert.equal(unnamedText(40, 40), "40 groups waiting for a name · largest first");
  assert.equal(
    unnamedText(100, 2205),
    "2,205 groups waiting for a name · the 100 largest shown",
  );
  // A count read a moment before the list never claims fewer than are shown.
  assert.equal(unnamedText(100, 90), "100 groups waiting for a name · largest first");
});

test("reading again keeps the pages already opened", () => {
  assert.equal(unnamedReload(0), UNNAMED_PAGE);
  assert.equal(unnamedReload(100), 100);
  assert.equal(unnamedReload(199), 200);
  assert.equal(unnamedReload(300), 300);
  assert.equal(unnamedReload(5000), 500);
});

test("a page joined on never repeats a group", () => {
  const have = [{ id: "a" }, { id: "b" }];
  assert.deepEqual(addPage(have, [{ id: "b" }, { id: "c" }]), [
    { id: "a" },
    { id: "b" },
    { id: "c" },
  ]);
});

test("show more is offered only while there may be more", () => {
  assert.equal(mayHaveMore(100, 2205, 100), true);
  assert.equal(mayHaveMore(40, 40, 40), false);
  assert.equal(mayHaveMore(240, 2205, 40), false, "a short page is the end");
  assert.equal(mayHaveMore(200, 200, 100), false, "every group is already shown");
  assert.equal(mayHaveMore(200, null, 100), true, "with no count, a full page may be followed");
});

test("the first few pairs are shown until all are asked for", () => {
  const pairs = Array.from({ length: 50 }, (_, i) => i);
  assert.equal(pairsShown(pairs, false).length, PAIRS_FIRST);
  assert.equal(pairsShown(pairs, true).length, 50);
  assert.deepEqual(pairsShown([1, 2], false), [1, 2]);
});

test("taking faces out of an unnamed group says where they went", async () => {
  const { takenOutText } = await import("../src/lib/peoplePage.ts");
  assert.equal(takenOutText(1, 0, 0), "1 face taken out of this group.");
  assert.equal(
    takenOutText(14, 3, 2),
    "14 faces taken out of this group. The ones that are alike were sorted into 3 new groups. 2 match nobody else yet and wait for the next re-check.",
  );
});
