// Correcting a transcript by hand on a clip's page, in words. No sibling
// imports: the tests load this file on its own.

/** What is sent for a line: as typed, with runs of spaces made one. */
export function tidyLine(typed: string): string {
  return typed.split(/\s+/).filter(Boolean).join(" ");
}

/** Whether what was typed differs from the line as it stands. */
export function lineChanged(before: string, typed: string): boolean {
  const tidy = tidyLine(typed);
  return tidy !== "" && tidy !== tidyLine(before);
}

/** Beside the transcript's model: whether somebody has corrected it. */
export function correctedNote(transcript: {
  corrected_at?: string | null;
  reference_kept?: boolean;
}): string {
  if (transcript.corrected_at) return "corrected by hand";
  if (transcript.reference_kept) return "your earlier corrections are kept";
  return "";
}

/** Asked before a corrected transcript is listened to again. */
export const REDO_CORRECTED =
  "This transcript was corrected by hand. Listening again replaces it. Your corrected " +
  "words are kept as this clip's reference for comparing engines, but they will no " +
  "longer be what the page shows. Listen again?";

export const REDO_QUEUED =
  "Listening again is queued. Load the page again in a few minutes for the new transcript.";

/** Under the transcript while correcting. */
export const CORRECT_HELP =
  "Play the clip and type each line as it is said. A line is saved when you leave it. " +
  "What the engine first wrote is kept.";

/** How many lines were changed in this sitting. */
export function savedText(count: number): string {
  if (count === 0) return "";
  return count === 1 ? "1 line saved" : `${count} lines saved`;
}
