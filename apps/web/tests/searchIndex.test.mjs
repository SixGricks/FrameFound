// Run with `npm test` (Node's own test runner; nothing to install).
//
// "A second search index" on the AI models page, in words.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  estimateText,
  fillActive,
  fillText,
  indexSentence,
  longText,
  progressText,
  secondsText,
  startable,
  tryText,
  tryable,
  unreadableText,
  usingText,
  wayBack,
  whenLabel,
} from "../src/lib/searchIndex.ts";

const index = (over = {}) => ({
  id: "i1",
  name: "onnx-community/siglip2@5555555",
  state: "filling",
  complete: false,
  complete_at: null,
  dimensions: 768,
  frames: 12400,
  made: 8117,
  unreadable: 3,
  behind: 4280,
  estimate_seconds: 7800,
  estimate_bytes: 38092800,
  seconds_spent: 5100,
  remaining_seconds: 2700,
  bytes_now: 24935424,
  model_installed: true,
  job: null,
  ...over,
});

test("a length of work is said in hours and minutes", () => {
  assert.equal(longText(20), "under a minute");
  assert.equal(longText(240), "4 min");
  assert.equal(longText(7800), "2 h 10 min");
  assert.equal(longText(7200), "2 h");
  assert.equal(longText(Number.NaN), "an unknown time");
});

test("the estimate is what was said before it started, or that none was", () => {
  assert.equal(
    estimateText(index()),
    "Estimated before it started: about 2 h 10 min of work and about 38 MB.",
  );
  assert.equal(
    estimateText(index({ estimate_bytes: null })),
    "Estimated before it started: about 2 h 10 min of work.",
  );
  assert.match(estimateText(index({ estimate_seconds: null, estimate_bytes: null })), /No estimate/);
});

test("progress counts every frame tried and never rounds up to done", () => {
  assert.equal(progressText(index()), "8,120 of 12,400 frames (65%)");
  assert.equal(progressText(index({ made: 12399, unreadable: 0 })), "12,399 of 12,400 frames (99%)");
  assert.equal(progressText(index({ frames: 0, made: 0, unreadable: 0 })), "0 of 0 frames (0%)");
});

test("an index says where it stands", () => {
  assert.equal(
    indexSentence(index()),
    "Filling: 8,120 of 12,400 frames (65%). About 45 min of work is left.",
  );
  assert.equal(
    indexSentence(index({ remaining_seconds: null })),
    "Filling: 8,120 of 12,400 frames (65%).",
  );
  assert.match(indexSentence(index({ state: "stopped" })), /^Stopped at 8,120 of 12,400.*kept/);
  assert.match(
    indexSentence(index({ complete: true, state: "filling" })),
    /^Complete: every frame.*\(25 MB\)\. New frames are added/,
  );
});

test("frames that could not be read are said, and none is not", () => {
  assert.equal(unreadableText(index({ unreadable: 0 })), null);
  assert.match(unreadableText(index({ unreadable: 1 })), /^1 frame's picture/);
  assert.match(unreadableText(index()), /^3 frames' pictures/);
});

test("a fill waiting, running or failed is told apart", () => {
  const job = (state, message = "") => ({ id: "j", state, message });
  assert.equal(fillActive(index()), false);
  assert.equal(fillActive(index({ job: job("waiting") })), true);
  assert.equal(fillActive(index({ job: job("failed") })), false);
  assert.equal(fillText(index()), null);
  assert.equal(fillText(index({ job: job("running", "x") })), null);
  assert.deepEqual(fillText(index({ job: job("failed", "The model would not load.") })), {
    text: "The last fill stopped: The model would not load.",
    alert: true,
  });
  assert.deepEqual(fillText(index({ job: job("waiting", "Waiting for the overnight window.") })), {
    text: "Waiting for the overnight window.",
    alert: false,
  });
});

test("only a model with no index yet can start one", () => {
  const state = {
    frames: 1,
    models: [
      { id: "a", name: "a", left_out: null, has_index: true },
      { id: "b", name: "b", left_out: null, has_index: false },
    ],
    indexes: [],
    problem: null,
    tonight: null,
  };
  assert.deepEqual(
    startable(state).map((model) => model.id),
    ["b"],
  );
  assert.deepEqual(startable(null), []);
});

test("when it would start is said beside the choice", () => {
  assert.equal(whenLabel("now", "2026-12-13T21:31:00"), "Now");
  assert.equal(whenLabel("tonight", null), "Tonight (the overnight window is open now)");
  assert.equal(whenLabel("tonight", "2026-12-13T21:31:00"), "Tonight (starts 21:31)");
  assert.equal(whenLabel("tonight", "nonsense"), "Tonight");
});

test("which vectors search reads is said, and a fallback is an alert with its reason", () => {
  assert.deepEqual(usingText({ using: "clip-onnx/b32", using_built_in: true, using_problem: null }), {
    text: "Search is reading the built-in model's vectors (clip-onnx/b32).",
    alert: false,
  });
  assert.deepEqual(usingText({ using: "maker/siglip2@5555555", using_built_in: false, using_problem: null }), {
    text: "Search is reading the second index made by maker/siglip2@5555555.",
    alert: false,
  });
  const fallen = usingText({
    using: "clip-onnx/b32",
    using_built_in: true,
    using_problem: "The model of the index search was set to read has been removed.",
  });
  assert.equal(fallen.alert, true);
  assert.match(fallen.text, /not the index it was switched to\. The model of the index/);
});

test("a try says its time and memory, and when the index is not complete", () => {
  const tried = {
    name: "maker/siglip2@5555555",
    words: "red barn",
    words_seconds: 1.234,
    search_seconds: 0.0351,
    memory_gb: 0.42,
    made: 12400,
    frames: 12400,
    hits: [],
  };
  assert.equal(
    tryText(tried),
    "Wording the search took 1.23 s and finding the nearest took 35 ms. It raised the server's memory by 0.42 GB.",
  );
  assert.match(tryText({ ...tried, memory_gb: null }), /did not raise the server's peak memory\.$/);
  assert.match(
    tryText({ ...tried, made: 8120 }),
    /Answered from 8,120 of 12,400 frames: this index is not complete\.$/,
  );
  assert.equal(secondsText(0.0002), "under 1 ms");
  assert.equal(secondsText(Number.NaN), "an unknown time");
});

test("an index can be tried once it has a vector and its model is installed", () => {
  assert.equal(tryable({ made: 0, model_installed: true }), false);
  assert.equal(tryable({ made: 3, model_installed: false }), false);
  assert.equal(tryable({ made: 3, model_installed: true }), true);
});

test("the way back is offered while an index is the stored choice, in use or not", () => {
  // Search reads the index.
  assert.equal(
    wayBack({ using_built_in: false, using_problem: null })?.label,
    "Go back to the built-in model",
  );
  // The index's model is gone and search fell back: the choice can still be
  // cleared, so it does not come back by itself with the model.
  const fallen = wayBack({ using_built_in: true, using_problem: "Its model was removed." });
  assert.equal(fallen?.label, "Stay with the built-in model");
  assert.match(fallen?.note ?? "", /does not go back to that index by itself/);
  // Nothing was ever switched.
  assert.equal(wayBack({ using_built_in: true, using_problem: null }), null);
});
