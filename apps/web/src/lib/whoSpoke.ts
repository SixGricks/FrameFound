// Who is talking, in words. The server works out the offers (one named
// person alone on screen while a line is said) and keeps the answers;
// nothing here decides anything.

import type { SpeakerLine, Speakers } from "./api";

export const REFUSED = "refused";

function lines(count: number): string {
  return count === 1 ? "1 line" : `${count.toLocaleString("en-US")} lines`;
}

/** Each line's answer, by the line's id. */
export function byLine(speakers: Speakers | null): Map<string, SpeakerLine> {
  return new Map((speakers?.lines ?? []).map((line) => [line.segment_id, line]));
}

/** The name to show beside a line when reading: only one somebody confirmed. */
export function confirmedName(line: SpeakerLine | undefined): string | null {
  return line?.state === "confirmed" ? line.name : null;
}

export interface Offer {
  person_id: string;
  name: string;
  count: number;
}

/** The names on offer, the one with the most lines first. */
export function offers(speakers: Speakers | null): Offer[] {
  const found = new Map<string, Offer>();
  for (const line of speakers?.lines ?? []) {
    if (line.state !== "offered" || !line.person_id || !line.name) continue;
    const had = found.get(line.person_id);
    if (had) had.count += 1;
    else found.set(line.person_id, { person_id: line.person_id, name: line.name, count: 1 });
  }
  return [...found.values()].sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
}

/** Beside the button, when not naming: what there is to do. */
export function waitingText(speakers: Speakers | null): string {
  if (!speakers || speakers.offered === 0) return "";
  return speakers.offered === 1
    ? "1 line has a name on offer."
    : `${speakers.offered.toLocaleString("en-US")} lines have a name on offer.`;
}

/** One offer, said as a question. A face on screen is not proof of a voice. */
export function offerText(offer: Offer): string {
  return `${offer.name} is alone on screen for ${lines(offer.count)}. Is ${offer.name} the one talking?`;
}

export function acceptedText(name: string, accepted: number): string {
  return accepted === 0
    ? "Nothing was on offer any more; nothing was changed."
    : `${name} is named on ${lines(accepted)}.`;
}

/** The value of a line's chooser. */
export function choice(line: SpeakerLine | undefined): string {
  if (line?.state === "confirmed" && line.person_id) return line.person_id;
  if (line?.state === "refused") return REFUSED;
  return "";
}

/** What a chosen value sends: a person, "not them", or the answer taken off. */
export function answerFor(value: string): { person_id?: string; refused?: boolean } {
  if (value === REFUSED) return { refused: true };
  return value ? { person_id: value } : {};
}

/** "Not the person on screen" only makes sense where a name was offered,
 *  or where that answer is already on the line. */
export function canRefuse(line: SpeakerLine | undefined): boolean {
  return line?.state === "offered" || line?.state === "refused";
}

export const NAMING_HELP =
  "Names are offered only where one named person is alone on screen. Nobody listens to the voice, so check before you say yes.";
