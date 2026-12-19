// A finished timeline read for cut history, in words. The server reads
// the file and matches its clips (nle/cut_import.py); here the reading is
// only described.

import type { CutImport } from "./api";

function seconds(value: number): string {
  const whole = Math.round(value);
  if (whole < 60) return `${whole} s`;
  return `${Math.floor(whole / 60)} min ${String(whole % 60).padStart(2, "0")} s`;
}

const pieces = (count: number) => (count === 1 ? "1 piece" : `${count} pieces`);

/** What recording would record, in one sentence. */
export function readingLine(reading: CutImport): string {
  if (reading.matched === 0) {
    return `“${reading.title}” has ${pieces(reading.pieces)}, and none of the clips is in this library. Nothing can be recorded. Is it the right library?`;
  }
  const all = reading.matched === reading.pieces;
  const count = all ? pieces(reading.matched) : `${reading.matched} of ${pieces(reading.pieces)}`;
  return `“${reading.title}”: ${count} found in this library, ${seconds(reading.duration_s)}.`;
}

/** The clips that would be left out, or nothing. */
export function unmatchedLine(reading: CutImport, show = 6): string {
  const names = reading.unmatched;
  if (names.length === 0 || reading.matched === 0) return "";
  const more = names.length > show ? ` and ${names.length - show} more` : "";
  return `Not in this library, left out: ${names.slice(0, show).join(", ")}${more}.`;
}

/** Whether Record can be pressed, and the sentence when it cannot. */
export function whyNotRecord(reading: CutImport | null): string | null {
  if (!reading) return "Choose a timeline file first.";
  if (reading.matched === 0) return "None of its clips is in this library.";
  if (reading.already_id) return "This timeline is already in cut history.";
  return null;
}

/** What to say after recording. */
export function recordedLine(reading: CutImport): string {
  return `Recorded “${reading.title}”: ${pieces(reading.matched)}. Its shots now count as used.`;
}

/** Only timeline files are worth reading: by name, since browsers give
 *  .xml files several types. */
export function looksLikeTimeline(name: string, size: number): string | null {
  if (!/\.(xml|fcpxml)$/i.test(name)) return "Choose the .xml file Premiere exported (File, Export, Final Cut Pro XML).";
  if (/\.fcpxml$/i.test(name)) return "That is a Final Cut Pro X file. Premiere's export is Final Cut Pro XML, an .xml file.";
  if (size > 20_000_000) return "That file is too large to be a timeline.";
  return null;
}
