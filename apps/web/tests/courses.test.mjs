// Run with `npm test` (Node's own test runner; nothing to install).
//
// Courses: the form sends nothing until it has a name and a shape, the
// preview says what saving would gather before anything is saved, and a
// place that is already a course is not offered as the centre of another.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  candidates,
  courseLine,
  coursesSummary,
  draftFrom,
  previewText,
  startingRadius,
} from "../src/lib/courses.ts";

const place = (over = {}) => ({
  name: "Jacobs",
  named_from: "folder",
  course_id: null,
  lat: 40.1,
  lon: -76.2,
  radius_km: 0.4,
  asset_count: 12,
  inferred_count: 0,
  first_captured_at: null,
  last_captured_at: null,
  cover_asset_id: null,
  ...over,
});

test("the closed section counts the courses", () => {
  assert.equal(coursesSummary(null), "Courses");
  assert.equal(coursesSummary([]), "Courses: none drawn yet");
  assert.equal(coursesSummary([{ id: "a" }]), "Courses: 1");
  assert.equal(coursesSummary([{ id: "a" }, { id: "b" }]), "Courses: 2");
});

test("a course says how much is inside it", () => {
  assert.equal(courseLine({ asset_count: 0 }), "nothing inside yet");
  assert.equal(courseLine({ asset_count: 1 }), "1 located item inside");
  assert.equal(courseLine({ asset_count: 1200 }), "1,200 located items inside");
});

test("nothing is sent without a name", () => {
  assert.equal(draftFrom("  ", "circle", place(), 0.5, ""), null);
});

test("a circle needs a place and a radius", () => {
  assert.equal(draftFrom("Jacobs", "circle", null, 0.5, ""), null);
  assert.equal(draftFrom("Jacobs", "circle", place(), 0, ""), null);
  assert.deepEqual(draftFrom(" Jacobs ", "circle", place(), 0.5, ""), {
    name: "Jacobs",
    lat: 40.1,
    lon: -76.2,
    radius_km: 0.5,
  });
});

test("an outline needs the pasted text, and sends it as it was pasted", () => {
  assert.equal(draftFrom("Jacobs", "geojson", null, 0.5, "  "), null);
  assert.deepEqual(draftFrom("Jacobs", "geojson", null, 0.5, '{"type":"Polygon"}'), {
    name: "Jacobs",
    geojson: '{"type":"Polygon"}',
  });
});

test("the starting circle is a little past the place's edge, never tiny", () => {
  assert.equal(startingRadius(place({ radius_km: 0.4 })), 0.5);
  assert.equal(startingRadius(place({ radius_km: 0.01 })), 0.3);
  assert.equal(startingRadius(place({ radius_km: 100 })), 30);
});

test("the preview says what saving would gather", () => {
  assert.match(previewText({ asset_count: 0, in_another_course: 0, points: 32 }), /Nothing located/);
  assert.equal(
    previewText({ asset_count: 14, in_another_course: 0, points: 32 }),
    "14 located items would be gathered under this name.",
  );
  assert.match(
    previewText({ asset_count: 14, in_another_course: 1, points: 32 }),
    /1 of them is inside another course already and stays there\.$/,
  );
  assert.match(
    previewText({ asset_count: 14, in_another_course: 3, points: 32 }),
    /3 of them are inside another course already and stay there\.$/,
  );
});

test("a place that is a course already is not offered again", () => {
  const list = [place(), place({ name: "Columbia", course_id: "c1", named_from: "course" })];
  assert.deepEqual(
    candidates(list).map((p) => p.name),
    ["Jacobs"],
  );
});
