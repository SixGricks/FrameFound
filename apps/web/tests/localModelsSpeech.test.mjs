// Run with `npm test` (Node's own test runner; nothing to install).
//
// The AI models page's Speech to text section: which models it offers, what
// Save sends, and how a finished try is put into words.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  isSpeechModel,
  speechEngineText,
  speechFacts,
  speechModels,
  speechPatch,
  speechSpeedText,
  testAnswer,
} from "../src/lib/localModels.ts";

const runtimes = [
  { name: "mlx-vlm", speech: false },
  { name: "mlx-whisper", speech: true },
];

test("only installed models of a speech program are offered", () => {
  const models = [
    { id: "a", runtime: "mlx-vlm", state: "installed" },
    { id: "b", runtime: "mlx-whisper", state: "installed" },
    { id: "c", runtime: "mlx-whisper", state: "downloading" },
  ];
  assert.deepEqual(
    speechModels({ models, runtimes }).map((model) => model.id),
    ["b"],
  );
  assert.equal(isSpeechModel(models[1], runtimes), true);
  assert.equal(isSpeechModel(models[0], runtimes), false);
});

test("the processor's models and the graphics chip's are offered apart", () => {
  const both = [...runtimes, { name: "faster-whisper", speech: true }];
  const models = [
    { id: "b", runtime: "mlx-whisper", state: "installed" },
    { id: "d", runtime: "faster-whisper", state: "installed" },
    { id: "e", runtime: "faster-whisper", state: "downloading" },
  ];
  assert.deepEqual(
    speechModels({ models, runtimes: both }).map((model) => model.id),
    ["b"],
  );
  assert.deepEqual(
    speechModels({ models, runtimes: both }, "processor").map((model) => model.id),
    ["d"],
  );
  assert.equal(isSpeechModel(models[1], both), true);
});

test("the processor's model is saved on its own", () => {
  const settings = { speech_on: "automatic", speech_model_id: "", speech_processor_model_id: "d" };
  assert.deepEqual(speechPatch({ processorId: "d" }, settings), {});
  assert.deepEqual(speechPatch({ processorId: "" }, settings), { speech_processor_model_id: "" });
  assert.deepEqual(speechPatch({ processorId: "f", modelId: "" }, settings), {
    speech_processor_model_id: "f",
  });
});

test("Save sends only what differs from the server's", () => {
  const settings = { speech_on: "automatic", speech_model_id: "" };
  assert.deepEqual(speechPatch({}, settings), {});
  assert.deepEqual(speechPatch({ on: "automatic", modelId: "" }, settings), {});
  assert.deepEqual(speechPatch({ on: "graphics", modelId: "b" }, settings), {
    speech_on: "graphics",
    speech_model_id: "b",
  });
  // A server from before the setting existed sends neither key.
  assert.deepEqual(speechPatch({ on: "processor" }, {}), { speech_on: "processor" });
  assert.deepEqual(speechPatch({ on: "automatic", modelId: "" }, {}), {});
});

test("speed is the sample's length against the time to listen", () => {
  assert.equal(speechSpeedText(60, 5), "12× as fast as it was said");
  assert.equal(speechSpeedText(60, 24), "2.5× as fast as it was said");
  assert.equal(speechSpeedText(60, 0), null);
  assert.equal(speechSpeedText(0, 5), null);
});

test("a finished try says where it ran and what it cost", () => {
  const facts = speechFacts({
    engine: "mlx",
    audio_seconds: 60,
    seconds: 5,
    load_seconds: 2,
    memory_gb: 1.8,
    memory_source: "runtime",
  });
  const labels = facts.map(([label]) => label);
  assert.deepEqual(labels.slice(0, 5), ["Ran on", "Sample", "Time to listen", "Speed", "Time to load"]);
  assert.equal(facts[0][1], speechEngineText("mlx"));
  assert.notEqual(speechEngineText("mlx"), speechEngineText("processor"));
  assert.equal(speechEngineText(null), speechEngineText("processor"));
  assert.ok(facts.some(([, value]) => value.includes("as the software reports it")));

  const processor = speechFacts({ engine: "processor", seconds: 30, memory_gb: 2, memory_source: "process" });
  assert.ok(processor.some(([, value]) => value.includes("whole worker")));
  assert.ok(!processor.some(([label]) => label === "Speed"));
});

test("a speech try's answer is the words heard", () => {
  assert.deepEqual(
    testAnswer({ state: "done", kind: "speech", answer: { heard: "Hello there.", words: 2 } }),
    { form: "heard", text: "Hello there.", words: 2 },
  );
  assert.deepEqual(testAnswer({ state: "done", kind: "speech", answer: null, raw: "" }), {
    form: "heard",
    text: "",
    words: 0,
  });
  assert.equal(testAnswer({ state: "running", kind: "speech" }), null);
});
