"use client";

// A second search index. An installed search model makes a vector for
// every frame search covers, in the background, beside the built-in
// model's. Once it has every frame, search can be switched to read it,
// and switched back at once. "Try it on a sample" runs one search against
// any of them and reports the measured time and memory. The page says
// what a fill was estimated to take before it started and how far it is.

import { useCallback, useEffect, useState } from "react";

import {
  ApiError,
  api,
  mediaUrl,
  type LocalModelsOverview,
  type SearchIndexState,
  type SearchTry,
} from "@/lib/api";
import {
  SECOND_INDEX_NOTE,
  estimateText,
  fillActive,
  fillText,
  indexSentence,
  startable,
  tryText,
  tryable,
  unreadableText,
  usingText,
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
  const [words, setWords] = useState("");
  const [trying, setTrying] = useState(false);
  const [tried, setTried] = useState<(SearchTry | { name: string; problem: string })[]>([]);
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

  // One search, answered by the built-in model and by every index that has
  // vectors, one after the other: each is measured by itself.
  async function tryThem() {
    const asked = words.trim();
    if (!asked || trying || !state) return;
    setTrying(true);
    setTried([]);
    const targets: { id: string | null; name: string }[] = [
      { id: null, name: "The built-in model" },
      ...state.indexes.filter(tryable).map((index) => ({ id: index.id, name: index.name })),
    ];
    const answers: (SearchTry | { name: string; problem: string })[] = [];
    for (const target of targets) {
      try {
        answers.push(await api.trySearchIndex(target.id, asked));
      } catch (err) {
        answers.push({
          name: target.name,
          problem: err instanceof ApiError ? err.message : "It could not be tried.",
        });
      }
      setTried([...answers]);
    }
    setTrying(false);
  }

  const using = state ? usingText(state) : null;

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
      {using && (
        <p
          role={using.alert ? "alert" : "status"}
          style={{ margin: "12px 0 0", color: using.alert ? "var(--ember)" : undefined }}
        >
          <strong>{using.text}</strong>
        </p>
      )}
      {manage && state && !state.using_built_in && (
        <div className="models-save">
          <button
            type="button"
            className="btn"
            disabled={working}
            onClick={() =>
              void doing(() => api.useBuiltInSearch(), "Search could not be switched back.")
            }
          >
            Go back to the built-in model
          </button>
          <span className="models-save-note faint">
            At once. The index is kept and goes on taking new files.
          </span>
        </div>
      )}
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
            {index.in_use && (
              <p role="status" style={{ margin: "6px 0 0" }}>
                Search and “more like this” read this index.
              </p>
            )}
            {index.complete && !index.in_use && index.not_ready && (
              <p className="faint" style={{ margin: "6px 0 0", fontSize: "0.84rem" }}>
                Search cannot be switched to it yet: {index.not_ready}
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
                  !index.in_use &&
                  (!index.complete || index.state === "stopped" || index.not_ready) && (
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
                      {!index.complete
                        ? "Go on filling"
                        : index.state === "stopped"
                          ? "Take new files again"
                          : "Go on"}
                    </button>
                  </>
                )}
                {index.complete && !index.in_use && !index.not_ready && (
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={working}
                    onClick={() =>
                      void doing(
                        () => api.useSearchIndex(index.id),
                        "Search could not be switched to this index.",
                      )
                    }
                  >
                    Use this index for search
                  </button>
                )}
                {index.state === "filling" && index.complete && !busy && !index.in_use && (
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
      {manage && state && state.frames > 0 && (
        <div style={{ marginTop: 18 }}>
          <h4 style={{ margin: 0 }}>Try it on a sample</h4>
          <p className="faint" style={{ margin: "4px 0 0", fontSize: "0.84rem" }}>
            One search of your own, answered by the built-in model and by each index that has
            vectors, with the measured time and memory. Nothing is changed.
          </p>
          <form
            className="models-save"
            onSubmit={(event) => {
              event.preventDefault();
              void tryThem();
            }}
          >
            <input
              type="text"
              value={words}
              maxLength={200}
              placeholder="red barn at sunset"
              aria-label="What to search for"
              disabled={trying}
              onChange={(event) => setWords(event.target.value)}
              style={{ minWidth: 240 }}
            />
            <button type="submit" className="btn" disabled={trying || !words.trim()}>
              {trying ? "Trying…" : "Try it on a sample"}
            </button>
          </form>
          {tried.map((one) => (
            <div key={one.name} style={{ marginTop: 12 }}>
              <p style={{ margin: 0 }}>
                <strong>{one.name}</strong>
              </p>
              {"problem" in one ? (
                <p role="alert" style={{ margin: "4px 0 0", color: "var(--ember)" }}>
                  {one.problem}
                </p>
              ) : (
                <>
                  <p className="faint" style={{ margin: "4px 0 0", fontSize: "0.84rem" }}>
                    {tryText(one)}
                  </p>
                  {one.hits.length === 0 ? (
                    <p role="status" style={{ margin: "4px 0 0" }}>
                      Nothing was found.
                    </p>
                  ) : (
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 6 }}>
                      {one.hits.map((hit) => (
                        <a key={hit.asset_id} href={`/assets/${hit.asset_id}`} title={hit.filename}>
                          {/* eslint-disable-next-line @next/next/no-img-element */}
                          <img
                            src={mediaUrl(hit.asset_id, "thumbnail")}
                            alt={hit.filename}
                            loading="lazy"
                            style={{ width: 112, height: 72, objectFit: "cover", borderRadius: 4 }}
                          />
                        </a>
                      ))}
                    </div>
                  )}
                </>
              )}
            </div>
          ))}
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
