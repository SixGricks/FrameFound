// "A second search index" on the AI models page, in words. An installed
// search model's vectors are made beside the built-in model's, in the
// background. Search goes on reading the built-in ones until a complete
// index is switched to, and can be switched back at once. The figures are
// the server's.

import type { SearchIndex, SearchIndexState, SearchTry } from "./api";

export const SECOND_INDEX_NOTE =
  "Filling an index does not change search. Search reads it only after you switch to it, which needs every frame to be in it, and you can switch back at once: the built-in model's vectors are always kept up to date. Tag suggestions, shot descriptions and rooms keep the built-in model either way.";

/** "2 h 10 min", "4 min", "under a minute". */
export function longText(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "an unknown time";
  if (seconds < 60) return "under a minute";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes - hours * 60;
  return rest ? `${hours} h ${rest} min` : `${hours} h`;
}

/** "1.2 GB" or "38 MB". Its own copy: a library file here imports no
 *  other for its values, so the tests can load it as it is. */
function indexText(bytes: number): string {
  if (bytes >= 1e9) return `${Math.round(bytes / 1e8) / 10} GB`;
  return `${Math.max(1, Math.round(bytes / 1e6))} MB`;
}

const count = (value: number) => value.toLocaleString("en-US");

/** What starting would take, said before it starts. */
export function estimateText(index: Pick<SearchIndex, "estimate_seconds" | "estimate_bytes">): string {
  const time =
    typeof index.estimate_seconds === "number" ? `about ${longText(index.estimate_seconds)}` : null;
  const size =
    typeof index.estimate_bytes === "number" && index.estimate_bytes > 0
      ? `about ${indexText(index.estimate_bytes)}`
      : null;
  if (time && size) return `Estimated before it started: ${time} of work and ${size}.`;
  if (time) return `Estimated before it started: ${time} of work.`;
  return "No estimate was given: this model had not been measured by Compare them when it started.";
}

/** "8,120 of 12,400 frames (65%)". */
export function progressText(index: Pick<SearchIndex, "frames" | "made" | "unreadable">): string {
  const tried = index.made + index.unreadable;
  const share = index.frames > 0 ? Math.floor((tried / index.frames) * 100) : 0;
  return `${count(tried)} of ${count(index.frames)} frames (${share}%)`;
}

/** Where an index stands, as one sentence. */
export function indexSentence(index: SearchIndex): string {
  if (index.complete) {
    return `Complete: every frame search covers has a vector from this model${
      index.bytes_now ? ` (${indexText(index.bytes_now)})` : ""
    }. New frames are added as they arrive.`;
  }
  const progress = progressText(index);
  if (index.state === "stopped") {
    return `Stopped at ${progress}. What was made is kept; it takes no new frames until you go on.`;
  }
  const left =
    typeof index.remaining_seconds === "number" && index.remaining_seconds > 0
      ? ` About ${longText(index.remaining_seconds)} of work is left.`
      : "";
  return `Filling: ${progress}.${left}`;
}

/** "3 frames could not be read and are left out."; null when none. */
export function unreadableText(index: Pick<SearchIndex, "unreadable">): string | null {
  if (!index.unreadable) return null;
  return index.unreadable === 1
    ? "1 frame's picture could not be read and is left out."
    : `${count(index.unreadable)} frames' pictures could not be read and are left out.`;
}

/** Is a fill waiting or running for this index? */
export function fillActive(index: Pick<SearchIndex, "job">): boolean {
  const state = index.job?.state;
  return state === "queued" || state === "waiting" || state === "running";
}

/** What the job is doing, or why it stopped; null when there is nothing to say. */
export function fillText(index: SearchIndex): { text: string; alert: boolean } | null {
  const job = index.job;
  if (!job) return null;
  if (job.state === "failed") return { text: `The last fill stopped: ${job.message}`, alert: true };
  if (job.state === "waiting") return { text: job.message || "Waiting for its turn.", alert: false };
  if (job.state === "queued") return { text: "Waiting for its turn.", alert: false };
  return null;
}

/** The models an index can be started with: installed, able to run, none yet. */
export function startable(state: SearchIndexState | null): SearchIndexState["models"] {
  return (state?.models ?? []).filter((model) => !model.has_index);
}

/** "Tonight (starts 21:30)" or "Now" for the two choices of when. */
export function whenLabel(when: "now" | "tonight", tonight: string | null): string {
  if (when === "now") return "Now";
  if (!tonight) return "Tonight (the overnight window is open now)";
  const at = new Date(tonight);
  if (Number.isNaN(at.getTime())) return "Tonight";
  const hh = String(at.getHours()).padStart(2, "0");
  const mm = String(at.getMinutes()).padStart(2, "0");
  return `Tonight (starts ${hh}:${mm})`;
}

/** Which model's vectors search reads now, as a sentence. */
export function usingText(
  state: Pick<SearchIndexState, "using" | "using_built_in" | "using_problem">,
): { text: string; alert: boolean } {
  if (state.using_problem) {
    return {
      text: `Search is reading the built-in model's vectors (${state.using}), not the index it was switched to. ${state.using_problem}`,
      alert: true,
    };
  }
  if (state.using_built_in) {
    return { text: `Search is reading the built-in model's vectors (${state.using}).`, alert: false };
  }
  return { text: `Search is reading the second index made by ${state.using}.`, alert: false };
}

/**
 * Whether the way back is offered: while search reads an index, and also
 * while an index is still the stored choice though search fell back to the
 * built-in model (its model was removed, say). Without the second, the
 * choice could not be cleared and would come back with the model.
 */
export function wayBack(
  state: Pick<SearchIndexState, "using_built_in" | "using_problem">,
): { label: string; note: string } | null {
  if (!state.using_built_in) {
    return {
      label: "Go back to the built-in model",
      note: "At once. The index is kept and goes on taking new files.",
    };
  }
  if (state.using_problem) {
    return {
      label: "Stay with the built-in model",
      note: "Forgets the switch, so search does not go back to that index by itself. The index is kept.",
    };
  }
  return null;
}

/** "0.84 s", "35 ms". */
export function secondsText(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "an unknown time";
  if (seconds < 0.001) return "under 1 ms";
  if (seconds < 1) return `${Math.round(seconds * 1000)} ms`;
  return `${Math.round(seconds * 100) / 100} s`;
}

/** What one try measured, as a sentence. */
export function tryText(tried: SearchTry): string {
  const memory =
    typeof tried.memory_gb === "number" && tried.memory_gb > 0
      ? `It raised the server's memory by ${tried.memory_gb} GB.`
      : "It did not raise the server's peak memory.";
  const partial =
    tried.made < tried.frames
      ? ` Answered from ${count(tried.made)} of ${count(tried.frames)} frames: this index is not complete.`
      : "";
  return `Wording the search took ${secondsText(tried.words_seconds)} and finding the nearest took ${secondsText(tried.search_seconds)}. ${memory}${partial}`;
}

/** Can this index be tried? It needs at least one vector. */
export function tryable(index: Pick<SearchIndex, "made" | "model_installed">): boolean {
  return index.made > 0 && index.model_installed;
}
