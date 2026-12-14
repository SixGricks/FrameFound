"use client";

// Compare search models on this catalogue. Visual search rests on one model
// that puts pictures and words in the same space; this measures the model in
// use and every installed search model on the same pictures and the same
// searches (your approved tags, the Looker's captions). It writes nothing to
// the catalogue and search goes on using the model it used. The table stays
// until the next run.

import { useCallback, useEffect, useState } from "react";

import { ApiError, api, type LocalModelsOverview, type SearchCompare } from "@/lib/api";
import {
  SEARCH_COMPARE_CAVEAT,
  foundText,
  indexText,
  rankedSearch,
  searchMarkdown,
  searchMemoryText,
  searchModelName,
  searchPreviewText,
  thousandText,
} from "@/lib/searchCompare";
import { compareActive } from "@/lib/speechCompare";

const EVERY_MS = 4000;

export default function ModelsSearchCompare({ overview }: { overview: LocalModelsOverview }) {
  const [state, setState] = useState<SearchCompare | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const [copied, setCopied] = useState(false);
  const job = state?.job ?? null;
  const active = compareActive(job);
  const result = state?.result ?? null;
  const rows = rankedSearch(result);

  const load = useCallback(async () => {
    try {
      setState(await api.searchCompare());
    } catch (err) {
      setProblem(err instanceof ApiError ? err.message : "The comparison could not be read.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // While a comparison waits or runs, ask again every few seconds.
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => void load(), EVERY_MS);
    return () => clearInterval(timer);
  }, [active, load]);

  async function start() {
    if (working || active) return;
    setWorking(true);
    setProblem(null);
    try {
      await api.compareSearch();
      await load();
    } catch (err) {
      setProblem(err instanceof ApiError ? err.message : "The comparison could not be started.");
    } finally {
      setWorking(false);
    }
  }

  async function cancel() {
    if (working || !job) return;
    setWorking(true);
    try {
      await api.cancelModelJob(job.id);
      await load();
    } catch (err) {
      setProblem(err instanceof ApiError ? err.message : "The comparison could not be cancelled.");
    } finally {
      setWorking(false);
    }
  }

  async function copy() {
    if (!result) return;
    try {
      await navigator.clipboard.writeText(searchMarkdown(result));
      setCopied(true);
    } catch {
      setProblem("The table could not be copied; select it and copy it by hand.");
    }
  }

  return (
    <div className="card">
      <h3 style={{ margin: 0 }}>Compare search models on your catalogue</h3>
      <p style={{ margin: "8px 0 0" }}>
        Searching by what a picture shows rests on one model. The model in use and every
        search model you have added prepare the same sample of your pictures and are searched
        for your approved tags and the Looker&rsquo;s captions: how many of the right files
        come back, how long a thousand pictures take, and how large the index would be. Nothing
        in the catalogue is changed, and search goes on using the model it uses now.
      </p>
      <p className="faint" style={{ margin: "6px 0 0", fontSize: "0.84rem" }}>
        A search model is added under Add a model (an ONNX build, for example of SigLIP 2) and
        ONNX Runtime is installed under Software; it downloads nothing.
      </p>
      {state && (
        <div role="status" style={{ marginTop: 12 }}>
          <p style={{ margin: 0 }}>{searchPreviewText(state)}</p>
          {state.models.some((model) => model.left_out) && (
            <ul className="faint" style={{ margin: "6px 0 0", paddingLeft: 18, fontSize: "0.84rem" }}>
              {state.models
                .filter((model) => model.left_out)
                .map((model) => (
                  <li key={model.name}>
                    {model.name} would be left out: {model.left_out}
                  </li>
                ))}
            </ul>
          )}
        </div>
      )}
      {overview.can_manage && state && (
        <div className="models-save">
          {!active && !state.problem && (
            <button type="button" className="btn btn-primary" disabled={working} onClick={start}>
              Compare them
            </button>
          )}
          {active && job?.can_cancel && (
            <button type="button" className="btn" disabled={working} onClick={cancel}>
              Cancel the comparison
            </button>
          )}
        </div>
      )}
      {problem && (
        <p role="alert" style={{ margin: "12px 0 0", color: "var(--ember)" }}>
          {problem}
        </p>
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
                  <th>Model</th>
                  <th>Typed tags (first 10 / 20)</th>
                  <th>Other tags</th>
                  <th>Captions</th>
                  <th>1,000 pictures</th>
                  <th>Memory</th>
                  <th>Index</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((model) =>
                  model.left_out ? (
                    <tr key={model.name}>
                      <td>{model.name}</td>
                      <td colSpan={6}>Not run: {model.left_out}</td>
                    </tr>
                  ) : (
                    <tr key={model.name}>
                      <td>{searchModelName(model)}</td>
                      <td>
                        {foundText(model.found?.typed_tags, 10)} /{" "}
                        {foundText(model.found?.typed_tags, 20)}
                      </td>
                      <td>
                        {foundText(model.found?.other_tags, 10)} /{" "}
                        {foundText(model.found?.other_tags, 20)}
                      </td>
                      <td>
                        {foundText(model.found?.captions, 10)} /{" "}
                        {foundText(model.found?.captions, 20)}
                      </td>
                      <td>{thousandText(model.per_thousand_seconds)}</td>
                      <td>{searchMemoryText(model.memory_gb)}</td>
                      <td>{indexText(model.index_bytes)}</td>
                    </tr>
                  ),
                )}
              </tbody>
            </table>
          </div>
          <p className="faint" style={{ margin: "8px 0 0", fontSize: "0.84rem" }}>
            {result.pictures.toLocaleString("en-US")} pictures; {result.typed_tags} typed tags,{" "}
            {result.other_tags} other tags and {result.captions} captions searched for.{" "}
            {SEARCH_COMPARE_CAVEAT}
          </p>
          <div className="models-save">
            <button type="button" className="btn" onClick={copy}>
              {copied ? "Copied" : "Copy the table"}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
