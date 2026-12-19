// Run with `npm test` (Node's own test runner; nothing to install).
//
// Who is talking: only a confirmed name is shown when reading, the offers
// are grouped by person, and a chooser's value sends the right answer.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  acceptedText,
  answerFor,
  byLine,
  canRefuse,
  choice,
  confirmedName,
  offerText,
  offers,
  waitingText,
} from "../src/lib/whoSpoke.ts";

const line = (segment_id, state, person_id = null, name = null) => ({
  segment_id,
  start_ms: 0,
  state,
  person_id,
  name,
});

const speakers = (lines) => ({
  lines,
  people: [],
  confirmed: lines.filter((l) => l.state === "confirmed").length,
  offered: lines.filter((l) => l.state === "offered").length,
});

test("only a confirmed name is shown when reading", () => {
  assert.equal(confirmedName(line("a", "confirmed", "p", "Brian Ley")), "Brian Ley");
  assert.equal(confirmedName(line("a", "offered", "p", "Brian Ley")), null);
  assert.equal(confirmedName(undefined), null);
});

test("lines are found by their id", () => {
  const found = byLine(speakers([line("a", "none"), line("b", "refused")]));
  assert.equal(found.get("b").state, "refused");
  assert.equal(byLine(null).size, 0);
});

test("offers are grouped by person, the most lines first", () => {
  const found = offers(
    speakers([
      line("a", "offered", "c", "Corey"),
      line("b", "offered", "p", "Brian Ley"),
      line("c", "offered", "p", "Brian Ley"),
      line("d", "confirmed", "p", "Brian Ley"),
    ]),
  );
  assert.deepEqual(found, [
    { person_id: "p", name: "Brian Ley", count: 2 },
    { person_id: "c", name: "Corey", count: 1 },
  ]);
});

test("an offer is asked as a question", () => {
  assert.equal(
    offerText({ person_id: "p", name: "Brian Ley", count: 12 }),
    "Brian Ley is alone on screen for 12 lines. Is Brian Ley the one talking?",
  );
  assert.match(offerText({ person_id: "p", name: "Corey", count: 1 }), /for 1 line\./);
});

test("what is waiting is said only when something is", () => {
  assert.equal(waitingText(null), "");
  assert.equal(waitingText(speakers([line("a", "none")])), "");
  assert.equal(waitingText(speakers([line("a", "offered", "p", "B")])), "1 line has a name on offer.");
  assert.equal(
    waitingText(speakers([line("a", "offered", "p", "B"), line("b", "offered", "p", "B")])),
    "2 lines have a name on offer.",
  );
});

test("saying yes to all says how many", () => {
  assert.equal(acceptedText("Brian Ley", 3), "Brian Ley is named on 3 lines.");
  assert.match(acceptedText("Brian Ley", 0), /nothing was changed/);
});

test("a chooser shows the answer on the line, and an offer is not an answer", () => {
  assert.equal(choice(line("a", "confirmed", "p", "B")), "p");
  assert.equal(choice(line("a", "refused")), "refused");
  assert.equal(choice(line("a", "offered", "p", "B")), "");
  assert.equal(choice(undefined), "");
});

test("a chosen value sends a person, not them, or takes the answer off", () => {
  assert.deepEqual(answerFor("p"), { person_id: "p" });
  assert.deepEqual(answerFor("refused"), { refused: true });
  assert.deepEqual(answerFor(""), {});
});

test("not the person on screen is offered only where a name was", () => {
  assert.equal(canRefuse(line("a", "offered", "p", "B")), true);
  assert.equal(canRefuse(line("a", "refused")), true);
  assert.equal(canRefuse(line("a", "none")), false);
  assert.equal(canRefuse(line("a", "confirmed", "p", "B")), false);
});
