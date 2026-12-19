// Run with `npm test` (Node's own test runner; nothing to install).
//
// Tagging many at once (src/lib/bulkTag.ts): ticking a selection on Browse
// and Search, and what the bar says the request did.

import assert from "node:assert/strict";
import { test } from "node:test";

import * as bulkTag from "../src/lib/bulkTag.ts";

const { MOST_AT_ONCE, NO_TICKS, countLine, outcomeLine, tick, tickAll, ticked, tooMany } = bulkTag;

const ORDER = ["a", "b", "c", "d", "e"];
const shown = (ticks) => ticked(ticks, ORDER).join("");

test("a tick adds one and a second tick takes it off", () => {
  let ticks = tick(NO_TICKS, ORDER, 1, false);
  assert.equal(shown(ticks), "b");
  ticks = tick(ticks, ORDER, 3, false);
  assert.equal(shown(ticks), "bd");
  ticks = tick(ticks, ORDER, 1, false);
  assert.equal(shown(ticks), "d");
});

test("shift ticks the range from the last one ticked, either way", () => {
  let ticks = tick(NO_TICKS, ORDER, 1, false);
  assert.equal(shown(tick(ticks, ORDER, 3, true)), "bcd");
  ticks = tick(NO_TICKS, ORDER, 3, false);
  assert.equal(shown(tick(ticks, ORDER, 0, true)), "abcd");
});

test("shift on a ticked one unticks the range", () => {
  let ticks = tickAll(ORDER);
  ticks = tick(ticks, ORDER, 1, false); // b off, and the anchor
  ticks = tick(ticks, ORDER, 3, true); // d was on: b..d go off
  assert.equal(shown(ticks), "ae");
});

test("shift with nothing ticked before is one tick", () => {
  assert.equal(shown(tick(NO_TICKS, ORDER, 2, true)), "c");
});

test("an anchor that has left the page is not a range", () => {
  const ticks = { chosen: new Set(["gone"]), anchor: "gone" };
  assert.equal(shown(tick(ticks, ORDER, 2, true)), "c");
});

test("a tick outside the page changes nothing, and the old set is not touched", () => {
  const before = tick(NO_TICKS, ORDER, 0, false);
  assert.equal(tick(before, ORDER, 9, false), before);
  tick(before, ORDER, 1, false);
  assert.equal(shown(before), "a");
  assert.equal(NO_TICKS.chosen.size, 0);
});

test("ticked ids come in the page's order, and only those still on it", () => {
  const ticks = { chosen: new Set(["e", "gone", "a"]), anchor: null };
  assert.deepEqual(ticked(ticks, ORDER), ["a", "e"]);
  assert.deepEqual(ticked(tickAll(ORDER), ORDER), ORDER);
});

test("the count is said plainly", () => {
  assert.equal(countLine(1), "1 selected");
  assert.equal(countLine(40), "40 selected");
});

test("more than the server takes is said before sending", () => {
  assert.equal(tooMany(MOST_AT_ONCE), null);
  assert.match(tooMany(MOST_AT_ONCE + 1), /at most 500/);
});

test("adding says what changed and what already had it", () => {
  assert.equal(
    outcomeLine({ name: "Barn", changed: 3, already: 0, missing: 0 }, false),
    "Barn added to 3 items. Looking for it in your other media.",
  );
  assert.equal(
    outcomeLine({ name: "Barn", changed: 1, already: 2, missing: 0 }, false),
    "Barn added to 1 item. Looking for it in your other media. 2 items already had it.",
  );
  assert.equal(
    outcomeLine({ name: "Barn", changed: 0, already: 3, missing: 0 }, false),
    "All of these already had Barn.",
  );
});

test("removing says it is remembered, and when there was nothing to take off", () => {
  assert.equal(
    outcomeLine({ name: "Barn", changed: 2, already: 1, missing: 0 }, true),
    "Barn taken off 2 items. It will not be suggested there again. 1 item did not have it.",
  );
  assert.equal(
    outcomeLine({ name: "Barn", changed: 0, already: 2, missing: 0 }, true),
    "None of these had Barn.",
  );
});

test("items that have gone are mentioned", () => {
  assert.match(
    outcomeLine({ name: "Barn", changed: 1, already: 0, missing: 1 }, false),
    /1 item could not be found any more\.$/,
  );
});
