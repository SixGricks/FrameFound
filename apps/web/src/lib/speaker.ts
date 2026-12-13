// The Speaker on the AI models page, in words. A script goes in and a WAV in
// a generated voice comes out; every such file is marked as a synthetic
// voice, in the file and in the catalogue, and the page says so beside each
// one.

import type { LocalModelJob, SpeakerState, SpokenAudio } from "./api";

export const SYNTHETIC_NOTE =
  "Every file made here is marked as a synthetic voice, in the file itself and in FrameFound. That cannot be turned off. When you publish a video that uses one, set the platform's altered or synthetic content disclosure.";

export const NOTHING_SPOKEN = "Nothing has been read aloud yet.";

/** Where the sound of one file is played from. */
export function spokenAudioUrl(id: string): string {
  return `/api/v1/local-models/speaker/spoken/${encodeURIComponent(id)}/audio`;
}

function seconds(value: number): string {
  if (value < 10) return `${Math.round(value * 10) / 10} s`;
  if (value < 60) return `${Math.round(value)} s`;
  const minutes = Math.floor(value / 60);
  const rest = Math.round(value - minutes * 60);
  return rest ? `${minutes} min ${rest} s` : `${minutes} min`;
}

/** "42 s of sound, made in 6 s": how long a reading is and how long it took. */
export function readingText(spoken: Pick<SpokenAudio, "audio_seconds" | "seconds">): string {
  const length = `${seconds(Math.max(0, spoken.audio_seconds))} of sound`;
  const took = spoken.seconds;
  return typeof took === "number" && Number.isFinite(took) && took > 0
    ? `${length}, made in ${seconds(took)}`
    : length;
}

/** "1,204 of 20,000 characters". */
export function scriptCount(script: string, max: number): string {
  return `${script.trim().length.toLocaleString("en-US")} of ${max.toLocaleString("en-US")} characters`;
}

/** Why "Read it aloud" cannot be pressed, as a sentence; null when it can. */
export function speakProblem(
  state: SpeakerState | null,
  script: string,
  libraryId: string,
): string | null {
  if (!state) return "The Speaker's settings are still being read.";
  if (state.problem) return state.problem;
  const length = script.trim().length;
  if (!length) return "Type or paste the script to read.";
  if (length > state.max_script) {
    return `The script is longer than ${state.max_script.toLocaleString("en-US")} characters. Read it in parts.`;
  }
  if (!libraryId) return "Choose the library whose output folder the file goes to.";
  return null;
}

/** Is a script waiting or being read? */
export function speakerBusy(jobs: LocalModelJob[] | null | undefined): boolean {
  return (jobs ?? []).some(
    (job) => job.state === "queued" || job.state === "waiting" || job.state === "running",
  );
}

/** The newest reading that stopped, as a sentence; null when none did. */
export function speakerFailure(jobs: LocalModelJob[] | null | undefined): string | null {
  const failed = (jobs ?? []).find((job) => job.state === "failed");
  return failed ? `The last reading stopped: ${failed.message}` : null;
}

/** What one file is called on the list: its title, or what it was for. */
export function spokenTitle(spoken: SpokenAudio): string {
  if (spoken.purpose === "sample") return "Sample reading";
  return spoken.title || "Narration";
}

/** Where one file went, for the line under its title. */
export function spokenWhere(spoken: SpokenAudio): string {
  if (spoken.purpose === "sample") return "Kept by FrameFound for listening; not in a library.";
  if (spoken.fallback) {
    return `${spoken.library ?? "The library"} could not be written to, so the file is on the FrameFound server${spoken.path ? `: ${spoken.path}` : "."}`;
  }
  return spoken.path ?? `In ${spoken.library ?? "the library"}'s output folder, under Narration.`;
}

/** "Heart, American, female, at normal speed". */
export function voiceText(spoken: Pick<SpokenAudio, "voice_label" | "speed">): string {
  const speed =
    spoken.speed === 1 ? "normal speed" : `${Math.round(spoken.speed * 100) / 100} times normal speed`;
  return `${spoken.voice_label}, at ${speed}`;
}

/** A name as the glossary has it, to be found as whole words whatever the
 *  capitals; the same rule as the server's (media/glossary.py). */
function namePattern(term: string): RegExp | null {
  const words = term.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return null;
  const parts = words.map((word, index) => {
    const last = index === words.length - 1;
    const plain = word.replace(/\.+$/, "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return plain + (word.endsWith(".") || !last ? "\\.?" : "");
  });
  try {
    return new RegExp(`(?<![\\p{L}\\p{N}_])${parts.join("\\s+")}(?![\\p{L}\\p{N}_])`, "giu");
  } catch {
    return null;
  }
}

/**
 * The names in a script that the library's glossary says how to say, as
 * "Ley → Lay", each once and in reading order. It is what the page shows
 * before a script is sent; the server decides again when it reads.
 */
export function saidNames(
  script: string,
  glossary: { term: string; say_as?: string }[] | null | undefined,
): string[] {
  const sayings = (glossary ?? [])
    .filter((entry) => entry.say_as)
    .sort((a, b) => b.term.length - a.term.length);
  const taken: { start: number; end: number; line: string }[] = [];
  for (const entry of sayings) {
    const pattern = namePattern(entry.term);
    if (!pattern) continue;
    for (const match of script.matchAll(pattern)) {
      const start = match.index ?? 0;
      const end = start + match[0].length;
      if (taken.some((other) => start < other.end && other.start < end)) continue;
      taken.push({ start, end, line: `${match[0].split(/\s+/).join(" ")} → ${entry.say_as}` });
    }
  }
  taken.sort((a, b) => a.start - b.start);
  return [...new Set(taken.map((found) => found.line))];
}
