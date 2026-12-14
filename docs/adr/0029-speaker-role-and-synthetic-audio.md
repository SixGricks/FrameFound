# ADR-0029: A Speaker role for text-to-speech; generated audio is always marked synthetic; a cloned voice needs a stored consent note

- Status: Accepted in part (the role, one local voice, the mark in the file and the record, the pronunciation list shared with the glossary, and a reading under a rough cut with its mark on the timeline built 2026-12-13; selects and drafts, cloud voices and the listening test are not)
- Date: 2026-12-12

## Context
The owner wants narration for videos they do not appear in (automated
"PA Farm and Land" reports, listing videos) and scratch voice-over for
rough cuts and slideshows. FrameFound has two model roles, Looker and
Editor (ADR-0023), and one ledger and cap for paid APIs (ADR-0020).
Speech raises things pictures and cuts did not: a generated voice can be
mistaken for a person, YouTube asks for disclosure of realistic synthetic
content, and cloning a voice needs that person's permission. Several
obvious candidates fail the owner's rules on inspection (roadmap,
2026-12-12): the macOS voices are licensed for personal, non-commercial
use, and one open model credits a blocked lab's components.

## Decision
- **A third role, the Speaker.** A script and a voice go in; a WAV comes
  out, written to the library's output folder (never beside originals),
  and can be placed as an audio track on a rough-cut or selects timeline.
  A local Speaker model is installed, gated and scheduled like any other
  (ADR-0026).
- **Local first, cloud by choice.** A local model is the default. Cloud
  providers are separate, opt-in engines, each call recorded on the
  existing spend ledger under a monthly cap. No automatic job calls a
  paid voice; a person or a schedule they set up asks for it.
- **Every generated file is marked synthetic,** in three places: the
  WAV's own metadata, a row in FrameFound (engine, model and revision,
  voice, script, date), and on any timeline or export that includes it.
  Anything FrameFound later hands to a publishing step carries the flag,
  so the disclosure can be set. The mark cannot be turned off.
- **A voice is a record with its rights.** Built-in voices carry their
  licence. A cloned voice cannot be created without a consent note
  (whose voice, who agreed, when, for what use) and the recordings it
  was made from; a voice without a note cannot be used. Cloning through
  a cloud provider additionally shows that the recordings will be
  uploaded.
- **One list of names for each library** serves both directions: the
  spelling for transcripts (the Phase 2 glossary) and the pronunciation
  for speech.
- **Chosen by ear.** The same three scripts are read by each candidate
  and rated by the owner; measured time and memory are shown beside
  each.

## Alternatives considered
- **macOS voices as the zero-download fallback.** Apple's licence limits
  system voices to personal, non-commercial projects. Not usable for
  client work or a monetised channel.
- **Cloud only.** Best voices today, a price on every minute, and every
  script leaves the Mac. Kept as an option, not the base.
- **Mark synthetic audio only in FrameFound's database.** The file is
  what travels to Premiere and to YouTube; the mark has to be in it.
- **Allow cloning from any recording in the catalogue.** The catalogue is
  full of clients and their staff. Consent first, stored, or not at all.

## Consequences
- A third role to schedule in the same memory; a small model (tens of
  megabytes to a few gigabytes) fits by day.
- If no cloning model passes the publisher rule, cloning exists only
  through a cloud provider, or not yet.
- Metadata in a WAV survives a copy but not every re-encode; the
  database row and the timeline mark are the ones to rely on.
- The consent record is a small legal responsibility FrameFound now
  holds, and belongs in the backup.
