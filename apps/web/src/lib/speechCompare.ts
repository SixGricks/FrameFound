// "Compare on your corrected clips" on the AI models page, in words. The
// figures are the server's: each engine's word error rate against the
// transcripts corrected by hand, its speed and the most memory it held.

import type {
  LocalModelJob,
  SpeechCompareClip,
  SpeechCompareEngine,
  SpeechComparePreview,
  SpeechCompareResult,
} from "./api";

/** What every comparison has to be read with: the reference is only as
 *  good as the correcting, and it favours the engine that wrote it first. */
export const COMPARE_CAVEAT =
  "A transcript counts as corrected once any word of it was. Words nobody checked are still the first engine's, so that engine starts ahead; the fairest reference is a transcript read through against the sound. Case and punctuation are not counted.";

/** "4.2%": the word error rate. "none measured" without one. */
export function rateText(rate: number | null | undefined): string {
  if (typeof rate !== "number" || !Number.isFinite(rate) || rate < 0)
    return "none measured";
  const percent = rate * 100;
  return `${percent >= 10 ? Math.round(percent) : Math.round(percent * 10) / 10}%`;
}

/** "12× real time", "0.8× real time". */
export function speedText(speed: number | null | undefined): string {
  if (typeof speed !== "number" || !Number.isFinite(speed) || speed <= 0)
    return "not timed";
  return `${speed >= 10 ? Math.round(speed) : Math.round(speed * 10) / 10}× real time`;
}

/** "2.8 GB", with what was measured: the model alone, or the whole worker. */
export function memoryText(
  engine: Pick<SpeechCompareEngine, "memory_gb" | "memory_source">,
): string {
  const gb = engine.memory_gb;
  if (typeof gb !== "number" || !Number.isFinite(gb) || gb <= 0)
    return "not measured";
  const amount = `${Math.round(gb * 10) / 10} GB`;
  return engine.memory_source === "process"
    ? `${amount} (the whole worker)`
    : amount;
}

/** The mistakes an engine made most: "ley → lake ×3, mallick → malik ×2, e left out". */
export function missesText(
  engine: Pick<SpeechCompareEngine, "misses">,
  most = 6,
): string {
  return (engine.misses ?? [])
    .slice(0, most)
    .map((miss) => {
      const times = miss.count > 1 ? ` ×${miss.count}` : "";
      return miss.written
        ? `${miss.wanted} → ${miss.written}${times}`
        : `${miss.wanted} left out${times}`;
    })
    .join(", ");
}

/** "1 minute", "12 minutes": sound, to the nearest minute. */
function minutesText(seconds: number): string {
  const minutes = Math.max(1, Math.round(seconds / 60));
  return minutes === 1 ? "1 minute" : `${minutes} minutes`;
}

/** What a comparison would listen to, in one sentence. */
export function previewText(preview: SpeechComparePreview): string {
  if (preview.problem) return preview.problem;
  const running = preview.engines.filter((engine) => !engine.left_out).length;
  const engines = running === 1 ? "1 engine" : `${running} engines`;
  const clips = preview.clips.length === 1 ? "1 clip" : `${preview.clips.length} clips`;
  const sound = preview.clips.reduce((sum, clip) => sum + clip.audio_seconds, 0);
  return `${engines} would each listen to ${clips}: ${minutesText(sound)} of sound, at most the first ${minutesText(preview.listen_seconds)} of each.`;
}

/** One clip of the reference; `writer` is its first engine as people know it. */
export function clipText(clip: SpeechCompareClip, writer: string = clip.written_by): string {
  return `${clip.filename}, ${clip.words.toLocaleString("en-US")} words, first written by ${writer}`;
}

/** A job is waiting or running. */
export function compareActive(job: LocalModelJob | null | undefined): boolean {
  return (
    job?.state === "queued" ||
    job?.state === "waiting" ||
    job?.state === "running"
  );
}

/** The engines that were measured, best first; then those left out. */
export function ranked(
  result: SpeechCompareResult | null | undefined,
): SpeechCompareEngine[] {
  const engines = [...(result?.engines ?? [])];
  const rate = (engine: SpeechCompareEngine) =>
    engine.left_out || typeof engine.rate !== "number"
      ? Number.POSITIVE_INFINITY
      : engine.rate;
  return engines.sort((a, b) => rate(a) - rate(b));
}

/** The table as Markdown, for docs/benchmarks.md or a message. */
export function asMarkdown(result: SpeechCompareResult): string {
  const lines = [
    "| Engine | Word error rate | Words | Speed | Peak memory |",
    "| --- | --- | --- | --- | --- |",
  ];
  for (const engine of ranked(result)) {
    if (engine.left_out) {
      lines.push(`| ${engine.name} | not run: ${engine.left_out} | | | |`);
      continue;
    }
    lines.push(
      `| ${engine.name} | ${rateText(engine.rate)} (${engine.errors ?? 0} wrong) | ${(engine.words ?? 0).toLocaleString("en-US")} | ${speedText(engine.speed)} | ${memoryText(engine)} |`,
    );
  }
  const clips = (result.clips ?? []).map((clip) => clip.filename).join(", ");
  return `${lines.join("\n")}\n\nClips: ${clips}.`;
}
