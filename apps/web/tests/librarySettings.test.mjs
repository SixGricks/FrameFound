// Run with `npm test` (Node's own test runner; nothing to install).
//
// A library's time zone, hot folders and output folder on the Libraries
// page:
// - a Canon's clips were stored five hours early (2026-12-10) because no
//   library could be told its cameras' zone;
// - 142 files copied into To Sort sat unseen until someone pressed Scan
//   now, twice, because the folders to watch were not a setting either.
//
// The form reads its boxes, sends only what changed, and shows the server's
// own reason when it refuses. The refusals below are the answers the server
// gave to those requests, copied whole. The form itself is a component
// (JSX), which Node cannot load, so it is checked in its source.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

import {
  DEFAULT_HOT_FOLDER,
  DEFAULT_OUTPUT_FOLDER,
  draftOf,
  fixTimesCommand,
  hotFoldersFrom,
  ruleLines,
  saveProblem,
  settingsPatch,
  validationReasons,
  zoneNames,
} from "../src/lib/librarySettings.ts";

const SRC = join(import.meta.dirname, "..", "src");
const source = (path) => readFileSync(join(SRC, path), "utf8");

const stored = (more = {}) => ({
  time_zone: "America/New_York",
  hot_folders: ["To Sort"],
  output_folder: null,
  ...more,
});

/** A refusal as the client throws it (`ApiError` in lib/api.ts). */
function refused(status, message, detail = null) {
  return Object.assign(new Error(message), { status, detail });
}

/** The `detail` of a 422 for one thing wrong. */
const said = (msg, loc = ["body"], type = "value_error") => [{ type, loc, msg, input: {} }];

// ---- reading the hot-folder box --------------------------------------------

test("the hot-folder box is read a folder to a line, without the spaces and empty lines around them", () => {
  assert.deepEqual(hotFoldersFrom("To Sort\n\n  Incoming/Cards  \n"), ["To Sort", "Incoming/Cards"]);
  // Pasted from a Windows machine.
  assert.deepEqual(hotFoldersFrom("To Sort\r\nIncoming\r\n"), ["To Sort", "Incoming"]);
  // A folder's own spaces and commas are part of its name.
  assert.deepEqual(hotFoldersFrom("2026 Shoots, Raw"), ["2026 Shoots, Raw"]);
});

test("a folder typed twice is sent once, however its second spelling differs", () => {
  // `To Sort`, `to sort/` and `To Sort\` are one folder on the share; the
  // server would list it three times every few minutes.
  assert.deepEqual(hotFoldersFrom("To Sort\nto sort/\n/To Sort\nTo Sort\\"), ["To Sort"]);
  assert.deepEqual(hotFoldersFrom("Incoming/Cards\nincoming\\cards"), ["Incoming/Cards"]);
});

test("an empty box is no folders, which is how listing them is turned off", () => {
  assert.deepEqual(hotFoldersFrom(""), []);
  assert.deepEqual(hotFoldersFrom("  \n\n \t "), []);
});

test("a name the server will refuse is sent as typed, so the server's sentence about it is what is read", () => {
  // Quietly dropping `..` here would save a different list from the one in
  // the box and say "Saved."
  assert.deepEqual(hotFoldersFrom("To Sort\n../Elsewhere"), ["To Sort", "../Elsewhere"]);
  assert.deepEqual(hotFoldersFrom("/"), ["/"]);
  assert.deepEqual(hotFoldersFrom("/\n//"), ["/", "//"]);
});

// ---- what the boxes show, and what a save sends ----------------------------

test("the boxes show what is stored, and a library from an older server shows empty boxes", () => {
  assert.deepEqual(draftOf(stored({ hot_folders: ["To Sort", "Incoming/Cards"], output_folder: "_cuts" })), {
    zone: "America/New_York",
    hot: "To Sort\nIncoming/Cards",
    output: "_cuts",
  });
  assert.deepEqual(draftOf(stored({ time_zone: null, hot_folders: [] })), { zone: "", hot: "", output: "" });
  // None of the three fields at all: the page must still draw.
  assert.deepEqual(draftOf({}), { zone: "", hot: "", output: "" });
});

test("boxes left as they were send nothing, so Save has nothing to do", () => {
  for (const library of [
    stored(),
    stored({ time_zone: null, hot_folders: [], output_folder: null }),
    stored({ hot_folders: ["To Sort", "Incoming/Cards"], output_folder: "_cuts" }),
    {},
  ]) {
    assert.deepEqual(settingsPatch(library, draftOf(library)), {});
  }
  // Spaces typed around a value are not a change.
  assert.deepEqual(settingsPatch(stored(), { zone: " America/New_York ", hot: "To Sort\n", output: "  " }), {});
});

test("a save sends only the setting that changed", () => {
  // Sending all three would let a stale tab put back a zone someone else
  // had just corrected.
  const library = stored();
  const draft = draftOf(library);
  assert.deepEqual(settingsPatch(library, { ...draft, zone: "America/Chicago" }), { time_zone: "America/Chicago" });
  assert.deepEqual(settingsPatch(library, { ...draft, hot: "To Sort\nIncoming" }), {
    hot_folders: ["To Sort", "Incoming"],
  });
  assert.deepEqual(settingsPatch(library, { ...draft, output: "_cuts" }), { output_folder: "_cuts" });
  assert.deepEqual(
    settingsPatch(library, { zone: "America/Chicago", hot: "Incoming", output: "_cuts" }),
    { time_zone: "America/Chicago", hot_folders: ["Incoming"], output_folder: "_cuts" },
  );
});

test("an emptied box is sent as the server's 'none', not left out", () => {
  const library = stored({ output_folder: "_cuts" });
  assert.deepEqual(settingsPatch(library, { zone: "", hot: "", output: "" }), {
    time_zone: "",
    hot_folders: [],
    output_folder: "",
  });
});

test("the order of the hot folders is theirs to change", () => {
  const library = stored({ hot_folders: ["To Sort", "Incoming"] });
  assert.deepEqual(settingsPatch(library, { ...draftOf(library), hot: "Incoming\nTo Sort" }), {
    hot_folders: ["Incoming", "To Sort"],
  });
});

test("the defaults named on the form are the server's", () => {
  // The server's nle/output.py writes to `_framefound`, and a new library
  // starts with `To Sort`.
  assert.equal(DEFAULT_OUTPUT_FOLDER, "_framefound");
  assert.equal(DEFAULT_HOT_FOLDER, "To Sort");
});

// ---- the zone --------------------------------------------------------------

test("the zone box suggests the names a server would take, UTC among them", () => {
  const names = zoneNames();
  assert.ok(names.includes("America/New_York"));
  assert.ok(names.includes("Europe/London"));
  assert.ok(names.includes("UTC"));
  assert.equal(new Set(names).size, names.length);
});

test("the command to go back over old files names the library, quoted when its name has a space", () => {
  assert.equal(fixTimesCommand("GELCO"), "framefound ops fix_capture_times --library GELCO");
  // Unquoted, the shell reads "Intel 2026" as a library called Intel and a
  // stray argument.
  assert.equal(fixTimesCommand("Intel 2026"), 'framefound ops fix_capture_times --library "Intel 2026"');
  assert.equal(fixTimesCommand('Bob\'s "A" roll'), 'framefound ops fix_capture_times --library "Bob\'s \\"A\\" roll"');
  assert.equal(fixTimesCommand("Cash $ale"), 'framefound ops fix_capture_times --library "Cash \\$ale"');
});

test("a library's exceptions to its zone are set out a line each, folders first", () => {
  assert.deepEqual(
    ruleLines({
      cameras: { "Canon EOS R5": "wall-clock", "GoPro HERO12": "utc" },
      folders: { "2026/Denver": "America/Denver" },
    }),
    [
      "Folder 2026/Denver: America/Denver",
      "Canon EOS R5: its clock shows local time",
      "GoPro HERO12: its files are right as they stand (UTC)",
    ],
  );
  assert.deepEqual(ruleLines({}), []);
  assert.deepEqual(ruleLines({ cameras: {} }), []);
  assert.deepEqual(ruleLines(null), []);
  assert.deepEqual(ruleLines(undefined), []);
});

// ---- what the server said no to --------------------------------------------

test("a refused zone or folder is explained in the server's own sentence, not as 'Invalid request'", () => {
  // The answer's message is the same two words for every 422; the reason is
  // in its detail, behind the framework's "Value error, ".
  assert.equal(
    saveProblem(
      refused(422, "Invalid request", said("Value error, 'Mars/Olympus' is not a time zone name; use one like America/New_York")),
    ),
    "'Mars/Olympus' is not a time zone name; use one like America/New_York.",
  );
  assert.equal(
    saveProblem(
      refused(422, "Invalid request", said("Value error, A hot folder must be a plain path inside the library, without '..'")),
    ),
    "A hot folder must be a plain path inside the library, without '..'.",
  );
  assert.equal(
    saveProblem(
      refused(422, "Invalid request", said("Value error, A hot folder needs a name, relative to the library's root")),
    ),
    "A hot folder needs a name, relative to the library's root.",
  );
  assert.equal(
    saveProblem(
      refused(422, "Invalid request", said("Value error, The output folder must be a plain path inside the library, without '..'")),
    ),
    "The output folder must be a plain path inside the library, without '..'.",
  );
});

test("a reason the framework wrote, which names no box, is given the setting's name", () => {
  assert.deepEqual(
    validationReasons(said("String should have at most 64 characters", ["body", "time_zone"], "string_too_long")),
    ["Time zone: String should have at most 64 characters."],
  );
  assert.deepEqual(
    validationReasons(
      said("List should have at most 20 items after validation, not 21", ["body", "hot_folders"], "too_long"),
    ),
    ["Hot folders: List should have at most 20 items after validation, not 21."],
  );
  assert.deepEqual(
    validationReasons(said("String should have at most 1024 characters", ["body", "output_folder"], "string_too_long")),
    ["Output folder: String should have at most 1024 characters."],
  );
  // A place the form has no name for is left as the framework said it.
  assert.deepEqual(validationReasons(said("Field required", ["body", "something_else"], "missing")), [
    "Field required.",
  ]);
});

test("several reasons are each said once, and one that ends its own sentence is not given a second full stop", () => {
  const detail = [
    ...said("Value error, 'Mars/Olympus' is not a time zone name; use one like America/New_York"),
    ...said("Value error, 'Mars/Olympus' is not a time zone name; use one like America/New_York"),
    ...said("Value error, Is this a folder?"),
  ];
  assert.deepEqual(validationReasons(detail), [
    "'Mars/Olympus' is not a time zone name; use one like America/New_York.",
    "Is this a folder?",
  ]);
  assert.equal(
    saveProblem(refused(422, "Invalid request", detail)),
    "'Mars/Olympus' is not a time zone name; use one like America/New_York. Is this a folder?",
  );
});

test("a detail that is not a list of reasons gives none, and the answer's own sentence is used", () => {
  for (const detail of [null, undefined, "text", 3, {}, [], [null], [{}], [{ msg: 5 }], [{ msg: "  " }]]) {
    assert.deepEqual(validationReasons(detail), []);
  }
  // A library removed in another tab while this form was open: the server's
  // sentence, as before.
  assert.equal(saveProblem(refused(404, "Library not found", null)), "Library not found.");
});

test("an answer with no sentence in it, or none at all, gets the form's own words", () => {
  // "Request failed (502)" is what the client writes when a proxy answered
  // in the server's place: it explains nothing to the person reading.
  assert.equal(saveProblem(refused(502, "Request failed (502)")), "Could not save these settings.");
  assert.equal(saveProblem(refused(422, "Invalid request", [])), "Invalid request.");
  assert.equal(saveProblem(new Error("")), "Could not save these settings.");
  assert.equal(saveProblem("nothing useful"), "Could not save these settings.");
  assert.equal(saveProblem(null), "Could not save these settings.");
  assert.equal(saveProblem(null, "Could not save."), "Could not save.");
});

// ---- the client and the form, in their source ------------------------------

test("the client keeps a refusal's detail, where a 422 carries its reason", () => {
  // It read the message alone, so every refused zone said "Invalid request".
  const api = source("lib/api.ts");
  assert.ok(api.includes("public detail: unknown = null,"));
  assert.ok(api.includes("body?.error?.detail ?? null,"));
});

test("the form says what each setting does, in the terms the server keeps", () => {
  const form = source("components/LibrarySettingsEditor.tsx").replace(/\s+/g, " ");
  // The zone: an IANA name, with one to copy, and what it changes.
  assert.ok(form.includes("as an IANA name such as America/New_York"));
  assert.ok(form.includes("is read as wall-clock time in this zone"));
  // Setting it moves nothing already catalogued, and the form says how to.
  assert.ok(form.includes("Files already catalogued keep the time they have"));
  assert.ok(form.includes("{fixTimesCommand(library.name)}"));
  // Hot folders: listed every few minutes, and how to turn that off.
  assert.ok(form.includes("The scanner lists these every few minutes for new files"));
  assert.ok(form.includes("Leave the box empty to turn this off."));
  // The output folder: what is written there, and the name used for none.
  assert.ok(form.includes("Where built timelines are written"));
  assert.ok(form.includes("placeholder={DEFAULT_OUTPUT_FOLDER}"));
});

test("a refusal is shown as an alert in the server's words, and Save waits for a change", () => {
  const form = source("components/LibrarySettingsEditor.tsx");
  assert.ok(form.includes("setProblem(saveProblem(err));"));
  assert.ok(form.includes('role="alert"'));
  assert.ok(form.includes("disabled={busy || !changed}"));
  // After a save the boxes show what the server kept, not what was typed.
  assert.ok(form.includes("setDraft(draftOf(updated));"));
});

test("every library on the page has the form, and a save keeps the count the list already has", () => {
  // The PATCH answers with the library but not its file count; merging it
  // in whole would blank "12,480 files" until the next reload.
  const page = source("app/libraries/page.tsx");
  assert.ok(page.includes("<LibrarySettingsEditor"));
  assert.ok(page.includes("asset_count: each.asset_count"));
});
