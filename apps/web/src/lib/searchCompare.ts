// "Compare search models on your catalogue" on the AI models page, in
// words. The figures are the server's: for each model, how many of the
// right files came back in the first ten and twenty for searches made of
// your approved tags and the Looker's captions, how long it takes to
// prepare a thousand pictures, the memory it held and the size the whole
// catalogue's index would be.

import type {
  SearchCompare,
  SearchCompareFound,
  SearchCompareModel,
  SearchCompareResult,
} from "./api";

export const SEARCH_COMPARE_CAVEAT =
  "Tags that began as a suggestion were proposed by the model search uses now, so they favour it. Tags you typed are the fairer test.";

/** "83%": the share of right answers found; "none asked" with no questions. */
export function foundText(
  found: SearchCompareFound | null | undefined,
  depth: 10 | 20,
): string {
  if (!found || !found.questions) return "none asked";
  const share = depth === 10 ? found.in_first_10 : found.in_first_20;
  if (typeof share !== "number" || !Number.isFinite(share)) return "none asked";
  return `${Math.round(share * 100)}%`;
}

/** "4 min 10 s": how long a thousand pictures take to prepare. */
export function thousandText(seconds: number | null | undefined): string {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds <= 0)
    return "not measured";
  if (seconds < 60) return `${Math.round(seconds)} s`;
  const minutes = Math.floor(seconds / 60);
  const rest = Math.round(seconds - minutes * 60);
  return rest ? `${minutes} min ${rest} s` : `${minutes} min`;
}

/** "1.2 GB": the size of the whole catalogue's index with this model. */
export function indexText(bytes: number | null | undefined): string {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes <= 0)
    return "not measured";
  if (bytes >= 1e9) return `${Math.round(bytes / 1e8) / 10} GB`;
  return `${Math.max(1, Math.round(bytes / 1e6))} MB`;
}

export function searchMemoryText(gb: number | null | undefined): string {
  if (typeof gb !== "number" || !Number.isFinite(gb) || gb <= 0)
    return "not measured";
  return `${Math.round(gb * 10) / 10} GB (the whole worker)`;
}

/** What a comparison would use, in one sentence. */
export function searchPreviewText(preview: SearchCompare): string {
  if (preview.problem) return preview.problem;
  const run = preview.models.filter((model) => !model.left_out).length;
  const asked = [
    preview.typed_tags ? `${preview.typed_tags} of your typed tags` : "",
    preview.other_tags
      ? `${preview.other_tags} ${preview.other_tags === 1 ? "tag" : "tags"} that began as a suggestion`
      : "",
    preview.captions
      ? `${preview.captions} of the Looker's captions`
      : "",
  ].filter(Boolean);
  return `${run} ${run === 1 ? "model" : "models"} would prepare ${preview.pictures.toLocaleString("en-US")} pictures and be searched for ${asked.join(", ")}.`;
}

/** Measured models first, best on typed tags (then other tags) first; then
 *  those left out. */
export function rankedSearch(
  result: SearchCompareResult | null | undefined,
): SearchCompareModel[] {
  const key = (model: SearchCompareModel) =>
    model.found?.typed_tags?.questions
      ? (model.found.typed_tags.in_first_10 ?? 0)
      : (model.found?.other_tags?.in_first_10 ?? 0);
  return [...(result?.models ?? [])].sort((a, b) => {
    if (Boolean(a.left_out) !== Boolean(b.left_out)) return a.left_out ? 1 : -1;
    return key(b) - key(a);
  });
}

export function searchModelName(model: SearchCompareModel): string {
  return model.built_in ? `${model.name} (used now)` : model.name;
}

/** The table as Markdown, for docs/benchmarks.md. */
export function searchMarkdown(result: SearchCompareResult): string {
  const lines = [
    "| Model | Typed tags, first 10 / 20 | Other tags, first 10 / 20 | Captions, first 10 / 20 | 1,000 pictures | Memory | Index |",
    "| --- | --- | --- | --- | --- | --- | --- |",
  ];
  for (const model of rankedSearch(result)) {
    if (model.left_out) {
      lines.push(`| ${model.name} | not run: ${model.left_out} | | | | | |`);
      continue;
    }
    const pair = (found: SearchCompareFound | undefined) =>
      `${foundText(found, 10)} / ${foundText(found, 20)}`;
    lines.push(
      `| ${searchModelName(model)} | ${pair(model.found?.typed_tags)} | ${pair(model.found?.other_tags)} | ${pair(model.found?.captions)} | ${thousandText(model.per_thousand_seconds)} | ${searchMemoryText(model.memory_gb)} | ${indexText(model.index_bytes)} (${model.dimensions ?? "?"} numbers a picture) |`,
    );
  }
  return `${lines.join("\n")}\n\n${result.pictures.toLocaleString("en-US")} pictures; ${result.typed_tags} typed tags, ${result.other_tags} other tags and ${result.captions} captions searched for.`;
}
