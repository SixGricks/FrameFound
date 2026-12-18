// Courses, in words. A course is a named outline on the map: anything
// located inside it is that place, however the clusters fall. The server
// keeps the outlines and decides what is inside; nothing here decides.

import type { Course, CourseDraft, CoursePreview, Place } from "./api";

function located(count: number): string {
  return count === 1 ? "1 located item" : `${count.toLocaleString("en-US")} located items`;
}

/** The closed section's one line. */
export function coursesSummary(courses: Course[] | null): string {
  if (!courses) return "Courses";
  if (courses.length === 0) return "Courses: none drawn yet";
  return courses.length === 1 ? "Courses: 1" : `Courses: ${courses.length.toLocaleString("en-US")}`;
}

/** Beside a course in the list. */
export function courseLine(course: Course): string {
  return course.asset_count === 0 ? "nothing inside yet" : `${located(course.asset_count)} inside`;
}

/** What the form would send, or null while it is not ready to send. */
export function draftFrom(
  name: string,
  shape: "circle" | "geojson",
  place: Place | null,
  radiusKm: number,
  geojson: string,
): CourseDraft | null {
  const named = name.trim();
  if (!named) return null;
  if (shape === "geojson") {
    return geojson.trim() ? { name: named, geojson } : null;
  }
  if (!place || !(radiusKm > 0)) return null;
  return { name: named, lat: place.lat, lon: place.lon, radius_km: radiusKm };
}

/** A starting radius for a circle round a place: a little past its edge,
 *  never smaller than a green, rounded so the box reads as a number. */
export function startingRadius(place: Place): number {
  const km = Math.min(Math.max(place.radius_km * 1.25, 0.3), 30);
  return Math.round(km * 20) / 20;
}

/** What saving would do, said before it is done. */
export function previewText(preview: CoursePreview): string {
  if (preview.asset_count === 0) {
    return "Nothing located is inside this outline yet. It can still be saved for footage to come.";
  }
  const base = `${located(preview.asset_count)} would be gathered under this name.`;
  if (preview.in_another_course === 0) return base;
  const stay =
    preview.in_another_course === 1
      ? "1 of them is inside another course already and stays there."
      : `${preview.in_another_course.toLocaleString("en-US")} of them are inside another course already and stay there.`;
  return `${base} ${stay}`;
}

/** The places a circle can be drawn round: the ones that are not a course. */
export function candidates(places: Place[]): Place[] {
  return places.filter((place) => !place.course_id);
}
