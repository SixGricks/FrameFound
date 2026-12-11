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

/**
 * The sentence for a save the server refused: its reasons when it gave
 * them (a 422), else its own message, else `fallback` for an answer that
 * had no sentence in it or a server that was not reached.
 */
export function saveProblem(err: unknown, fallback = "Could not save these settings."): string {
  const detail =
    err && typeof err === "object" && "detail" in err ? (err as { detail: unknown }).detail : null;
  const reasons = validationReasons(detail);
  if (reasons.length > 0) return reasons.join(" ");
  const message = err instanceof Error ? err.message.trim() : "";
  if (!message || FILLER.test(message)) return fallback;
  return sentence(message);
}
