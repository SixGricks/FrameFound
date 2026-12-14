// Run with `npm test` (Node's own test runner; nothing to install).
//
// The library page's Glossary section: what is typed in the box becomes the
// entries a save sends, found names are added without repeating one, and
// the report of what would change reads the same for one line as for many.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  countRows,
  entriesFrom,
  fixesLine,
  glossaryChanged,
  glossarySummary,
  linesOf,
  withSuggestions,
} from "../src/lib/glossary.ts";

test("the box's lines become entries, and entries become the same lines", () => {
  const typed = "Mallick = Malik,  Mallik\n\n  GELCO  \nBrian  Ley =Brian Lee,";
  const entries = entriesFrom(typed);
  assert.deepEqual(entries, [
    { term: "Mallick", heard_as: ["Malik", "Mallik"] },
    { term: "GELCO", heard_as: [] },
    { term: "Brian Ley", heard_as: ["Brian Lee"] },
  ]);
  assert.equal(linesOf(entries), "Mallick = Malik, Mallik\nGELCO\nBrian Ley = Brian Lee");
});

test("a line with nothing before the = is sent as typed, for the server to refuse", () => {
  assert.deepEqual(entriesFrom("= Malik"), [{ term: "", heard_as: ["Malik"] }]);
});

test("a library from a server without a glossary shows an empty box", () => {
  assert.equal(linesOf(undefined), "");
  assert.equal(glossarySummary(undefined), "Glossary (no names yet)");
  assert.equal(glossarySummary([{ term: "GELCO" }]), "Glossary (1 name)");
  assert.equal(glossarySummary([{ term: "GELCO" }, { term: "Corey" }]), "Glossary (2 names)");
});

test("only a real difference counts as a change to save", () => {
  const stored = [{ term: "Mallick", heard_as: ["Malik"] }, { term: "GELCO", heard_as: [] }];
  assert.equal(glossaryChanged(stored, "Mallick = Malik\nGELCO"), false);
  assert.equal(glossaryChanged(stored, "  Mallick =  Malik \n\nGELCO\n"), false);
  assert.equal(glossaryChanged(stored, "Mallick = Malik, Mallik\nGELCO"), true);
  assert.equal(glossaryChanged(stored, "GELCO\nMallick = Malik"), true);
  assert.equal(glossaryChanged(undefined, ""), false);
});

test("found names are added below, and one already in the box is not added again", () => {
  const found = [
    { term: "GELCO", heard_as: ["Gelko"] },
    { term: "Malik" },
    { term: "Corey", heard_as: ["Cory"] },
  ];
  assert.deepEqual(withSuggestions("Mallick = Malik\ngelco\n", found), {
    text: "Mallick = Malik\ngelco\nCorey = Cory",
    added: 1,
  });
  assert.deepEqual(withSuggestions("", [{ term: "GELCO" }]), { text: "GELCO", added: 1 });
  assert.deepEqual(withSuggestions("GELCO", [{ term: "GELCO" }]), { text: "GELCO", added: 0 });
});

test("the report says what would change, what did, and when there is nothing", () => {
  const fixes = { applied: false, lines: 1, files: 1, counts: {}, examples: [] };
  assert.equal(fixesLine(fixes), "This would change 1 line in 1 file. Nothing has been changed yet.");
  assert.equal(
    fixesLine({ ...fixes, applied: true, lines: 1234, files: 56 }),
    "Changed 1,234 lines in 56 files. What was heard is kept beside each one.",
  );
  assert.equal(
    fixesLine({ ...fixes, lines: 0, files: 0 }),
    "No existing transcript has a spelling this glossary would change.",
  );
});

test("the spellings counted are listed most frequent first", () => {
  assert.deepEqual(countRows({ counts: { "Cory → Corey": 2, "Malik → Mallick": 9, "A → B": 2 } }), [
    ["Malik → Mallick", 9],
    ["A → B", 2],
    ["Cory → Corey", 2],
  ]);
});

test("how a name is said is kept through the box and back", () => {
  const text = "Ley = Lee | say: Lay\nGELCO |  Say:  JEL-koh \nMallick = Malik\nCorey | say:";
  const entries = entriesFrom(text);
  assert.deepEqual(entries, [
    { term: "Ley", heard_as: ["Lee"], say_as: "Lay" },
    { term: "GELCO", heard_as: [], say_as: "JEL-koh" },
    { term: "Mallick", heard_as: ["Malik"] },
    { term: "Corey", heard_as: [] },
  ]);
  assert.equal(linesOf(entries), "Ley = Lee | say: Lay\nGELCO | say: JEL-koh\nMallick = Malik\nCorey");
  // A save from the page does not drop it, and changing it is a change.
  assert.equal(glossaryChanged(entries, text), false);
  assert.equal(glossaryChanged(entries, text.replace("Lay", "Lye")), true);
  // Anything else after the bar goes to the server, which says what is wrong.
  assert.deepEqual(entriesFrom("Ley | Lay"), [{ term: "Ley", heard_as: [], say_as: "| Lay" }]);
});
