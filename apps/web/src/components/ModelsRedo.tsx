"use client";

// Redo transcripts with the model now chosen. Two steps, on purpose: "See
// what would be redone" asks the server for a report and changes nothing;
// "Redo them overnight" starts the run. The run waits for the overnight
// window, gives the transcription worker a few clips at a time, and leaves
// a clip's old transcript in place until its new one is saved.

import { useEffect, useState } from "react";

import { ApiError, api, type Library, type LocalModelsOverview, type SpeechRedoReport } from "@/lib/api";
import { clockText, type ModelsAct } from "@/lib/localModels";
import {
  redoActive,
  redoEstimate,
  redoJobLine,
  redoLeftAlone,
  redoSummary,
} from "@/lib/speechRedo";

export default function ModelsRedo({
  overview,
  act,
  busy,
}: {
  overview: LocalModelsOverview;
  act: ModelsAct;
  busy: boolean;
}) {
  const [libraries, setLibraries] = useState<Library[]>([]);
  const [libraryId, setLibraryId] = useState("");
  const [corrected, setCorrected] = useState(false);
  const [report, setReport] = useState<SpeechRedoReport | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [looking, setLooking] = useState(false);
  const job = overview.speech?.redo ?? null;
  const active = redoActive(job);

  useEffect(() => {
    let gone = false;
    api
      .libraries()
      .then((found) => {
        if (!gone) setLibraries(found);
      })
      .catch(() => {
        // The list only narrows the report; without it, every library is asked.
      });
    return () => {
      gone = true;
    };
  }, []);

  const ask = { library_id: libraryId || null, include_corrected: corrected };

  async function see() {
    setLooking(true);
    setProblem(null);
    try {
      setReport(await api.speechRedoReport(ask));
    } catch (err) {
      setReport(null);
      setProblem(err instanceof ApiError ? err.message : "The report could not be made.");
    } finally {
      setLooking(false);
    }
  }

  function start() {
    if (busy || active || !report || report.clips === 0) return;
    act(
      "speech",
      async () => {
        try {
          return await api.redoTranscripts({ ...ask, written_by: report.written_by });
        } catch (err) {
          if (!(err instanceof ApiError)) throw err;
          // The report on screen may no longer be what would be done.
          setReport(null);
          setProblem(err.message);
          return null;
        }
      },
      (started) => {
        if (!started) return null;
        setReport(null);
        return started.starts_at
          ? "The run starts with the overnight window."
          : "The run has started.";
      },
    );
  }

  function cancel() {
    if (busy || !job) return;
    act("speech", () => api.cancelModelJob(job.id), "The run was cancelled.");
  }

  const left = report ? redoLeftAlone(report) : [];
  const line = redoJobLine(job, overview.speech?.redo_result);

  return (
    <div className="card" style={{ marginTop: 12 }}>
      <h3 style={{ margin: 0 }}>Redo transcripts with this model</h3>
      <p style={{ margin: "8px 0 0" }}>
        Transcripts made by an older model stay as they are until they are redone. This makes
        them again overnight, with the settings above. Each old transcript is kept until its
        new one is saved.
      </p>
      <div className="models-sharing-fields">
        <label className="field">
          Library
          <select
            className="input"
            value={libraryId}
            disabled={active}
            onChange={(event) => {
              setLibraryId(event.target.value);
              setReport(null);
            }}
          >
            <option value="">Every library</option>
            {libraries.map((library) => (
              <option key={library.id} value={library.id}>
                {library.name}
              </option>
            ))}
          </select>
        </label>
        <label className="field" style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
          <input
            type="checkbox"
            checked={corrected}
            disabled={active}
            onChange={(event) => {
              setCorrected(event.target.checked);
              setReport(null);
            }}
          />
          Also redo transcripts corrected by hand (the corrections are lost)
        </label>
      </div>
      <div className="models-save">
        <button type="button" className="btn" disabled={looking || active} onClick={see}>
          {looking ? "Counting…" : "See what would be redone"}
        </button>
        {overview.can_manage && report && report.clips > 0 && !active && (
          <button type="button" className="btn btn-primary" disabled={busy} onClick={start}>
            Redo them overnight
          </button>
        )}
        {overview.can_manage && active && job?.can_cancel && (
          <button type="button" className="btn" disabled={busy} onClick={cancel}>
            Cancel the run
          </button>
        )}
      </div>
      {problem && (
        <p role="alert" style={{ margin: "12px 0 0", color: "var(--ember)" }}>
          {problem}
        </p>
      )}
      {report && (
        <div role="status" style={{ marginTop: 12 }}>
          <p style={{ margin: 0 }}>{redoSummary(report)}</p>
          {report.clips > 0 && (
            <>
              <p style={{ margin: "6px 0 0" }}>{redoEstimate(report)}</p>
              <p className="faint" style={{ margin: "6px 0 0", fontSize: "0.84rem" }}>
                {report.starts_at
                  ? `It would start at ${clockText(overview.settings.night_start)}, with the overnight window, and stop when the window ends; the next night carries on.`
                  : "It would start now."}{" "}
                {report.reason}
              </p>
            </>
          )}
          {left.length > 0 && (
            <p className="faint" style={{ margin: "6px 0 0", fontSize: "0.84rem" }}>
              Left alone: {left.join("; ")}.
            </p>
          )}
        </div>
      )}
      {line && (
        <p style={{ margin: "12px 0 0" }}>
          {active && <strong>Redoing: </strong>}
          {line}
        </p>
      )}
    </div>
  );
}
