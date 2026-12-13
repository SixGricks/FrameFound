// Run with `npm test` (Node's own test runner; nothing to install).
//
// The Speaker on the AI models page, in words.

import assert from "node:assert/strict";
import { test } from "node:test";

import { testAnswer, testTitle, takesText } from "../src/lib/localModels.ts";
import {
  readingText,
  saidNames,
  scriptCount,
  speakProblem,
  speakerBusy,
  speakerFailure,
  spokenAudioUrl,
  spokenTitle,
  spokenWhere,
  voiceText,
} from "../src/lib/speaker.ts";

const state = (over = {}) => ({
  models: [],
  model_id: "m",
  voice: "af_heart",
  speed: 1,
  voices: [{ id: "af_heart", label: "Heart, American, female" }],
  problem: null,
  sample_script: "A sample.",
  max_script: 20000,
  spoken: [],
  jobs: [],
  ...over,
});

const spoken = (over = {}) => ({
  id: "s1",
  purpose: "narration",
  title: "Ledgerock VO",
  library: "Intel",
  path: "/Volumes/Intel/_framefound/Narration/Ledgerock VO.wav",
  fallback: false,
  voice: "af_heart",
  voice_label: "Heart, American, female",
  voice_licence: "apache-2.0",
  model: "onnx-community/Kokoro@6666666",
  engine: "kokoro-onnx/0.6.1",
  script: "Forty-two acres.",
  speed: 1,
  audio_seconds: 42,
  seconds: 6.2,
  created_at: "2026-12-13T15:00:00Z",
  synthetic: true,
  ...over,
});

test("a reading says how long it is and how long it took", () => {
  assert.equal(readingText(spoken()), "42 s of sound, made in 6.2 s");
  assert.equal(readingText(spoken({ audio_seconds: 135, seconds: null })), "2 min 15 s of sound");
  assert.equal(readingText(spoken({ audio_seconds: 4.39, seconds: 0 })), "4.4 s of sound");
});

test("the script's length is counted without the space around it", () => {
  assert.equal(scriptCount("  Hello.  ", 20000), "6 of 20,000 characters");
});

test("the button says why it cannot be pressed", () => {
  assert.equal(speakProblem(null, "Hi.", "lib"), "The Speaker's settings are still being read.");
  assert.equal(
    speakProblem(state({ problem: "No model is chosen for the Speaker." }), "Hi.", "lib"),
    "No model is chosen for the Speaker.",
  );
  assert.equal(speakProblem(state(), "   ", "lib"), "Type or paste the script to read.");
  assert.match(speakProblem(state({ max_script: 5 }), "Too long.", "lib"), /longer than 5 characters/);
  assert.match(speakProblem(state(), "Hi.", ""), /Choose the library/);
  assert.equal(speakProblem(state(), "Hi.", "lib"), null);
});

test("a script waiting or being read keeps the page asking; a failed one is said", () => {
  const job = (stateOf, message = "") => ({ id: stateOf, state: stateOf, message });
  assert.equal(speakerBusy([job("queued")]), true);
  assert.equal(speakerBusy([job("failed"), job("done")]), false);
  assert.equal(speakerBusy(null), false);
  assert.equal(
    speakerFailure([job("failed", "The share is away.")]),
    "The last reading stopped: The share is away.",
  );
  assert.equal(speakerFailure([job("running")]), null);
});

test("a file on the list says what it is and where it went", () => {
  assert.equal(spokenTitle(spoken()), "Ledgerock VO");
  assert.equal(spokenTitle(spoken({ title: "" })), "Narration");
  assert.equal(spokenTitle(spoken({ purpose: "sample", title: "Try it on a sample" })), "Sample reading");
  assert.equal(spokenWhere(spoken()), "/Volumes/Intel/_framefound/Narration/Ledgerock VO.wav");
  // Somebody who is not an administrator is sent no path.
  assert.equal(
    spokenWhere(spoken({ path: null })),
    "In Intel's output folder, under Narration.",
  );
  assert.match(spokenWhere(spoken({ fallback: true, path: "/data/outputs/Intel/VO.wav" })), /could not be written to.*\/data\/outputs\/Intel\/VO.wav/);
  assert.match(spokenWhere(spoken({ purpose: "sample" })), /not in a library/);
  assert.equal(voiceText(spoken()), "Heart, American, female, at normal speed");
  assert.equal(voiceText(spoken({ speed: 1.1 })), "Heart, American, female, at 1.1 times normal speed");
  assert.equal(spokenAudioUrl("a b"), "/api/v1/local-models/speaker/spoken/a%20b/audio");
});

test("a Speaker model's Test is titled and answered as a reading", () => {
  const model = { repo_id: "onnx-community/Kokoro-82M", name: "Kokoro-82M", takes: ["speak"], variant: "" };
  assert.match(testTitle(model), /read a short sample aloud/);
  assert.equal(takesText(["speak"]), "a script, to read aloud");
  const answer = testAnswer({ state: "done", kind: "speak", raw: "A sample.", audio_seconds: 6.7, answer: null });
  assert.equal(answer.form, "said");
  assert.match(answer.text, /7 s of sound/);
  assert.match(answer.text, /synthetic voice/);
});

test("names the glossary says how to say are listed before a script is sent", () => {
  const glossary = [
    { term: "Ley", heard_as: ["Lee"], say_as: "Lay" },
    { term: "Brian Ley", say_as: "Bryan Lay" },
    { term: "George E. Ley Co.", say_as: "George E Lay Company" },
    { term: "Mallick", heard_as: ["Malik"] },
  ];
  assert.deepEqual(
    saidNames("Brian  Ley and the LEY family; Leyland and Mallick. Then Ley again.", glossary),
    ["Brian Ley → Bryan Lay", "LEY → Lay", "Ley → Lay"],
  );
  assert.deepEqual(saidNames("At George E Ley Co. today.", glossary), [
    "George E Ley Co. → George E Lay Company",
  ]);
  assert.deepEqual(saidNames("Nothing here.", glossary), []);
  assert.deepEqual(saidNames("Ley", undefined), []);
  assert.deepEqual(saidNames("C++ (beta)", [{ term: "C++ (beta)", say_as: "see plus plus" }]), [
    "C++ (beta) → see plus plus",
  ]);
});
