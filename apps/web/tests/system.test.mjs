// Run with `npm test` (Node's own test runner; nothing to install).
//
// The System page starts an update and shows ingest times so that neither
// needs a Terminal. These pin the words it shows: where the install stands,
// why the Update button cannot be pressed, and times that read the same in
// every row.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  clock,
  coverage,
  ingestQuery,
  moreChanges,
  realTime,
  runLine,
  standingLine,
  updateBlocked,
} from "../src/lib/system.ts";

const report = (standing = {}, run = {}, may_update = true) => ({
  standing: {
    can_update: true,
    why_not: "",
    version: "0.9.0",
    commit: "fd93a5a",
    behind: 0,
    changes: [],
    in_the_way: [],
    checked_at: "2026-12-12T18:00:00+00:00",
    check_failed: "",
    ...standing,
  },
  run: {
    state: "none",
    started_at: null,
    finished_at: null,
    from_commit: "",
    to_commit: "",
    log: "",
    ...run,
  },
  may_update,
});

test("where the install stands is one sentence", () => {
  assert.equal(standingLine(report({ checked_at: null })), "Not checked for a newer release yet.");
  assert.equal(standingLine(report()), "This is the latest release.");
  assert.equal(standingLine(report({ behind: 1 })), "1 change is waiting in a newer release.");
  assert.equal(standingLine(report({ behind: 31 })), "31 changes are waiting in a newer release.");
  const containers = report({ can_update: false, why_not: "It is updated the way it was installed." });
  assert.equal(standingLine(containers), "It is updated the way it was installed.");
});

test("changes the list leaves out are counted, not dropped", () => {
  assert.equal(moreChanges(report({ behind: 2, changes: ["a", "b"] })), "");
  assert.equal(moreChanges(report({ behind: 31, changes: Array(20).fill("x") })), "and 11 more");
});

test("the Update button says why it cannot be pressed", () => {
  assert.equal(updateBlocked(report({ behind: 3 })), "");
  // Never checked: pressing Update is still allowed, as the command is.
  assert.equal(updateBlocked(report({ checked_at: null })), "");
  assert.equal(updateBlocked(report()), "Nothing to update.");
  assert.match(updateBlocked(report({ behind: 3 }, {}, false)), /Only an administrator/);
  assert.equal(updateBlocked(report({ behind: 3 }, { state: "running" })), "An update is running.");
  // A run that failed after pulling: nothing newer to fetch, an install
  // half done. The button stays, to finish it.
  assert.equal(updateBlocked(report({}, { state: "failed" })), "");
  assert.equal(updateBlocked(report({}, { state: "stopped" })), "");
  assert.equal(updateBlocked(report({}, { state: "succeeded" })), "Nothing to update.");
  const edited = updateBlocked(report({ behind: 3, in_the_way: ["apps/server/x.py"] }));
  assert.match(edited, /never overwrites an edit: apps\/server\/x\.py/);
});

test("the newest run is said, and a server that went quiet mid-update is a restart", () => {
  assert.equal(runLine(report(), false), "");
  assert.match(runLine(report({}, { state: "running" }), false), /Updating now/);
  assert.match(runLine(report({}, { state: "running" }), true), /restarting/);
  const done = report({}, { state: "succeeded", from_commit: "fd93a5a", to_commit: "8974b02" });
  assert.equal(runLine(done, false), "The last update finished: fd93a5a to 8974b02.");
  const same = report({}, { state: "succeeded", from_commit: "fd93a5a", to_commit: "fd93a5a" });
  assert.match(runLine(same, false), /nothing newer/);
  assert.match(runLine(report({}, { state: "failed" }), false), /did not finish/);
  assert.match(runLine(report({}, { state: "stopped" }), false), /stopped part way/);
});

test("a time reads the same in every row", () => {
  assert.equal(clock(null), "—");
  assert.equal(clock(2.04), "2.0 s");
  assert.equal(clock(42.4), "42 s");
  assert.equal(clock(185), "3 min 05 s");
  assert.equal(clock(59.7 + 60), "2 min 00 s");
  assert.equal(clock(4320), "1 h 12 min");
});

test("speed against the footage is left blank where length means nothing", () => {
  assert.equal(realTime({ times_real_time: null }), "");
  assert.equal(realTime({ times_real_time: 0.75 }), "0.8x");
  assert.equal(realTime({ times_real_time: 2.44 }), "2.4x");
});

test("the report says what it covered, and what to try when it covered nothing", () => {
  const base = { library: "GELCO", chosen: "captured on 2026-12-10", still_running: 0 };
  assert.equal(
    coverage({ ...base, files: 0 }),
    "No files in GELCO match (captured on 2026-12-10). Try another day or folder.",
  );
  assert.equal(coverage({ ...base, files: 1420 }), "1,420 files in GELCO, captured on 2026-12-10.");
  assert.match(coverage({ ...base, files: 142, still_running: 4 }), /4 jobs are still running/);
});

test("only what was filled in is asked for", () => {
  assert.equal(ingestQuery({ library: "GELCO", day: "", folder: " ", slowest: 0 }), "library=GELCO");
  assert.equal(
    ingestQuery({ library: "GELCO", day: "2026-12-10", folder: "A B/Interview", slowest: 3 }),
    "library=GELCO&captured_on=2026-12-10&folder=A+B%2FInterview&slowest=3",
  );
});
