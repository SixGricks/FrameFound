"use client";

// "Re-check faces" on the People page.
//
// Naming, confirming and merging teach a person's reference face. This card
// is how that reaches the faces already in the catalogue: the button works
// out what a pass would change and shows it, and nothing changes until the
// answer. The same pass runs by itself after a review session and overnight;
// those only make guesses and suggestions, which the review queue can undo.

import { useCallback, useEffect, useRef, useState } from "react";

import { api, type FaceRecheck } from "@/lib/api";
import {
  lastPassText,
  looksText,
  measureRows,
  otherPassText,
  peopleLines,
  progressText,
  recheckActive,
  recheckWaitsForAnswer,
  reportChangesAnything,
  reportLines,
  triggerText,
} from "@/lib/faceRecheck";

const POLL_MS = 2000;

export default function FaceRecheckCard({ onChanged }: { onChanged: () => void }) {
  const [state, setState] = useState<FaceRecheck | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const wasActive = useRef(false);

  const load = useCallback(async () => {
    try {
      const next = await api.faceRecheck();
      const nowActive = recheckActive(next.run);
      // A pass that has just finished changed the lists above.
      if (wasActive.current && !nowActive) onChanged();
      wasActive.current = nowActive;
      setState(next);
    } catch {
      // The page works without this card; the next poll tries again.
    }
  }, [onChanged]);

  useEffect(() => {
    load();
  }, [load]);

  const active = recheckActive(state?.run);
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(load, POLL_MS);
    return () => clearInterval(timer);
  }, [active, load]);

  async function act(what: () => Promise<unknown>) {
    setBusy(true);
    setNote(null);
    try {
      await what();
      await load();
    } catch (err) {
      setNote(err instanceof Error ? err.message : "That did not work");
    } finally {
      setBusy(false);
    }
  }

  async function setJoins(joins: boolean) {
    await act(() => api.updateFaceSettings({ recheck_joins_unreviewed: joins }));
  }

  if (!state || !state.enabled) return null;

  const run = state.run;
  const waiting = recheckWaitsForAnswer(run);
  const report = run?.report ?? null;
  const finished = run && run.state === "done" && report ? run : null;
  const rows = measureRows(state.measures, finished?.before ?? null);
  const learned = lastPassText(state.last_pass);
  const compared = otherPassText(state.last_pass, state.last_pass_other);

  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div
        style={{
          display: "flex",
          gap: 12,
          alignItems: "center",
          justifyContent: "space-between",
          flexWrap: "wrap",
        }}
      >
        <div>
          <strong>Keep people up to date</strong>
          <p className="faint" style={{ margin: "4px 0 0", fontSize: "0.86rem" }}>
            Takes what you have taught it (names, confirmations, merges) to the faces
            already in the catalogue. It reports first and changes nothing until you say so.
          </p>
        </div>
        <button
          className="btn btn-primary"
          disabled={busy || active}
          onClick={() => act(() => api.startFaceRecheck())}
        >
          Re-check faces
        </button>
      </div>

      {note && (
        <p role="alert" style={{ margin: "10px 0 0", color: "var(--ember)" }}>
          {note}
        </p>
      )}

      {run && active && (
        <p role="status" style={{ margin: "10px 0 0" }}>
          {progressText(run)}
        </p>
      )}

      {run && run.state === "failed" && (
        <p role="alert" style={{ margin: "10px 0 0", color: "var(--ember)" }}>
          {run.message || "The last re-check stopped without finishing."}
        </p>
      )}

      {run && waiting && report && (
        <div style={{ marginTop: 12 }}>
          {reportChangesAnything(report) ? (
            <>
              <strong>What a pass would change</strong>
              <ul style={{ margin: "6px 0", paddingLeft: 20 }}>
                {reportLines(report, "would").map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
              {report.people.length > 0 && (
                <p className="faint" style={{ margin: "6px 0", fontSize: "0.86rem" }}>
                  {peopleLines(report).join(" · ")}
                </p>
              )}
              <p className="faint" style={{ margin: "6px 0 10px", fontSize: "0.86rem" }}>
                Nothing is confirmed by this and nothing is deleted. Looked at{" "}
                {report.considered.toLocaleString("en-US")} faces that are nobody yet.
              </p>
              <button
                className="btn btn-primary"
                disabled={busy}
                onClick={() => act(() => api.applyFaceRecheck(run.id))}
              >
                Do it
              </button>
            </>
          ) : (
            <p style={{ margin: 0 }}>
              Nothing would change: every face that is nobody yet was compared (
              {report.considered.toLocaleString("en-US")}) and none matches better than it
              already did.
            </p>
          )}
        </div>
      )}

      {finished && report && (
        <div style={{ marginTop: 12 }}>
          <strong>The last pass, {triggerText(finished.trigger)}</strong>
          {reportLines(report, "did").length > 0 ? (
            <ul style={{ margin: "6px 0", paddingLeft: 20 }}>
              {reportLines(report, "did").map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          ) : (
            <p className="faint" style={{ margin: "6px 0", fontSize: "0.86rem" }}>
              It found nothing to change.
            </p>
          )}
        </div>
      )}

      {learned && <p style={{ margin: "10px 0 0" }}>{learned}</p>}
      {compared && (
        <p className="faint" style={{ margin: "4px 0 0", fontSize: "0.86rem" }}>
          {compared}
        </p>
      )}

      <table className="mono" style={{ marginTop: 12, fontSize: "0.84rem", borderSpacing: "0 2px" }}>
        <tbody>
          {rows.map((row) => (
            <tr key={row.label}>
              <td className="faint" style={{ paddingRight: 16 }}>
                {row.label}
              </td>
              <td style={{ paddingRight: 16 }}>{row.now}</td>
              <td className="faint">{row.before && `was ${row.before} before the last pass`}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <label className="field" data-layout="row" style={{ marginTop: 12 }}>
        <input
          type="checkbox"
          checked={state.joins_unreviewed}
          disabled={busy}
          onChange={(e) => setJoins(e.target.checked)}
        />
        <span>
          Let a strong match join a named person as an unreviewed guess
          <span className="faint">
            {" "}
            — off, everything a pass finds waits as a suggestion instead
          </span>
        </span>
      </label>

      <label className="field" data-layout="row" style={{ marginTop: 6 }}>
        <input
          type="checkbox"
          checked={state.looks_per_person}
          disabled={busy}
          onChange={(e) =>
            act(() => api.updateFaceSettings({ looks_per_person: e.target.checked }))
          }
        />
        <span>
          Compare a face to the nearest of a person&apos;s looks (an age, a beard, glasses)
          <span className="faint">
            {" "}
            — off, to the one average of all their confirmed faces. A trial
            {state.looks_per_person ? `: ${looksText(state.people_with_looks)}` : ""}.
          </span>
        </span>
      </label>
    </div>
  );
}
