"use client";

// The System page's Ingest times section: how long each stage took on a
// batch of files, which `framefound ops ingest_times` prints in a Terminal.
// It reads the record of jobs already run and starts nothing.

import { useEffect, useState } from "react";

import { api, type IngestTimes as Report, type Library } from "@/lib/api";
import { KIND_WORDS, clock, coverage, ingestQuery, realTime } from "@/lib/system";

export default function IngestTimes() {
  const [libraries, setLibraries] = useState<Library[]>([]);
  const [library, setLibrary] = useState("");
  const [day, setDay] = useState("");
  const [folder, setFolder] = useState("");
  const [slowest, setSlowest] = useState(false);
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    api
      .libraries()
      .then((found) => {
        if (!live) return;
        setLibraries(found);
        setLibrary((current) => current || found[0]?.name || "");
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, []);

  const measure = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      setReport(
        await api.ingestTimes(ingestQuery({ library, day, folder, slowest: slowest ? 3 : 0 })),
      );
    } catch (err) {
      setReport(null);
      setError(err instanceof Error ? err.message : "Request failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <div className="sectionhead">
        <h2>Ingest times</h2>
        <span className="faint">How long each stage took on a batch of files</span>
      </div>
      <form className="card" onSubmit={measure}>
        <div style={{ display: "flex", gap: 14, flexWrap: "wrap", alignItems: "end" }}>
          <label className="field" style={{ marginTop: 0 }}>
            Library
            <select
              className="select"
              value={library}
              onChange={(event) => setLibrary(event.target.value)}
            >
              {libraries.map((item) => (
                <option key={item.id} value={item.name}>
                  {item.name}
                </option>
              ))}
            </select>
          </label>
          <label className="field" style={{ marginTop: 0 }}>
            Shot on (optional)
            <input
              className="input"
              type="date"
              value={day}
              onChange={(event) => setDay(event.target.value)}
            />
          </label>
          <label className="field" style={{ marginTop: 0, flex: "1 1 220px" }}>
            Folder (optional)
            <input
              className="input"
              type="text"
              placeholder="Coatesville/2026/Interview"
              value={folder}
              onChange={(event) => setFolder(event.target.value)}
            />
          </label>
          <button type="submit" className="btn btn-primary" disabled={busy || !library}>
            {busy ? "Measuring…" : "Show times"}
          </button>
        </div>
        <label className="field" data-layout="row">
          <input
            type="checkbox"
            checked={slowest}
            onChange={(event) => setSlowest(event.target.checked)}
          />
          Name the three slowest files for each stage
        </label>
      </form>

      {error && (
        <p role="alert" style={{ color: "var(--ember)" }}>
          {error}
        </p>
      )}

      {report && <p style={{ margin: "14px 0 0" }}>{coverage(report)}</p>}

      {report?.kinds.map((kind) => (
        <div key={kind.kind} style={{ marginTop: 18 }}>
          <p className="eyebrow">
            {KIND_WORDS[kind.kind] ?? kind.kind} · {kind.files.toLocaleString("en-US")} files
            {kind.footage_s > 0 && ` · ${clock(kind.footage_s)} of footage`}
          </p>
          <div className="tablewrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Stage</th>
                  <th>Files</th>
                  <th>Median</th>
                  <th>95th percentile</th>
                  <th>Slowest</th>
                  <th>Total</th>
                  <th title="Footage length divided by time taken. Above 1 is faster than playing it.">
                    × real time
                  </th>
                  <th>Failed tries</th>
                </tr>
              </thead>
              <tbody>
                {kind.stages.map((stage) => (
                  <tr key={stage.stage}>
                    <td>
                      {stage.label}
                      {stage.slowest.map(([path, seconds]) => (
                        <div key={path} className="faint mono" style={{ fontSize: "0.72rem" }}>
                          {clock(seconds)} · {path}
                        </div>
                      ))}
                    </td>
                    <td className="mono">{stage.files}</td>
                    <td className="mono">{clock(stage.median_s)}</td>
                    <td className="mono">{clock(stage.p95_s)}</td>
                    <td className="mono">{clock(stage.max_s)}</td>
                    <td className="mono">{clock(stage.total_s)}</td>
                    <td className="mono">{realTime(stage)}</td>
                    <td className="mono">{stage.failed_attempts || ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {kind.to_done_median_s !== null && (
            <p className="faint" style={{ fontSize: "0.82rem" }}>
              Catalogued to last stage done: median {clock(kind.to_done_median_s)}, 95th
              percentile {clock(kind.to_done_p95_s)} (queue waits included).
            </p>
          )}
        </div>
      ))}

      {report && report.files > 0 && (
        <p className="faint" style={{ fontSize: "0.82rem" }}>
          Times are each file&apos;s newest successful run of a stage. Time spent reading the
          share and memory use are not recorded.
        </p>
      )}
    </>
  );
}
