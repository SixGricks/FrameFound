"use client";

// A finished Premiere timeline, recorded in cut history so its shots
// count as used.
//
// The browser reads the file's text and the server says what it would
// record: which clips it found in the library and which it would leave
// out. Nothing is recorded until Record is pressed, and the footage is
// never opened.

import { useState } from "react";
import Link from "next/link";

import { api, type CutImport as Reading, type Library } from "@/lib/api";
import { looksLikeTimeline, readingLine, recordedLine, unmatchedLine, whyNotRecord } from "@/lib/cutImport";
import { saveProblem } from "@/lib/librarySettings";

type Chosen = { name: string; text: string; when: string | null };

export default function CutImport({ onRecorded }: { onRecorded: () => void }) {
  const [libraries, setLibraries] = useState<Library[] | null>(null);
  const [libraryId, setLibraryId] = useState("");
  const [chosen, setChosen] = useState<Chosen | null>(null);
  const [title, setTitle] = useState("");
  const [reading, setReading] = useState<Reading | null>(null);
  const [done, setDone] = useState<{ id: string; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  // A new file input after each recording, so the same file can be chosen again.
  const [round, setRound] = useState(0);

  async function open() {
    if (libraries) return;
    try {
      const found = await api.libraries();
      setLibraries(found);
      const first = found[0];
      if (first) setLibraryId((current) => current || first.id);
    } catch (err) {
      setProblem(saveProblem(err, "The libraries could not be listed."));
    }
  }

  async function look(file: Chosen | null, library: string, called: string) {
    setReading(null);
    setDone(null);
    setProblem("");
    if (!file || !library) return;
    setBusy(true);
    try {
      setReading(
        await api.importCut({
          library_id: library,
          xml: file.text,
          filename: file.name,
          title: called,
          cut_on: file.when,
          record: false,
        }),
      );
    } catch (err) {
      setProblem(saveProblem(err, "The timeline could not be read."));
    } finally {
      setBusy(false);
    }
  }

  async function choose(file: File | undefined) {
    setChosen(null);
    setReading(null);
    setDone(null);
    setProblem("");
    if (!file) return;
    const why = looksLikeTimeline(file.name, file.size);
    if (why) {
      setProblem(why);
      return;
    }
    const next = {
      name: file.name,
      text: await file.text(),
      when: file.lastModified ? new Date(file.lastModified).toISOString() : null,
    };
    setChosen(next);
    await look(next, libraryId, title);
  }

  async function record() {
    if (!chosen || !reading || busy) return;
    setBusy(true);
    setProblem("");
    try {
      const kept = await api.importCut({
        library_id: libraryId,
        xml: chosen.text,
        filename: chosen.name,
        title,
        cut_on: chosen.when,
        record: true,
      });
      if (kept.recorded_id) setDone({ id: kept.recorded_id, text: recordedLine(kept) });
      setReading(null);
      setChosen(null);
      setRound((count) => count + 1);
      onRecorded();
    } catch (err) {
      setProblem(saveProblem(err, "The timeline could not be recorded."));
    } finally {
      setBusy(false);
    }
  }

  const whyNot = whyNotRecord(reading);
  const leftOut = reading ? unmatchedLine(reading) : "";

  return (
    <details className="libsettings" style={{ marginTop: 18 }} onToggle={(event) => event.currentTarget.open && void open()}>
      <summary className="faint">Record a finished Premiere timeline</summary>

      <p className="faint" style={{ margin: "8px 0", fontSize: "0.86rem" }}>
        For a cut that was made or finished in Premiere. Export the sequence there (File, Export,
        Final Cut Pro XML) and choose the file here. Its clips are found in the library by file
        name and the cut is added to this list, so its shots count as used. The footage is not
        opened and nothing on the share changes.
      </p>

      <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap", margin: "0 0 8px" }}>
        <label>
          Library{" "}
          <select
            value={libraryId}
            disabled={busy || !libraries}
            onChange={(event) => {
              setLibraryId(event.target.value);
              void look(chosen, event.target.value, title);
            }}
          >
            {(libraries ?? []).map((library) => (
              <option key={library.id} value={library.id}>
                {library.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Timeline{" "}
          <input
            key={round}
            type="file"
            accept=".xml,text/xml,application/xml"
            disabled={busy}
            onChange={(event) => void choose(event.target.files?.[0])}
          />
        </label>
        <label>
          Title{" "}
          <input
            type="text"
            value={title}
            maxLength={300}
            placeholder={reading?.title ?? "the sequence's name"}
            disabled={busy}
            onChange={(event) => setTitle(event.target.value)}
            onBlur={() => chosen && void look(chosen, libraryId, title)}
          />
        </label>
      </div>

      {reading && (
        <div role="status" style={{ margin: "0 0 8px" }}>
          <p style={{ margin: "0 0 4px" }}>{readingLine(reading)}</p>
          {leftOut && (
            <p className="faint" style={{ margin: "0 0 4px", fontSize: "0.86rem" }}>
              {leftOut}
            </p>
          )}
          {reading.already_id && (
            <p style={{ margin: "0 0 4px" }}>
              This timeline is already in cut history: <Link href={`/cuts/${reading.already_id}`}>open it</Link>.
            </p>
          )}
        </div>
      )}

      <button type="button" className="btn btn-primary" disabled={busy || whyNot !== null} title={whyNot ?? undefined} onClick={() => void record()}>
        {busy ? "Reading…" : "Record in cut history"}
      </button>

      {done && (
        <p role="status" style={{ margin: "8px 0 0" }}>
          {done.text} <Link href={`/cuts/${done.id}`}>Open it</Link>.
        </p>
      )}
      {problem && (
        <p role="alert" style={{ margin: "8px 0 0" }}>
          {problem}
        </p>
      )}
    </details>
  );
}
