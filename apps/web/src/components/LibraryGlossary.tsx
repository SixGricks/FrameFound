"use client";

// A library's glossary: the names its people say, and the wrong spellings
// speech recognition has written for them. New transcripts are made with
// it. The transcripts a library already has are changed only from here (or
// `framefound ops glossary`), and only after a report of what would change.

import { useState } from "react";

import { api, type GlossaryFixes, type Library } from "@/lib/api";
import {
  countRows,
  entriesFrom,
  fixesLine,
  glossaryChanged,
  glossarySummary,
  linesOf,
  withSuggestions,
} from "@/lib/glossary";
import { saveProblem } from "@/lib/librarySettings";

export default function LibraryGlossary({
  library,
  onSaved,
}: {
  library: Library;
  /** The library as the server now holds it, after a save. */
  onSaved: (updated: Library) => void;
}) {
  // What the box was made from, and what is in it.
  const [base, setBase] = useState(() => linesOf(library.glossary));
  const [text, setText] = useState(base);
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState("");
  const [fixes, setFixes] = useState<GlossaryFixes | null>(null);

  // The page hands the library over again after changes made elsewhere. A
  // box nobody typed in then shows what is stored now.
  const stored = linesOf(library.glossary);
  if (stored !== base) {
    if (text === base) setText(stored);
    setBase(stored);
  }
  const changed = glossaryChanged(library.glossary, text);

  async function run(what: string, work: () => Promise<void>) {
    if (busy) return;
    setBusy(what);
    setNote("");
    setProblem("");
    try {
      await work();
    } catch (err) {
      setProblem(saveProblem(err, "That did not work; nothing was changed."));
    } finally {
      setBusy("");
    }
  }

  const save = () =>
    run("save", async () => {
      const updated = await api.updateLibrary(library.id, { glossary: entriesFrom(text) });
      const kept = linesOf(updated.glossary);
      setBase(kept);
      setText(kept);
      setFixes(null);
      onSaved(updated);
      setNote("Saved. New transcripts will use these names.");
    });

  const suggest = () =>
    run("suggest", async () => {
      const found = await api.glossarySuggestions(library.id);
      const next = withSuggestions(text, found);
      setText(next.text);
      setNote(
        next.added === 0
          ? "No more names were found for this library."
          : `Added ${next.added} found ${next.added === 1 ? "name" : "names"} to the box. ` +
              "Check them, then Save.",
      );
    });

  const check = (apply: boolean) =>
    run(apply ? "apply" : "check", async () => {
      setFixes(await api.glossaryFixes(library.id, apply));
    });

  return (
    <details className="libsettings">
      <summary className="faint">{glossarySummary(library.glossary)}</summary>

      <label className="field">
        Names, one per line
        <textarea
          className="input mono"
          rows={10}
          wrap="off"
          spellCheck={false}
          style={{ width: "100%" }}
          value={text}
          placeholder={"George E. Ley Company = George Eli Company\nMallick = Malik, Mallik\nLey = Lee | say: Lay\nGELCO"}
          onChange={(event) => {
            setText(event.target.value);
            setNote("");
          }}
        />
        <small className="faint">
          Write a name the way it should be spelled. After an = you can list wrong spellings it
          has been heard as, with commas between them. Speech recognition is given the names
          before it listens, and the wrong spellings are replaced in what it writes. After a |
          you can write say: and how the name sounds, for a script the Speaker reads aloud; it
          changes nothing in a transcript.
        </small>
      </label>

      <div className="toolbar">
        <button className="btn btn-primary" disabled={Boolean(busy) || !changed} onClick={save}>
          {busy === "save" ? "Saving…" : "Save"}
        </button>
        <button className="btn" disabled={Boolean(busy)} onClick={suggest}>
          {busy === "suggest" ? "Looking…" : "Add found names"}
        </button>
        <button
          className="btn"
          disabled={Boolean(busy) || changed || !library.glossary?.length}
          title={changed ? "Save the glossary first" : undefined}
          onClick={() => check(false)}
        >
          {busy === "check" ? "Checking…" : "Check existing transcripts"}
        </button>
        {note && (
          <span className="faint" role="status">
            {note}
          </span>
        )}
      </div>

      {fixes && (
        <div className="card" style={{ marginTop: 12 }}>
          <p role="status">{fixesLine(fixes)}</p>
          {fixes.lines > 0 && (
            <>
              <table className="table">
                <tbody>
                  {countRows(fixes).map(([pair, count]) => (
                    <tr key={pair}>
                      <td className="mono">{pair}</td>
                      <td style={{ textAlign: "right" }}>{count.toLocaleString("en-US")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {fixes.examples.map((line, index) => (
                <p key={index} className="faint" style={{ margin: "6px 0" }}>
                  <del>{line.before}</del>
                  <br />
                  {line.after}
                </p>
              ))}
              {!fixes.applied && (
                <div className="toolbar">
                  <button
                    className="btn btn-primary"
                    disabled={Boolean(busy)}
                    onClick={() => check(true)}
                  >
                    {busy === "apply" ? "Changing…" : "Change these transcripts"}
                  </button>
                </div>
              )}
            </>
          )}
        </div>
      )}
      {problem && (
        <p className="lib-looknote" role="alert" style={{ color: "var(--ember)" }}>
          {problem}
        </p>
      )}
    </details>
  );
}
