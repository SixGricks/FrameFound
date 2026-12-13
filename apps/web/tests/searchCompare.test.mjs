// Run with `npm test` (Node's own test runner; nothing to install).
//
// "Compare search models on your catalogue" on the AI models page, in words.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  foundText,
  indexText,
  rankedSearch,
  searchMarkdown,
  searchPreviewText,
  thousandText,
} from "../src/lib/searchCompare.ts";
import { testAnswer, testTitle } from "../src/lib/localModels.ts";

const found = (ten, twenty, questions = 12) => ({
  questions,
  in_first_10: ten,
  in_first_20: twenty,
});

const model = (over = {}) => ({
  name: "onnx-community/siglip2-base@5555555",
  left_out: null,
  built_in: false,
  dimensions: 768,
  pictures: 1000,
  per_thousand_seconds: 250,
  search_seconds: 0.03,
  load_seconds: 2,
  memory_gb: 1.84,
  index_bytes: 400000 * 768 * 4,
  found: {
    typed_tags: found(0.83, 0.9),
    other_tags: found(0.7, 0.8),
    captions: found(0.5, 0.6, 40),
  },
  ...over,
});

const result = (models) => ({
  kind: "search_compare",
  pictures: 1000,
  typed_tags: 12,
  other_tags: 12,
  captions: 40,
  indexed_frames: 400000,
  models,
});

test("a share of right answers is a percentage, and no questions is said", () => {
  assert.equal(foundText(found(0.826, 0.9), 10), "83%");
  assert.equal(foundText(found(0.826, 0.9), 20), "90%");
  assert.equal(foundText(found(null, null, 0), 10), "none asked");
  assert.equal(foundText(undefined, 10), "none asked");
});

test("times and sizes are in words", () => {
  assert.equal(thousandText(42.4), "42 s");
  assert.equal(thousandText(250), "4 min 10 s");
  assert.equal(thousandText(120), "2 min");
  assert.equal(thousandText(null), "not measured");
  assert.equal(indexText(400000 * 768 * 4), "1.2 GB");
  assert.equal(indexText(12 * 512 * 4), "1 MB");
});

test("what would be compared is one sentence, or the reason it cannot be", () => {
  const preview = {
    pictures: 1000,
    typed_tags: 12,
    other_tags: 1,
    captions: 40,
    models: [
      { name: "clip-onnx/clip-vit-base-patch32", left_out: null },
      { name: "big", left_out: "It needs more than the budget." },
    ],
    problem: null,
    job: null,
    result: null,
  };
  assert.equal(
    searchPreviewText(preview),
    "1 model would prepare 1,000 pictures and be searched for 12 of your typed tags, 1 tag that began as a suggestion, 40 of the Looker's captions.",
  );
  assert.equal(
    searchPreviewText({ ...preview, problem: "There are no pictures." }),
    "There are no pictures.",
  );
});

test("the best on typed tags is first, and a model left out is last", () => {
  const old = model({
    name: "clip-onnx/clip-vit-base-patch32",
    built_in: true,
    found: { typed_tags: found(0.6, 0.7), other_tags: found(0.9, 0.95), captions: found(0.3, 0.4) },
  });
  const out = { name: "big", left_out: "It needs more than the budget." };
  const rows = rankedSearch(result([out, old, model()]));
  assert.deepEqual(
    rows.map((row) => row.name),
    ["onnx-community/siglip2-base@5555555", "clip-onnx/clip-vit-base-patch32", "big"],
  );
  const table = searchMarkdown(result([out, old, model()]));
  assert.match(table, /\| onnx-community\/siglip2-base@5555555 \| 83% \/ 90% \| 70% \/ 80% \| 50% \/ 60% \| 4 min 10 s \| 1\.8 GB \(the whole worker\) \| 1\.2 GB \(768 numbers a picture\) \|/);
  assert.match(table, /clip-vit-base-patch32 \(used now\)/);
  assert.match(table, /\| big \| not run: It needs more than the budget\. \|/);
  assert.match(table, /1,000 pictures; 12 typed tags, 12 other tags and 40 captions searched for\.$/);
});

test("a search model's Test says what it made, not that it answered wrongly", () => {
  const done = {
    state: "done",
    kind: "search",
    answer: null,
    raw: "It turned the picture and the words into 768 numbers each.",
    structured_ok: true,
  };
  assert.deepEqual(testAnswer(done), {
    form: "said",
    text: "It turned the picture and the words into 768 numbers each.",
  });
  assert.equal(
    testTitle({ name: "siglip2", variant: "", variant_label: "", takes: ["search"] }),
    "Have siglip2 prepare your newest picture and one sentence",
  );
});
