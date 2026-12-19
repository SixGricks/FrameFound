"use client";

// Google Drive: a guided setup for the service account.
//
// FrameFound talks to Drive as a service account, a robot Google account.
// The operator creates it in Google Cloud, chooses its key file here (sealed
// at rest like every other key), and adds its address to the shared drive
// once. It can only ever see what it was invited to, and removing it from
// the drive shuts the door. The steps are numbered, each links to where it
// is done, and "Test connection" says which step is still missing.

import { useEffect, useRef, useState } from "react";

import DriveFolderBrowser from "@/components/DriveFolderBrowser";
import { api, type GdriveSettings, type GdriveTest } from "@/lib/api";
import {
  KEY_BLOCKED_NOTE,
  SETUP_STEPS,
  addFolderLine,
  keyFileProblem,
  namesLine,
  stepToFix,
} from "@/lib/driveSetup";

export default function GdriveCard() {
  const [settings, setSettings] = useState<GdriveSettings | null>(null);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [folders, setFolders] = useState<string | null>(null);
  const [tested, setTested] = useState<GdriveTest | null>(null);
  const [testing, setTesting] = useState(false);
  const [copied, setCopied] = useState(false);
  const [browsing, setBrowsing] = useState(false);
  const [showSteps, setShowSteps] = useState<boolean | null>(null);
  const chooser = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    api.gdriveSettings().then(setSettings).catch(() => setSettings(null));
  }, []);

  async function test() {
    setTesting(true);
    setTested(null);
    try {
      setTested(await api.gdriveTest());
    } catch (err) {
      setTested({
        state: "failed",
        ok: false,
        message: err instanceof Error ? err.message : "The test could not run",
        client_email: "",
        shared_drives: 0,
        shared_folders: 0,
        names: [],
      });
    } finally {
      setTesting(false);
    }
  }

  async function save(patch: {
    service_account_json?: string;
    enabled?: boolean;
    training_folders?: string[];
  }): Promise<boolean> {
    setBusy(true);
    setMessage(null);
    try {
      const updated = await api.updateGdriveSettings(patch);
      setSettings(updated);
      setDraft("");
      setMessage(
        patch.service_account_json === ""
          ? "Service account removed."
          : patch.service_account_json
            ? "Saved. The key is sealed and will not be shown again. You can delete the file from Downloads."
            : "Saved.",
      );
      return true;
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Could not save");
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function saveKey(text: string) {
    const problem = keyFileProblem(text);
    if (problem) {
      setMessage(problem);
      return;
    }
    setTested(null);
    // A new key is tried at once, so a mistake shows now and not later on
    // the Drive page.
    if (await save({ service_account_json: text })) await test();
  }

  async function chooseFile(file: File | undefined) {
    if (!file) return;
    try {
      await saveKey((await file.text()).trim());
    } catch {
      setMessage("That file could not be read.");
    } finally {
      if (chooser.current) chooser.current.value = "";
    }
  }

  async function copyEmail() {
    if (!settings) return;
    try {
      await navigator.clipboard.writeText(settings.client_email);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setMessage("Could not copy. Select the address and copy it by hand.");
    }
  }

  if (!settings) return null;

  const fix = tested ? stepToFix(tested.state) : null;
  // Open until it is set up; afterwards one click away, or opened by a
  // failed test so the step to fix is in view.
  const stepsOpen = showSteps ?? (!settings.configured || fix !== null);
  const found = tested ? tested.shared_drives + tested.shared_folders : 0;

  return (
    <>
      <div className="sectionhead">
        <h2>Google Drive</h2>
        <span className="faint mono">
          {settings.configured
            ? settings.enabled
              ? "service account saved"
              : "switched off"
            : "not set up"}
        </span>
      </div>
      <div className="card">
        <p className="faint" style={{ marginTop: 0 }}>
          Lets the Drive page sort listing folders (classify, rename in place, undo) and
          collects finished photos as training pairs. FrameFound connects as a service
          account: it sees only the shared drives and folders you add it to.
        </p>

        <details
          open={stepsOpen}
          onToggle={(e) => setShowSteps((e.target as HTMLDetailsElement).open)}
        >
          <summary>
            {settings.configured ? "Setup steps" : "Set it up: six steps, about ten minutes"}
          </summary>
          <ol className="drive-steps">
            {SETUP_STEPS.map((step, index) => (
              <li key={step.title} data-fix={fix === index + 1 ? "true" : undefined}>
                <strong>{step.title}.</strong>{" "}
                {step.href && (
                  <a href={step.href} target="_blank" rel="noreferrer">
                    {step.linkText} (opens Google Cloud)
                  </a>
                )}
                <span className="faint">{step.detail}</span>
                {index === 3 && <span className="faint">{KEY_BLOCKED_NOTE}</span>}
              </li>
            ))}
          </ol>
        </details>

        <div className="toolbar" style={{ marginTop: 8 }}>
          <input
            ref={chooser}
            type="file"
            accept=".json,application/json"
            hidden
            onChange={(e) => void chooseFile(e.target.files?.[0])}
            aria-label="Service account key file"
          />
          <button
            className={settings.configured ? "btn" : "btn btn-primary"}
            disabled={busy}
            onClick={() => chooser.current?.click()}
          >
            {settings.configured ? "Choose a new key file…" : "Choose the key file…"}
          </button>
          {settings.configured && (
            <button
              className="btn btn-primary"
              disabled={busy || testing}
              onClick={() => void test()}
            >
              {testing ? "Testing…" : "Test connection"}
            </button>
          )}
          {settings.configured && (
            <button
              className="btn"
              disabled={busy}
              onClick={() => save({ enabled: !settings.enabled })}
            >
              {settings.enabled ? "Disable" : "Enable"}
            </button>
          )}
          {settings.configured && (
            <button
              className="btn"
              disabled={busy}
              onClick={() => {
                setTested(null);
                void save({ service_account_json: "" });
              }}
            >
              Remove
            </button>
          )}
        </div>

        <details style={{ marginTop: 8 }}>
          <summary className="faint">Paste the key instead</summary>
          <textarea
            className="input"
            style={{ width: "100%", minHeight: 96, fontFamily: "var(--font-mono)" }}
            placeholder="Paste the whole contents of the JSON key file"
            value={draft}
            disabled={busy}
            onChange={(e) => setDraft(e.target.value)}
            aria-label="Service account JSON key"
          />
          <button
            className="btn"
            style={{ marginTop: 6 }}
            disabled={busy || !draft.trim()}
            onClick={() => void saveKey(draft.trim())}
          >
            Save pasted key
          </button>
        </details>

        {settings.configured && (
          <p style={{ marginBottom: 0 }}>
            Add this address to the shared drive:{" "}
            <strong className="mono" style={{ userSelect: "all" }}>
              {settings.client_email}
            </strong>{" "}
            <button className="btn" onClick={() => void copyEmail()}>
              {copied ? "Copied" : "Copy"}
            </button>
          </p>
        )}

        <div aria-live="polite">
          {message && <p className="faint">{message}</p>}
          {tested && (
            <div className="drive-test" data-ok={tested.ok ? "true" : "false"}>
              <strong>{tested.ok ? "Working." : "Not working yet."}</strong> {tested.message}
              {tested.ok && tested.names.length > 0 && (
                <span className="faint"> It sees: {namesLine(tested.names, found)}.</span>
              )}
              {fix !== null && <span className="faint"> See step {fix} above.</span>}
            </div>
          )}
        </div>

        {settings.configured && (
          <>
            <p className="faint" style={{ marginBottom: 4 }}>
              <strong>Training pairs.</strong> Drive folders whose shoot subfolders hold
              finished photos (MLS, Edited, Fotello Edited), such as the Intel Auctions / 2026
              folder. Each night FrameFound pairs those finals with their originals on the NAS,
              read-only, to learn your editing look. One link or id per line, or choose from
              Drive.
            </p>
            <textarea
              className="input"
              style={{ width: "100%", minHeight: 60, fontFamily: "var(--font-mono)" }}
              value={folders ?? settings.training_folder_ids.join("\n")}
              disabled={busy}
              onChange={(e) => setFolders(e.target.value)}
              aria-label="Drive folders to collect training pairs from"
            />
            <div className="toolbar" style={{ marginTop: 6 }}>
              <button
                className="btn"
                disabled={busy || folders === null}
                onClick={async () => {
                  const saved = await save({
                    training_folders: (folders ?? "")
                      .split("\n")
                      .map((f) => f.trim())
                      .filter(Boolean),
                  });
                  if (saved) setFolders(null);
                }}
              >
                Save training folders
              </button>
              <button
                className="btn"
                disabled={busy || browsing || !settings.enabled}
                onClick={() => setBrowsing(true)}
              >
                Choose from Drive…
              </button>
            </div>
            {browsing && (
              <DriveFolderBrowser
                chooseLabel="Add this folder"
                onClose={() => setBrowsing(false)}
                onChoose={(folder) => {
                  setFolders((now) =>
                    addFolderLine(now ?? settings.training_folder_ids.join("\n"), folder.id),
                  );
                  setBrowsing(false);
                  setMessage(`Added ${folder.name}. Press Save training folders to keep it.`);
                }}
              />
            )}
          </>
        )}
      </div>
    </>
  );
}
