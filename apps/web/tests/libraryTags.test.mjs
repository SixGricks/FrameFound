// Run with `npm test` (Node's own test runner; nothing to install).
//
// A library's tag list: the closed section says how many tags are
// suggested there, "every tag" stays "every tag" when nothing was
// unticked, and unticking says what it leaves waiting.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  changed,
  leftWaitingText,
  tagListSummary,
  toSave,
  usedButOff,
  usedText,
} from "../src/lib/libraryTags.ts";

const tag = (id, listed, used_here = 0, waiting_here = 0) => ({
  id,
  name: id.toUpperCase(),
  listed,
  used_here,
  waiting_here,
});

test("the closed section says how many tags are suggested here", () => {
  assert.equal(tagListSummary(null), "Tags suggested here");
  assert.equal(tagListSummary({ has_list: false, tags: [] }), "Tags suggested here: there are no tags yet");
  assert.equal(
    tagListSummary({ has_list: false, tags: [tag("a", true), tag("b", true)] }),
    "Tags suggested here: every tag (2)",
  );
  assert.equal(
    tagListSummary({ has_list: true, tags: [tag("a", true), tag("b", false)] }),
    "Tags suggested here: 1 of 2 tags",
  );
});

test("a tag says how much it is used in this library", () => {
  assert.equal(usedText(tag("a", true)), "");
  assert.equal(usedText(tag("a", true, 1200, 3)), "on 1,200 here · 3 waiting");
  assert.equal(usedText(tag("a", true, 0, 3)), "3 waiting");
});

test("every tag stays every tag, and a choice is saved as the ticked ones", () => {
  const none = { has_list: false, tags: [tag("a", true), tag("b", true)] };
  assert.equal(toSave(none, new Set(["a", "b"])), null);
  assert.deepEqual(toSave(none, new Set(["a"])), ["a"]);
  const some = { has_list: true, tags: [tag("a", true), tag("b", false)] };
  assert.deepEqual(toSave(some, new Set(["a", "b"])), ["a", "b"]);
  assert.equal(changed(some, new Set(["a"])), false);
  assert.equal(changed(some, new Set(["a", "b"])), true);
});

test("unticking says what stays waiting and what was used here", () => {
  const state = { has_list: false, tags: [tag("a", true, 5, 2), tag("b", true, 0, 1), tag("c", true)] };
  assert.equal(leftWaitingText(state, new Set(["a", "b", "c"])), "");
  assert.equal(
    leftWaitingText(state, new Set(["a", "c"])),
    "1 suggestion of a tag you are taking off is already waiting. It stays in the review queue for you to answer.",
  );
  assert.match(leftWaitingText(state, new Set(["c"])), /^3 suggestions of tags you are taking off/);
  assert.deepEqual(usedButOff(state, new Set(["b", "c"])), ["A"]);
});
