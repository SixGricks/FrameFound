# ADR-0027: Speech-to-text engines chosen in the UI; one transcript format; the graphics chip only when the memory budget has room

- Status: Proposed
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
