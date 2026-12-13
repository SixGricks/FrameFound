"use client";

// The Speaker: a script goes in, a WAV in a generated voice comes out, on
// this machine. The model, voice and speed are chosen here; "Try it on a
// sample" reads a short script and reports the measured time and memory;
// "Read it aloud" writes a file into a library's output folder. Every file is
// marked as a synthetic voice, in the file and in FrameFound, and the list
// says so beside each one.

import { useCallback, useEffect, useState } from "react";

import {
  ApiError,
  api,
  type Library,
  type LocalModelsOverview,
  type SpeakerState,
} from "@/lib/api";
import { type ModelsAct, testFacts } from "@/lib/localModels";
import {
  NOTHING_SPOKEN,
  SYNTHETIC_NOTE,
  readingText,
  saidNames,
  scriptCount,
  speakProblem,
  speakerBusy,
  speakerFailure,
  spokenAudioUrl,
  spokenTitle,
  spokenWhere,
  voiceText,
} from "@/lib/speaker";

const EVERY_MS = 4000;
const SPEEDS = [0.8, 0.9, 1, 1.1, 1.2];

export default function ModelsSpeaker({
  overview,
  act,
  busy,
}: {
  overview: LocalModelsOverview;
  act: ModelsAct;
  busy: boolean;
}) {
  const [state, setState] = useState<SpeakerState | null>(null);
  const [libraries, setLibraries] = useState<Library[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const [script, setScript] = useState("");
  const [title, setTitle] = useState("");
  const [libraryId, setLibraryId] = useState("");
  const manage = overview.can_manage;
  const active = speakerBusy(state?.jobs);
  const cannot = speakProblem(state, script, libraryId);
  const said = saidNames(script, libraries.find((library) => library.id === libraryId)?.glossary);
  const failure = active ? null : speakerFailure(state?.jobs);
  // The chosen model's last sample: the page keeps it with the model.
  const sampled = overview.models.find((model) => model.id === state?.model_id)?.test ?? null;
  const lastSample = sampled?.kind === "speak" || (sampled && !sampled.kind) ? sampled : null;
  const sampling =
    lastSample?.state === "queued" || lastSample?.state === "waiting" || lastSample?.state === "running";

  const load = useCallback(async () => {
    try {
      setState(await api.speaker());
    } catch (err) {
      setProblem(err instanceof ApiError ? err.message : "The Speaker could not be read.");
    }
  }, []);

  useEffect(() => {
    void load();
    api
      .libraries()
      .then((found) => setLibraries(found.filter((library) => library.enabled)))
      .catch(() => setLibraries([]));
  }, [load]);

  // A sample that finished has a new file on the list.
  const sampleState = lastSample?.state ?? null;
  useEffect(() => {
    if (sampleState === "done") void load();
  }, [sampleState, load]);

  // While a script waits or is being read, ask again every few seconds.
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => void load(), EVERY_MS);
    return () => clearInterval(timer);
  }, [active, load]);

  async function doing(what: () => Promise<unknown>, otherwise: string) {
    if (working) return;
    setWorking(true);
    setProblem(null);
    try {
      await what();
      await load();
    } catch (err) {
      setProblem(err instanceof ApiError ? err.message : otherwise);
    } finally {
      setWorking(false);
    }
  }

  const change = (patch: { model_id?: string; voice?: string; speed?: number }) =>
    doing(async () => setState(await api.setSpeaker(patch)), "The setting could not be saved.");

  const sample = () => {
    const id = state?.model_id;
    if (!id) return;
    void act(
      "speaker",
      () => api.testModel(id),
      "The sample is being read. Its sound, the time it took and the memory it used appear here.",
    );
  };

  const read = () =>
    doing(async () => {
      await api.speak({ script, library_id: libraryId, title: title.trim() || undefined });
      setScript("");
      setTitle("");
    }, "The script could not be sent to the Speaker.");

  const waiting = (state?.jobs ?? []).filter((job) => job.state !== "failed");

  return (
    <div className="card">
      <h3 style={{ margin: 0 }}>Read a script aloud</h3>
      <p style={{ margin: "8px 0 0" }}>
        The Speaker turns a script into a sound file in a generated voice, on this machine;
        nothing is sent anywhere. The file goes to the library&rsquo;s output folder, under
        Narration, and no file is ever replaced.
      </p>
      <p className="faint" style={{ margin: "6px 0 0", fontSize: "0.84rem" }}>
        {SYNTHETIC_NOTE}
      </p>
      {state && state.models.length === 0 && (
        <p role="status" style={{ margin: "12px 0 0" }}>
          No Speaker model is installed. Install Kokoro (ONNX Runtime) under Software, then add
          a Kokoro ONNX model under Add a model.
        </p>
      )}
      {state && state.models.length > 0 && (
        <div className="models-sharing-fields" style={{ marginTop: 12 }}>
          <label>
            <span>Model</span>
            <select
              value={state.model_id}
              disabled={!manage || working}
              onChange={(event) => void change({ model_id: event.target.value })}
            >
              <option value="">None</option>
              {state.models.map((model) => (
                <option key={model.id} value={model.id}>
                  {model.name}
                  {model.licence ? ` (${model.licence})` : ""}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span>Voice</span>
            <select
              value={state.voice}
              disabled={!manage || working || state.voices.length === 0}
              onChange={(event) => void change({ voice: event.target.value })}
            >
              {state.voices.length === 0 && <option value="">Choose a model first</option>}
              {state.voices.map((voice) => (
                <option key={voice.id} value={voice.id}>
                  {voice.label}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span>Speed</span>
            <select
              value={String(state.speed)}
              disabled={!manage || working}
              onChange={(event) => void change({ speed: Number(event.target.value) })}
            >
              {(SPEEDS.includes(state.speed) ? SPEEDS : [...SPEEDS, state.speed].sort()).map(
                (speed) => (
                  <option key={speed} value={String(speed)}>
                    {speed === 1 ? "Normal" : `${speed} times`}
                  </option>
                ),
              )}
            </select>
          </label>
        </div>
      )}
      {state?.problem && state.models.length > 0 && (
        <p role="status" style={{ margin: "12px 0 0" }}>
          {state.problem}
        </p>
      )}
      {manage && state && state.model_id && (
        <div className="models-save">
          <button
            type="button"
            className="btn"
            disabled={working || busy || active || sampling}
            onClick={sample}
          >
            {sampling ? "Reading the sample…" : "Try it on a sample"}
          </button>
          <span className="models-save-note faint">
            Reads a short script and reports the time it took and the memory it used.
          </span>
        </div>
      )}
      {lastSample && sampling && lastSample.message && (
        <p role="status" style={{ margin: "8px 0 0" }}>
          {lastSample.message}
        </p>
      )}
      {lastSample?.state === "failed" && (
        <p role="alert" style={{ margin: "8px 0 0", color: "var(--ember)" }}>
          The sample stopped: {lastSample.message}
        </p>
      )}
      {lastSample?.state === "done" && lastSample.kind === "speak" && (
        <div style={{ marginTop: 8 }}>
          <dl className="kv">
            {testFacts(lastSample, overview.runtimes).map(([label, value]) => (
              <div key={label} style={{ display: "contents" }}>
                <dt>{label}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
          {lastSample.spoken_id && (
            <audio
              controls
              preload="none"
              src={spokenAudioUrl(lastSample.spoken_id)}
              style={{ marginTop: 6, width: "100%", maxWidth: 480 }}
            />
          )}
        </div>
      )}
      {manage && state && state.models.length > 0 && (
        <div style={{ marginTop: 16 }}>
          <label style={{ display: "block" }}>
            <span style={{ display: "block", fontWeight: 600 }}>Script</span>
            <textarea
              value={script}
              rows={6}
              style={{ width: "100%", marginTop: 4 }}
              placeholder={state.sample_script}
              onChange={(event) => setScript(event.target.value)}
            />
          </label>
          <p className="faint" style={{ margin: "4px 0 0", fontSize: "0.84rem" }}>
            {scriptCount(script, state.max_script)}
          </p>
          <div className="models-sharing-fields" style={{ marginTop: 8 }}>
            <label>
              <span>Name of the file</span>
              <input
                type="text"
                value={title}
                maxLength={120}
                placeholder="Narration"
                onChange={(event) => setTitle(event.target.value)}
              />
            </label>
            <label>
              <span>Library</span>
              <select value={libraryId} onChange={(event) => setLibraryId(event.target.value)}>
                <option value="">Choose a library</option>
                {libraries.map((library) => (
                  <option key={library.id} value={library.id}>
                    {library.name}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <p className="faint" style={{ margin: "8px 0 0", fontSize: "0.84rem" }}>
            {said.length > 0
              ? `Said the way the library's glossary says: ${said.join(", ")}. The script is kept as written.`
              : "A name the Speaker gets wrong can be given a way to say it in the library's glossary (Ley = Lee | say: Lay)."}
          </p>
          <div className="models-save">
            <button
              type="button"
              className="btn btn-primary"
              disabled={working || cannot !== null}
              onClick={read}
            >
              Read it aloud
            </button>
            {cannot && script.trim() && (
              <span className="models-save-note faint">{cannot}</span>
            )}
          </div>
        </div>
      )}
      {problem && (
        <p role="alert" style={{ margin: "12px 0 0", color: "var(--ember)" }}>
          {problem}
        </p>
      )}
      {waiting.map((job) => (
        <p key={job.id} style={{ margin: "12px 0 0" }}>
          <strong>Reading: </strong>
          {job.message || "waiting for its turn"}{" "}
          {manage && job.can_cancel && (
            <button
              type="button"
              className="btn"
              disabled={working}
              onClick={() =>
                void doing(() => api.cancelModelJob(job.id), "The reading could not be cancelled.")
              }
            >
              Cancel
            </button>
          )}
        </p>
      ))}
      {failure && (
        <p role="alert" style={{ margin: "12px 0 0", color: "var(--ember)" }}>
          {failure}
        </p>
      )}
      {state && (
        <div style={{ marginTop: 16 }}>
          <h4 style={{ margin: 0 }}>Read so far</h4>
          {state.spoken.length === 0 ? (
            <p className="faint" style={{ margin: "6px 0 0" }}>
              {NOTHING_SPOKEN}
            </p>
          ) : (
            <ul style={{ listStyle: "none", margin: "8px 0 0", padding: 0 }}>
              {state.spoken.map((spoken) => (
                <li key={spoken.id} style={{ margin: "0 0 14px" }}>
                  <p style={{ margin: 0 }}>
                    <strong>{spokenTitle(spoken)}</strong>{" "}
                    <span className="badge" title={SYNTHETIC_NOTE}>
                      Synthetic voice
                    </span>
                  </p>
                  <p className="faint" style={{ margin: "2px 0 0", fontSize: "0.84rem" }}>
                    {voiceText(spoken)}. {readingText(spoken)}.
                  </p>
                  <p
                    className="faint"
                    style={{ margin: "2px 0 0", fontSize: "0.84rem", overflowWrap: "anywhere" }}
                  >
                    {spokenWhere(spoken)}
                  </p>
                  <audio
                    controls
                    preload="none"
                    src={spokenAudioUrl(spoken.id)}
                    style={{ marginTop: 6, width: "100%", maxWidth: 480 }}
                  />
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
