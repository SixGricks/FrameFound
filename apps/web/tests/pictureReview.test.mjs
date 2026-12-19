// Run with `npm test` (Node's own test runner; nothing to install).
//
// Review by picture (src/lib/pictureReview.ts): its address, its filter
// choices, which picture comes next, and what a saved answer says.

import assert from "node:assert/strict";
import { test } from "node:test";

import * as pictureReview from "../src/lib/pictureReview.ts";

const {
  emptyLine,
  folderLabel,
  nextOpen,
  openCount,
  originChoices,
  picturesHref,
  positionLine,
  savedLine,
  unanswered,
} = pictureReview;

const NAMES = { clip: "match", claude: "Claude", mcp: "Claude (chat)", local: "local model" };
const picture = (asset_id, ...tagIds) => ({
  asset_id,
  suggestions: tagIds.map((tag_id) => ({ tag_id })),
});
const QUEUE = [picture("a", "t1", "t2"), picture("b", "t1"), picture("c", "t3")];

test("the address carries only the filters that are set", () => {
  assert.equal(picturesHref(), "/tags/review/pictures");
  assert.equal(picturesHref({ origin: "local" }), "/tags/review/pictures?source=local");
  assert.equal(
    picturesHref({ origin: "claude", library: "L1", folder: "2026/Tuesday shoot" }),
    "/tags/review/pictures?source=claude&library=L1&folder=2026%2FTuesday+shoot",
  );
});

test("the source filter lists only sources with something waiting, in a fixed order", () => {
  assert.deepEqual(originChoices({ local: 4, clip: 9, claude: 0 }, NAMES), [
    { value: "clip", label: "match (9)" },
    { value: "local", label: "local model (4)" },
  ]);
});

test("a source chosen in the address stays listed when it has nothing", () => {
  assert.deepEqual(originChoices({ clip: 2 }, NAMES, "local"), [
    { value: "clip", label: "match (2)" },
    { value: "local", label: "local model (0)" },
  ]);
});

test("where you are in the queue", () => {
  assert.equal(positionLine(2, 100, 1730, false), "Picture 3 of 1,730");
  assert.equal(positionLine(0, 100, 5000, true), "Picture 1 of 5,000 or more");
  assert.equal(positionLine(0, 0, 0, false), "");
});

test("what is still to answer on a picture", () => {
  assert.deepEqual(unanswered(QUEUE[0].suggestions, { t1: "yes" }), [{ tag_id: "t2" }]);
  assert.equal(unanswered(QUEUE[0].suggestions, undefined).length, 2);
});

test("the next picture is the next one with something left, either way", () => {
  const answers = { b: { t1: "no" } };
  assert.equal(nextOpen(QUEUE, answers, 0), 2);
  assert.equal(nextOpen(QUEUE, answers, 2), -1);
  assert.equal(nextOpen(QUEUE, answers, 2, -1), 0);
  assert.equal(nextOpen(QUEUE, { a: { t1: "yes" } }, 1, -1), 0);
  assert.equal(openCount(QUEUE, answers), 2);
  assert.equal(openCount(QUEUE, {}), 3);
});

test("a saved answer says what happened", () => {
  assert.equal(
    savedLine("a.jpg", { accepted: 2, rejected: 1, skipped: 0 }),
    "a.jpg: 2 tags added, 1 tag refused.",
  );
  assert.equal(
    savedLine("a.jpg", { accepted: 0, rejected: 0, skipped: 1 }),
    "a.jpg: 1 already answered elsewhere.",
  );
});

test("an empty queue says whether the filters emptied it", () => {
  assert.equal(emptyLine({}), "Nothing is waiting for review.");
  assert.equal(emptyLine({ folder: "tuesday" }), "Nothing is waiting under these filters.");
});

test("a long folder keeps its start and its end; a short one is whole", () => {
  assert.equal(folderLabel("GELCO/2026/Interviews"), "GELCO/2026/Interviews");
  assert.equal(
    folderLabel("Jacobs Creek Golf Club/2026/Spring renovation/Week 3/Drone"),
    "Jacobs Creek Golf Club/…/Week 3/Drone",
  );
});
