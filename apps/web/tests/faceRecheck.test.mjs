// Run with `npm test` (Node's own test runner; nothing to install).
//
// "Re-check faces" on the People page: the report reads as what would
// happen before the answer and as what happened after it, the small faces
// line says whether this pass sets them aside, and the figures show what
// they were before.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  lastPassText,
  looksText,
  measureRows,
  otherPassText,
  peopleLines,
  progressText,
  recheckActive,
  recheckWaitsForAnswer,
  reportChangesAnything,
  reportLines,
  triggerText,
} from "../src/lib/faceRecheck.ts";

const report = {
  considered: 9000,
  joins: 212,
  suggestions: 1,
  groups_grown: 30,
  faces_into_groups: 75,
  new_groups: 1,
  faces_into_new_groups: 2,
  small: 1840,
  sets_small_aside: true,
  unmeasured: 0,
  people: [
    { id: "a", name: "Stef Grick", joins: 200, suggestions: 1 },
    { id: "b", name: "Brian Ley", joins: 12, suggestions: 0 },
  ],
  people_more: 1,
};

const run = (state, more = {}) => ({
  id: "r",
  trigger: "button",
  state,
  applied: false,
  phase: "",
  done: 0,
  total: 0,
  message: "",
  report: null,
  before: null,
  after: null,
  created_at: "2026-12-18T19:00:00Z",
  finished_at: null,
  ...more,
});

test("a report says what would happen, and afterwards what did", () => {
  assert.deepEqual(reportLines(report, "would"), [
    "212 faces would join a named person as unreviewed guesses, to confirm or refuse on that person's page.",
    "1 face would be offered as a suggestion. A suggestion does not move the face.",
    "75 faces would join 30 unnamed groups that are already there.",
    "1 new unnamed group would be made from 2 faces.",
    "1,840 faces under 40 pixels would be set aside: kept, but in no group and never matched.",
  ]);
  const did = reportLines(report, "did");
  assert.match(did[0], /^212 faces joined a named person/);
  assert.equal(did[3], "1 new unnamed group was made from 2 faces.");
  assert.match(did[4], /were set aside/);
});

test("an automatic pass says it left small faces out, not that it set them aside", () => {
  const lines = reportLines({ ...report, sets_small_aside: false }, "did");
  assert.equal(
    lines[4],
    "1,840 faces under 40 pixels were left out of matching. Press Re-check faces to set them aside.",
  );
});

test("a report with nothing in it changes nothing", () => {
  const empty = {
    ...report,
    joins: 0,
    suggestions: 0,
    faces_into_groups: 0,
    faces_into_new_groups: 0,
    new_groups: 0,
    small: 0,
  };
  assert.equal(reportChangesAnything(empty), false);
  assert.deepEqual(reportLines(empty, "would"), []);
  assert.equal(reportChangesAnything(report), true);
  // Small faces an automatic pass only leaves out are not a change.
  assert.equal(reportChangesAnything({ ...empty, small: 5, sets_small_aside: false }), false);
});

test("the people in a report, and how many more there are", () => {
  assert.deepEqual(peopleLines(report), [
    "Stef Grick: 200 to join, 1 suggested",
    "Brian Ley: 12 to join",
    "and 1 more person",
  ]);
});

test("the figures show what they were before the pass", () => {
  const before = {
    faces: 10000,
    faces_with_a_name: 800,
    named_share: 0.08,
    loose_faces: 828,
    unnamed_groups: 2230,
    suggestions_waiting: 0,
    small_set_aside: 0,
  };
  const now = {
    faces: 8160,
    faces_with_a_name: 1012,
    named_share: 0.124,
    loose_faces: 700,
    unnamed_groups: 2100,
    suggestions_waiting: 1,
    small_set_aside: 1840,
  };
  const rows = measureRows(now, before);
  assert.deepEqual(rows[0], {
    label: "Faces with a name",
    now: "12% (1,012 of 8,160)",
    before: "8%",
  });
  assert.deepEqual(rows[1], { label: "Unnamed groups", now: "2,100", before: "2,230" });
  assert.equal(measureRows(now, null)[1].before, "");
});

test("the last pass is judged by what was accepted and refused", () => {
  assert.equal(lastPassText(null), "");
  assert.equal(
    lastPassText({ run_id: "r", finished_at: null, trigger: "button", made: 213, accepted: 0, refused: 0, waiting: 213 }),
    "The last pass made 213 guesses. None has been answered yet.",
  );
  assert.equal(
    lastPassText({ run_id: "r", finished_at: null, trigger: "button", made: 213, accepted: 150, refused: 9, waiting: 54 }),
    "Of the last pass's 213 guesses, you accepted 150 and refused 9; 54 still wait.",
  );
});

test("a pass is under way until it reports, and a report waits for an answer", () => {
  assert.equal(recheckActive(null), false);
  assert.equal(recheckActive(run("queued")), true);
  assert.equal(recheckActive(run("applying")), true);
  assert.equal(recheckActive(run("reported")), false);
  assert.equal(recheckWaitsForAnswer(run("reported", { report })), true);
  assert.equal(recheckWaitsForAnswer(run("done", { report })), false);
});

test("progress and what started a pass, in words", () => {
  assert.equal(progressText(run("queued")), "Waiting for the worker to pick it up.");
  assert.equal(
    progressText(run("reporting", { phase: "Measuring faces", done: 1200, total: 9000 })),
    "Measuring faces: 1,200 of 9,000.",
  );
  assert.equal(progressText(run("applying")), "Saving.");
  assert.equal(triggerText("review"), "after your last review session");
  assert.equal(triggerText("overnight"), "overnight");
  assert.equal(triggerText("button"), "from this page");
});

test("looks are judged by comparing a pass made each way", () => {
  const pass = (looks, accepted, refused) => ({
    run_id: "r",
    finished_at: null,
    trigger: "overnight",
    looks,
    made: 100,
    accepted,
    refused,
    waiting: 100 - accepted - refused,
  });
  assert.equal(otherPassText(pass(true, 45, 5), null), "");
  assert.equal(
    otherPassText(pass(true, 45, 5), pass(false, 30, 10)),
    "Made by each person's looks, 90% of the answered guesses were right. The last pass made by one reference per person: 75%.",
  );
  assert.match(otherPassText(pass(true, 0, 0), pass(false, 30, 10)), /^To compare: the last pass was made by each person's looks/);
  assert.equal(looksText(0), "nobody has more than one look learned yet, so this changes nothing so far");
  assert.equal(looksText(1), "1 person has more than one look learned");
  assert.equal(looksText(3), "3 people have more than one look learned");
});

test("what a pass takes back is said first, and counts as a change", () => {
  const tidy = {
    ...report,
    joins: 0,
    suggestions: 0,
    faces_into_groups: 0,
    groups_grown: 0,
    new_groups: 0,
    faces_into_new_groups: 0,
    small: 0,
    people: [],
    people_more: 0,
    let_go: 9,
    doubles: 3,
    not_born: 1,
    unlike: 1,
    split_off: 4,
    groups_split: 2,
    stranded: 0,
    confirmed_doubles: 2,
    takes_confirmed_doubles: true,
  };
  assert.equal(reportChangesAnything(tidy), true);
  const lines = reportLines(tidy, "would");
  assert.match(lines[0], /^3 faces would be taken back .* One person is in a picture once\.$/);
  assert.match(lines[1], /^2 faces confirmed .* would go back to that person as suggestions/);
  assert.match(lines[2], /^2 unnamed groups held more than one person: 4 faces would be taken out/);
  assert.match(lines[3], /^1 face would be taken back from people who were not born yet, or were a very different age/);
  assert.match(lines[4], /^1 unreviewed guess that no longer looks like the person would be/);
  // An automatic pass leaves confirmed faces alone, and says so.
  const left = reportLines({ ...tidy, takes_confirmed_doubles: false }, "did");
  assert.match(left[1], /were left\. Press Re-check faces/);
  // A report from before these were counted reads as it did.
  assert.equal(reportLines(report, "would").some((line) => /taken back/.test(line)), false);
});
