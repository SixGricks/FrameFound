// Run with `npm test` (Node's own test runner; nothing to install).
//
// Next tag and Previous tag on the Tags page's review (src/lib/tagReview.ts):
// which tag comes next, and what an emptied queue says.

import assert from "node:assert/strict";
import { test } from "node:test";

import * as tagReview from "../src/lib/tagReview.ts";

const {
  answeredLine,
  changedLine,
  undoneLine,
  arrivals,
  arrivedLine,
  elsewhere,
  firstWaiting,
  movedOn,
  neighbour,
  restLine,
  reviewAllLabel,
  reviewHref,
  stepTitle,
  waitingLine,
  whyLines,
} = tagReview;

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

test("a review has an address of its own, by the tag's slug", () => {
  assert.equal(reviewHref("power-broom"), "/tags/review?tag=power-broom");
  assert.equal(reviewHref("a&b"), "/tags/review?tag=a%26b");
  assert.equal(reviewHref(), "/tags/review");
});

test("a review of everything starts at the first tag with something waiting", () => {
  assert.equal(firstWaiting([tag("a", 0), tag("b", 3), tag("c", 9)])?.id, "b");
  assert.equal(firstWaiting([tag("a", 0)]), null);
  assert.equal(firstWaiting([]), null);
});

test("the heading says how many wait, and nothing before the queue is read", () => {
  assert.equal(waitingLine(null), "");
  assert.equal(waitingLine(0), "Nothing waiting");
  assert.equal(waitingLine(12), "12 waiting");
});

test("only suggestions new to the screen count as arrived", () => {
  assert.equal(arrivals(["a", "b"], ["b", "c", "d"]), 2);
  assert.equal(arrivals(["a", "b"], ["a"]), 0);
  assert.equal(arrivals([], []), 0);
  assert.equal(arrivedLine(12), "12 more arrived.");
  assert.equal(arrivedLine(0), "");
});

test("the Tags page's button counts everything waiting", () => {
  assert.equal(reviewAllLabel(TABLE), "Review everything waiting (8)");
});

test("a set of answers is listed by tag and count", () => {
  assert.equal(answeredLine({ tagName: "Barn", accept: ["a", "b"], reject: ["c"] }), "Barn: 2 yes, 1 no");
  assert.equal(answeredLine({ tagName: "Barn", accept: [], reject: ["c"] }), "Barn: 1 no");
});

test("undo says how many went back, and when some had been changed since", () => {
  assert.equal(undoneLine("Barn", 3, 3), "3 put back to be reviewed for Barn.");
  assert.equal(
    undoneLine("Barn", 2, 3),
    "2 put back to be reviewed for Barn. 1 had been changed since.",
  );
  assert.match(undoneLine("Barn", 0, 3), /^Nothing to undo for Barn/);
});

test("a changed answer is said in words", () => {
  assert.equal(changedLine("a.jpg", "no", "Barn"), "a.jpg is not Barn.");
  assert.equal(changedLine("a.jpg", "yes", "Barn"), "a.jpg is Barn.");
  assert.match(changedLine("a.jpg", "waiting", "Barn"), /waiting to be reviewed for Barn again/);
});

test("why these suggestions: the bar, its reason, and what answers do", () => {
  const lines = whyLines({
    name: "Mower",
    example_count: 12,
    threshold: 0.2345,
    threshold_reason: "midway between the weakest yes and the strongest no",
  });
  assert.match(lines[0], /12 examples of Mower/);
  assert.match(lines[0], /0\.234|0\.235/);
  assert.match(lines[1], /midway between/);
  assert.equal(lines.length, 3);
});

test("why these suggestions: a tag with no bar yet says so", () => {
  const lines = whyLines({ name: "Aerial", example_count: 1, threshold: null, threshold_reason: "" });
  assert.match(lines[0], /has not set a match bar for Aerial yet/);
  assert.match(lines[0], /1 example so far/);
  assert.equal(lines.length, 2);
});

test("a queue longer than the screen reads says how many there are in all", () => {
  assert.equal(waitingLine(200, 1737), "200 of 1,737 waiting");
  assert.equal(waitingLine(200, 200), "200 waiting");
  assert.equal(waitingLine(3, 2), "3 waiting");
  assert.equal(waitingLine(0, 5), "Nothing waiting");
  assert.equal(reviewAllLabel([tag("a", 30000), tag("b", 28)]), "Review everything waiting (30,028)");
});
