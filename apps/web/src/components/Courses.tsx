"use client";

// Courses: named outlines on the map.
//
// Places are otherwise worked out by how close things were shot, so two
// courses side by side can run together and one large course can split.
// A course outline settles it: anything located inside is that place.
// Nothing is written on the pictures; removing an outline puts the map
// back as it was.

import { useEffect, useState } from "react";

import { api, type Course, type CoursePreview, type Place } from "@/lib/api";
import {
  candidates,
  courseLine,
  coursesSummary,
  draftFrom,
  previewText,
  startingRadius,
} from "@/lib/courses";
import { saveProblem } from "@/lib/librarySettings";

export default function Courses({
  places,
  onChanged,
}: {
  places: Place[];
  onChanged: () => void;
}) {
  const [courses, setCourses] = useState<Course[] | null>(null);
  const [name, setName] = useState("");
  const [shape, setShape] = useState<"circle" | "geojson">("circle");
  const [placeKey, setPlaceKey] = useState("");
  const [radiusKm, setRadiusKm] = useState(0.5);
  const [geojson, setGeojson] = useState("");
  const [preview, setPreview] = useState<CoursePreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState("");

  useEffect(() => {
    api
      .courses()
      .then(setCourses)
      .catch(() => setCourses(null));
  }, []);

  const around = candidates(places);
  const key = (place: Place) => `${place.lat},${place.lon}`;
  const place = around.find((p) => key(p) === placeKey) ?? null;
  const draft = draftFrom(name, shape, place, radiusKm, geojson);

  function edited() {
    setPreview(null);
    setNote("");
    setProblem("");
  }

  function pick(next: string) {
    edited();
    setPlaceKey(next);
    const chosen = around.find((p) => key(p) === next);
    if (chosen) {
      setRadiusKm(startingRadius(chosen));
      if (!name.trim()) setName(chosen.name);
    }
  }

  async function check() {
    if (!draft || busy) return;
    setBusy(true);
    setProblem("");
    try {
      setPreview(await api.previewCourse(draft));
    } catch (err) {
      setProblem(saveProblem(err, "That outline could not be read."));
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    if (!draft || !preview || busy) return;
    setBusy(true);
    setProblem("");
    try {
      const made = await api.addCourse(draft);
      setCourses(await api.courses());
      setNote(`Saved. ${made.name} is a course now.`);
      setName("");
      setPlaceKey("");
      setGeojson("");
      setPreview(null);
      onChanged();
    } catch (err) {
      setProblem(saveProblem(err, "That did not work; nothing was saved."));
    } finally {
      setBusy(false);
    }
  }

  async function remove(course: Course) {
    if (busy) return;
    setBusy(true);
    setNote("");
    setProblem("");
    try {
      await api.removeCourse(course.id);
      setCourses(await api.courses());
      setNote(`Removed the outline for ${course.name}. Its pictures are grouped by distance again.`);
      onChanged();
    } catch (err) {
      setProblem(saveProblem(err, "That did not work; nothing was removed."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="libsettings" style={{ marginBottom: 18 }}>
      <summary className="faint">{coursesSummary(courses)}</summary>

      <p className="faint" style={{ margin: "8px 0", fontSize: "0.86rem" }}>
        A course is a named outline on the map. Everything located inside it is shown as
        that one place, even when two courses sit side by side or one is spread wide.
        Nothing on the pictures changes, and removing an outline puts the map back.
      </p>

      {courses && courses.length > 0 && (
        <ul style={{ listStyle: "none", padding: 0, margin: "0 0 12px" }}>
          {courses.map((course) => (
            <li
              key={course.id}
              style={{ display: "flex", gap: 12, alignItems: "center", padding: "3px 0" }}
            >
              <span>{course.name}</span>
              <span className="faint mono">{courseLine(course)}</span>
              <button
                type="button"
                className="btn"
                disabled={busy}
                style={{ marginLeft: "auto" }}
                onClick={() => remove(course)}
              >
                Remove outline
              </button>
            </li>
          ))}
        </ul>
      )}

      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
        <select
          className="select"
          aria-label="How to give the outline"
          value={shape}
          onChange={(e) => {
            edited();
            setShape(e.target.value === "geojson" ? "geojson" : "circle");
          }}
        >
          <option value="circle">A circle round a place</option>
          <option value="geojson">An outline pasted as GeoJSON</option>
        </select>
        {shape === "circle" && (
          <>
            <select
              className="select"
              aria-label="The place at the centre"
              value={placeKey}
              onChange={(e) => pick(e.target.value)}
            >
              <option value="">Choose a place…</option>
              {around.map((p) => (
                <option key={key(p)} value={key(p)}>
                  {p.name} ({p.asset_count})
                </option>
              ))}
            </select>
            <label className="faint" style={{ display: "flex", gap: 6, alignItems: "center" }}>
              out to
              <input
                className="input"
                type="number"
                min={0.05}
                max={30}
                step={0.05}
                style={{ width: 84 }}
                value={radiusKm}
                onChange={(e) => {
                  edited();
                  setRadiusKm(Number(e.target.value));
                }}
              />
              km
            </label>
          </>
        )}
        <input
          className="input"
          aria-label="Course name"
          placeholder="Course name"
          maxLength={200}
          value={name}
          onChange={(e) => {
            edited();
            setName(e.target.value);
          }}
        />
      </div>

      {shape === "geojson" && (
        <textarea
          className="input"
          aria-label="GeoJSON outline"
          placeholder="Paste GeoJSON holding one polygon, as a mapping site exports it"
          rows={4}
          style={{ width: "100%", marginTop: 8, fontFamily: "var(--mono, monospace)" }}
          value={geojson}
          onChange={(e) => {
            edited();
            setGeojson(e.target.value);
          }}
        />
      )}

      <div style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 8, flexWrap: "wrap" }}>
        <button type="button" className="btn" disabled={!draft || busy} onClick={check}>
          See what is inside
        </button>
        <button
          type="button"
          className="btn btn-primary"
          disabled={!draft || !preview || busy}
          title={preview ? undefined : "Look at what is inside first"}
          onClick={save}
        >
          Save course
        </button>
        {preview && <span className="faint">{previewText(preview)}</span>}
      </div>

      {note && (
        <p className="faint" role="status" style={{ margin: "8px 0 0" }}>
          {note}
        </p>
      )}
      {problem && (
        <p role="alert" style={{ margin: "8px 0 0", color: "var(--ember)" }}>
          {problem}
        </p>
      )}
    </details>
  );
}
