// Run with `npm test` (Node's own test runner; nothing to install).
//
// The guided Google Drive setup and folder browser (src/lib/driveSetup.ts).

import assert from "node:assert/strict";
import { test } from "node:test";

import * as driveSetup from "../src/lib/driveSetup.ts";

const {
  SETUP_STEPS,
  addFolderLine,
  backTo,
  crumbTrail,
  emptyLine,
  folderLink,
  keyFileProblem,
  namesLine,
  stepToFix,
} = driveSetup;

test("a failed test points back at the step that fixes it", () => {
  assert.equal(stepToFix("api_off"), 2);
  assert.equal(stepToFix("key_rejected"), 4);
  assert.equal(stepToFix("no_key"), 4);
  assert.equal(stepToFix("nothing_shared"), 5);
  assert.equal(stepToFix("ok"), null);
  assert.equal(stepToFix("failed"), null);
  for (const state of ["api_off", "key_rejected", "nothing_shared"]) {
    assert.ok(SETUP_STEPS[stepToFix(state) - 1], state);
  }
});

test("the steps that happen in Google Cloud link straight there", () => {
  assert.equal(SETUP_STEPS.length, 6);
  for (const step of SETUP_STEPS.slice(0, 4)) {
    assert.match(step.href, /^https:\/\/console\.cloud\.google\.com\//);
    assert.ok(step.linkText);
  }
  assert.match(SETUP_STEPS[1].href, /drive\.googleapis\.com/);
});

test("names found are listed, with a count of the rest", () => {
  assert.equal(namesLine([], 0), "");
  assert.equal(namesLine(["Intel Auctions"], 1), "Intel Auctions");
  assert.equal(namesLine(["A", "B"], 5), "A, B and 3 more");
});

test("a key file is told from other JSON before it is sent", () => {
  assert.equal(
    keyFileProblem(JSON.stringify({ client_email: "a@b.iam.gserviceaccount.com", private_key: "k" })),
    null,
  );
  assert.match(keyFileProblem("not json"), /not JSON/);
  assert.match(keyFileProblem("[]"), /no client_email/);
  assert.match(keyFileProblem("null"), /not a service account key/);
  assert.match(keyFileProblem(JSON.stringify({ installed: {} })), /sign-in client file/);
  assert.match(keyFileProblem(JSON.stringify({ client_email: "x" })), /no client_email and private_key/);
});

test("the trail starts at what is shared and steps back cleanly", () => {
  const crumbs = [
    { id: "d1", name: "Intel Auctions" },
    { id: "y1", name: "2026" },
    { id: "s1", name: "09-22 Kings Hwy" },
  ];
  assert.deepEqual(
    crumbTrail(crumbs).map((c) => c.name),
    ["Shared with FrameFound", "Intel Auctions", "2026", "09-22 Kings Hwy"],
  );
  assert.deepEqual(backTo(crumbs, "y1"), crumbs.slice(0, 2));
  assert.deepEqual(backTo(crumbs, ""), []);
  assert.deepEqual(backTo(crumbs, "nope"), crumbs);
});

test("a chosen folder becomes Drive's own link, and joins the training list once", () => {
  assert.equal(folderLink("abc123"), "https://drive.google.com/drive/folders/abc123");
  assert.equal(addFolderLine("", "abc123"), "abc123");
  assert.equal(addFolderLine("one\n\n two ", "abc123"), "one\ntwo\nabc123");
  assert.equal(addFolderLine("abc123", "abc123"), "abc123");
  assert.equal(addFolderLine(folderLink("abc123"), "abc123"), folderLink("abc123"));
});

test("an empty level says why", () => {
  assert.match(emptyLine(true), /Nothing is shared/);
  assert.equal(emptyLine(false), "No folders inside this one.");
});
