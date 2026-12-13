"use client";

// Compare speech-to-text engines on the clips whose transcripts were
// corrected by hand. "See what would be compared" changes nothing; "Compare
// them" starts a job that listens to each clip with each engine in turn and
// writes nothing to the catalogue. The table stays until the next run.

import { useState } from "react";

import {
  ApiError,
  api,
  type LocalModelsOverview,
  type SpeechCompareHeard,
  type SpeechComparePreview,
} from "@/lib/api";
import type { ModelsAct } from "@/lib/localModels";
import {
  COMPARE_CAVEAT,
  asMarkdown,
  clipText,
  compareActive,
  memoryText,
  missesText,
  previewText,
  ranked,
  rateText,
  speedText,
} from "@/lib/speechCompare";
import { modelText } from "@/lib/speechRedo";

export default function ModelsSpeechCompare({
  overview,
  act,
  busy,
}: {
  overview: LocalModelsOverview;
  act: ModelsAct;
  busy: boolean;
}) {
  const [preview, setPreview] = useState<SpeechComparePreview | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [looking, setLooking] = useState(false);
  const [copied, setCopied] = useState(false);
  // What each engine wrote, asked for only when somebody wants to read it.
  const [heard, setHeard] = useState<SpeechCompareHeard[] | null>(null);
  const job = overview.speech?.compare ?? null;
  const result = overview.speech?.compare_result ?? null;
  const active = compareActive(job);
  const rows = ranked(result);

  async function see() {
    setLooking(true);
    setProblem(null);
    try {
      setPreview(await api.speechComparePreview());
    } catch (err) {
      setPreview(null);
      setProblem(
        err instanceof ApiError
          ? err.message
          : "The clips could not be listed.",
      );
    } finally {
      setLooking(false);
    }
  }

  function start() {
    if (busy || active) return;
    act(
      "speech",
      async () => {
        try {
          return await api.compareSpeech();
        } catch (err) {
          if (!(err instanceof ApiError)) throw err;
          setProblem(err.message);
          return null;
        }
      },
      (started) => {
        if (!started) return null;
        setPreview(null);
        return "The comparison has started. It listens to one clip at a time.";
      },
    );
  }

  function cancel() {
    if (busy || !job) return;
    act(
      "speech",
      () => api.cancelModelJob(job.id),
      "The comparison was cancelled.",
    );
  }

  async function readHeard() {
    setProblem(null);
    try {
      setHeard(await api.speechCompareHeard());
    } catch (err) {
      setProblem(
        err instanceof ApiError
          ? err.message
          : "What the engines wrote could not be read.",
      );
    }
  }

  async function copy() {
    if (!result) return;
    try {
      await navigator.clipboard.writeText(asMarkdown(result));
      setCopied(true);
    } catch {
      setProblem(
        "The table could not be copied; select it and copy it by hand.",
      );
    }
  }

  return (
    <div className="card" style={{ marginTop: 12 }}>
      <h3 style={{ margin: 0 }}>Compare on your corrected clips</h3>
      <p style={{ margin: "8px 0 0" }}>
        Each engine this Mac can run listens to the newest clips whose
        transcripts you corrected by hand, and is scored against your words: how
        many it got wrong, how fast it was and how much memory it held. Nothing
        in the catalogue is changed.
      </p>
      <div className="models-save">
        <button
          type="button"
          className="btn"
          disabled={looking || active}
          onClick={see}
        >
          {looking ? "Looking…" : "See what would be compared"}
        </button>
        {overview.can_manage && preview && !preview.problem && !active && (
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy}
            onClick={start}
          >
            Compare them
          </button>
        )}
        {overview.can_manage && active && job?.can_cancel && (
          <button
            type="button"
            className="btn"
            disabled={busy}
            onClick={cancel}
          >
            Cancel the comparison
          </button>
        )}
      </div>
      {problem && (
        <p role="alert" style={{ margin: "12px 0 0", color: "var(--ember)" }}>
          {problem}
        </p>
      )}
      {preview && (
        <div role="status" style={{ marginTop: 12 }}>
          <p style={{ margin: 0 }}>{previewText(preview)}</p>
          {preview.clips.length > 0 && (
            <ul
              className="faint"
              style={{
                margin: "6px 0 0",
                paddingLeft: 18,
                fontSize: "0.84rem",
              }}
            >
              {preview.clips.map((clip) => (
                <li key={clip.asset_id}>{clipText(clip, modelText(clip.written_by))}</li>
              ))}
              {preview.engines
                .filter((engine) => engine.left_out)
                .map((engine) => (
                  <li key={engine.name}>
                    {engine.name} would be left out: {engine.left_out}
                  </li>
                ))}
            </ul>
          )}
        </div>
      )}
      {active && job && (
        <p style={{ margin: "12px 0 0" }}>
          <strong>Comparing: </strong>
          {job.message || "waiting for its turn"}
          {job.total > 0 ? ` (${job.done} of ${job.total})` : ""}
        </p>
      )}
      {!active && job?.state === "failed" && (
        <p role="alert" style={{ margin: "12px 0 0", color: "var(--ember)" }}>
          The last comparison stopped: {job.message}
        </p>
      )}
      {!active && rows.length > 0 && result && (
        <div style={{ marginTop: 12 }}>
          <div style={{ overflowX: "auto" }}>
            <table className="table">
              <thead>
                <tr>
                  <th>Engine</th>
                  <th>Words wrong</th>
                  <th>Speed</th>
                  <th>Peak memory</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((engine) => (
                  <tr key={engine.name}>
                    <td>
                      {engine.name}
                      {!engine.left_out && missesText(engine) && (
                        <div className="faint" style={{ fontSize: "0.84rem" }}>
                          {missesText(engine)}
                        </div>
                      )}
                    </td>
                    {engine.left_out ? (
                      <td colSpan={3} className="faint">
                        Not run: {engine.left_out}
                      </td>
                    ) : (
                      <>
                        <td>
                          {rateText(engine.rate)}
                          <span className="faint">
                            {" "}
                            ({engine.errors ?? 0} of{" "}
                            {(engine.words ?? 0).toLocaleString("en-US")})
                          </span>
                        </td>
                        <td>{speedText(engine.speed)}</td>
                        <td>{memoryText(engine)}</td>
                      </>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p
            className="faint"
            style={{ margin: "8px 0 0", fontSize: "0.84rem" }}
          >
            On {(result.clips ?? []).map((clip) => clip.filename).join(", ")}.{" "}
            {COMPARE_CAVEAT}
          </p>
          <div className="models-save">
            <button type="button" className="btn" onClick={copy}>
              {copied ? "Copied" : "Copy the table"}
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => (heard ? setHeard(null) : readHeard())}
            >
              {heard ? "Hide what each engine wrote" : "Read what each engine wrote"}
            </button>
          </div>
          {heard && heard.length === 0 && (
            <p className="faint" style={{ margin: "8px 0 0", fontSize: "0.84rem" }}>
              This comparison was made before the words were kept. Run it again to
              read them.
            </p>
          )}
          {heard?.map((clip) => (
            <details key={clip.asset_id} style={{ marginTop: 10 }}>
              <summary>{clip.filename}</summary>
              <p style={{ margin: "8px 0 0", fontSize: "0.88rem" }}>
                <strong>Your words: </strong>
                {clip.reference}
              </p>
              {clip.engines.map((engine) => (
                <p key={engine.name} style={{ margin: "8px 0 0", fontSize: "0.88rem" }}>
                  <strong>{modelText(engine.name)}: </strong>
                  {engine.heard || "(nothing)"}
                </p>
              ))}
            </details>
          ))}
        </div>
      )}
    </div>
  );
}
