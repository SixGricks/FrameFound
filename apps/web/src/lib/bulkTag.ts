// Tagging many at once: a selection on Browse or Search, and one tag put on
// it or taken off it (components/BulkTagBar.tsx).
//
// The ticking itself and the sentences are here, apart from the pages, so
// they can be tested without one.

/** The most the server takes in one request (MAX_BULK_TAGGED). */
export const MOST_AT_ONCE = 500;

export interface Ticks {
  chosen: Set<string>;
  /** The last one ticked by hand: where a shift-click's range starts. */
  anchor: string | null;
}

export const NO_TICKS: Ticks = { chosen: new Set(), anchor: null };

/**
 * Tick or untick the item at `index` of `order` (the ids as shown). With
 * shift held, everything from the last one ticked to this one follows it:
 * all ticked if this one was not, all unticked if it was.
 */
export function tick(ticks: Ticks, order: readonly string[], index: number, shift: boolean): Ticks {
  const target = order[index];
  if (target === undefined) return ticks;
  const anchored = ticks.anchor !== null ? order.indexOf(ticks.anchor) : -1;
  const from = shift && anchored >= 0 ? anchored : index;
  const [lo, hi] = from <= index ? [from, index] : [index, from];
  const chosen = new Set(ticks.chosen);
  const adding = !chosen.has(target);
  for (const id of order.slice(lo, hi + 1)) {
    if (adding) chosen.add(id);
    else chosen.delete(id);
  }
  return { chosen, anchor: target };
}

/** Everything shown, ticked. */
export function tickAll(order: readonly string[]): Ticks {
  return { chosen: new Set(order), anchor: null };
}

/** The ticked ids that are still on the page, in the page's order. */
export function ticked(ticks: Ticks, order: readonly string[]): string[] {
  return order.filter((id) => ticks.chosen.has(id));
}

/** "1 selected", "12 selected". */
export function countLine(count: number): string {
  return `${count} selected`;
}

/** Why the selection cannot be sent as it is, or null when it can. */
export function tooMany(count: number): string | null {
  return count > MOST_AT_ONCE
    ? `That is ${count}; at most ${MOST_AT_ONCE} can be tagged at once.`
    : null;
}

interface Outcome {
  name: string;
  changed: number;
  already: number;
  missing: number;
}

const things = (count: number) => (count === 1 ? "1 item" : `${count} items`);

/** What the request did, in a sentence or two. */
export function outcomeLine(result: Outcome, removed: boolean): string {
  const parts: string[] = [];
  if (removed) {
    parts.push(
      result.changed
        ? `${result.name} taken off ${things(result.changed)}. It will not be suggested there again.`
        : `None of these had ${result.name}.`,
    );
    if (result.changed && result.already)
      parts.push(`${things(result.already)} did not have it.`);
  } else {
    parts.push(
      result.changed
        ? `${result.name} added to ${things(result.changed)}. Looking for it in your other media.`
        : `All of these already had ${result.name}.`,
    );
    if (result.changed && result.already)
      parts.push(`${things(result.already)} already had it.`);
  }
  if (result.missing)
    parts.push(`${things(result.missing)} could not be found any more.`);
  return parts.join(" ");
}
