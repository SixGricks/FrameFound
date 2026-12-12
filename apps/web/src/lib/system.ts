// The words and sums of the System page's Update and Ingest times sections
// (components/SystemUpdate.tsx, components/IngestTimes.tsx), kept apart from
// the page so they can be tested.
//
// Nothing is imported at run time (the one import is types only), so
// `node --test` can load this file as it is (tests/system.test.mjs).

import type { IngestTimes, StageTimes, UpdateReport } from "./api";

/** What pressing Update does, said before it is done. */
export const UPDATE_QUESTION =
  "Update FrameFound now?\n\n" +
  "It backs up the catalogue, installs the latest release and restarts every " +
  "service. This page stops answering for a few minutes while that happens, " +
  "and jobs that are running are stopped and picked up again afterwards.";

/** One line on where this install stands against the latest release. */
export function standingLine(report: UpdateReport): string {
  const { standing } = report;
  if (!standing.can_update) return standing.why_not;
  if (standing.checked_at === null) return "Not checked for a newer release yet.";
  if (standing.behind === 0) return "This is the latest release.";
  return standing.behind === 1
    ? "1 change is waiting in a newer release."
    : `${standing.behind} changes are waiting in a newer release.`;
}

/** Changes the list leaves out, as "and N more"; "" when it shows them all. */
export function moreChanges(report: UpdateReport): string {
  const left = report.standing.behind - report.standing.changes.length;
  return left > 0 ? `and ${left} more` : "";
}

/** Whether the Update button can be pressed, and why not when it cannot. */
export function updateBlocked(report: UpdateReport): string {
  const { standing, run } = report;
  if (!standing.can_update) return standing.why_not;
  if (!report.may_update) return "Only an administrator can update FrameFound.";
  if (run.state === "running") return "An update is running.";
  if (standing.in_the_way.length > 0) {
    return (
      "Files edited on this Mac are changed by the new release too, and an update " +
      `never overwrites an edit: ${standing.in_the_way.join(", ")}. ` +
      "Set them aside in Terminal (the update command says how), then update."
    );
  }
  // An update that failed after pulling leaves nothing newer to fetch and an
  // install half done: the button has to stay, to finish it.
  const unfinished = run.state === "failed" || run.state === "stopped";
  if (standing.checked_at !== null && standing.behind === 0 && !unfinished) {
    return "Nothing to update.";
  }
  return "";
}

/** The newest run, in a sentence; "" when there has never been one. */
export function runLine(report: UpdateReport, restarting: boolean): string {
  const { run } = report;
  if (restarting) return "FrameFound is restarting. This page comes back by itself.";
  switch (run.state) {
    case "running":
      return "Updating now. Leave this page open; it follows along.";
    case "succeeded":
      return run.from_commit && run.to_commit && run.from_commit !== run.to_commit
        ? `The last update finished: ${run.from_commit} to ${run.to_commit}.`
        : "The last update finished. There was nothing newer to install.";
    case "failed":
      return "The last update did not finish. What it said is below. Update runs it again.";
    case "stopped":
      return "The last update stopped part way (the Mac restarted, or it was stopped). Update again.";
    default:
      return "";
  }
}

/** A length of time for a table: 42 s, 3 min 05 s, 1 h 12 min. */
export function clock(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return "—";
  if (seconds < 60) return `${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)} s`;
  const whole = Math.round(seconds);
  if (whole < 3600) return `${Math.floor(whole / 60)} min ${String(whole % 60).padStart(2, "0")} s`;
  return `${Math.floor(whole / 3600)} h ${String(Math.floor((whole % 3600) / 60)).padStart(2, "0")} min`;
}

/** Speed against the footage's own length: "2.4x", or "" where it means nothing. */
export function realTime(stage: StageTimes): string {
  return stage.times_real_time === null ? "" : `${stage.times_real_time.toFixed(1)}x`;
}

export const KIND_WORDS: Record<string, string> = {
  image: "Stills",
  video: "Videos",
  audio: "Sound files",
};

/** What the report covered, in a sentence, for the head of the results. */
export function coverage(report: IngestTimes): string {
  if (report.files === 0) {
    return `No files in ${report.library} match (${report.chosen}). Try another day or folder.`;
  }
  const running =
    report.still_running > 0 ? ` ${report.still_running} jobs are still running and not counted.` : "";
  return `${report.files.toLocaleString("en-US")} files in ${report.library}, ${report.chosen}.${running}`;
}

/** The query for the report: only what was filled in. A day wins over a
 *  range, as the form shows one or the other. */
export function ingestQuery(form: {
  library: string;
  day: string;
  folder: string;
  slowest: number;
}): string {
  const query = new URLSearchParams({ library: form.library });
  if (form.day.trim()) query.set("captured_on", form.day.trim());
  if (form.folder.trim()) query.set("folder", form.folder.trim());
  if (form.slowest > 0) query.set("slowest", String(form.slowest));
  return query.toString();
}
