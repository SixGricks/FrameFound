// The sort plan, in words. The server decides where a waiting file
// belongs; here it is only grouped by folder and described.

import type { SortMove, SortPlan } from "./api";

function files(count: number): string {
  return count === 1 ? "1 file" : `${count.toLocaleString("en-US")} files`;
}

/** The closed section's one line. */
export function sortSummary(plan: SortPlan | null): string {
  if (!plan) return "Sort plan for new footage";
  const where = plan.hot_folders.join(", ") || "the hot folder";
  if (plan.waiting === 0) return `Sort plan: nothing is waiting in ${where}`;
  return `Sort plan: ${files(plan.waiting)} waiting in ${where}, a folder suggested for ${plan.placed.toLocaleString("en-US")}`;
}

export interface SortGroup {
  to_folder: string;
  moves: SortMove[];
  new_folder: boolean;
  sure: boolean;
  why: string;
}

/** The files with a suggestion, grouped by where they would go. */
export function groups(plan: SortPlan): SortGroup[] {
  const found = new Map<string, SortGroup>();
  for (const move of plan.moves) {
    if (move.to_folder === null) continue;
    const had = found.get(move.to_folder);
    if (had) {
      had.moves.push(move);
      had.sure = had.sure && move.sure;
    } else {
      found.set(move.to_folder, {
        to_folder: move.to_folder,
        moves: [move],
        new_folder: move.new_folder,
        sure: move.sure,
        why: move.why,
      });
    }
  }
  return [...found.values()];
}

export function unplaced(plan: SortPlan): SortMove[] {
  return plan.moves.filter((move) => move.to_folder === null);
}

/** Beside a folder: what to check before acting on it. */
export function marks(group: SortGroup): string {
  const said: string[] = [];
  if (group.new_folder) said.push("new folder");
  if (!group.sure) said.push("not sure");
  return said.join(", ");
}

/** A few names, then how many more. */
export function namesText(moves: SortMove[], show = 4): string {
  const names = moves.slice(0, show).map((move) => move.filename);
  const more = moves.length - names.length;
  return more > 0 ? `${names.join(", ")}, and ${more.toLocaleString("en-US")} more` : names.join(", ");
}

export function groupTitle(group: SortGroup): string {
  return `${files(group.moves.length)} to ${group.to_folder}`;
}
