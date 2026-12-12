# ADR-0027: Speech-to-text engines chosen in the UI; one transcript format; the graphics chip only when the memory budget has room

- Status: Accepted in part (engines, settings and "Redo transcripts" built 2026-12-12; the benchmark is not)
- Date: 2026-12-12

## Context
Transcription runs faster-whisper (CTranslate2) on the processor at int8,
with the model named in `framefound.env` (`base` on the Mac, below the
code's default of `small`). CTranslate2 cannot use the Apple GPU. An MLX
engine can, but the Apple GPU's memory is the same memory the Looker and
Editor use and Premiere needs by day (ADR-0023). Selects cut on word
timings, so a transcript without them is of little use. Phase 2 of the
December work already plans an MLX provider, a glossary and word
timestamps; this decides how the engines sit together.

## Decision
- **Two settings on the page, not in the env file.** *Run speech-to-text
  on*: Processor, Graphics chip or Automatic. *Model*: from the installed
  speech-to-text models (ADR-0026). The env variables remain as the
  starting values for an install that has never opened the page.
- **Processor** is faster-whisper at int8. **Graphics chip** is an MLX
  engine on Apple silicon and faster-whisper on CUDA at float16 on an
  NVIDIA host. **Automatic** asks the memory gate: with room in the
  budget in force it uses the graphics chip; while the Looker or Editor
  holds the budget it uses the processor. Transcription never waits for
  the overnight window; only the choice of chip depends on it.
- **One transcript format.** Every engine returns the same result:
  segments with start, end and text, and word timings inside each
  segment. What reads a transcript (`build_selects`, search, the panel)
  never asks which engine wrote it; `Transcript.model_name` records the
  engine, model and revision. An engine that cannot give word timings is
  not offered.
- **A model is chosen by measurement on the owner's footage:** word error
  rate against hand-corrected transcripts of three clips, speed against
  real time, and peak memory, for every engine and model pair, published
  in `docs/benchmarks.md`.
- **Redoing a library's transcripts** is an action that reports first
  (clips, estimated hours) and runs overnight. The new transcript is
  written beside the old and replaces it only once saved, with the
  version raised. Transcripts corrected by hand are skipped unless the
  owner includes them.

## Alternatives considered
- **MLX only on the Mac.** Simpler, but transcription would then queue
  behind the Looker all night, or push it out of memory by day.
- **whisper.cpp with Metal** as the GPU engine. A third runtime to
  install and update; MLX is already managed for the Looker (ADR-0023).
  Reconsider if MLX Whisper measures badly.
- **A cloud speech API.** Fast and accurate, and it sends every client's
  audio off the Mac at a price per minute. Against local first.
- **Keep the model in `framefound.env`.** It is how the Mac came to run
  `base` without anyone choosing it.

## Consequences
- The glossary and corrections of Phase 2 are written once, against the
  shared format, and work for any engine.
- Two engines to keep working, and a benchmark to rerun when either
  changes.
- Automatic means the same clip can be transcribed by different chips on
  different days; with the same model the words should agree, and the
  benchmark is where that is checked.
- English-only models are faster and wrong for a library with Spanish in
  it; the model may need to be a setting for each library.

## As built (2026-12-12, first of two pull requests)
- **The MLX engine is MLX Whisper** (Apple's `mlx-whisper`, MIT), a third
  kind beside MLX-VLM and llama.cpp. It is installed from "Software that
  runs models" into its own environment and its models are added from "Add
  a model", so a speech model passes the same makers, converters and
  blocked check. It takes sound, so it can hold neither role.
- **There is no server for it.** The transcription worker starts MLX
  Whisper's own Python on one file, reads the answer and lets it end, so
  the graphics chip's memory is held only while a file is listened to.
  The cost is a few seconds to start and load for each file.
- **The rules, exactly.** *Graphics chip*: used when local AI is not
  paused and the model fits the budget in force. *Automatic*: the same,
  and the model plus whatever the model server has loaded must fit the
  budget together. Otherwise, and on any failure, the processor. With no
  model chosen, Automatic is the processor: an install that sets nothing
  is unchanged.
- **Two differences from the processor engine.** MLX Whisper has no voice
  detector; its guard against words invented over music is Whisper's own
  silence rule plus skipping doubtful cues beside two seconds of silence.
  And the glossary reaches it as a prompt, which Whisper forgets after the
  first thirty seconds; the glossary's fixes after decoding still apply
  to the whole transcript.
- **Not in this pull request:** the processor's own model is still
  `FRAMEFOUND_WHISPER_MODEL`; it moves to the page with the benchmark.
  A speech model is read from the model library where that is, with no
  copy kept on this machine when the library is on a share. The benchmark
  table and "Redo transcripts" are the second pull request.

## As built (2026-12-12, "Redo transcripts")
- **The report and the run are separate requests.** The report counts
  transcripts not written by what tonight's settings would write, and is
  what the run then works through. The estimate is the sound's length
  divided by the speed the newest "Try it on a sample" of that model
  measured; with no try there is no estimate.
- **The run is a job that listens to nothing.** Inside the overnight
  window it gives the transcription worker ten clips, comes back in five
  minutes, and gives ten more once the queue is empty. Outside the window
  it waits for the next one. So the one transcription worker stays the
  only thing that listens, and a clip that arrives overnight waits behind
  ten at most.
- **That model or nothing.** Each clip is handed over with the name of
  the model it must be written by. If the worker's choice at that moment
  is another engine, the clip is left and tried again later, and there is
  no processor behind the graphics chip for a redo.
- **What ends a clip's turn:** a new transcript; a failure (the old
  transcript stays and the run does not come back to it); or three turns
  without a new transcript.
- "Written beside the old" is one database transaction: the old rows are
  deleted and the new written together, after the listening has finished.
