"use client";

// A second search index. An installed search model makes a vector for
// every frame search covers, in the background, beside the ones search
// reads. Search is not changed: switching to a complete index is a later
// release. The page says what it was estimated to take before it started
// and how far it is.

import { useCallback, useEffect, useState } from "react";

import { ApiError, api, type LocalModelsOverview, type SearchIndexState } from "@/lib/api";
import {
  SECOND_INDEX_NOTE,
  estimateText,
  fillActive,
  fillText,
  indexSentence,
  startable,
  unreadableText,
  whenLabel,
} from "@/lib/searchIndex";

const EVERY_MS = 5000;

type When = "now" | "tonight";

export default function ModelsSearchIndex({ overview }: { overview: LocalModelsOverview }) {
  const [state, setState] = useState<SearchIndexState | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const [modelId, setModelId] = useState("");
  const [when, setWhen] = useState<When>("tonight");
  const manage = overview.can_manage;
  const active = (state?.indexes ?? []).some(fillActive);
  const choices = startable(state);
  const chosen = choices.find((model) => model.id === modelId) ?? choices[0] ?? null;

  const load = useCallback(async () => {
    try {
      setState(await api.searchIndexes());
    } catch (err) {
      setProblem(err instanceof ApiError ? err.message : "The second index could not be read.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // While an index is being filled, ask again every few seconds.
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => void load(), EVERY_MS);
    return () => clearInterval(timer);
  }, [active, load]);

  async function doing(what: () => Promise<SearchIndexState>, otherwise: string) {
    if (working) return;
    setWorking(true);
    setProblem(null);
    try {
      setState(await what());
    } catch (err) {
      setProblem(err instanceof ApiError ? err.message : otherwise);
      await load();
    } finally {
      setWorking(false);
    }
  }

  const whenChoice = (
    <label>
      <span>When</span>
      <select value={when} disabled={working} onChange={(event) => setWhen(event.target.value as When)}>
        <option value="tonight">{whenLabel("tonight", state?.tonight ?? null)}</option>
        <option value="now">{whenLabel("now", null)}</option>
      </select>
    </label>
  );

  return (
    <div className="card">
      <h3 style={{ margin: 0 }}>A second search index</h3>
      <p style={{ margin: "8px 0 0" }}>
        To move search to a newer model, that model first prepares every frame search covers,
        in the background, beside the vectors search uses now. It can be stopped and gone on
        with, and new files are added as they arrive.
      </p>
      <p className="faint" style={{ margin: "6px 0 0", fontSize: "0.84rem" }}>
        {SECOND_INDEX_NOTE}
      </p>
      {state?.problem && (
        <p role="status" style={{ margin: "12px 0 0" }}>
          {state.problem}
        </p>
      )}
      {state?.indexes.map((index) => {
        const said = fillText(index);
        const unreadable = unreadableText(index);
        const busy = fillActive(index);
        return (
          <div key={index.id} style={{ marginTop: 14 }}>
            <p style={{ margin: 0 }}>
              <strong>{index.name}</strong>
            </p>
            <p role="status" style={{ margin: "4px 0 0" }}>
              {indexSentence(index)}
            </p>
            {index.frames > 0 && !index.complete && (
              <progress
                max={index.frames}
                value={index.made + index.unreadable}
                style={{ width: "100%", maxWidth: 480, marginTop: 6 }}
              />
            )}
            <p className="faint" style={{ margin: "4px 0 0", fontSize: "0.84rem" }}>
              {estimateText(index)}
              {unreadable ? ` ${unreadable}` : ""}
            </p>
            {!index.model_installed && (
              <p role="status" style={{ margin: "4px 0 0" }}>
                The model that fills this index has been removed. What was made is kept; add the
                same build again under Add a model to go on.
              </p>
            )}
            {said && (
              <p
                role={said.alert ? "alert" : "status"}
                style={{ margin: "6px 0 0", color: said.alert ? "var(--ember)" : undefined }}
              >
                {said.text}
              </p>
            )}
            {manage && (
              <div className="models-save">
                {index.state === "filling" && (busy || !index.complete) && (
                  <button
                    type="button"
                    className="btn"
                    disabled={working}
                    onClick={() =>
                      void doing(
                        () => api.stopSearchIndex(index.id),
                        "The index could not be stopped.",
                      )
                    }
                  >
                    Stop filling
                  </button>
                )}
                {!busy &&
                  index.model_installed &&
                  (!index.complete || index.state === "stopped") && (
                  <>
                    <div className="models-sharing-fields">{whenChoice}</div>
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={working}
                      onClick={() =>
                        void doing(
                          () => api.resumeSearchIndex(index.id, when),
                          "The index could not be gone on with.",
                        )
                      }
                    >
                      {index.complete ? "Take new files again" : "Go on filling"}
                    </button>
                  </>
                )}
                {index.state === "filling" && index.complete && !busy && (
                  <button
                    type="button"
                    className="btn"
                    disabled={working}
                    onClick={() =>
                      void doing(
                        () => api.stopSearchIndex(index.id),
                        "The index could not be stopped.",
                      )
                    }
                  >
                    Stop adding new files
                  </button>
                )}
              </div>
            )}
          </div>
        );
      })}
      {manage && state && !state.problem && choices.length > 0 && (
        <div style={{ marginTop: 16 }}>
          <div className="models-sharing-fields">
            <label>
              <span>Model</span>
              <select
                value={chosen?.id ?? ""}
                disabled={working}
                onChange={(event) => setModelId(event.target.value)}
              >
                {choices.map((model) => (
                  <option key={model.id} value={model.id}>
                    {model.name}
                  </option>
                ))}
              </select>
            </label>
            {whenChoice}
          </div>
          {chosen?.left_out && (
            <p className="faint" style={{ margin: "6px 0 0", fontSize: "0.84rem" }}>
              It cannot run at the moment: {chosen.left_out} A fill started now waits until it can.
            </p>
          )}
          <div className="models-save">
            <button
              type="button"
              className="btn btn-primary"
              disabled={working || !chosen}
              onClick={() =>
                chosen &&
                void doing(
                  () => api.startSearchIndex(chosen.id, when),
                  "The index could not be started.",
                )
              }
            >
              Start a second index
            </button>
            <span className="models-save-note faint">
              {state.frames.toLocaleString("en-US")} frames. Run Compare them first: the estimate
              of the time and size comes from its measurement of this model.
            </span>
          </div>
        </div>
      )}
      {problem && (
        <p role="alert" style={{ margin: "12px 0 0", color: "var(--ember)" }}>
          {problem}
        </p>
      )}
    </div>
  );
}
