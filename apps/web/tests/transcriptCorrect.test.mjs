// Run with `npm test` (Node's own test runner; nothing to install).
//
// Correcting a transcript by hand on a clip's page, in words.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  clipIdFrom,
  correctedNote,
  inTurn,
  lineChanged,
  savedText,
  tidyLine,
} from "../src/lib/transcriptCorrect.ts";
import { readFileSync } from "node:fs";
import { sent } from "../src/lib/sent.ts";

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

test("a clip is named by its page's address or its id, and nothing else", () => {
  const id = "c5806766-1111-4222-8333-444455556666";
  assert.equal(clipIdFrom(`https://mini.local/assets/${id.toUpperCase()}?t=12`), id);
  assert.equal(clipIdFrom(`  ${id} `), id);
  assert.equal(clipIdFrom("MVI_5249.MP4"), null);
  assert.equal(clipIdFrom(""), null);
});

test("two lines left one after the other are saved one after the other", async () => {
  const turn = inTurn();
  const seen = [];
  let release;
  const first = turn(
    () =>
      new Promise((resolve) => {
        seen.push("first started");
        release = () => {
          seen.push("first done");
          resolve(1);
        };
      }),
  );
  const second = turn(async () => {
    seen.push("second started");
    return 2;
  });
  await Promise.resolve();
  assert.deepEqual(seen, ["first started"]);
  release();
  assert.deepEqual(await Promise.all([first, second]), [1, 2]);
  assert.deepEqual(seen, ["first started", "first done", "second started"]);
  // One that fails does not hold up the next.
  const failed = turn(() => Promise.reject(new Error("no")));
  const after = turn(async () => 3);
  await assert.rejects(failed);
  assert.equal(await after, 3);
});

test("a body of text is sent as JSON, and Try it on a sample says so", async () => {
  assert.equal(new Headers(sent({ method: "POST", body: "{}" }).headers).get("Content-Type"), "application/json");
  assert.equal(new Headers(sent({ method: "POST" }).headers).get("Content-Type"), null);
  const form = sent({ body: "a=b", headers: { "Content-Type": "application/x-www-form-urlencoded" } });
  assert.equal(new Headers(form.headers).get("Content-Type"), "application/x-www-form-urlencoded");

  assert.equal(sent({ method: "POST", body: "{}" }).credentials, "same-origin");

  // Every JSON request goes through it, so no caller can forget the header.
  const source = readFileSync(new URL("../src/lib/api.ts", import.meta.url), "utf8");
  assert.match(source, /fetch\(`\/api\/v1\$\{path\}`, sent\(init\)\)/);
});
