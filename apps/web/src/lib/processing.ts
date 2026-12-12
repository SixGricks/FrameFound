// The words of the Processing page's two warnings (app/processing/page.tsx):
// the stages that are failing, and the files that arrived damaged. Kept
// apart from the page so they can be tested.
//
// Every transcription failed for a month in 2026-11 and the only sign was a
// list at the foot of that page. The server now says which stage is failing
// (its processing/health.py has the rules); these say it on the page, in the
// same words its banner and the connector use.
//
// Nothing is imported at run time (the one import is types only), so
// `node --test` can load this file as it is (tests/processing.test.mjs).

import type { DamagedFile, ProcessingReport, StageHealth } from "./api";

const n = (value: number) => value.toLocaleString("en-US");

/**
 * A sentence the server wrote, cut into plain text and commands.
 *
 * The server marks a command the way a README does, between backticks
 * ("Run `framefound update`: it brings…"), because the same sentence goes
 * to Claude through the connector. Shown as written, a page reads as markup
 * that failed to draw. Each part comes back with whether it is a command;
 * a backtick with no partner is left in the text as it was.
 */
export function codeParts(text: string): Array<[string, boolean]> {
  const parts: Array<[string, boolean]> = [];
  const add = (part: string, code: boolean) => {
    if (!part) return;
    const last = parts[parts.length - 1];
    if (last && last[1] === code) last[0] += part;
    else parts.push([part, code]);
  };
  let rest = text;
  for (;;) {
    const open = rest.indexOf("`");
    const close = open < 0 ? -1 : rest.indexOf("`", open + 1);
    if (close < 0) {
      add(rest, false);
      return parts;
    }
    add(rest.slice(0, open), false);
    // Two backticks with nothing between them mark nothing.
    add(rest.slice(open + 1, close), true);
    rest = rest.slice(close + 1);
  }
}

/**
 * A moment as the person reading would say it: "Nov 2, 9:02 AM", with the
 * year when it is not this one. In their own time zone, where the banner
 * (written on the server) can only say UTC. "" for no moment.
 *
 * `locale` and `timeZone` are for tests; a page leaves them out.
 */
export function momentWords(
  iso: string | null | undefined,
  { now = Date.now(), locale, timeZone }: { now?: number; locale?: string; timeZone?: string } = {},
): string {
  if (!iso) return "";
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return "";
  const year = (date: Date) =>
    date.toLocaleDateString("en-US", { year: "numeric", timeZone });
  return then.toLocaleString(locale, {
    month: "short",
    day: "numeric",
    year: year(then) === year(new Date(now)) ? undefined : "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZone,
  });
}

/**
 * How much of a stage failed, as a clause: "37 of 40 files failed in the
 * last 24 hours, 31 in a row since Nov 2, 9:02 AM".
 *
 * The server's own wording (`counts` in processing/health.py), so the page,
 * the banner and the connector agree. A day is named only when the server
 * counted a whole one; otherwise the count is of the files since the stage
 * last worked. The run is said from two files up: "1 in a row" says
 * nothing.
 */
export function stageCounts(
  stage: StageHealth,
  when: { now?: number; locale?: string; timeZone?: string } = {},
): string {
  let text =
    stage.window_hours !== null && stage.window_hours !== undefined
      ? `${n(stage.failed)} of ${n(stage.of)} files failed in the last ${n(stage.window_hours)} hours`
      : `${n(stage.failed)} of the last ${n(stage.of)} files failed`;
  if (stage.in_a_row >= 2) {
    text += `, ${stage.more ? "at least " : ""}${n(stage.in_a_row)} in a row`;
    const since = momentWords(stage.since, when);
    if (since) text += ` since ${since}`;
  }
  return text;
}

/**
 * How many of the failed files carry the error shown, when not all of them
 * do: "on 35 of the 37 files that failed". "" when every one does, which is
 * the usual case and needs no saying.
 */
export function errorShare(stage: StageHealth): string {
  if (stage.error_files <= 0 || stage.error_files >= stage.failed) return "";
  return `on ${n(stage.error_files)} of the ${n(stage.failed)} files that failed`;
}

/** What the page says where the server knows no fix for the error. */
export const NO_FIX = "No fix is recorded for this error.";

/**
 * Whether the page's own list of recent failures holds any of this stage's,
 * so "listed below" is only said when it is true. A thumbnail or a proxy
 * that ffmpeg could not make is recorded on the file it would have made,
 * not as a failed job, and is not in that list.
 */
export function listedBelow(
  stage: StageHealth,
  report: Pick<ProcessingReport, "recent_failures">,
): boolean {
  return (report.recent_failures ?? []).some((job) => job.task_name === stage.stage);
}

/**
 * Where a damaged file is: its library, then the folder inside it.
 * "GELCO › To Sort"; the library alone for a file at its top.
 */
export function damagedPlace(file: DamagedFile): string {
  const cut = file.path.lastIndexOf("/");
  const folder = cut > 0 ? file.path.slice(0, cut).split("/").join(" › ") : "";
  return folder ? `${file.library} › ${folder}` : file.library;
}

/**
 * How many damaged files there are, beside the heading. The server lists
 * the newest fifty; past that the count says what is not shown.
 */
export function damagedCount(listed: number, total: number | null | undefined): string {
  const all = Math.max(listed, total ?? 0);
  if (all > listed) return `the newest ${n(listed)} of ${n(all)}`;
  return `${n(all)} ${all === 1 ? "file" : "files"}`;
}
