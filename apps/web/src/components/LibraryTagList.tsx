"use client";

// Which tags are suggested in a library.
//
// Tags are one list for the whole catalogue. A library can keep its own
// selection, so golf footage is not offered real-estate tags. The list
// limits suggestions only: tagging by hand, or saying yes to a suggestion,
// puts that tag on the library's list. Nothing already on a picture changes.

import { useState } from "react";

import { api, type Library, type LibraryTags } from "@/lib/api";
import {
  changed,
  leftWaitingText,
  tagListSummary,
  toSave,
  usedButOff,
  usedText,
} from "@/lib/libraryTags";
import { saveProblem } from "@/lib/librarySettings";

export default function LibraryTagList({ library }: { library: Library }) {
  const [state, setState] = useState<LibraryTags | null>(null);
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState("");

  function show(next: LibraryTags) {
    setState(next);
    setTicked(new Set(next.tags.filter((tag) => tag.listed).map((tag) => tag.id)));
  }

  async function load() {
    if (state || busy) return;
    setBusy(true);
    try {
      show(await api.libraryTags(library.id));
    } catch (err) {
      setProblem(saveProblem(err, "The tags could not be read."));
    } finally {
      setBusy(false);
    }
  }

  async function save(everyTag = false) {
    if (!state || busy) return;
    setBusy(true);
    setNote("");
    setProblem("");
    try {
      const next = await api.chooseLibraryTags(library.id, everyTag ? null : toSave(state, ticked));
      show(next);
      setNote(
        next.has_list
          ? "Saved. Only the ticked tags are suggested in this library from now on."
          : "Saved. Every tag is suggested in this library, new ones too.",
      );
    } catch (err) {
      setProblem(saveProblem(err, "That did not work; nothing was changed."));
    } finally {
      setBusy(false);
    }
  }

  function tick(id: string, on: boolean) {
    setNote("");
    setTicked((current) => {
      const next = new Set(current);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  }

  const dirty = state ? changed(state, ticked) : false;
  const waiting = state ? leftWaitingText(state, ticked) : "";
  const off = state ? usedButOff(state, ticked) : [];

  return (
    <details className="libsettings" onToggle={(event) => event.currentTarget.open && load()}>
      <summary className="faint">{tagListSummary(state)}</summary>

      <p className="faint" style={{ margin: "8px 0", fontSize: "0.86rem" }}>
        Untick the tags that have no place in this library and they stop being suggested
        here. You can still put any tag on anything by hand, and doing that ticks it here.
        Tags already on a picture are not touched.
      </p>

      {state && state.tags.length > 0 && (
        <>
          <div style={{ display: "flex", gap: 8, marginBottom: 8, flexWrap: "wrap" }}>
            <button
              type="button"
              className="btn"
              disabled={busy}
              onClick={() => setTicked(new Set(state.tags.map((tag) => tag.id)))}
            >
              Tick all
            </button>
            <button
              type="button"
              className="btn"
              disabled={busy}
              title="Keeps only the tags you have used in this library"
              onClick={() =>
                setTicked(new Set(state.tags.filter((tag) => tag.used_here > 0).map((tag) => tag.id)))
              }
            >
              Only the ones used here
            </button>
          </div>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fill, minmax(240px, 1fr))",
              gap: "4px 16px",
              maxHeight: 320,
              overflowY: "auto",
            }}
          >
            {state.tags.map((tag) => (
              <label key={tag.id} className="field" data-layout="row" style={{ margin: 0 }}>
                <input
                  type="checkbox"
                  checked={ticked.has(tag.id)}
                  disabled={busy}
                  onChange={(event) => tick(tag.id, event.target.checked)}
                />
                <span>
                  {tag.name}
                  {usedText(tag) && <span className="faint mono"> {usedText(tag)}</span>}
                </span>
              </label>
            ))}
          </div>
          {dirty && off.length > 0 && (
            <p className="faint" style={{ margin: "8px 0 0", fontSize: "0.86rem" }}>
              Already used in this library and about to be unticked: {off.slice(0, 8).join(", ")}
              {off.length > 8 ? ` and ${off.length - 8} more` : ""}.
            </p>
          )}
          {dirty && waiting && (
            <p className="faint" style={{ margin: "8px 0 0", fontSize: "0.86rem" }}>
              {waiting}
            </p>
          )}
          <div style={{ display: "flex", gap: 8, marginTop: 10, flexWrap: "wrap" }}>
            <button
              type="button"
              className="btn btn-primary"
              disabled={busy || !dirty || ticked.size === 0}
              onClick={() => save()}
            >
              Save
            </button>
            {state.has_list && (
              <button type="button" className="btn" disabled={busy} onClick={() => save(true)}>
                Go back to every tag
              </button>
            )}
          </div>
          {ticked.size === 0 && (
            <p className="faint" style={{ margin: "8px 0 0", fontSize: "0.86rem" }}>
              Tick at least one tag, or go back to every tag.
            </p>
          )}
        </>
      )}
      {state && state.tags.length === 0 && (
        <p className="faint" style={{ margin: 0 }}>
          There are no tags yet. Tag something first.
        </p>
      )}
      {note && (
        <p role="status" style={{ margin: "8px 0 0" }}>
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
