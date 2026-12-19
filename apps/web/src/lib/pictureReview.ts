// Review by picture (app/tags/review/pictures): one picture at a time with
// every tag suggested for it. The wording and the bookkeeping live here so
// they can be tested without a browser.

export type Origin = "clip" | "claude" | "mcp" | "local";
export type Answer = "yes" | "no";

export interface Filters {
  origin?: string | null;
  library?: string | null;
  folder?: string | null;
}

/** The screen's address for a set of filters; none is the whole queue. */
export function picturesHref(filters: Filters = {}): string {
  const params = new URLSearchParams();
  if (filters.origin) params.set("source", filters.origin);
  if (filters.library) params.set("library", filters.library);
  if (filters.folder) params.set("folder", filters.folder);
  const query = params.toString();
  return `/tags/review/pictures${query ? `?${query}` : ""}`;
}

const ORIGIN_ORDER: readonly string[] = ["clip", "claude", "mcp", "local"];

/** The source filter's choices: only sources that have something waiting
 *  here, in a fixed order, each with its count. One chosen in the address
 *  stays listed at 0 so the select can show it. */
export function originChoices(
  origins: Record<string, number>,
  names: Record<string, string>,
  chosen?: string | null,
): Array<{ value: string; label: string }> {
  const known = Object.keys(origins).filter((key) => (origins[key] ?? 0) > 0);
  if (chosen && !known.includes(chosen)) known.push(chosen);
  const rank = (key: string) => {
    const at = ORIGIN_ORDER.indexOf(key);
    return at < 0 ? ORIGIN_ORDER.length : at;
  };
  return known
    .sort((a, b) => rank(a) - rank(b) || a.localeCompare(b))
    .map((value) => ({
      value,
      label: `${names[value] ?? value} (${origins[value] ?? 0})`,
    }));
}

/** "Picture 3 of 17", and what the number leaves out. */
export function positionLine(index: number, loaded: number, total: number, more: boolean): string {
  if (!loaded) return "";
  const of = more ? `${total.toLocaleString("en-US")} or more` : total.toLocaleString("en-US");
  return `Picture ${Math.min(index + 1, loaded)} of ${of}`;
}

/** What is still to answer on a picture. */
export function unanswered<T extends { tag_id: string }>(
  suggestions: readonly T[],
  answers: Readonly<Record<string, Answer>> | undefined,
): T[] {
  return suggestions.filter((s) => !answers?.[s.tag_id]);
}

/** The next picture from `from` (going `step`) that still has something to
 *  answer; -1 when there is none that way. */
export function nextOpen<T extends { asset_id: string; suggestions: readonly { tag_id: string }[] }>(
  pictures: readonly T[],
  answers: Readonly<Record<string, Record<string, Answer>>>,
  from: number,
  step: 1 | -1 = 1,
): number {
  for (let at = from + step; at >= 0 && at < pictures.length; at += step) {
    const picture = pictures[at];
    if (picture && unanswered(picture.suggestions, answers[picture.asset_id]).length) return at;
  }
  return -1;
}

/** How many pictures of those loaded still have something to answer. */
export function openCount<T extends { asset_id: string; suggestions: readonly { tag_id: string }[] }>(
  pictures: readonly T[],
  answers: Readonly<Record<string, Record<string, Answer>>>,
): number {
  return pictures.filter((p) => unanswered(p.suggestions, answers[p.asset_id]).length).length;
}

function tags(n: number): string {
  return `${n} tag${n === 1 ? "" : "s"}`;
}

/** Said once a picture's answers are saved. */
export function savedLine(
  filename: string,
  result: { accepted: number; rejected: number; skipped: number },
): string {
  const parts: string[] = [];
  if (result.accepted) parts.push(`${tags(result.accepted)} added`);
  if (result.rejected) parts.push(`${tags(result.rejected)} refused`);
  if (result.skipped) parts.push(`${result.skipped} already answered elsewhere`);
  return `${filename}: ${parts.length ? parts.join(", ") : "nothing changed"}.`;
}

/** What the filters say when they leave nothing. */
export function emptyLine(filters: Filters): string {
  return filters.origin || filters.library || filters.folder
    ? "Nothing is waiting under these filters."
    : "Nothing is waiting for review.";
}

/** A folder as the filter shows it: whole while it is short, since two
 *  shoots often end in the same folder names ("2026/Drone"); a long one
 *  keeps its start and its end. The whole path is the tooltip. */
export function folderLabel(folder: string): string {
  if (folder.length <= 44) return folder;
  const parts = folder.split("/").filter(Boolean);
  if (parts.length < 3) return folder;
  return `${parts[0]}/…/${parts.slice(-2).join("/")}`;
}
