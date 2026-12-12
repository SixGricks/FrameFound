// Run with `npm test` (Node's own test runner; nothing to install).
//
// The Processing page's two warnings, and the alert bar that carries the
// first of them to every page:
// - every transcription failed for a month (2026-11) and the only sign was
//   twenty rows at the foot of Processing, so a failing stage is now said
//   first, in the words the server's banner and the connector use;
// - MVI_5243 arrived as 0 bytes (2026-12-10) with nothing to say so, so
//   damaged files are listed with the reason.
//
// The figures and the answers below are the ones the server gave for a
// catalogue seeded with those two cases. The page and the bar are
// components (JSX), which Node cannot load, so they are checked in their
// source.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

import {
  NO_FIX,
  codeParts,
  damagedCount,
  damagedPlace,
  errorShare,
  listedBelow,
  momentWords,
  stageCounts,
} from "../src/lib/processing.ts";

const SRC = join(import.meta.dirname, "..", "src");
const source = (path) => readFileSync(join(SRC, path), "utf8");
// The server's side of the same words (processing/health.py).
const HEALTH = readFileSync(
  join(SRC, "..", "..", "server", "framefound", "processing", "health.py"),
  "utf8",
);

// A reader in New York on the afternoon of 2026-12-11. Node writes the gap
// before "AM" as a narrow space; the tests read it as a plain one.
const READER = { now: Date.parse("2026-12-11T20:00:00Z"), locale: "en-US", timeZone: "America/New_York" };
const plain = (text) => text.replace(/\s/g, " ");

const FIX =
  "PyAV 19 removed an argument faster-whisper passes. Run `framefound update`: it brings the " +
  "release that holds PyAV below 19 and restarts the workers. Then queue the backlog again, " +
  "because the scanner stops retrying a file after three failed turns: " +
  "`framefound ops requeue_transcripts --library <name>` reports, --apply queues.";

const transcribing = (more = {}) => ({
  stage: "transcribe_asset",
  label: "Transcribing speech",
  failed: 37,
  of: 37,
  window_hours: 24,
  in_a_row: 40,
  more: false,
  since: "2026-11-02T14:02:00Z",
  error: "open() got an unexpected keyword argument 'metadata_errors'",
  error_files: 34,
  fix: FIX,
  ...more,
});

const indexing = (more = {}) => ({
  stage: "embed_frames",
  label: "Indexing for visual search",
  failed: 6,
  of: 6,
  window_hours: 24,
  in_a_row: 6,
  more: false,
  since: "2026-12-11T14:30:53.717679Z",
  error: "FileNotFoundError: [Errno <n>] No such file or directory: '<path>'",
  error_files: 6,
  fix: null,
  ...more,
});

// ---- a command inside a sentence -------------------------------------------

test("a command the server put between backticks comes back as a command, the rest as text", () => {
  // The fix went to the page as written, and read as markup that had failed
  // to draw: "Run `framefound update`: it brings…".
  const parts = codeParts(FIX);
  assert.deepEqual(
    parts.filter(([, isCommand]) => isCommand).map(([part]) => part),
    ["framefound update", "framefound ops requeue_transcripts --library <name>"],
  );
  assert.equal(parts.length, 5);
  assert.equal(parts[0][0], "PyAV 19 removed an argument faster-whisper passes. Run ");
  assert.equal(parts[4][0], " reports, --apply queues.");
  // Nothing is lost or added but the backticks themselves.
  assert.equal(parts.map(([part]) => part).join(""), FIX.replaceAll("`", ""));
});

test("a sentence with no command is one piece of text, and no sentence is no pieces", () => {
  const backup = "No automatic backup exists. The catalogue lives only in the database until one does.";
  assert.deepEqual(codeParts(backup), [[backup, false]]);
  assert.deepEqual(codeParts(""), []);
});

test("a backtick with no partner stays in the text, so nothing after it is taken for a command", () => {
  // An error can quote one: the rest of the alert must not turn into a chip.
  assert.deepEqual(codeParts("unexpected ` in the file name"), [["unexpected ` in the file name", false]]);
  assert.deepEqual(codeParts("Run `framefound update` and mind the ` after it"), [
    ["Run ", false],
    ["framefound update", true],
    [" and mind the ` after it", false],
  ]);
});

test("two backticks with nothing between them mark nothing and draw no empty chip", () => {
  assert.deepEqual(codeParts("before `` after"), [["before  after", false]]);
});

// ---- how much of a stage failed --------------------------------------------

test("a failing stage says how much failed in the day and how long the run is, in the reader's own time", () => {
  assert.equal(
    plain(stageCounts(transcribing(), READER)),
    "37 of 37 files failed in the last 24 hours, 40 in a row since Nov 2, 9:02 AM",
  );
  assert.equal(
    plain(stageCounts(indexing(), READER)),
    "6 of 6 files failed in the last 24 hours, 6 in a row since Dec 11, 9:30 AM",
  );
});

test("the page counts in the words of the server's banner, up to the moment", () => {
  // Two descriptions of one failure in two wordings would read as two
  // failures. The banner (written on the server) can only say UTC.
  const banner =
    "37 of 37 files failed in the last 24 hours, 40 in a row since 2026-11-02 14:02 UTC. " +
    "Error: \"open() got an unexpected keyword argument 'metadata_errors'\".";
  const [counts] = stageCounts(transcribing(), READER).split(" since ");
  assert.ok(banner.startsWith(`${counts} since `));
  // The banner above was typed here, so the server's own wording is read
  // too: `counts` in processing/health.py builds the clause from these.
  const serverCounts = HEALTH.slice(HEALTH.indexOf("def counts("), HEALTH.indexOf("def title("));
  for (const words of [
    'window = f"in the last {alert.window_hours} hours"',
    'f"{alert.failed:,} of {alert.of:,} files failed {window}"',
    'f"{alert.failed:,} of the last {alert.of:,} files failed"',
    "{alert.in_a_row:,} in a row\"",
    "{'at least ' if alert.more else ''}",
    'f" since {',
  ]) {
    assert.ok(serverCounts.includes(words), words);
  }
  const short = transcribing({ failed: 5, of: 5, window_hours: null, in_a_row: 5, more: true, since: null });
  assert.equal(stageCounts(short, READER), "5 of the last 5 files failed, at least 5 in a row");
});

test("one failure in a row is said by the banner and left out by the page, on purpose", () => {
  // The one place the two wordings part. The server writes the run from the
  // first file (`if alert.in_a_row:`); the page says it from two up, because
  // "1 in a row" tells the reader nothing the count has not.
  const serverCounts = HEALTH.slice(HEALTH.indexOf("def counts("), HEALTH.indexOf("def title("));
  assert.ok(serverCounts.includes("if alert.in_a_row:"));
  const once = transcribing({ failed: 6, of: 10, in_a_row: 1, since: "2026-12-11T10:00:00Z" });
  assert.equal(stageCounts(once, READER), "6 of 10 files failed in the last 24 hours");
  const twice = transcribing({ failed: 6, of: 10, in_a_row: 2, since: "2026-12-11T10:00:00Z" });
  assert.ok(stageCounts(twice, READER).startsWith("6 of 10 files failed in the last 24 hours, 2 in a row since "));
});

test("a stage that has not seen a day's worth of files is counted by its last files, not by a day", () => {
  // Five in a row is enough to call a stage down on a quiet day, and "in
  // the last 24 hours" would be untrue of them.
  const stage = transcribing({ failed: 5, of: 5, window_hours: null, in_a_row: 5, since: "2026-12-08T16:10:00Z" });
  assert.equal(plain(stageCounts(stage, READER)), "5 of the last 5 files failed, 5 in a row since Dec 8, 11:10 AM");
});

test("a run that reaches further back than the server read is 'at least' that long", () => {
  const stage = transcribing({ in_a_row: 200, more: true });
  assert.equal(
    plain(stageCounts(stage, READER)),
    "37 of 37 files failed in the last 24 hours, at least 200 in a row since Nov 2, 9:02 AM",
  );
});

test("one failure is not a run, and a run with no known start names none", () => {
  assert.equal(
    stageCounts(transcribing({ failed: 12, of: 20, in_a_row: 1 }), READER),
    "12 of 20 files failed in the last 24 hours",
  );
  assert.equal(
    stageCounts(transcribing({ failed: 12, of: 20, in_a_row: 0, since: null }), READER),
    "12 of 20 files failed in the last 24 hours",
  );
  assert.equal(
    stageCounts(transcribing({ since: null }), READER),
    "37 of 37 files failed in the last 24 hours, 40 in a row",
  );
});

test("large counts are grouped in threes", () => {
  const stage = transcribing({ failed: 1204, of: 1300, in_a_row: 1100, since: null });
  assert.equal(stageCounts(stage, READER), "1,204 of 1,300 files failed in the last 24 hours, 1,100 in a row");
});

test("a moment in another year carries its year, and no moment is no words", () => {
  // A run that began last December would otherwise read as one that began
  // this week.
  assert.equal(plain(momentWords("2025-12-30T18:05:00Z", READER)), "Dec 30, 2025, 1:05 PM");
  assert.equal(plain(momentWords("2026-01-03T02:00:00Z", READER)), "Jan 2, 9:00 PM");
  assert.equal(momentWords(null, READER), "");
  assert.equal(momentWords("", READER), "");
  assert.equal(momentWords("not a time", READER), "");
});

// ---- the error, and what to do ---------------------------------------------

test("the error's share is said only when some of the failed files failed another way", () => {
  assert.equal(errorShare(transcribing()), "on 34 of the 37 files that failed");
  assert.equal(errorShare(indexing()), "");
  // A server that sent no count is not read as "on 0 of 37".
  assert.equal(errorShare(transcribing({ error_files: 0 })), "");
  assert.equal(errorShare(transcribing({ error_files: 50 })), "");
});

test("'listed below' is said only when the failure list holds one of the stage's own", () => {
  // A thumbnail ffmpeg could not make is recorded on the file, not as a
  // failed job: the link would lead to a list without it.
  const report = {
    recent_failures: [
      { id: "j1", task_name: "embed_frames", asset_id: "a1", error: "FileNotFoundError", started_at: null, worker: null },
    ],
  };
  assert.equal(listedBelow(indexing(), report), true);
  assert.equal(listedBelow(transcribing(), report), false);
  assert.equal(listedBelow(indexing(), { recent_failures: [] }), false);
});

test("a stage with no recorded fix says so in the server's sentence, and only when there is no fix", () => {
  // This compared the constant with a copy of itself. The sentence is the
  // one the server's banner and the connector use, read from the server.
  const sentence = HEALTH.match(/^NO_FIX = "([^"]+)"$/m)?.[1];
  assert.ok(sentence, "processing/health.py has the sentence");
  assert.equal(NO_FIX, sentence);
  // The page draws it in one place: where the stage carries no fix. A fix
  // is drawn in its stead, never beside it.
  const page = source("app/processing/page.tsx");
  assert.equal(page.match(/\bNO_FIX\b/g)?.length, 2); // the import, and here:
  assert.ok(page.includes("{stage.fix ? <Said text={stage.fix} /> : NO_FIX}"));
  // "Listed below" follows only when no fix is known and the list has them.
  assert.ok(page.includes("{!stage.fix && listedBelow(stage, report) && ("));
});

// ---- damaged files ---------------------------------------------------------

test("a damaged file is placed by its library and its folder, and by the library alone at its top", () => {
  const file = (path, library = "GELCO") => ({
    id: "f1",
    filename: path.split("/").pop(),
    library,
    path,
    reason: "zero length",
    size_bytes: 0,
    first_indexed_at: "2026-12-10T13:20:53Z",
  });
  assert.equal(damagedPlace(file("To Sort/MVI_5243.MP4")), "GELCO › To Sort");
  assert.equal(
    damagedPlace(file("410 Old Mill Rd/Walkthrough/export-final.mov", "Intel 2026")),
    "Intel 2026 › 410 Old Mill Rd › Walkthrough",
  );
  assert.equal(damagedPlace(file("MVI_0001.MP4")), "GELCO");
});

test("the count beside the heading says what is not shown once the list is cut at fifty", () => {
  assert.equal(damagedCount(3, 3), "3 files");
  assert.equal(damagedCount(1, 1), "1 file");
  assert.equal(damagedCount(50, 73), "the newest 50 of 73");
  assert.equal(damagedCount(50, 1250), "the newest 50 of 1,250");
  // No total (an older server), or one behind the list it came with: the
  // rows on the page are what is counted.
  assert.equal(damagedCount(3, undefined), "3 files");
  assert.equal(damagedCount(3, null), "3 files");
  assert.equal(damagedCount(3, 2), "3 files");
});

// ---- the page and the bar, in their source ---------------------------------

test("the page draws neither warning when the server has nothing to report, or cannot yet", () => {
  // An empty card headed "Damaged files" on every healthy day teaches
  // people not to read it. Absent fields (a server from before either
  // check) count as none.
  const page = source("app/processing/page.tsx");
  assert.ok(page.includes("const failing = report.stage_health ?? [];"));
  assert.ok(page.includes("if (failing.length === 0) return null;"));
  assert.ok(page.includes("const damaged = report.damaged ?? [];"));
  assert.ok(page.includes("if (damaged.length === 0) return null;"));
});

test("the failing stages come before the queue tiles, and the damaged files after the media tiles", () => {
  // The news was on the page for a month, under four other sections.
  const page = source("app/processing/page.tsx");
  const body = page.slice(page.indexOf("export default function ProcessingPage"));
  const failing = body.indexOf("<FailingStages report={report} />");
  const tiles = body.indexOf('<div className="statgrid">');
  const damaged = body.indexOf("<DamagedFiles report={report} />");
  const failures = body.indexOf("<h2>Recent failures</h2>");
  assert.ok(failing > 0 && tiles > 0 && damaged > 0 && failures > 0);
  assert.ok(failing < tiles, "failing stages are first");
  assert.ok(tiles < damaged && damaged < failures, "damaged files sit between the tiles and the failure list");
});

test("the link to the failure list has a list to land on", () => {
  const page = source("app/processing/page.tsx");
  assert.ok(page.includes('href="#recent-failures"'));
  assert.ok(page.includes('<div className="sectionhead" id="recent-failures">'));
  // And it lands below the bar that stays at the top of the window.
  assert.match(source("app/globals.css"), /#recent-failures \{\s*scroll-margin-top: \d+px;/);
});

test("a damaged file's size and age keep their names when the table becomes blocks on a phone", () => {
  // Five columns on a phone left the reason one word to a line; as blocks,
  // "870 MB" and "21h ago" stood alone with no word for what they were.
  const page = source("app/processing/page.tsx");
  assert.ok(page.includes('data-label="Size"'));
  assert.ok(page.includes('data-label="First seen"'));
  assert.ok(source("app/globals.css").includes(".damaged-files td[data-label]::before"));
});

test("the alert bar draws a command in the fix as a command, and the error as it is", () => {
  // The same fix reaches every page through the bar, backticks and all.
  // The bar read the whole alert for commands, the job's error included:
  // `beam_size` in an error was drawn as a command to run, and an odd
  // backtick in an error swapped command and text in the fix after it.
  // The server now sends the fix apart from the error.
  const shell = source("components/Shell.tsx");
  assert.ok(shell.includes('import { codeParts } from "@/lib/processing";'));
  assert.ok(shell.includes("codeParts(alert.fix)"));
  assert.ok(!shell.includes("codeParts(alert.detail)"));
  // The detail is a text node, and the fix is drawn only when there is one:
  // a warning has none, and a server older than this sends none.
  assert.match(shell, /<span>\s*\{alert\.detail\}\s*\{alert\.fix && \(/);
  assert.match(source("lib/api.ts"), /export interface SystemAlert \{[^}]*\n  fix\?: string \| null;\n\}/);
});

test("an error's own backticks are not commands once the fix is read apart from it", () => {
  // The alert the server wrote for 25 failed transcriptions, as it is sent.
  const alert = {
    detail:
      '25 of 25 files failed in the last 24 hours, 25 in a row since 2026-12-11 16:49 UTC. ' +
      'Error: "ValueError: `beam_size` must be positive, got <n>".',
    fix: "No fix is recorded for this error. The Processing page lists the newest failures.",
  };
  assert.deepEqual(codeParts(alert.fix), [[alert.fix, false]]);
  // What the bar did: a word of the error came out as a command.
  assert.deepEqual(codeParts(alert.detail)[1], ["beam_size", true]);
  // An error with one backtick no longer reaches into the fix after it.
  const known = "PyAV 19 removed an argument faster-whisper passes. Run `framefound update`: it brings the release.";
  assert.deepEqual(codeParts(known)[1], ["framefound update", true]);
  assert.deepEqual(codeParts(`near \`x". ${known}`)[1], [`x". PyAV 19 removed an argument faster-whisper passes. Run `, true]);
});
