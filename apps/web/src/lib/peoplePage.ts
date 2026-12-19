// The People page's order, in one place: the people who have names, then the
// unnamed groups from the largest down, then "Possibly the same person".
// The server sorts; this says how much of each list is asked for and shown.

/** Named people asked for at once. The API's ceiling. */
export const NAMED_LIMIT = 500;

/** Unnamed groups per page, largest first. */
export const UNNAMED_PAGE = 100;

/** "Possibly the same person" pairs shown before "Show all". */
export const PAIRS_FIRST = 5;

function groups(n: number): string {
  return n === 1 ? "1 group" : `${n.toLocaleString("en-US")} groups`;
}

/** Beside "Who is this?": how many wait, and how many of them are on the page. */
export function unnamedText(shown: number, total: number): string {
  const all = Math.max(shown, total);
  if (shown >= all) return `${groups(all)} waiting for a name · largest first`;
  return `${groups(all)} waiting for a name · the ${shown.toLocaleString("en-US")} largest shown`;
}

/** How many unnamed groups to read when the page reads again, so a list the
 *  operator has paged through does not shrink back under them. */
export function unnamedReload(loaded: number): number {
  const pages = Math.max(1, Math.ceil(loaded / UNNAMED_PAGE));
  return Math.min(NAMED_LIMIT, pages * UNNAMED_PAGE);
}

/** The next page joined on. A group that moved between pages while the
 *  operator worked is kept once, where it was first seen. */
export function addPage<T extends { id: string }>(have: T[], next: T[]): T[] {
  const seen = new Set(have.map((p) => p.id));
  return [...have, ...next.filter((p) => !seen.has(p.id))];
}

/** Whether another page of unnamed groups may exist: the last one read was
 *  full, and the count (when it is known) says some are not yet shown. */
export function mayHaveMore(shown: number, total: number | null, lastPage: number): boolean {
  if (lastPage < UNNAMED_PAGE) return false;
  return total === null || shown < total;
}

/** The pairs on the page: the first few until the operator asks for all. */
export function pairsShown<T>(pairs: T[], all: boolean): T[] {
  return all ? pairs : pairs.slice(0, PAIRS_FIRST);
}

/** What happened to faces taken out of an unnamed group. */
export function takenOutText(taken: number, newGroups: number, alone: number): string {
  const faces = (n: number) => (n === 1 ? "1 face" : `${n.toLocaleString("en-US")} faces`);
  const parts = [`${faces(taken)} taken out of this group.`];
  if (newGroups > 0) {
    parts.push(
      newGroups === 1
        ? "The ones that are alike are a new group of their own."
        : `The ones that are alike were sorted into ${newGroups} new groups.`,
    );
  }
  if (alone > 0) {
    parts.push(
      alone === 1
        ? "1 matches nobody else yet and waits for the next re-check."
        : `${alone.toLocaleString("en-US")} match nobody else yet and wait for the next re-check.`,
    );
  }
  return parts.join(" ");
}
