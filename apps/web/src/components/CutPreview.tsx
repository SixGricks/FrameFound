"use client";

// A version of a cut as one video to watch: rendered on the Mac from the
// search copies, with what is said and who says it burned in when asked.
//
// A preview to judge the cut by, not an export. The render runs in the
// worker; this reads how far it is every 3 s while one is under way and
// never while the tab is hidden.

import { useCallback, useEffect, useState } from "react";

import { api, type CutRender } from "@/lib/api";
import { leftOutLine, optionsChanged, renderButton, renderLine, underWay } from "@/lib/cutRender";
import { saveProblem } from "@/lib/librarySettings";

export default function CutPreview({ cutId, canAsk }: { cutId: string; canAsk: boolean }) {
  const [render, setRender] = useState<CutRender | null>(null);
  const [captions, setCaptions] = useState(false);
  const [names, setNames] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");

  const read = useCallback(async () => {
    try {
      setRender(await api.cutRender(cutId));
    } catch {
      // The next reading says it; a preview is not worth an alert.
    }
  }, [cutId]);

  useEffect(() => {
    setRender(null);
    setProblem("");
    let live = true;
    api
      .cutRender(cutId)
      .then((found) => {
        if (!live) return;
        setRender(found);
        if (found.state !== "none") {
          setCaptions(found.captions);
          setNames(found.names);
        }
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [cutId]);

  const waiting = underWay(render);
  useEffect(() => {
    if (!waiting) return;
    const timer = window.setInterval(() => {
      if (!document.hidden) void read();
    }, 3000);
    return () => window.clearInterval(timer);
  }, [waiting, read]);

  async function ask() {
    if (busy || waiting) return;
    setBusy(true);
    setProblem("");
    try {
      setRender(await api.askCutRender(cutId, { captions, names }));
    } catch (err) {
      setProblem(saveProblem(err, "The render could not be started."));
    } finally {
      setBusy(false);
    }
  }

  const leftOut = leftOutLine(render);
  const done = render?.state === "done" && render.url;

  return (
    <div className="card" style={{ margin: "12px 0" }}>
      <p style={{ margin: "0 0 8px" }}>
        <strong>Watch it.</strong>{" "}
        <span role="status">{renderLine(render)}</span>
      </p>
      {done && (
        // The key makes a new render load instead of the browser's old copy.
        <video
          key={render.finished_at ?? "preview"}
          controls
          preload="metadata"
          src={`${render.url}?at=${encodeURIComponent(render.finished_at ?? "")}`}
          style={{ width: "100%", maxWidth: 720, display: "block", margin: "0 0 8px", background: "#000" }}
        />
      )}
      {leftOut && (
        <p className="faint" style={{ margin: "0 0 8px", fontSize: "0.86rem" }}>
          {leftOut}
        </p>
      )}
      {canAsk && (
        <div style={{ display: "flex", gap: 14, alignItems: "center", flexWrap: "wrap" }}>
          <button type="button" className="btn" disabled={busy || waiting} onClick={ask}>
            {renderButton(render)}
          </button>
          <label>
            <input
              type="checkbox"
              checked={captions}
              disabled={waiting}
              onChange={(event) => setCaptions(event.target.checked)}
            />{" "}
            Captions
          </label>
          <label>
            <input
              type="checkbox"
              checked={names}
              disabled={waiting}
              onChange={(event) => setNames(event.target.checked)}
            />{" "}
            Name lines
          </label>
          {optionsChanged(render, { captions, names }) && (
            <span className="faint" style={{ fontSize: "0.86rem" }}>
              Render again to see the change.
            </span>
          )}
        </div>
      )}
      {problem && (
        <p role="alert" style={{ margin: "8px 0 0" }}>
          {problem}
        </p>
      )}
    </div>
  );
}
