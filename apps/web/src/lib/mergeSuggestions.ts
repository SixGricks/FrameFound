// "Possibly the same person" on the People page, and "Undo merge" on a
// person's page, in words. The server decides which pairs are offered;
// nothing here decides anything.

import type { MergeSuggestion, MergeUndone, PersonMergeRecord } from "./api";

function faces(count: number): string {
  return count === 1 ? "1 face" : `${count.toLocaleString("en-US")} faces`;
}

/** What a pair is, said plainly. */
export function pairText(pair: MergeSuggestion): string {
  if (pair.keep.named && pair.other.named) {
    return `${pair.keep.name} and ${pair.other.name} may be one person`;
  }
  if (pair.keep.named) return `This unnamed group may be ${pair.keep.name}`;
  return "These two unnamed groups may be one person";
}

/** Why it is offered: how alike the two are, and how many faces say so. */
export function evidenceText(pair: MergeSuggestion): string {
  const alike = `${Math.round(pair.score * 100)}% alike`;
  if (pair.compared === 0) return alike;
  const agree =
    pair.agreeing === pair.compared
      ? pair.compared === 1
        ? "the one face compared matches"
        : `all ${pair.compared.toLocaleString("en-US")} faces compared match`
      : `${pair.agreeing.toLocaleString("en-US")} of ${pair.compared.toLocaleString("en-US")} faces compared match`;
  return `${alike} · ${agree}`;
}

/** What Merge will do, on the button's title. */
export function mergeWillText(pair: MergeSuggestion): string {
  const into = pair.keep.named ? pair.keep.name : "the larger group";
  const what = pair.other.named ? pair.other.name : "the unnamed group";
  const guesses = pair.other.named ? "" : " They stay unreviewed guesses.";
  return `Moves ${faces(pair.other.faces)} from ${what} into ${into}.${guesses} It can be undone from that person's page.`;
}

/** The pairs not yet looked at, then the ones put off. */
export function splitPairs(pairs: MergeSuggestion[]): {
  fresh: MergeSuggestion[];
  later: MergeSuggestion[];
} {
  return { fresh: pairs.filter((p) => !p.later), later: pairs.filter((p) => p.later) };
}

/** One merge on a person's page. */
export function mergeRecordText(merge: PersonMergeRecord, now: Date = new Date()): string {
  const who = merge.name ? merge.name : "An unnamed group";
  return `${who} (${faces(merge.faces)}) was merged in ${agoText(merge.merged_at, now)}.`;
}

export function agoText(iso: string, now: Date = new Date()): string {
  const minutes = Math.max(0, Math.round((now.getTime() - new Date(iso).getTime()) / 60000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return minutes === 1 ? "1 minute ago" : `${minutes} minutes ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return hours === 1 ? "1 hour ago" : `${hours} hours ago`;
  const days = Math.round(hours / 24);
  return days === 1 ? "yesterday" : `${days} days ago`;
}

/** What an undo did, including what it left alone and why. */
export function undoneText(merge: PersonMergeRecord, result: MergeUndone): string {
  const who = merge.name ? merge.name : "The unnamed group";
  const back = `${who} is back with ${faces(result.faces_moved)}.`;
  if (result.faces_left === 0) return back;
  const left =
    result.faces_left === 1
      ? "1 face stayed where it is because it was answered or moved since the merge."
      : `${result.faces_left.toLocaleString("en-US")} faces stayed where they are because they were answered or moved since the merge.`;
  return `${back} ${left}`;
}
