"use client";

// The System page's Update section: what `framefound update` does, from a
// button. The update restarts the server this page talks to, so for a few
// minutes every request fails; that is said as "restarting", not as an error.

import { useCallback, useEffect, useRef, useState } from "react";

import { api, type UpdateReport } from "@/lib/api";
import { relativeTime } from "@/lib/format";
import { UPDATE_QUESTION, moreChanges, runLine, standingLine, updateBlocked } from "@/lib/system";

const WHILE_RUNNING_MS = 4000;
const AT_REST_MS = 30000;

export default function SystemUpdate() {
  const [report, setReport] = useState<UpdateReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"check" | "start" | null>(null);
  // An update was running when the server last answered, and it has stopped
  // answering: it is being restarted.
  const [restarting, setRestarting] = useState(false);
  const wasRunning = useRef(false);

  const running = report?.run.state === "running" || restarting;

  const look = useCallback(async () => {
    if (document.hidden) return;
    try {
      const next = await api.updateStanding();
      wasRunning.current = next.run.state === "running";
      setReport(next);
      setRestarting(false);
      setError(null);
    } catch (err) {
      if (wasRunning.current) setRestarting(true);
      else setError(err instanceof Error ? err.message : "Request failed");
    }
  }, []);

  useEffect(() => {
    look();
    const timer = setInterval(look, running ? WHILE_RUNNING_MS : AT_REST_MS);
    return () => clearInterval(timer);
  }, [look, running]);

  const act = async (what: "check" | "start") => {
    if (what === "start" && !window.confirm(UPDATE_QUESTION)) return;
    setBusy(what);
    setError(null);
    try {
      const next = what === "check" ? await api.checkForUpdate() : await api.startUpdate();
      wasRunning.current = next.run.state === "running";
      setReport(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Request failed");
    } finally {
      setBusy(null);
    }
  };

  if (!report) {
    return error ? <div className="empty">{error}</div> : null;
  }
  const { standing, run } = report;
  const blocked = updateBlocked(report);
  const ran = runLine(report, restarting);
  const more = moreChanges(report);

  return (
    <div className="card" style={{ marginTop: 16 }}>
      <p className="eyebrow">FrameFound update</p>
      <p style={{ margin: "10px 0 0" }}>
        {standingLine(report)}{" "}
        {standing.can_update && (
          <span className="faint mono" style={{ fontSize: "0.78rem" }}>
            v{standing.version} · {standing.commit}
            {standing.checked_at && ` · checked ${relativeTime(standing.checked_at)}`}
          </span>
        )}
      </p>

      {standing.check_failed && (
        <p role="alert" style={{ color: "var(--ember)", margin: "10px 0 0" }}>
          {standing.check_failed}
        </p>
      )}

      {standing.changes.length > 0 && (
        <ul className="faint" style={{ margin: "10px 0 0", paddingLeft: 18, fontSize: "0.84rem" }}>
          {standing.changes.map((change, index) => (
            <li key={`${index}:${change}`}>{change}</li>
          ))}
          {more && <li>{more}</li>}
        </ul>
      )}

      {standing.can_update && report.may_update && (
        <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginTop: 14 }}>
          <button
            type="button"
            className="btn"
            disabled={busy !== null || running}
            onClick={() => act("check")}
          >
            {busy === "check" ? "Checking…" : "Check for updates"}
          </button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy !== null || blocked !== ""}
            onClick={() => act("start")}
          >
            {busy === "start" || running ? "Updating…" : "Update"}
          </button>
        </div>
      )}
      {standing.can_update && blocked && !running && (
        <p className="faint" style={{ fontSize: "0.82rem", margin: "10px 0 0" }}>
          {blocked}
        </p>
      )}

      {error && (
        <p role="alert" style={{ color: "var(--ember)", margin: "12px 0 0" }}>
          {error}
        </p>
      )}

      {ran && (
        <p role="status" style={{ margin: "14px 0 0" }}>
          {ran}
        </p>
      )}
      {run.log && (run.state === "running" || run.state === "failed" || run.state === "stopped") && (
        <pre
          className="mono"
          style={{
            margin: "10px 0 0",
            padding: 12,
            maxHeight: 260,
            overflow: "auto",
            whiteSpace: "pre-wrap",
            fontSize: "0.74rem",
            border: "1px solid var(--line)",
            borderRadius: 9,
          }}
        >
          {run.log}
        </pre>
      )}
    </div>
  );
}
