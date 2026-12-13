// The library page's "Dialogue level" section: the loudness a timeline's
// dialogue is brought to. Kept apart from the component so `npm test` can
// run it.

/** The range the server takes (media/loudness.py). */
export const QUIETEST = -40;
export const LOUDEST = -8;
/** What a new library starts at. */
export const USUAL = -22;

/** What is in the box for a stored level: empty when levelling is off. */
export function boxOf(stored: number | null | undefined): string {
  return stored === null || stored === undefined ? "" : String(stored);
}

/** The box read as a level: a number, null for an empty box (off), or the
 *  reason it cannot be saved. */
export function levelFrom(box: string): { level: number | null } | { problem: string } {
  const typed = box.trim().replace(/^[−–]/, "-").replace(/\s*lufs$/i, "");
  if (!typed) return { level: null };
  const level = Number(typed);
  if (!Number.isFinite(level) || level < QUIETEST || level > LOUDEST) {
    return {
      problem: `Enter a loudness in LUFS from ${QUIETEST} to ${LOUDEST}, such as ${USUAL}, or leave the box empty to turn levelling off.`,
    };
  }
  return { level: Math.round(level * 10) / 10 };
}

/** Whether the box holds something other than what is stored. */
export function levelChanged(stored: number | null | undefined, box: string): boolean {
  const read = levelFrom(box);
  if ("problem" in read) return true;
  return read.level !== (stored ?? null);
}

/** The section's one-line heading. */
export function levelSummary(stored: number | null | undefined): string {
  return stored === null || stored === undefined
    ? "Dialogue level: off (clips play as recorded)"
    : `Dialogue level: ${stored} LUFS`;
}

/** What the page says after a save. */
export function savedNote(stored: number | null | undefined): string {
  return stored === null || stored === undefined
    ? "Saved. Timelines built from now on leave every clip as it was recorded."
    : `Saved. Timelines built from now on bring dialogue to ${stored} LUFS.`;
}
