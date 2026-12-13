// Run with `npm test` (Node's own test runner; nothing to install).
//
// "Redo transcripts" on the AI models page: the report and the run, in words.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  clipsText,
  lengthText,
  modelText,
  redoActive,
  redoEstimate,
  redoJobLine,
  redoLeftAlone,
  redoSummary,
} from "../src/lib/speechRedo.ts";

const report = (over = {}) => ({
  written_by: "mlx-whisper/0.4.3/mlx-community/whisper-large-v3-turbo@5555555",
  engine: "mlx",
  reason: "",
  clips: 142,
  audio_seconds: 12_000,
  estimated_seconds: 1_000,
  already: 0,
  corrected: 0,
  sidecar: 0,
  offline: 0,
  libraries: [{ name: "GELCO", clips: 142 }],
  starts_at: "2026-12-12T21:30:00Z",
  ...over,
});

test("counts and lengths read the same for one as for many", () => {
  assert.equal(clipsText(1), "1 clip");
  assert.equal(clipsText(1420), "1,420 clips");
  assert.equal(lengthText(20), "1 min");
  assert.equal(lengthText(59 * 60), "59 min");
  assert.equal(lengthText(3 * 3600), "3 h");
  assert.equal(lengthText(12_000), "3 h 20 min");
});

test("a model is named as people know it", () => {
  assert.equal(modelText("faster-whisper/small"), "Whisper small on the processor");
  assert.equal(
    modelText("mlx-whisper/0.4.3/mlx-community/whisper-large-v3-turbo@5555555"),
    "mlx-community/whisper-large-v3-turbo on the graphics chip",
  );
  assert.equal(
    modelText("faster-whisper/1.2.1/Systran/faster-whisper-large-v3@7777777"),
    "Systran/faster-whisper-large-v3 on the processor",
  );
  assert.equal(modelText("sidecar/srt"), "sidecar/srt");
});

test("the report says what would be redone, by what, and how long it is", () => {
  assert.equal(
    redoSummary(report()),
    "142 clips in GELCO would be transcribed again by mlx-community/whisper-large-v3-turbo on the graphics chip: 3 h 20 min of sound.",
  );
  const two = report({ libraries: [{ name: "GELCO", clips: 100 }, { name: "Weddings", clips: 42 }] });
  assert.ok(!redoSummary(two).includes(" in GELCO"));
  assert.match(redoSummary(report({ clips: 0, libraries: [] })), /^No transcript would be redone/);
});

test("an estimate is given only when a try has measured the speed", () => {
  assert.equal(redoEstimate(report()), "About 17 min of work, going by the last try on a sample.");
  assert.match(redoEstimate(report({ estimated_seconds: null })), /^No estimate yet/);
  assert.equal(redoEstimate(report({ clips: 0 })), "");
});

test("what is left alone is listed, each reason once", () => {
  assert.deepEqual(redoLeftAlone(report()), []);
  assert.deepEqual(redoLeftAlone(report({ already: 3, corrected: 1, sidecar: 2, offline: 40 })), [
    "3 clips already written by this model",
    "1 clip corrected by hand",
    "2 clips from a subtitle file",
    "40 clips whose file is offline",
  ]);
});

test("the newest run is put in one line", () => {
  assert.equal(redoJobLine(null, null), "");
  const waiting = { state: "waiting", message: "Waiting for the overnight window." };
  assert.equal(redoActive(waiting), true);
  assert.equal(redoJobLine(waiting, null), "Waiting for the overnight window.");
  assert.equal(redoActive({ state: "done" }), false);
  assert.equal(redoJobLine({ state: "done" }, { redone: 141, not_redone: 0 }), "The last run redid 141 clips.");
  assert.equal(
    redoJobLine({ state: "done" }, { redone: 141, not_redone: 1 }),
    "The last run redid 141 clips. 1 clip could not be redone and still has the old transcript.",
  );
  assert.match(redoJobLine({ state: "cancelled" }, null), /cancelled/);
  assert.equal(redoJobLine({ state: "failed", message: "It failed unexpectedly." }, null), "It failed unexpectedly.");
});
