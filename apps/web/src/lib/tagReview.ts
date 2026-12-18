// Moving between tags in the review on the Tags page.
//
// The queue opens under the tag table, so the next tag used to mean scrolling
// back up, finding its row and pressing Review again — and an emptied queue
// said "Nothing left to review for this tag" and offered nothing. These work
// out which tag comes next from the list the page already holds: the tags
// with something waiting, in the table's own order, round and round.

/** What these need of a tag: the page's TagSummary has all three. */
export interface Waiting {
  id: string;
  name: string;
  pending_count: number;
}

/**
 * The tag to review after (`by` 1) or before (`by` -1) the open one: the
 * nearest in the table's order with something waiting, wrapping at the ends.
 * Null when no other tag has anything waiting. The open tag need not have
 * anything waiting itself (its queue was just emptied), nor still be listed.
 */
export function neighbour<T extends Waiting>(
  tags: readonly T[],
  openId: string,
  by: 1 | -1,
): T | null {
  const count = tags.length;
  if (!count) return null;
  const at = tags.findIndex((tag) => tag.id === openId);
  // A tag that has left the list: start from just outside it, so Next is the
  // first waiting tag and Previous the last.
  const from = at >= 0 ? at : by === 1 ? -1 : count;
  for (let step = 1; step <= count; step += 1) {
    const tag = tags[(((from + by * step) % count) + count) % count];
    if (tag && tag.id !== openId && tag.pending_count > 0) return tag;
  }
  return null;
}

/** How many other tags have something waiting, and how much in all. */
export function elsewhere(
  tags: readonly Waiting[],
  openId: string,
): { tags: number; waiting: number } {
  const others = tags.filter((tag) => tag.id !== openId && tag.pending_count > 0);
  return {
    tags: others.length,
    waiting: others.reduce((sum, tag) => sum + tag.pending_count, 0),
  };
}

/** The hover text of Next tag / Previous tag. */
export function stepTitle(target: Waiting | null, by: 1 | -1): string {
  if (!target) return "No other tag has anything waiting";
  const key = by === 1 ? "]" : "[";
  return `Review ${target.name} (${target.pending_count} waiting) — press ${key}`;
}

/** What an emptied queue says about the rest. */
export function restLine(tags: readonly Waiting[], openId: string): string {
  const rest = elsewhere(tags, openId);
  if (!rest.tags) return "No other tag has anything waiting.";
  return `${rest.waiting} waiting on ${rest.tags} other tag${rest.tags === 1 ? "" : "s"}.`;
}

/** Added to the answer's notice when the page moved on by itself. */
export function movedOn(from: string, to: Waiting): string {
  return `Nothing left for ${from}, so this is ${to.name} (${to.pending_count} waiting).`;
}
