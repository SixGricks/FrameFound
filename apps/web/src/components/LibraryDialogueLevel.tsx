"use client";

// A library's dialogue level: the loudness the speech in a built timeline
// (selects, a rough cut) is brought to, by a level on each dialogue clip.
// Nothing already built changes, and no file is touched: it is a number
// the next timeline is written with.

import { useState } from "react";

import { api, type Library } from "@/lib/api";
import {
  LOUDEST,
  QUIETEST,
  USUAL,
  boxOf,
  levelChanged,
  levelFrom,
  levelSummary,
  savedNote,
} from "@/lib/dialogueLevel";
import { saveProblem } from "@/lib/librarySettings";

export default function LibraryDialogueLevel({
  library,
  onSaved,
}: {
  library: Library;
  /** The library as the server now holds it, after a save. */
  onSaved: (updated: Library) => void;
}) {
  const [base, setBase] = useState(() => boxOf(library.dialogue_lufs));
  const [box, setBox] = useState(base);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState("");

  // The page hands the library over again after changes made elsewhere. A
  // box nobody typed in then shows what is stored now.
  const stored = boxOf(library.dialogue_lufs);
  if (stored !== base) {
    if (box === base) setBox(stored);
    setBase(stored);
  }
  // A server older than the setting sends no value: there is nothing to save to.
  if (library.dialogue_lufs === undefined) return null;
  const changed = levelChanged(library.dialogue_lufs, box);

  async function save() {
    if (busy) return;
    const read = levelFrom(box);
    setNote("");
    if ("problem" in read) {
      setProblem(read.problem);
      return;
    }
    setProblem("");
    setBusy(true);
    try {
      const updated = await api.updateLibrary(library.id, { dialogue_lufs: read.level });
      const kept = boxOf(updated.dialogue_lufs);
      setBase(kept);
      setBox(kept);
      onSaved(updated);
      setNote(savedNote(updated.dialogue_lufs));
    } catch (err) {
      setProblem(saveProblem(err, "That did not work; nothing was changed."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="libsettings">
      <summary className="faint">{levelSummary(library.dialogue_lufs)}</summary>

      <label className="field">
        Dialogue loudness (LUFS)
        <input
          className="input mono"
          inputMode="decimal"
          style={{ width: 120 }}
          value={box}
          placeholder={String(USUAL)}
          onChange={(event) => {
            setBox(event.target.value);
            setNote("");
            setProblem("");
          }}
        />
        <small className="faint">
          FrameFound measures how loud each spoken line is. When it builds selects or a rough
          cut, each clip that is mostly speech gets a clip level that brings it to this loudness
          ({QUIETEST} to {LOUDEST}), so bites from different days sit together. You can change
          any level in Premiere. Leave the box empty to turn this off.
        </small>
      </label>

      <div className="toolbar">
        <button className="btn btn-primary" disabled={busy || !changed} onClick={save}>
          {busy ? "Saving…" : "Save"}
        </button>
        {note && (
          <span className="faint" role="status">
            {note}
          </span>
        )}
      </div>
      {problem && (
        <p className="lib-looknote" role="alert" style={{ color: "var(--ember)" }}>
          {problem}
        </p>
      )}
    </details>
  );
}
