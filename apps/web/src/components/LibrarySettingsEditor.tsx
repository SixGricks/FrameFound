"use client";

// A library's time zone, the folders new footage lands in, and the folder
// built timelines are written to.
//
// All three were settings nobody could reach. On 2026-12-10 a Canon's clips
// were stored five hours early, because a camera writes the time on its own
// clock and the catalogue read it as UTC: the zone is what puts that right.
// The same day 142 files copied into To Sort from another computer sat
// unseen until someone pressed Scan now, twice: the hot folders are what the
// scanner now lists every few minutes. And a timeline Claude builds is
// written to the share instead of sent back whole: the output folder says
// where.
//
// The server decides what is a zone and what is a folder inside the library.
// When it refuses, its reason is shown here as it wrote it.

import { useId, useMemo, useState } from "react";

import { api, type Library } from "@/lib/api";
import {
  DEFAULT_HOT_FOLDER,
  DEFAULT_OUTPUT_FOLDER,
  fixTimesCommand,
  followStored,
  formOf,
  hotFoldersFrom,
  outputFolderProblem,
  ruleLines,
  saveProblem,
  settingsPatch,
  zoneNames,
  type SettingsDraft,
  type SettingsForm,
} from "@/lib/librarySettings";

export default function LibrarySettingsEditor({
  library,
  onSaved,
}: {
  library: Library;
  /** The library as the server now holds it, after a save. */
  onSaved: (updated: Library) => void;
}) {
  const [open, setOpen] = useState(false);
  // The boxes, and the stored values they were made from.
  const [held, setHeld] = useState<SettingsForm>(() => formOf(library));
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  // The server's reason for refusing a save, until the next try.
  const [problem, setProblem] = useState("");
  const zonesId = useId();
  // Four hundred names: listed only once the form is open.
  const zones = useMemo(() => (open ? zoneNames() : []), [open]);

  // The page hands the library over again after each change made beside
  // this form, and it can carry a setting changed somewhere else. Boxes
  // nobody typed in then show what is stored now, and a change is counted
  // against what the boxes were made from: counted against the library as
  // it is now, a zone set elsewhere read as one cleared here, and the next
  // save cleared it (lib/librarySettings.ts, followStored). Set while
  // drawing, so no frame shows the old boxes.
  const form = followStored(held, library);
  if (form !== held) setHeld(form);
  const draft = form.draft;

  const patch = settingsPatch(form.base, form.draft);
  const changed = Object.keys(patch).length > 0;
  // Said beside the box before anything is sent; the server refuses the
  // same folder in the same words.
  const outputProblem = outputFolderProblem(form.draft.output);
  const rules = ruleLines(library.capture_time_rules);

  function edit(change: Partial<SettingsDraft>) {
    setHeld((current) => ({ ...current, draft: { ...current.draft, ...change } }));
    setNote("");
  }

  async function save() {
    if (!changed || busy || outputProblem) return;
    setBusy(true);
    setNote("");
    setProblem("");
    try {
      const updated = await api.updateLibrary(library.id, patch);
      // The boxes again from what was stored: the server tidies a folder
      // (`To Sort/` is kept as `To Sort`), and the boxes show what it kept.
      setHeld(formOf(updated));
      onSaved(updated);
      setNote("Saved.");
    } catch (err) {
      setProblem(saveProblem(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details
      className="libsettings"
      open={open}
      onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}
    >
      <summary className="faint">
        Time zone and folders ({library.time_zone || "no time zone set"})
      </summary>

      <label className="field">
        <span>Time zone</span>
        <input
          className="input mono"
          list={zonesId}
          value={draft.zone}
          maxLength={64}
          placeholder="America/New_York"
          autoCapitalize="off"
          autoCorrect="off"
          spellCheck={false}
          onChange={(e) => edit({ zone: e.target.value })}
        />
        <small className="faint">
          Where the cameras&apos; clocks are set, as an IANA name such as America/New_York. A
          capture time a camera writes without an offset is read as wall-clock time in this
          zone, daylight saving included. A camera known to write UTC (a DJI drone, an iPhone)
          is left as it is, and so is a file that states its own offset. With no zone set, a
          time without an offset is read as UTC.
        </small>
        <small className="faint">
          This places files as they arrive. Files already catalogued keep the time they have
          until <code>{fixTimesCommand(library.name)}</code> is run on the server: it reports
          what would move, and changes nothing without <code>--apply</code>.
        </small>
      </label>
      {open && zones.length > 0 && (
        <datalist id={zonesId}>
          {zones.map((zone) => (
            <option key={zone} value={zone} />
          ))}
        </datalist>
      )}
      {rules.length > 0 && (
        <div className="faint libsettings-rules">
          Exceptions to the zone set for this library (they are not edited here):
          <ul>
            {rules.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </div>
      )}

      <label className="field">
        <span>Hot folders</span>
        <textarea
          className="input mono"
          rows={Math.max(2, hotFoldersFrom(draft.hot).length + 1)}
          value={draft.hot}
          placeholder={DEFAULT_HOT_FOLDER}
          autoCapitalize="off"
          autoCorrect="off"
          spellCheck={false}
          onChange={(e) => edit({ hot: e.target.value })}
        />
        <small className="faint">
          Where new footage is copied to: one folder per line, from the top of the library
          (a new library starts with {DEFAULT_HOT_FOLDER}). The scanner lists these every few
          minutes for new files, so a shoot copied in from another computer is picked up
          without waiting for the next scan. Leave the box empty to turn this off.
        </small>
      </label>

      <label className="field">
        <span>Output folder</span>
        <input
          className="input mono"
          value={draft.output}
          maxLength={1024}
          placeholder={DEFAULT_OUTPUT_FOLDER}
          autoCapitalize="off"
          autoCorrect="off"
          spellCheck={false}
          onChange={(e) => edit({ output: e.target.value })}
        />
        <small className="faint">
          Where built timelines are written, from the top of the library. Leave it empty for{" "}
          {DEFAULT_OUTPUT_FOLDER}. Nothing there is overwritten: a name already taken gets a
          number.
        </small>
        {outputProblem && (
          <small role="alert" style={{ color: "var(--ember)" }}>
            {outputProblem}
          </small>
        )}
      </label>

      <div className="toolbar">
        <button
          className="btn btn-primary"
          disabled={busy || !changed || Boolean(outputProblem)}
          onClick={save}
        >
          {busy ? "Saving…" : "Save"}
        </button>
        {note && (
          <span className="faint" role="status">
            {note}
          </span>
        )}
      </div>
      {problem && (
        <p className="lib-looknote" role="alert" style={{ color: "var(--ember)" }}>
          {problem}
        </p>
      )}
    </details>
  );
}
