"use client";

// Choose a Drive folder by clicking down to it, instead of pasting a link.
//
// It lists only what the service account can see: the shared drives it is a
// member of and the folders shared with it one by one, then the folders
// inside whichever is opened. Names only; nothing is read from the files.

import { useCallback, useEffect, useRef, useState } from "react";

import { api, type GdriveFolder } from "@/lib/api";
import { backTo, crumbTrail, emptyLine, type Crumb } from "@/lib/driveSetup";

export default function DriveFolderBrowser({
  onChoose,
  onClose,
  chooseLabel = "Use this folder",
}: {
  onChoose: (folder: Crumb) => void;
  onClose: () => void;
  chooseLabel?: string;
}) {
  const [crumbs, setCrumbs] = useState<Crumb[]>([]);
  const [folders, setFolders] = useState<GdriveFolder[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const reading = useRef(0);

  const here = crumbs[crumbs.length - 1] ?? null;

  const load = useCallback(async (parent: string | null) => {
    const ticket = ++reading.current;
    setFolders(null);
    setProblem(null);
    try {
      const found = await api.gdriveBrowse(parent);
      // A slower answer for a folder already left must not land here.
      if (ticket === reading.current) setFolders(found.folders);
    } catch (err) {
      if (ticket !== reading.current) return;
      setFolders([]);
      setProblem(err instanceof Error ? err.message : "Could not read Drive");
    }
  }, []);

  useEffect(() => {
    void load(here?.id ?? null);
  }, [here?.id, load]);

  return (
    <div className="card drive-browser" role="group" aria-label="Choose a Drive folder">
      <nav className="drive-browser-trail" aria-label="Where you are in Drive">
        {crumbTrail(crumbs).map((crumb, index, all) =>
          index === all.length - 1 ? (
            <strong key={crumb.id || "top"} aria-current="location">
              {crumb.name}
            </strong>
          ) : (
            <span key={crumb.id || "top"}>
              <button className="linklike" onClick={() => setCrumbs(backTo(crumbs, crumb.id))}>
                {crumb.name}
              </button>
              {" / "}
            </span>
          ),
        )}
      </nav>

      {folders === null && <p className="faint">Reading Drive…</p>}
      {problem && (
        <p role="alert" style={{ color: "var(--ember)" }}>
          {problem}
        </p>
      )}
      {folders !== null && !problem && folders.length === 0 && (
        <p className="faint">{emptyLine(!here)}</p>
      )}
      {folders !== null && folders.length > 0 && (
        <ul className="drive-browser-list">
          {folders.map((folder) => (
            <li key={folder.id}>
              <button
                className="linklike"
                onClick={() => setCrumbs([...crumbs, { id: folder.id, name: folder.name }])}
              >
                {folder.name || "(no name)"}
              </button>
              {folder.kind === "drive" && <span className="faint"> shared drive</span>}
            </li>
          ))}
        </ul>
      )}

      <div className="toolbar" style={{ marginTop: 8 }}>
        <button
          className="btn btn-primary"
          disabled={!here}
          onClick={() => here && onChoose(here)}
          title={here ? undefined : "Open a folder first"}
        >
          {here ? `${chooseLabel}: ${here.name}` : chooseLabel}
        </button>
        <button className="btn" onClick={() => void load(here?.id ?? null)}>
          Refresh
        </button>
        <button className="btn" onClick={onClose}>
          Close
        </button>
      </div>
    </div>
  );
}
