// "Redo transcripts" on the AI models page, in words. The report is the
// server's count of what tonight's settings would write again and what is
// left alone; nothing here decides anything.

import type { LocalModelJob, SpeechRedoReport } from "./api";

export function clipsText(count: number): string {
  return count === 1 ? "1 clip" : `${count.toLocaleString("en-US")} clips`;
}

/** "12 min", "3 h 20 min": a length of sound or of work, never to the second. */
export function lengthText(seconds: number): string {
  const minutes = Math.max(1, Math.round(seconds / 60));
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest === 0 ? `${hours} h` : `${hours} h ${rest} min`;
}

/** The model's name as people know it: the last part of what a transcript carries. */
export function modelText(writtenBy: string): string {
  const [engine, ...rest] = writtenBy.split("/");
  const name = rest.join("/").replace(/@[0-9a-f]+$/, "");
  if (engine === "faster-whisper") {
    // faster-whisper/<size> for the model FrameFound came with;
    // faster-whisper/<version>/<publisher>/<model> for one from the page.
    const parts = name.split("/");
    if (parts.length >= 3) return `${parts.slice(1).join("/")} on the processor`;
    return `Whisper ${name} on the processor`;
  }
  if (engine === "mlx-whisper") {
    // mlx-whisper/<version>/<publisher>/<model>
    return `${name.split("/").slice(1).join("/")} on the graphics chip`;
  }
  return writtenBy;
}

/** The report's first sentence: what would be redone, by what, and how long it is. */
export function redoSummary(report: SpeechRedoReport): string {
  if (report.clips === 0) {
    return `No transcript would be redone: none was written by another model than ${modelText(report.written_by)}.`;
  }
  const only = report.libraries.length === 1 ? report.libraries[0] : undefined;
  const where = only ? ` in ${only.name}` : "";
  return `${clipsText(report.clips)}${where} would be transcribed again by ${modelText(report.written_by)}: ${lengthText(report.audio_seconds)} of sound.`;
}

/** How long it should take, or why nobody can say yet. */
export function redoEstimate(report: SpeechRedoReport): string {
  if (report.clips === 0) return "";
  if (report.estimated_seconds == null) {
    return "No estimate yet: press Try it on a sample first, and the time it measures is used here.";
  }
  return `About ${lengthText(report.estimated_seconds)} of work, going by the last try on a sample.`;
}

/** What is left alone, one line for each reason that applies. */
export function redoLeftAlone(report: SpeechRedoReport): string[] {
  const lines: string[] = [];
  if (report.already > 0) lines.push(`${clipsText(report.already)} already written by this model`);
  if (report.corrected > 0) lines.push(`${clipsText(report.corrected)} corrected by hand`);
  if (report.sidecar > 0) lines.push(`${clipsText(report.sidecar)} from a subtitle file`);
  if (report.offline > 0) lines.push(`${clipsText(report.offline)} whose file is offline`);
  return lines;
}

/** Is a run under way (waiting for tonight counts)? */
export function redoActive(job: LocalModelJob | null | undefined): boolean {
  return !!job && (job.state === "queued" || job.state === "waiting" || job.state === "running");
}

/** The line about the newest run. */
export function redoJobLine(
  job: LocalModelJob | null | undefined,
  result: { redone?: number; not_redone?: number } | null | undefined,
): string {
  if (!job) return "";
  if (redoActive(job)) return job.message || "Waiting to start.";
  if (job.state === "done") {
    const redone = clipsText(result?.redone ?? 0);
    const left = result?.not_redone ?? 0;
    return left > 0
      ? `The last run redid ${redone}. ${clipsText(left)} could not be redone and still ${left === 1 ? "has" : "have"} the old transcript.`
      : `The last run redid ${redone}.`;
  }
  if (job.state === "cancelled") return "The last run was cancelled. Transcripts already redone stay.";
  return job.message || "The last run failed.";
}
