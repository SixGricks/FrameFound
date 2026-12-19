// The Tags table: its order, its search box, and what its row menu asks
// before it changes anything. Kept apart from the page so each can be tested
// without a browser.

export interface TableTag {
  id: string;
  name: string;
  asset_count: number;
  pending_count: number;
  learned_at: string | null;
}

export type SortKey = "name" | "tagged" | "waiting" | "learned";
export type SortDir = "asc" | "desc";
export interface Sort {
  key: SortKey;
  dir: SortDir;
}

/** The table opens on what there is to do. */
export const OPENING_SORT: Sort = { key: "waiting", dir: "desc" };

// A column's first press: names read A to Z, numbers and dates biggest and
// newest first, since that is the end of each anyone looks for.
const FIRST_DIR: Record<SortKey, SortDir> = {
  name: "asc",
  tagged: "desc",
  waiting: "desc",
  learned: "desc",
};

/** What pressing a column header does: a new column starts at its natural
 *  end, the same column turns round. */
export function nextSort(now: Sort, key: SortKey): Sort {
  if (now.key !== key) return { key, dir: FIRST_DIR[key] };
  return { key, dir: now.dir === "asc" ? "desc" : "asc" };
}

/** For aria-sort on a header. */
export function ariaSort(now: Sort, key: SortKey): "ascending" | "descending" | "none" {
  if (now.key !== key) return "none";
  return now.dir === "asc" ? "ascending" : "descending";
}

function byName(a: TableTag, b: TableTag): number {
  return a.name.localeCompare(b.name, undefined, { sensitivity: "base", numeric: true });
}

/** A new array in the asked order. Ties fall back to the name, so the order
 *  never depends on what the server happened to send. A tag never learned
 *  sorts as the oldest. */
export function sortTags<T extends TableTag>(tags: readonly T[], sort: Sort): T[] {
  const sign = sort.dir === "asc" ? 1 : -1;
  const value = (tag: T): number => {
    if (sort.key === "tagged") return tag.asset_count;
    if (sort.key === "waiting") return tag.pending_count;
    if (sort.key === "learned") return tag.learned_at ? Date.parse(tag.learned_at) || 0 : 0;
    return 0;
  };
  return [...tags].sort((a, b) => {
    if (sort.key === "name") return sign * byName(a, b);
    const diff = value(a) - value(b);
    return diff ? sign * diff : byName(a, b);
  });
}

/** The search box and the "only tags with something to review" switch. Every
 *  word typed must be somewhere in the name, in any order. */
export function filterTags<T extends TableTag>(
  tags: readonly T[],
  query: string,
  onlyWaiting: boolean,
): T[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  return tags.filter((tag) => {
    if (onlyWaiting && tag.pending_count <= 0) return false;
    const name = tag.name.toLowerCase();
    return words.every((word) => name.includes(word));
  });
}

/** Said above the table when the box or the switch hides rows. */
export function shownLine(shown: number, all: number): string {
  if (shown === all) return "";
  if (!shown) return `None of the ${all} tags match.`;
  return `Showing ${shown} of ${all} tags.`;
}

function pictures(n: number): string {
  return `${n.toLocaleString("en-US")} picture${n === 1 ? "" : "s"}`;
}

/** Asked before a tag is deleted: what goes with it. */
export function deleteQuestion(tag: TableTag): string {
  const parts: string[] = [];
  if (tag.asset_count > 0) parts.push(`${pictures(tag.asset_count)} will lose this tag`);
  if (tag.pending_count > 0) {
    parts.push(
      `${tag.pending_count.toLocaleString("en-US")} suggestion${tag.pending_count === 1 ? "" : "s"} waiting for review will be dropped`,
    );
  }
  const what = parts.length
    ? `${parts.join(", and ")}.`
    : "Nothing is tagged with it.";
  return `Delete ${tag.name}? ${what} The pictures themselves are not touched. This cannot be undone.`;
}

/** Asked before one tag is folded into another. */
export function mergeQuestion(from: TableTag, into: TableTag): string {
  return `Everything tagged ${from.name} becomes ${into.name}, and ${from.name} goes away. This cannot be undone.`;
}

/** Said in the kept tag's row once a merge is done. */
export function mergedLine(
  from: string,
  result: { name: string; moved: number; already: number },
): string {
  const moved = result.moved
    ? `${pictures(result.moved)} moved to ${result.name}`
    : `Nothing needed moving to ${result.name}`;
  const already = result.already ? `; ${result.already} already had it` : "";
  return `Merged ${from}. ${moved}${already}.`;
}

/** The tags one can be merged into: every other one, by name. */
export function mergeTargets<T extends TableTag>(tags: readonly T[], from: TableTag): T[] {
  return tags.filter((tag) => tag.id !== from.id).sort(byName);
}
