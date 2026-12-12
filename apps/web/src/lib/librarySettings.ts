// A library's time zone, hot folders and output folder: reading the form
// (components/LibrarySettingsEditor.tsx), working out what changed, and
// saying why the server refused. Kept apart from the form so it can be
// tested.
//
// Nothing is imported at run time (the one import is types only), so
// `node --test` can load this file as it is (tests/librarySettings.test.mjs).

import type { CaptureTimeRules, Library, LibraryPatch } from "./api";

/** Where the server writes timelines for a library that names no folder. */
export const DEFAULT_OUTPUT_FOLDER = "_framefound";
/** The hot folder a new library starts with. */
export const DEFAULT_HOT_FOLDER = "To Sort";

/** The three settings as the server holds them. */
export type StoredSettings = Pick<Library, "time_zone" | "hot_folders" | "output_folder">;

/** The three settings as the form holds them: what is in each box. */
export interface SettingsDraft {
  zone: string;
  /** One folder per line. */
  hot: string;
  output: string;
}

/**
 * What the boxes show for a library as stored. A library read from a server
 * older than these settings has none of them; the boxes are then empty
 * rather than the page failing.
 */
export function draftOf(library: Partial<StoredSettings>): SettingsDraft {
  return {
    zone: library.time_zone ?? "",
    hot: (library.hot_folders ?? []).join("\n"),
    output: library.output_folder ?? "",
  };
}

/** How the server tidies a folder, for telling two spellings of one apart. */
function folderKey(folder: string): string {
  return folder.replace(/\\/g, "/").replace(/^\/+|\/+$/g, "").toLowerCase();
}

/**
 * The folders typed into the hot-folder box: one per line, spaces around
 * each dropped, empty lines left out, and a folder typed twice kept once
 * (`To Sort` and `to sort/` are one folder on the share).
 *
 * Nothing else is put right here. A name the server will not take (`..`,
 * or a bare `/`) is sent as typed, so the server's own sentence about it is
 * what the person reads. An empty box is an empty list, which turns the
 * listing of hot folders off.
 */
export function hotFoldersFrom(text: string): string[] {
  const folders: string[] = [];
  const seen = new Set<string>();
  for (const line of text.split(/\r?\n/)) {
    const folder = line.trim();
    if (!folder) continue;
    // A line of slashes has no key of its own; it stands for itself.
    const key = folderKey(folder) || folder;
    if (seen.has(key)) continue;
    seen.add(key);
    folders.push(folder);
  }
  return folders;
}

/**
 * Only what the form changed, as the PATCH takes it. Empty when the boxes
 * hold what is stored, which is when Save has nothing to do. "" for the
 * zone or the output folder means "none": the server stores no value.
 */
export function settingsPatch(library: Partial<StoredSettings>, draft: SettingsDraft): LibraryPatch {
  const patch: LibraryPatch = {};
  const zone = draft.zone.trim();
  if (zone !== (library.time_zone ?? "")) patch.time_zone = zone;
  const hot = hotFoldersFrom(draft.hot);
  const stored = library.hot_folders ?? [];
  if (hot.length !== stored.length || hot.some((folder, index) => folder !== stored[index])) {
    patch.hot_folders = hot;
  }
  const output = draft.output.trim();
  if (output !== (library.output_folder ?? "")) patch.output_folder = output;
  return patch;
}

/** The form: its boxes, and the stored values they were made from. */
export interface SettingsForm {
  /** What the server held when the boxes were last set from it. */
  base: StoredSettings;
  draft: SettingsDraft;
}

function storedOf(library: Partial<StoredSettings>): StoredSettings {
  return {
    time_zone: library.time_zone ?? null,
    hot_folders: [...(library.hot_folders ?? [])],
    output_folder: library.output_folder ?? null,
  };
}

/** The form for a library as it is stored: nothing typed yet. */
export function formOf(library: Partial<StoredSettings>): SettingsForm {
  return { base: storedOf(library), draft: draftOf(library) };
}

/**
 * The form after the page hands it the library again, which it does after
 * every change made beside the form (the schedule, the look box) and may
 * carry settings changed somewhere else: another tab, or
 * `framefound ops fix_capture_times --zone`, which stores the zone.
 *
 * A box nobody typed in shows the stored value again. A box that was typed
 * in keeps what was typed. What changed is then worked out against the
 * values the boxes were made from (`base`), so a setting changed elsewhere
 * is never read as a change typed here: the form once sent `time_zone: ""`
 * with an unrelated save and cleared a zone that had just been set.
 *
 * The same object comes back when the three stored values are as they
 * were, so the caller can tell there is nothing to set.
 */
export function followStored(form: SettingsForm, library: Partial<StoredSettings>): SettingsForm {
  const now = storedOf(library);
  const { base } = form;
  if (
    now.time_zone === base.time_zone &&
    now.output_folder === base.output_folder &&
    now.hot_folders.length === base.hot_folders.length &&
    now.hot_folders.every((folder, index) => folder === base.hot_folders[index])
  ) {
    return form;
  }
  const typed = settingsPatch(base, form.draft);
  const fresh = draftOf(now);
  return {
    base: now,
    draft: {
      zone: "time_zone" in typed ? form.draft.zone : fresh.zone,
      hot: "hot_folders" in typed ? form.draft.hot : fresh.hot,
      output: "output_folder" in typed ? form.draft.output : fresh.output,
    },
  };
}

/**
 * Why timelines cannot be written to the folder in the output box, or ""
 * when they can: the server's rule (api/v1/libraries.py), said before the
 * save is sent.
 *
 * A scan skips a folder that holds an entry named like one of FrameFound's
 * storage markers, and every one of those names starts with a dot; a
 * timeline written into such a folder once made a whole library read as
 * missing. `.` and `..` are left to the server, which has its own sentence
 * about a path that leaves the library.
 */
export function outputFolderProblem(output: string): string {
  for (const part of output.trim().replace(/\\/g, "/").split("/")) {
    if (part.startsWith(".") && part !== "." && part !== "..") {
      return (
        `The output folder cannot hold a folder named '${part}': FrameFound keeps names that ` +
        "start with a dot for its own storage, and a scan skips a folder that holds one. " +
        "Enter a folder whose name does not start with a dot, such as Timelines."
      );
    }
  }
  return "";
}

/**
 * The time-zone names this browser knows, for the box's suggestions. None
 * where the browser cannot list them: the box still takes any name, and the
 * server is what decides whether it is one.
 */
export function zoneNames(): string[] {
  try {
    if (typeof Intl.supportedValuesOf !== "function") return [];
    const names = Intl.supportedValuesOf("timeZone");
    // Some browsers leave the plainest zone out of their own list.
    return names.includes("UTC") ? names : [...names, "UTC"];
  } catch {
    return [];
  }
}

/**
 * The command that goes back over a library's catalogued files after its
 * zone is set (the server's ops/fix_capture_times.py). A name with a space
 * in it is quoted, or the shell would read it as two arguments.
 */
export function fixTimesCommand(libraryName: string): string {
  const name = /^[A-Za-z0-9._-]+$/.test(libraryName)
    ? libraryName
    : `"${libraryName.replace(/(["\\$`])/g, "\\$1")}"`;
  return `framefound ops fix_capture_times --library ${name}`;
}

/**
 * A library's exceptions to its zone, a line each, for showing (they are
 * not edited on the page). Folders first: a folder's zone is the commoner
 * exception. None when there are no rules.
 */
export function ruleLines(rules: CaptureTimeRules | null | undefined): string[] {
  const lines: string[] = [];
  for (const [folder, zone] of Object.entries(rules?.folders ?? {})) {
    lines.push(`Folder ${folder}: ${zone}`);
  }
  for (const [camera, rule] of Object.entries(rules?.cameras ?? {})) {
    lines.push(
      rule === "utc"
        ? `${camera}: its files are right as they stand (UTC)`
        : `${camera}: its clock shows local time`,
    );
  }
  return lines;
}

// --- what the server said no to ---------------------------------------------

// What the client puts in place of a sentence when an answer had none in it
// (see `request` in api.ts).
const FILLER = /^Request failed \(\d+\)$/;

// The settings by the names the server gives them, for a reason that does
// not name its own.
const SETTING_WORDS: Record<string, string> = {
  time_zone: "Time zone",
  hot_folders: "Hot folders",
  output_folder: "Output folder",
  capture_time_rules: "Capture-time rules",
  glossary: "Glossary",
};

function sentence(text: string): string {
  return /[.?!…]$/.test(text) ? text : `${text}.`;
}

/**
 * The reasons in a 422's `detail`, each a sentence.
 *
 * The server checks a zone and a folder in its own words ("'Mars/Olympus'
 * is not a time zone name; use one like America/New_York") and the
 * framework hands them over as "Value error, …" inside a list: that prefix
 * is dropped. A reason the framework wrote itself ("String should have at
 * most 64 characters") does not say which box it means, so the setting's
 * name is put before it. Anything that is not such a list gives none.
 */
export function validationReasons(detail: unknown): string[] {
  if (!Array.isArray(detail)) return [];
  const reasons: string[] = [];
  for (const entry of detail) {
    if (!entry || typeof entry !== "object") continue;
    const { msg, loc } = entry as { msg?: unknown; loc?: unknown };
    if (typeof msg !== "string" || !msg.trim()) continue;
    const own = msg.trim().replace(/^(?:Value|Assertion) error,\s*/, "");
    const written = own !== msg.trim();
    const setting = Array.isArray(loc)
      ? loc.find((part): part is string => typeof part === "string" && part in SETTING_WORDS)
      : undefined;
    const reason = sentence(!written && setting ? `${SETTING_WORDS[setting]}: ${own}` : own);
    if (!reasons.includes(reason)) reasons.push(reason);
  }
  return reasons;
}

/** What the form says when the save got no answer at all. */
export const NOT_REACHED = "Could not reach the server; nothing was saved.";

/**
 * The sentence for a save that failed: the server's reasons when it gave
 * them (a 422), else its own message, else `fallback` for an answer that
 * had no sentence in it.
 *
 * Only an answer from the server is quoted: it carries a status (`ApiError`
 * in api.ts). When the server was not reached `fetch` throws a TypeError
 * whose text is the browser's own ("Failed to fetch", "Load failed"), which
 * tells the person nothing: that case gets NOT_REACHED. Anything else that
 * is not an answer gets `fallback`.
 */
export function saveProblem(err: unknown, fallback = "Could not save these settings."): string {
  const answered =
    err !== null && typeof err === "object" && typeof (err as { status?: unknown }).status === "number";
  if (!answered) return err instanceof TypeError ? NOT_REACHED : fallback;
  const reasons = validationReasons((err as { detail?: unknown }).detail);
  if (reasons.length > 0) return reasons.join(" ");
  const message = err instanceof Error ? err.message.trim() : "";
  if (!message || FILLER.test(message)) return fallback;
  return sentence(message);
}
