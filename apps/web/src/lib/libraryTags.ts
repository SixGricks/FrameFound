// A library's tag list, in words. The server keeps the list and decides
// what is suggested; nothing here decides anything.

import type { LibraryTag, LibraryTags } from "./api";

function tags(count: number): string {
  return count === 1 ? "1 tag" : `${count.toLocaleString("en-US")} tags`;
}

/** The closed section's one line. */
export function tagListSummary(state: LibraryTags | null): string {
  if (!state) return "Tags suggested here";
  if (state.tags.length === 0) return "Tags suggested here: there are no tags yet";
  if (!state.has_list) return `Tags suggested here: every tag (${state.tags.length.toLocaleString("en-US")})`;
  const listed = state.tags.filter((tag) => tag.listed).length;
  return `Tags suggested here: ${listed.toLocaleString("en-US")} of ${tags(state.tags.length)}`;
}

/** Beside a tag: how much it is used in this library already. */
export function usedText(tag: LibraryTag): string {
  const parts: string[] = [];
  if (tag.used_here > 0) parts.push(`on ${tag.used_here.toLocaleString("en-US")} here`);
  if (tag.waiting_here > 0) parts.push(`${tag.waiting_here.toLocaleString("en-US")} waiting`);
  return parts.join(" · ");
}

/** The ticked ids as they would be saved: null when every tag is ticked and
 *  the library had no list, so "every tag" stays "every tag, new ones too". */
export function toSave(state: LibraryTags, ticked: Set<string>): string[] | null {
  const all = state.tags.every((tag) => ticked.has(tag.id));
  if (all && !state.has_list) return null;
  return state.tags.filter((tag) => ticked.has(tag.id)).map((tag) => tag.id);
}

export function changed(state: LibraryTags, ticked: Set<string>): boolean {
  return state.tags.some((tag) => tag.listed !== ticked.has(tag.id));
}

/** What saving will leave waiting: suggestions of tags being taken off. */
export function leftWaitingText(state: LibraryTags, ticked: Set<string>): string {
  const waiting = state.tags
    .filter((tag) => tag.listed && !ticked.has(tag.id))
    .reduce((sum, tag) => sum + tag.waiting_here, 0);
  if (waiting === 0) return "";
  return waiting === 1
    ? "1 suggestion of a tag you are taking off is already waiting. It stays in the review queue for you to answer."
    : `${waiting.toLocaleString("en-US")} suggestions of tags you are taking off are already waiting. They stay in the review queue for you to answer.`;
}

/** Tags used in this library by hand that are about to be taken off. */
export function usedButOff(state: LibraryTags, ticked: Set<string>): string[] {
  return state.tags.filter((tag) => tag.used_here > 0 && !ticked.has(tag.id)).map((tag) => tag.name);
}
