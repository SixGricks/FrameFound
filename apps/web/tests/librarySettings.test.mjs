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
  NOT_REACHED,
  draftOf,
  fixTimesCommand,
  followStored,
  formOf,
  hotFoldersFrom,
  outputFolderProblem,
  ruleLines,
  saveProblem,
  settingsPatch,
  validationReasons,
  zoneNames,
} from "../src/lib/librarySettings.ts";

const SRC = join(import.meta.dirname, "..", "src");
const source = (path) => readFileSync(join(SRC, path), "utf8");
// The server's own source, for the values the form repeats.
const SERVER = join(SRC, "..", "..", "server", "framefound");
const server = (path) => readFileSync(join(SERVER, path), "utf8");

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

test("the defaults named on the form are the server's, read from the server", () => {
  // This compared each constant with a copy of itself typed here, so the
  // server could change where it writes and the form would go on naming
  // the old folder. The server's two values are read where it keeps them.
  const folder = server("nle/output.py").match(/^DEFAULT_FOLDER = "([^"]+)"$/m)?.[1];
  assert.ok(folder, "nle/output.py names the folder timelines go to");
  assert.equal(DEFAULT_OUTPUT_FOLDER, folder);
  // A new library's hot folders, on the model and in the migration that
  // gave them to the libraries already there.
  const models = server("db/models.py");
  const first = models.match(/^\s+hot_folders: Mapped\[list\[str\]\] = mapped_column\(JSON, default=lambda: (\[.*\])\)$/m)?.[1];
  assert.ok(first, "db/models.py gives a new library its hot folders");
  assert.deepEqual(JSON.parse(first), [DEFAULT_HOT_FOLDER]);
  const migration = readFileSync(
    join(SERVER, "..", "migrations", "versions", "0037_december_fixes.py"),
    "utf8",
  );
  assert.ok(migration.includes(`server_default='${JSON.stringify([DEFAULT_HOT_FOLDER])}'`));
});

// ---- a library that changes while the form is open ------------------------

test("a zone set somewhere else is not offered back as a change, and a save does not clear it", () => {
  // The Libraries tab was open with no zone. `fix_capture_times --zone
  // America/New_York --apply` stored one; changing the rescan schedule in
  // the tab then brought the library back with it. The box still held the
  // empty draft made when the form opened, so Save was lit for a change
  // nobody typed, and saving a hot folder sent time_zone "" with it: the
  // zone was cleared and new Canon clips were placed as UTC again.
  const opened = stored({ time_zone: null });
  let form = formOf(opened);
  form = { ...form, draft: { ...form.draft, hot: "To Sort\nIncoming" } };
  const now = stored({ time_zone: "America/New_York" });
  form = followStored(form, now);
  assert.deepEqual(settingsPatch(form.base, form.draft), { hot_folders: ["To Sort", "Incoming"] });
  // The untouched box shows what is stored now; the typed one is kept.
  assert.deepEqual(form.draft, { zone: "America/New_York", hot: "To Sort\nIncoming", output: "" });
});

test("boxes nobody touched follow what is stored, and Save stays unlit", () => {
  const form = followStored(
    formOf(stored({ time_zone: null })),
    stored({ time_zone: "America/New_York", hot_folders: ["To Sort", "Cards"], output_folder: "Timelines" }),
  );
  assert.deepEqual(form.draft, { zone: "America/New_York", hot: "To Sort\nCards", output: "Timelines" });
  assert.deepEqual(settingsPatch(form.base, form.draft), {});
});

test("a box that was typed in keeps what was typed, whatever changed elsewhere", () => {
  let form = formOf(stored({ time_zone: null }));
  form = { ...form, draft: { ...form.draft, zone: "Europe/Paris", output: "_cuts" } };
  form = followStored(form, stored({ time_zone: "America/New_York", hot_folders: [] }));
  assert.deepEqual(form.draft, { zone: "Europe/Paris", hot: "", output: "_cuts" });
  assert.deepEqual(settingsPatch(form.base, form.draft), { time_zone: "Europe/Paris", output_folder: "_cuts" });
  // What was typed is already what is stored now: nothing is left to send.
  form = followStored(form, stored({ time_zone: "Europe/Paris", hot_folders: [], output_folder: "_cuts" }));
  assert.deepEqual(settingsPatch(form.base, form.draft), {});
});

test("a library that comes back with the same three settings leaves the form as it is", () => {
  // The page polls and merges answers all the time; the form is the same
  // object, so nothing is set and nothing is drawn again.
  let form = formOf(stored());
  form = { ...form, draft: { ...form.draft, zone: "America/Chic" } }; // half typed
  assert.equal(followStored(form, stored()), form);
  assert.equal(followStored(form, { ...stored(), name: "Renamed", scan_interval_minutes: 60 }), form);
  // A library from an older server has none of the three.
  const bare = formOf({});
  assert.equal(followStored(bare, {}), bare);
  assert.deepEqual(bare.draft, { zone: "", hot: "", output: "" });
});

// ---- an output folder FrameFound keeps for itself -------------------------

const OWN_FOLDER = (name) =>
  `The output folder cannot hold a folder named '${name}': FrameFound keeps names that start ` +
  "with a dot for its own storage, and a scan skips a folder that holds one. Enter a folder " +
  "whose name does not start with a dot, such as Timelines.";

test("an output folder with a name FrameFound keeps for its own storage is refused before saving", () => {
  // A timeline written into `.framefound-incoming` put a folder of that
  // name on the share, and a scan skips whatever holds one: the whole
  // library was flagged missing. The server refuses the setting; the form
  // says so before sending it.
  // The names are read from the server: the set the scanner goes by
  // (STORE_MARKERS in storage/stores.py) and the value of each member.
  const stores = server("storage/stores.py");
  const values = Object.fromEntries(
    [...(stores + server("storage/worker_roots.py")).matchAll(/^([A-Z_]+_MARKER) = "([^"]+)"$/gm)].map((m) => [m[1], m[2]]),
  );
  const members = stores.match(/^STORE_MARKERS = frozenset\(\s*\{([^}]+)\}\s*\)$/m)?.[1].match(/[A-Z_]+/g) ?? [];
  assert.ok(members.length >= 4, "storage/stores.py lists its markers");
  const markers = members.map((name) => values[name]);
  for (const marker of markers) {
    // The form's rule is "starts with a dot": true of every marker.
    assert.ok(marker?.startsWith("."), String(marker));
    assert.equal(outputFolderProblem(marker), OWN_FOLDER(marker));
    assert.equal(outputFolderProblem(`Timelines/${marker}`), OWN_FOLDER(marker));
  }
  assert.equal(outputFolderProblem(".hidden"), OWN_FOLDER(".hidden"));
  assert.equal(outputFolderProblem(" /Timelines\\.built\\Dec/ "), OWN_FOLDER(".built"));
});

test("an ordinary output folder, an empty box and what the server words itself are left alone", () => {
  for (const folder of ["", "  ", "Timelines", "Timelines/Built", "Timelines/v1.2 built", "_framefound", "/"]) {
    assert.equal(outputFolderProblem(folder), "", folder);
  }
  // `..` and `.` get the server's sentence about a plain path, as before.
  assert.equal(outputFolderProblem(".."), "");
  assert.equal(outputFolderProblem("Timelines/./Built"), "");
});

test("the form and the server say the same sentence about such a folder", () => {
  // The server's answer to output_folder ".framefound-incoming", copied whole.
  const answer = refused(
    422,
    "Invalid request",
    said(
      "Value error, The output folder cannot hold a folder named '.framefound-incoming': FrameFound keeps " +
        "names that start with a dot for its own storage, and a scan skips a folder that holds one. Enter " +
        "a folder whose name does not start with a dot, such as Timelines",
    ),
  );
  assert.equal(saveProblem(answer), outputFolderProblem(".framefound-incoming"));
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
  assert.equal(saveProblem(refused(500, "")), "Could not save these settings.");
  assert.equal(saveProblem(new Error("")), "Could not save these settings.");
  assert.equal(saveProblem("nothing useful"), "Could not save these settings.");
  assert.equal(saveProblem(null), "Could not save these settings.");
  assert.equal(saveProblem(null, "Could not save."), "Could not save.");
});

test("a save that never reached the server says so, not the browser's own words", () => {
  // The server was restarting when Save was pressed. `fetch` throws a
  // TypeError whose text is the browser's ("Failed to fetch" in Chrome,
  // "Load failed" in Safari), and the form showed it as it was.
  assert.equal(NOT_REACHED, "Could not reach the server; nothing was saved.");
  for (const words of ["Failed to fetch", "Load failed", "NetworkError when attempting to fetch resource."]) {
    assert.equal(saveProblem(new TypeError(words)), NOT_REACHED, words);
    // The caller's own fallback is for an answer with no sentence in it.
    assert.equal(saveProblem(new TypeError(words), "Could not save."), NOT_REACHED, words);
  }
  // An error that is not an answer from the server is never shown raw.
  assert.equal(saveProblem(new Error("Unexpected token < in JSON at position 0")), "Could not save these settings.");
  // What the server did say is still shown in its words.
  assert.equal(saveProblem(refused(404, "Library not found")), "Library not found.");
  assert.equal(saveProblem(refused(403, "Admin access required")), "Admin access required.");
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
  assert.ok(form.includes("disabled={busy || !changed || Boolean(outputProblem)}"));
  // After a save the boxes show what the server kept, not what was typed.
  assert.ok(form.includes("setHeld(formOf(updated));"));
});

test("the form works out what changed against what its boxes were made from, and follows the library", () => {
  // Against the live library, a setting changed elsewhere read as a change
  // typed here (see the tests of followStored above).
  const form = source("components/LibrarySettingsEditor.tsx");
  assert.ok(form.includes("useState<SettingsForm>(() => formOf(library))"));
  assert.ok(form.includes("const form = followStored(held, library);"));
  assert.ok(form.includes("const patch = settingsPatch(form.base, form.draft);"));
  assert.ok(!form.includes("settingsPatch(library,"));
});

test("the form says why an output folder cannot be used, beside the box, and does not send it", () => {
  const form = source("components/LibrarySettingsEditor.tsx");
  assert.ok(form.includes("const outputProblem = outputFolderProblem(form.draft.output);"));
  assert.ok(form.includes("if (!changed || busy || outputProblem) return;"));
  assert.match(form, /\{outputProblem && \(\s*<small role="alert"[^>]*>\s*\{outputProblem\}\s*<\/small>\s*\)\}/);
});

test("every library on the page has the form, and a save keeps the count the list already has", () => {
  // The PATCH answers with the library but not its file count; merging it
  // in whole would blank "12,480 files" until the next reload.
  const page = source("app/libraries/page.tsx");
  assert.ok(page.includes("<LibrarySettingsEditor"));
  assert.ok(page.includes("asset_count: each.asset_count"));
});

test("the pill on a library says what is read only: its originals", () => {
  // "read only" was shown on every library, while a timeline FrameFound is
  // asked to build is now a new file in the library's output folder.
  const page = source("app/libraries/page.tsx").replace(/\s+/g, " ");
  assert.ok(!page.includes(">read only<"));
  assert.ok(page.includes("originals read only"));
  assert.ok(
    page.includes(
      'title="FrameFound never changes, moves or deletes a file in this library. ' +
        'Timelines it is asked to build are new files in the output folder."',
    ),
  );
});
