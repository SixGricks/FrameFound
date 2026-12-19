// Run with `npm test` (Node's own test runner; nothing to install).
//
// A cut's preview: one sentence for each state, the button's word, and
// when the boxes ticked no longer match the video on screen.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  leftOutLine,
  optionsChanged,
  renderButton,
  renderLine,
  underWay,
} from "../src/lib/cutRender.ts";

const render = (over = {}) => ({
  state: "none",
  message: "",
  captions: false,
  names: false,
  pieces: 0,
  pieces_done: 0,
  duration_s: 0,
  bytes: 0,
  asked_at: null,
  finished_at: null,
  left_out: [],
  url: null,
  ...over,
});

test("a cut with no preview offers one", () => {
  assert.match(renderLine(null), /^No preview yet\./);
  assert.match(renderLine(render()), /^No preview yet\./);
  assert.equal(renderButton(render()), "Render a preview");
  assert.equal(underWay(render()), false);
});

test("a render under way says how far it is and cannot be asked for twice", () => {
  const queued = render({ state: "queued", pieces: 12, duration_s: 95, captions: true });
  assert.equal(renderLine(queued), "Waiting to render: 12 pieces, 1 min 35 s with captions.");
  const working = render({ state: "working", pieces: 12, pieces_done: 5, captions: true, names: true });
  assert.equal(renderLine(working), "Rendering with captions and name lines: 5 of 12 pieces done.");
  assert.equal(renderButton(working), "Rendering");
  assert.ok(underWay(queued) && underWay(working));
});

test("a finished preview says what it is and what it is not", () => {
  const done = render({ state: "done", duration_s: 31.4, bytes: 4_210_000, names: true });
  assert.equal(renderLine(done), "Preview with name lines: 31 s, 4.2 MB. Proxy quality, straight cuts.");
  assert.equal(renderButton(done), "Render again");
});

test("a render that stopped gives the server's reason", () => {
  const failed = render({ state: "failed", message: "MVI_5249.MP4 has no playable copy yet." });
  assert.equal(renderLine(failed), "The render stopped. MVI_5249.MP4 has no playable copy yet.");
  assert.equal(renderButton(failed), "Render again");
});

test("clips left out are named, the first four", () => {
  assert.equal(leftOutLine(render()), "");
  assert.equal(
    leftOutLine(render({ left_out: ["a.mp4", "b.mp4", "c.mp4", "d.mp4", "e.mp4", "f.mp4"] })),
    "Left out, no longer in the catalogue: a.mp4, b.mp4, c.mp4, d.mp4 and 2 more.",
  );
});

test("ticking a box after a render says the video is not that yet", () => {
  const done = render({ state: "done", captions: true });
  assert.equal(optionsChanged(done, { captions: true, names: false }), false);
  assert.equal(optionsChanged(done, { captions: true, names: true }), true);
  assert.equal(optionsChanged(render(), { captions: true, names: false }), false);
});
