// Run with `npm test` (Node's own test runner; nothing to install).
//
// Correcting a transcript by hand on a clip's page, in words.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  correctedNote,
  lineChanged,
  savedText,
  tidyLine,
} from "../src/lib/transcriptCorrect.ts";

test("a line is sent with its runs of spaces made one", () => {
  assert.equal(tidyLine("  George E.  Ley\nCompany "), "George E. Ley Company");
});

test("only a real change is saved", () => {
  assert.equal(lineChanged("George Lake Company", "George E. Ley Company"), true);
  // Spaces alone are not a change, and a line is never emptied by leaving it.
  assert.equal(lineChanged("George Lake Company", " George  Lake Company "), false);
  assert.equal(lineChanged("George Lake Company", "   "), false);
});

test("the page says when a transcript was corrected, or its corrections kept", () => {
  assert.equal(correctedNote({ corrected_at: "2026-12-13T10:00:00Z" }), "corrected by hand");
  assert.equal(
    correctedNote({ corrected_at: null, reference_kept: true }),
    "your earlier corrections are kept",
  );
  assert.equal(correctedNote({}), "");
});

test("the count of saved lines reads as a sentence", () => {
  assert.equal(savedText(0), "");
  assert.equal(savedText(1), "1 line saved");
  assert.equal(savedText(4), "4 lines saved");
});
