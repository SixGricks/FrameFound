// Run with `npm test` (Node's own test runner; nothing to install).
//
// "Compare on your corrected clips" on the AI models page, in words.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  asMarkdown,
  clipText,
  compareActive,
  memoryText,
  missesText,
  previewText,
  ranked,
  rateText,
  speedText,
} from "../src/lib/speechCompare.ts";

const clip = (over = {}) => ({
  asset_id: "a1",
  filename: "MVI_5249.MP4",
  words: 1480,
  audio_seconds: 600,
  written_by: "faster-whisper/1.1.0/base",
  ...over,
});

const engine = (over = {}) => ({
  name: "Whisper base on the processor",
  left_out: null,
  words: 1480,
  errors: 74,
  rate: 0.05,
  seconds: 120,
  audio_seconds: 600,
  speed: 5,
  memory_gb: 1.24,
  memory_source: "process",
  misses: [
    { wanted: "ley", written: "lake", count: 3 },
    { wanted: "e", written: "", count: 1 },
  ],
  ...over,
});

test("a rate reads as a percentage, finer below ten", () => {
  assert.equal(rateText(0.042), "4.2%");
  assert.equal(rateText(0.237), "24%");
  assert.equal(rateText(0), "0%");
  assert.equal(rateText(null), "none measured");
  assert.equal(rateText(undefined), "none measured");
});

test("speed is sound per second of work", () => {
  assert.equal(speedText(12.4), "12× real time");
  assert.equal(speedText(0.84), "0.8× real time");
  assert.equal(speedText(null), "not timed");
  assert.equal(speedText(0), "not timed");
});

test("memory says when it is the whole worker's", () => {
  assert.equal(
    memoryText({ memory_gb: 2.84, memory_source: "runtime" }),
    "2.8 GB",
  );
  assert.equal(
    memoryText({ memory_gb: 1.24, memory_source: "process" }),
    "1.2 GB (the whole worker)",
  );
  assert.equal(
    memoryText({ memory_gb: null, memory_source: null }),
    "not measured",
  );
});

test("the commonest mistakes are listed, a dropped word said so", () => {
  assert.equal(missesText(engine()), "ley → lake ×3, e left out");
  assert.equal(missesText({ misses: [] }), "");
  assert.equal(missesText({}), "");
  assert.equal(missesText(engine(), 1), "ley → lake ×3");
});

test("the preview says what would be listened to, or why nothing would", () => {
  const preview = {
    clips: [clip(), clip({ asset_id: "a2", audio_seconds: 300 })],
    engines: [
      { name: "A", left_out: null },
      { name: "B", left_out: null },
      { name: "C", left_out: "it needs more memory than the budget allows" },
    ],
    listen_seconds: 600,
    problem: null,
  };
  const text = previewText(preview);
  assert.equal(
    text,
    "2 engines would each listen to 2 clips: 15 minutes of sound, at most the first 10 minutes of each.",
  );
  assert.equal(
    previewText({
      ...preview,
      problem: "No transcript has been corrected by hand yet.",
    }),
    "No transcript has been corrected by hand yet.",
  );
  assert.match(
    previewText({ ...preview, engines: [{ name: "A", left_out: null }] }),
    /^1 engine would/,
  );
});

test("a clip names who wrote it first", () => {
  assert.match(
    clipText(clip()),
    /^MVI_5249\.MP4, 1,480 words, first written by /,
  );
});

test("only a waiting or running job is active", () => {
  assert.equal(compareActive(null), false);
  assert.equal(compareActive({ state: "running" }), true);
  assert.equal(compareActive({ state: "waiting" }), true);
  assert.equal(compareActive({ state: "done" }), false);
  assert.equal(compareActive({ state: "failed" }), false);
});

test("engines are ranked best first, those left out last", () => {
  const result = {
    engines: [
      engine({
        name: "left",
        left_out: "MLX Whisper is not installed",
        rate: undefined,
      }),
      engine({ name: "worse", rate: 0.09 }),
      engine({ name: "better", rate: 0.02 }),
    ],
  };
  assert.deepEqual(
    ranked(result).map((one) => one.name),
    ["better", "worse", "left"],
  );
  assert.deepEqual(ranked(null), []);
  // The server's order is not changed in place.
  assert.equal(result.engines[0].name, "left");
});

test("the table copies as Markdown", () => {
  const text = asMarkdown({
    clips: [clip()],
    engines: [
      engine(),
      engine({ name: "Turbo", left_out: "over the memory budget" }),
    ],
  });
  const lines = text.split("\n");
  assert.equal(
    lines[0],
    "| Engine | Word error rate | Words | Speed | Peak memory |",
  );
  assert.equal(
    lines[2],
    "| Whisper base on the processor | 5% (74 wrong) | 1,480 | 5× real time | 1.2 GB (the whole worker) |",
  );
  assert.equal(lines[3], "| Turbo | not run: over the memory budget | | | |");
  assert.equal(lines.at(-1), "Clips: MVI_5249.MP4.");
});
