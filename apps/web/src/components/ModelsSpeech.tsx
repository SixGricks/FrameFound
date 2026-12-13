"use client";

// Speech to text: where it runs, which model the graphics chip is given and
// which the processor is. Three settings and one button. The sentence under them is the
// server's: which engine the next file would get, and why — a model too big
// for the daytime budget, local AI paused, no model chosen. "Try it on a
// sample" has that engine listen to the first minute of the newest clip
// with sound and reports the time and the memory; nothing is saved.
//
// A speech model is added, checked and downloaded like every other model
// (Add a model), and its software is installed under Software.

import { useState } from "react";

import { ApiError, api, type LocalModelsOverview, type LocalSpeechOn } from "@/lib/api";
import {
  SPEECH_ON_LABELS,
  isActiveTest,
  rowName,
  speechEngineText,
  speechFacts,
  speechModels,
  speechPatch,
  testAnswer,
  type ModelsAct,
} from "@/lib/localModels";

import { modelText } from "@/lib/speechRedo";
import { SAMPLE_CLIP_HELP, SAMPLE_CLIP_UNREADABLE, clipIdFrom } from "@/lib/transcriptCorrect";

type Note = { tone: "alert" | "status"; text: string };

const ON: LocalSpeechOn[] = ["automatic", "processor", "graphics"];

export default function ModelsSpeech({
  overview,
  act,
  busy,
}: {
  overview: LocalModelsOverview;
  act: ModelsAct;
  busy: boolean;
}) {
  const { settings, speech } = overview;
  const [drafts, setDrafts] = useState<{
    on?: LocalSpeechOn;
    modelId?: string;
    processorId?: string;
  }>({});
  const [note, setNote] = useState<Note | null>(null);
  const [sampleClip, setSampleClip] = useState("");
  const models = speechModels(overview);
  const processorModels = speechModels(overview, "processor");
  const processorId = drafts.processorId ?? settings.speech_processor_model_id ?? "";
  const on = drafts.on ?? settings.speech_on ?? "automatic";
  const modelId = drafts.modelId ?? settings.speech_model_id ?? "";
  const patch = speechPatch(drafts, settings);
  const dirty = Object.keys(patch).length > 0;
  const test = speech?.test ?? null;
  const trying = isActiveTest(test);

  function save(event: React.FormEvent) {
    event.preventDefault();
    if (busy || !dirty) return;
    setNote(null);
    act(
      "speech",
      async () => {
        try {
          return await api.updateLocalModelSettings(patch);
        } catch (err) {
          if (!(err instanceof ApiError)) throw err;
          setNote({ tone: "alert", text: err.message });
          return null;
        }
      },
      (saved) => {
        if (saved) {
          setDrafts({});
          setNote({ tone: "status", text: "Saved. It applies from the next file." });
        }
        return null;
      },
    );
  }

  function tryIt() {
    if (busy || trying) return;
    const pasted = sampleClip.trim();
    const clip = pasted ? clipIdFrom(pasted) : null;
    if (pasted && !clip) {
      setNote({ tone: "alert", text: SAMPLE_CLIP_UNREADABLE });
      return;
    }
    setNote(null);
    act(
      "speech",
      async () => {
        try {
          return await api.tryLocalSpeech(clip);
        } catch (err) {
          if (!(err instanceof ApiError)) throw err;
          setNote({ tone: "alert", text: err.message });
          return null;
        }
      },
      "Listening to a sample…",
    );
  }

  const answer = test ? testAnswer(test) : null;
  const facts = test && test.state === "done" ? speechFacts(test) : [];

  return (
    <form className="card" onSubmit={save} noValidate>
      <p style={{ margin: 0 }}>
        Transcripts are written on the processor unless a graphics chip is allowed to help. On
        this Mac the graphics chip shares its memory with the Looker and the Editor, so it is
        used only inside the memory budgets above; otherwise the processor does the file.
      </p>
      <div className="models-sharing-fields">
        <label className="field">
          Run speech to text on
          <select
            className="input"
            value={on}
            disabled={!overview.can_manage}
            onChange={(event) => {
              setDrafts((before) => ({ ...before, on: event.target.value as LocalSpeechOn }));
              setNote(null);
            }}
          >
            {ON.map((choice) => (
              <option key={choice} value={choice}>
                {SPEECH_ON_LABELS[choice]}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          Model for the graphics chip
          <select
            className="input"
            value={modelId}
            disabled={!overview.can_manage}
            onChange={(event) => {
              setDrafts((before) => ({ ...before, modelId: event.target.value }));
              setNote(null);
            }}
          >
            <option value="">None</option>
            {models.map((model) => (
              <option key={model.id} value={model.id}>
                {rowName(model)}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          Model for the processor
          <select
            className="input"
            value={processorId}
            disabled={!overview.can_manage}
            onChange={(event) => {
              setDrafts((before) => ({ ...before, processorId: event.target.value }));
              setNote(null);
            }}
          >
            <option value="">Built in</option>
            {processorModels.map((model) => (
              <option key={model.id} value={model.id}>
                {rowName(model)}
              </option>
            ))}
          </select>
        </label>
      </div>
      {models.length === 0 && (
        <p className="faint" style={{ margin: "8px 0 0", fontSize: "0.84rem" }}>
          No speech-to-text model for the graphics chip is installed yet. Add one under Add a
          model (an MLX build of Whisper) and install MLX Whisper under Software.
        </p>
      )}
      {processorModels.length === 0 && (
        <p className="faint" style={{ margin: "8px 0 0", fontSize: "0.84rem" }}>
          The processor uses the model FrameFound came with. To give it another, add a
          CTranslate2 build of Whisper under Add a model and install faster-whisper under
          Software.
        </p>
      )}
      {speech && (
        <p style={{ margin: "12px 0 0" }}>
          <strong>Now:</strong> {speech.reason}
        </p>
      )}
      {speech?.processor && (
        <p className="faint" style={{ margin: "6px 0 0", fontSize: "0.84rem" }}>
          On the processor: {modelText(speech.processor)}.
        </p>
      )}
      {speech?.processor_problem && (
        <p role="alert" style={{ margin: "6px 0 0", color: "var(--ember)" }}>
          {speech.processor_problem}
        </p>
      )}
      {overview.can_manage && (
        <label style={{ display: "block", marginTop: 10 }}>
          <span style={{ display: "block" }}>Clip to try it on</span>
          <input
            type="text"
            value={sampleClip}
            onChange={(event) => setSampleClip(event.target.value)}
            placeholder="The newest clip somebody speaks in"
            style={{ width: "100%", maxWidth: 520 }}
            aria-describedby="speech-sample-help"
          />
          <small id="speech-sample-help" style={{ display: "block", color: "var(--paper-dim)" }}>
            {SAMPLE_CLIP_HELP}
          </small>
        </label>
      )}
      {overview.can_manage && (
        <div className="models-save">
          <button type="submit" className="btn btn-primary" disabled={busy || !dirty}>
            Save
          </button>
          <button type="button" className="btn" disabled={busy || trying || dirty} onClick={tryIt}>
            {trying ? "Listening…" : "Try it on a sample"}
          </button>
          {note && (
            <span
              role={note.tone}
              className="models-save-note"
              data-tone={note.tone === "alert" ? "bad" : "ok"}
            >
              {note.text}
            </span>
          )}
        </div>
      )}
      {test && test.state === "failed" && (
        <p style={{ margin: "12px 0 0", color: "var(--ember)" }}>{test.message || "It failed."}</p>
      )}
      {test && trying && (
        <p className="faint" style={{ margin: "12px 0 0" }}>
          {test.message || "Listening to a sample…"}
        </p>
      )}
      {test && test.state === "done" && (
        <div style={{ marginTop: 12 }}>
          <p className="faint" style={{ margin: 0, fontSize: "0.82rem" }}>
            {speechEngineText(test.engine)} heard this in{" "}
            {test.sample?.filename ?? "the sample"} — nothing was saved
          </p>
          {/* Text, never HTML: React escapes it, and it scrolls in its box. */}
          <pre className="answerbox">
            {answer?.form === "heard" && answer.text ? answer.text : "(it heard no words)"}
          </pre>
          {facts.length > 0 && (
            <dl className="kv" style={{ marginTop: 12 }}>
              {facts.map(([label, value]) => (
                <span key={label} style={{ display: "contents" }}>
                  <dt>{label}</dt>
                  <dd>{value}</dd>
                </span>
              ))}
            </dl>
          )}
        </div>
      )}
    </form>
  );
}
