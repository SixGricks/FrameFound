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

/** Where a tag's review lives. No tag: the first one with something waiting. */
export function reviewHref(slug?: string): string {
  return slug ? `/tags/review?tag=${encodeURIComponent(slug)}` : "/tags/review";
}

/** The tag a review screen with no tag named opens on: the first waiting. */
export function firstWaiting<T extends Waiting>(tags: readonly T[]): T | null {
  return tags.find((tag) => tag.pending_count > 0) ?? null;
}

/** "3 waiting", "Nothing waiting": beside the tag in the review's heading.
 *  The screen reads a couple of hundred at a time; when the tag has more
 *  than are shown it says so ("200 of 1,737 waiting"), since a queue that
 *  reads "200" and never shrinks looks stuck. */
export function waitingLine(count: number | null, all?: number): string {
  if (count === null) return "";
  if (!count) return "Nothing waiting";
  const shown = count.toLocaleString("en-US");
  return all && all > count
    ? `${shown} of ${all.toLocaleString("en-US")} waiting`
    : `${shown} waiting`;
}

/**
 * How many of a queue read again are new to the screen, for "12 more
 * arrived" after the re-learn an answer started has finished.
 */
export function arrivals(before: readonly string[], after: readonly string[]): number {
  const had = new Set(before);
  return after.filter((id) => !had.has(id)).length;
}

/** Said when a queue read again brought more. "" when it brought none. */
export function arrivedLine(count: number): string {
  return count > 0 ? `${count} more arrived.` : "";
}

/** The button on the Tags page that starts a review of everything. */
export function reviewAllLabel(tags: readonly Waiting[]): string {
  const waiting = tags.reduce((sum, tag) => sum + tag.pending_count, 0);
  return `Review everything waiting (${waiting.toLocaleString("en-US")})`;
}

/** One set of answers given on the review screen, kept so it can be undone. */
export interface Answered {
  key: number;
  tagId: string;
  tagName: string;
  accept: string[];
  reject: string[];
  undone: boolean;
}

/** "Barn: 2 yes, 1 no", for the list of what was answered here. */
export function answeredLine(entry: Pick<Answered, "tagName" | "accept" | "reject">): string {
  const parts: string[] = [];
  if (entry.accept.length) parts.push(`${entry.accept.length} yes`);
  if (entry.reject.length) parts.push(`${entry.reject.length} no`);
  return `${entry.tagName}: ${parts.join(", ") || "nothing"}`;
}

/** What Undo did, from how many the server put back and how many it named. */
export function undoneLine(tagName: string, changed: number, asked: number): string {
  if (!changed) return `Nothing to undo for ${tagName}: those answers were already changed.`;
  const back = `${changed} put back to be reviewed for ${tagName}.`;
  return changed < asked ? `${back} ${asked - changed} had been changed since.` : back;
}

/** What changing an answer in the Answered list did. */
export function changedLine(filename: string, to: "waiting" | "yes" | "no", tagName: string): string {
  if (to === "waiting") return `${filename} is waiting to be reviewed for ${tagName} again.`;
  return to === "yes" ? `${filename} is ${tagName}.` : `${filename} is not ${tagName}.`;
}

/** "Why these suggestions?" on the review screen: the bar a match had to
 *  clear for this tag, and the learner's reason for putting it there. */
export function whyLines(tag: {
  name: string;
  example_count: number;
  threshold: number | null;
  threshold_reason: string;
}): string[] {
  const lines: string[] = [];
  const examples = `${tag.example_count} example${tag.example_count === 1 ? "" : "s"}`;
  if (tag.threshold == null) {
    lines.push(
      `FrameFound has not set a match bar for ${tag.name} yet. It learns one from the pictures you tag and the answers you give here (${examples} so far).`,
    );
  } else {
    lines.push(
      `FrameFound compares every picture with the ${examples} of ${tag.name} it has learned from. A picture is suggested when its match score clears the bar, which is ${tag.threshold.toFixed(3)} for this tag.`,
    );
  }
  if (tag.threshold_reason) lines.push(`Why the bar is there: ${tag.threshold_reason}`);
  lines.push(
    "Each tile says who suggested it. Every Yes and No moves the bar, so strange suggestions get rarer as you answer.",
  );
  return lines;
}

/** A tag's Answered list, for a tag with nothing waiting: its row on the
 *  Tags page has no Review to lead there. */
export function answeredHref(slug: string): string {
  return `/tags/review?tag=${encodeURIComponent(slug)}&show=answered`;
}

/** Whether the Answered list may hold older rows than it shows: a page that
 *  came back full. */
export const ANSWERED_PAGE = 120;
