// A library's glossary on the page: the box's lines to entries and back,
// what a save would send, and the sentences about fixing the transcripts a
// library already has (components/LibraryGlossary.tsx). The server checks
// every entry again (media/glossary.py); this only shapes what is typed.
//
// Nothing is imported at run time, so `node --test` can load this file as
// it is (tests/glossary.test.mjs).

import type { GlossaryEntry, GlossaryFixes } from "./api";

function tidy(text: string): string {
  return text.trim().split(/\s+/).filter(Boolean).join(" ");
}

/**
 * The entries typed into the box: one term per line, and after an `=` the
 * wrong spellings it has been heard as, with commas between them. After a
 * `|`, `say: …` is how the Speaker should say the name (ADR-0029). Empty
 * lines are left out; a line with nothing before the `=` is kept as typed
 * so the server's own sentence about it is what the person reads.
 */
export function entriesFrom(text: string): GlossaryEntry[] {
  const entries: GlossaryEntry[] = [];
  for (const whole of text.split(/\r?\n/)) {
    if (!whole.trim()) continue;
    const bar = whole.indexOf("|");
    const line = bar < 0 ? whole : whole.slice(0, bar);
    const cut = line.indexOf("=");
    const term = tidy(cut < 0 ? line : line.slice(0, cut));
    const heard = cut < 0 ? [] : line.slice(cut + 1).split(",").map(tidy).filter(Boolean);
    const entry: GlossaryEntry = { term, heard_as: heard };
    if (bar >= 0) {
      const after = whole.slice(bar + 1).trim();
      const marked = /^say\s*:/i.test(after);
      // Anything else after the bar is sent as it is, so the server's own
      // sentence about it is what the person reads.
      const said = marked ? tidy(after.replace(/^say\s*:/i, "")) : `| ${after}`;
      if (said) entry.say_as = said;
    }
    entries.push(entry);
  }
  return entries;
}

/** The box's text for a glossary as stored. */
export function linesOf(entries: GlossaryEntry[] | null | undefined): string {
  return (entries ?? [])
    .map((entry) => {
      const line = entry.heard_as?.length
        ? `${entry.term} = ${entry.heard_as.join(", ")}`
        : entry.term;
      return entry.say_as ? `${line} | say: ${entry.say_as}` : line;
    })
    .join("\n");
}

/** Whether the box holds something other than what is stored. */
export function glossaryChanged(
  stored: GlossaryEntry[] | null | undefined,
  text: string,
): boolean {
  return linesOf(entriesFrom(text)) !== linesOf(stored);
}

/**
 * The box with found names added below what is there. A name already in
 * the box, as a term or as a heard-as spelling, is not added again.
 */
export function withSuggestions(text: string, found: GlossaryEntry[]): { text: string; added: number } {
  const have = new Set<string>();
  for (const entry of entriesFrom(text)) {
    have.add(entry.term.toLowerCase());
    for (const heard of entry.heard_as ?? []) have.add(heard.toLowerCase());
  }
  const fresh = found.filter((entry) => !have.has(entry.term.toLowerCase()));
  if (fresh.length === 0) return { text, added: 0 };
  const base = text.replace(/\s+$/, "");
  return { text: (base ? `${base}\n` : "") + linesOf(fresh), added: fresh.length };
}

/** "3 lines in 2 files", with each word in the singular for one. */
function extent(fixes: Pick<GlossaryFixes, "lines" | "files">): string {
  const lines = `${fixes.lines.toLocaleString("en-US")} ${fixes.lines === 1 ? "line" : "lines"}`;
  const files = `${fixes.files.toLocaleString("en-US")} ${fixes.files === 1 ? "file" : "files"}`;
  return `${lines} in ${files}`;
}

/** The sentence above a report of what the glossary changes. */
export function fixesLine(fixes: GlossaryFixes): string {
  if (fixes.lines === 0) {
    return "No existing transcript has a spelling this glossary would change.";
  }
  return fixes.applied
    ? `Changed ${extent(fixes)}. What was heard is kept beside each one.`
    : `This would change ${extent(fixes)}. Nothing has been changed yet.`;
}

/** The spellings a report counts, most frequent first: ["Malik → Mallick", 12]. */
export function countRows(fixes: Pick<GlossaryFixes, "counts">): [string, number][] {
  return Object.entries(fixes.counts ?? {}).sort(
    (a, b) => b[1] - a[1] || a[0].localeCompare(b[0]),
  );
}

/** The summary line of the section: how many names the glossary holds. */
export function glossarySummary(stored: GlossaryEntry[] | null | undefined): string {
  const count = stored?.length ?? 0;
  if (count === 0) return "Glossary (no names yet)";
  return `Glossary (${count} ${count === 1 ? "name" : "names"})`;
}
