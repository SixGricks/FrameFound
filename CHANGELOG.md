# Changelog

All notable changes to this project will be documented in this file.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versioning: [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed (2026-12-19) — People: ages are read from the pictures
The operator did not want to type birthdays. Tested with made-up faces and
ages; the age model itself was run on one sample photograph of adults and
gave believable ages. How well it reads children is not measured, and it
has not been run on the Mac's catalogue.
- Each face now gets **the age it looks**, from the small age model in the
  face pack already in use (`buffalo_l`, `genderage.onnx`; only its age is
  read). New faces get one as they are found. The next re-check reads one
  for every face already in the catalogue first ("Reading ages"), once.
- Each named person's **birth year is worked out** from their confirmed
  faces: the picture's date less the age the face looks, the middle of
  them. It needs five confirmed, dated faces. The **Born** date on a
  person's page is now optional and only makes it exact.
- **A face must look about the right age.** Where the person was a child
  in the picture, or the face looks like a child's, a face more than five
  years off the age they were (or 40% of it, if more) is only offered, and
  one more than twice that is not them: a boy who looks eight is not
  somebody who was one that year. A picture from more than two years
  before their worked-out birth year is not them either.
- Without the age model on a worker, nothing breaks: faces are found and
  matched as before, without the age check.
- A picture with no date cannot be checked this way.
- Migration 0055: `faces.age`, `people.born_estimate`.

### Changed (2026-12-19) — People: mixed groups, one face a picture, birthdays
Written and tested on Linux with made-up faces; not yet run on the Mac's
real catalogue, and the pages were not looked at in a browser.
- **One person is in a picture once.** A new face is never given to a
  person who already has a face in that frame (new detections used to skip
  this check), "Find more of them" does not offer one, and a re-check takes
  back the weaker of two a person or group already holds. Two *confirmed*
  faces are only touched by a pass started from the page: the weaker goes
  back to that person as a suggestion, and saying yes keeps it for good (a
  mirror, a photograph on the wall).
- **A re-check takes mixed groups apart.** An unnamed group that holds more
  than one person keeps its largest part; the rest is grouped by who it is
  (`ai/face_groups.py`). A named person's unreviewed guess that no longer
  looks like them is taken back. Nothing let go is put back where it was.
- **Birthdays.** A named person's page has a **Born** date. No picture
  from before that day is given or offered to them. While they are under
  14, a face is compared to their confirmed faces from about that age, so
  a cousin photographed at seven is not matched to a child who was one
  that year; at an age nobody has confirmed them at, a match is only
  offered. It goes by the picture's date and the birthday. It does not
  estimate anybody's age from the face.
- **An unnamed group has a base face**, shown at the top of its page. The
  others are ranked against it, Yes means "the same person as this face",
  and any face can be made the base. **No** now takes a face out of the
  group and groups it by who it is; it used to leave it in the group marked
  refused, where no pass looked at it again (a re-check frees those too).
  **Split by person** does the whole group at once.
- What it cannot do: tell apart two small children the face model itself
  cannot tell apart, when neither has a birthday or the picture no date.
- Migration 0054: `people.born_on`, `people.eras`, `faces.twin_ok`.

### Fixed (2026-12-19) — a draft or comparison that had just finished could read as stopped
- The Cuts page reads a draft and then its job, and the model comparison
  page reads its columns and then their jobs. When the work ended between
  the two reads, a draft that had just become a cut showed "It stopped
  without finishing. Draft it again." and a column that had just finished
  showed as stopped, until the page read again. Both now read the row
  again when its job turns out to have ended.
- This is also why two tests failed now and then in CI
  (`test_cuts_demo` with `failed` for `done`, and
  `test_local_models_compare_api` with `stopped` for `done`).

### Changed (2026-12-19) — People: the people you named come first
Written and tested on Linux with made-up groups; not yet seen on the
Mac's real faces.
- The People page now reads: **Named**, then **Who is this?** with the
  unnamed groups from the largest down, then the re-check card and
  **Possibly the same person** last. The pairs used to come first and
  pushed everyone else down the page.
- Unnamed groups come a hundred at a time, largest first, with **Show
  the next 100 groups**; the heading says how many wait in all.
- **Possibly the same person** opens with five pairs and **Show all**.
- `GET /people` lists named people before unnamed groups, and takes
  `unnamed_only` and `offset`. A named person with a few faces could
  fall off the first hundred when thousands of unnamed groups were
  larger; the page now asks for the two lists separately.

### Added (2026-12-19) — Tagging and tag review cleanup
Written and tested on Linux and tried in a browser on a demo catalogue;
not used on the Mac's catalogue.
- **Next tag.** Review moves to the next tag with suggestions waiting when
  a queue is empty; **Next tag** / **Previous tag**, or `]` and `[`.
- **Review has a screen of its own** (`/tags/review`) rather than a panel
  under the table.
- **Undo** for each set of answers, and an **Answered** list per tag that
  changes any earlier answer. Undo covers only what the press changed:
  `POST /tags/{id}/decide` and `POST /tags/review/pictures/{asset}` now
  return `accepted_ids` and `rejected_ids`.
- **Review by picture** (`/tags/review/pictures`): one picture, every tag
  suggested for it, with filters for library, folder and source.
- **Rename, merge and delete** a tag from the Tags table, which also
  sorts, searches and can show only tags with suggestions waiting.
- **Bulk tagging**: tick pictures on Browse or Search and put one tag on
  all of them, or take it off (`POST /tags/bulk`).
- A phone layout for the Tags table, and "200 of 736 waiting" where a
  queue is longer than the screen shows.
- Migration 0053: an index on `asset_tags (source, tag_id)`. Counting
  what is waiting per tag read the whole table without it.

### Added (2026-12-19) — Google Drive: a guided setup
Written and tested on Linux against a made-up Drive. Against Google
itself only a refused key was tried; no real shared drive was read.
- **Security → Google Drive** walks through the setup in six numbered
  steps with links into Google Cloud, takes the key as a chosen file,
  and has a **Copy** button for the address to invite.
- **Test connection** says what the account can see, or which step is
  missing: key refused, Drive API not turned on, nothing shared yet
  (`POST /gdrive/test`).
- **Choose from Drive…** on the Drive page and for training folders:
  click down from the shared drives to a folder instead of pasting a
  link (`GET /gdrive/browse`).

### Fixed (2026-12-19) — the Drive organizer in a shared drive
- The organizer's calls did not tell Google they understand shared
  drives, so a shoot in one was "not found". Every file call now does.
  Read from the code and fixed with a test; not confirmed on the Mac.

### Added (2026-12-18) — Phase 4: music under a cut
Written and tested on Linux; the timeline has not been opened in Premiere.
- `build_rough_cut` takes `music` (a sound file in a library) and
  `music_gain_db`. The song lies under the cut on two more audio
  tracks, left and right, linked to each other, and stops with the
  picture.
- Cut history keeps the song and its level (migration 0052), so a later
  download or `revise_cut` has it.

### Added (2026-12-18) — Phase 4, local jobs: `revise_cut`
Written and tested on Linux with SQLite; not used on a real cut.
- **`revise_cut`** (Claude's tool): change a cut in history by naming
  only what changes (drop, trim, swap, add or move a piece). The result
  is the next version beside the one it came from.
- Called with no changes, it lists the cut's numbered pieces.

### Added (2026-12-18) — Phase 4, local jobs: black is not a shot
Written and tested on Linux on made-up frames; not run on the Mac.
- A stretch with no picture (lens cap, a fade to black) ends a shot and
  is marked black when a clip is analysed. Nothing more is decoded.
- `find_shots` and the local Editor leave black out; `build_rough_cut`
  names a piece that lies on black.
- Wholly black shots already in the catalogue are left out at once.
  A clip that only starts or ends on black needs
  `framefound ops shots backfill --redo`.

### Added (2026-12-18) — Phase 4, local jobs: record a finished timeline
Written and tested on Linux; not tried with a real Premiere export.
- **Cuts → "Record a finished Premiere timeline".** Choose the .xml
  Premiere exports; the page says which clips it found and which it
  would leave out, then records the cut so its shots count as used.
- The same timeline is not recorded twice. Clips are matched by file
  name; the footage is not opened.

### Added (2026-12-18) — Phase 4, local jobs: a cut you can watch
Written and tested on Linux with ffmpeg; not run on the Mac.
- **Cuts → a cut → "Watch it".** Render a version into one MP4 from the
  search copies and play it on the page. Proxy quality, straight cuts:
  a preview, not an export.
- **Captions** and **Name lines** tick boxes burn in what is said and,
  where a line is named under Who is talking, who says it.
- Claude has `render_cut`. No model is used.
- A clip with no search copy stops the render and is named.

### Added (2026-12-18) — Phase 4, local jobs: `find_quotes` and quote digests
Written and tested on Linux with SQLite; not run on the Mac.
- **`find_quotes`** (Claude's tool): whole sentences that say the words
  asked for, or that a named person said, each with the in and out to
  cut on, its length, its loudness and who said it.
- **`quote_digest`**: a shoot's interviews at a glance, with a few
  sentences from each picked by rule (whole, about six seconds, no "um").
- No model is asked and nothing is stored.

### Added (2026-12-18) — Phase 4, local jobs: the sort planner
Written and tested on Linux with SQLite; not run on the Mac.
- **Libraries → a library → "Sort plan".** For each file waiting in To
  Sort, the folder it belongs in and why, from where files shot at the
  same course or place already are, or the same camera on the same day.
- Last year's folder is offered for this year and marked "new folder".
  A suggestion most neighbours do not agree with is marked "not sure".
- A report: nothing is moved. A sheet can be downloaded, and Claude has
  `sort_plan`.

### Added (2026-12-18) — Phase 3, quality: who is talking
Written and tested on Linux with SQLite; not run on the Mac.
- **A clip's transcript → "Who is talking".** A name is offered beside a
  line where one named person was alone on screen while it was said.
  Yes, No, or choose somebody else; "Yes, on all of them" for one person.
- Nobody listens to the voice: an offer is a guess from the picture and
  is never stored. Only an answered line carries a name.
- A rename or a merge is followed; forgetting a person removes their
  name from every line.
- Not yet: a voice model, search by who said it, names in SRT and VTT.
- Migration `0051`: two nullable columns on `transcript_segments`.

### Added (2026-12-18) — Phase 3, quality: courses on the Places map
Written and tested on Linux with SQLite; not run on the Mac.
- **Places → Courses.** A course is a named outline: a circle round a
  place, or one polygon pasted as GeoJSON. Everything located inside is
  shown as that one place, so two courses side by side stay two.
- **See what is inside** counts what an outline would gather before it
  is saved. Nothing is written on a photo or clip; removing an outline
  puts the map back.
- Not yet: drawing on the map, placing a drone clip by where it flew,
  and courses in Search or Showcase.
- Migration `0050`: one new table, `geofences`.

### Added (2026-12-18) — Phase 3, quality: a tag list for each library
Written and tested on Linux with SQLite; not run on the Mac.
- **Libraries → a library → "Tags suggested here".** Untick the tags
  that have no place in a library and they stop being suggested there, by
  the learner, by Claude's review and by the Looker. A library with no
  list is offered every tag, as before.
- Tagging by hand, or saying yes to a suggestion, puts the tag on that
  library's list. Tags already on a picture, and suggestions already
  waiting, are not touched.
- Migration `0049`: one new table, `library_tags`.

### Added (2026-12-18) — Phase 3, quality: more than one look per person (a trial, off)
Written and tested on Linux with made-up face vectors. Off until it has
been judged on the real catalogue.
- **A checkbox on the People page's re-check card:** compare a face to
  the nearest of a person's looks (an age, a beard, glasses) in place of
  the one average of all their confirmed faces. Up to four looks a
  person, each with its own match bar.
- **A figure to judge it by:** for the last pass made each way, the share
  of answered guesses that were right.
- Migration `0048`: one nullable column, `people.looks`.

### Added (2026-12-18) — Phase 3, quality: merge suggestions and undo
Written and tested on Linux, with SQLite and made-up face vectors: nothing
below has run on the Mac or on the real catalogue.
- **"Possibly the same person", on the People page.** After each re-check
  pass, pairs of groups that may be one person are listed with both
  groups' faces, how alike they are and how many faces agree. Three
  answers: **Merge**, **Not the same**, **Later**. Nothing merges until
  you say so.
- **"Not the same" is remembered** for the pair and follows either side
  into a later merge.
- **Two groups seen in one picture are never offered.**
- **Undo merge, on a person's page.** Every merge is recorded. Undo
  brings back the person who was folded in, under the name they had,
  with the faces that came with them as they were. Faces refused or
  moved since the merge stay where they are, and the page says how many.
- The re-check card shows how many pairs are waiting.
- Migration `0047`: three new tables, `person_merge_suggestions`,
  `person_pair_refusals` and `person_merges`.
- `docs/roadmap.md`: the rest of Phase 3 written out as it is understood
  without the December brief, for correction before it is built.

### Added (2026-12-18) — Phase 3, quality: re-check faces
Written and tested on Linux, with SQLite and made-up face vectors: nothing
below has run on the Mac or on the real catalogue.
- **Re-check faces, on the People page.** Takes what naming, confirming
  and merging have taught to the faces already in the catalogue. Every
  face that is nobody yet is compared to every named person: a strong
  match joins them as an unreviewed guess, a weaker one becomes a
  suggestion and does not move. Loose faces join the unnamed groups that
  exist before a new one is opened. The button reports first and changes
  nothing until **Do it**.
- **It also runs by itself:** five minutes after a review session goes
  quiet, and at 04:00 Eastern each night. By day it gives way to new
  footage.
- **Faces under 40 pixels are set aside** by a pass you ask for: kept in
  the database, in no group, never matched or suggested. Nothing is
  deleted.
- **Figures to judge it by:** faces with a name, unnamed groups, loose
  faces and suggestions waiting, before and after the last pass, and how
  many of its guesses you accepted and refused.
- **A setting:** whether a strong match may join a named person
  unreviewed (on by default), or everything waits as a suggestion.
- `framefound ops recheck_faces` reports from a terminal; `--apply` does it.
- A face you refused for a person is never given or offered to that
  person by a pass, and two faces in one frame are never given to one
  person.
- Grouping new faces (the scanner's own pass) now compares them to the
  existing unnamed groups first, and is no longer held to 2,000 a time.
- Migration `0046`: a new table, `face_recheck_runs`, and two nullable
  columns on `faces`.

### Fixed (2026-12-18)
- Merge conflict markers left in this file, `docs/roadmap.md` and
  `docs/mac.md` by the merge of phase 2, parts 13 to 18. Both sides are
  kept; only the markers are gone.

### Added (2026-12-12) — December fixes, phase 2: speed and transcripts (in progress)
- **One read of each original.** A new video on the share was read three
  times: for its proxy, for its transcript and for its frames. The proxy
  pass now also writes the 16 kHz speech track (every audio stream mixed,
  sample for sample what the separate extraction made), and frames and
  transcription run after it from files on this machine. Only the ingest
  of a new file does this: a proxy remade by a sweep, by Reprocess or for
  shot analysis writes no speech track and queues nothing. If no proxy is
  made (no room, proxies switched off, a codec ffmpeg lacks) frames and
  transcription read the original, as before. Blackmagic RAW, sound files
  and libraries without proxies are queued as before.
- **New footage first.** A file in one of its library's hot folders (`To
  Sort` unless changed) or in a folder named `Interview` has its proxy,
  frames, transcript and every later stage queued ahead of ordinary work.
  It jumps the queue only: nothing running is stopped, and nothing starts
  before a worker is free. Each queue is now several Redis lists, one per
  priority step; the System page, the scanner's "is this queue busy" guard
  and the Looker's wait for copies count all of them.
- **The processor's speech model is chosen on the page.** AI models →
  Speech to text → **Model for the processor**. A CTranslate2 build of
  Whisper (for example `Systran/faster-whisper-large-v3`) is added under
  Add a model, where it passes the same makers, converters and blocked
  check as every other model, and the processor (or an NVIDIA card) is
  then given it. It is also what stands behind the graphics chip. "Built
  in" is the size named by `FRAMEFOUND_WHISPER_MODEL`, as before, and an
  install that chooses nothing transcribes exactly as it did. **Software**
  lists faster-whisper: it is part of FrameFound, so installing it
  downloads nothing and records which version would run. Transcripts by a
  chosen model are recorded as
  `faster-whisper/<version>/<publisher>/<model>@<build>`, so Redo
  transcripts and the comparison tell them apart. A chosen model that
  cannot be used (not installed, no longer approved) is said on the page,
  and the built-in size is used until it can.
- **One `.bin` is now downloaded.** Models were limited to safetensors
  and GGUF because other formats can carry program code. CTranslate2's
  `model.bin` is added: only that file name, only at a repository's top,
  only when the page says the build is CTranslate2's, and only if the
  file that arrives begins as CTranslate2 writes a Whisper model. A
  pickle or an archive under that name is thrown away. Every other
  `.bin`, `.pt` and the rest stay refused.
- **Compare speech to text on your own clips.** AI models → Speech to
  text → **Compare on your corrected clips**. Each engine this machine can
  run (the processor's model, and every installed MLX Whisper model that
  fits the memory budget now) listens to the first ten minutes of the
  three newest clips whose transcripts were corrected by hand, and is
  scored against the corrected words: word error rate, the mistakes it
  made most, seconds of sound per second of work, and the most memory it
  held. "See what would be compared" changes nothing; the run is a job in
  the local AI lane, one clip at a time, and writes nothing to the
  catalogue. The library's glossary is used for every engine as it is at
  ingest. "Copy the table" gives Markdown for `docs/benchmarks.md`.
  `GET` and `POST /local-models/speech/compare`.
- **Fewer questions for the Looker.** A shot whose middle picture is all
  but the same as a shot of the same clip the Looker has already looked at
  takes that shot's caption, score and tags, and the model is not asked
  again: a locked-off interview is one question, not one for every shot.
  The copied look says whose answer it is ("Shows the same picture as the
  shot at 0:00"), a finished review says how many shots were spared, and
  the first shot's own look is always one the model gave. Only within one
  clip, only under the same model and question, and never for a picture
  with no detail (black, a blown-out sky). On by default; AI models →
  **What the Looker does** → **Skip shots that show the same picture**
  turns it off. Looks from before have no fingerprint, so nothing changes
  for them until they are looked at again. Migration 0041 adds
  `looks.still_hash`, `looks.same_as` and `look_requests.same_picture`.
- **Cut points in the gaps between words.** Each transcript segment now
  keeps an in and an out point: a few frames before its first sound and a
  little after its last, never into the line beside it. They come from the
  word times and from the level of the proxy's sound every 20 ms, so a
  voice is found over wind or traffic where a silence detector finds no
  silence. They are worked out when a clip is transcribed, or the first
  time a timeline uses it. `build_selects` starts and ends a spoken select
  on them, and splits two sentences in one segment at the gap between
  their words. `build_rough_cut` has a new `snap_to_speech` (off unless
  asked for) that moves an in or out point within 0.6 s of a line's start
  or end into that gap and says how many it moved. Migration 0040 adds
  `transcript_segments.cut_in_ms` and `cut_out_ms`.
- **Dialogue at one loudness in built timelines.** Each transcript segment
  now keeps how loud it is (BS.1770 integrated loudness, in LUFS), measured
  from the clip's proxy when it is transcribed, or the first time a cut
  uses a clip transcribed before this. `build_selects` and `build_rough_cut`
  put a clip level on every piece that is mostly speech, bringing it to the
  library's dialogue level (-22 LUFS to start with; Libraries → a library →
  **Dialogue level**, where an empty box turns it off). The level is an
  ordinary clip volume in Premiere, at most +12 dB, and the tool's answer
  says how many pieces were levelled and by how much. B-roll and photos get
  no level. A recorded cut keeps each piece's level, so downloading it
  again from cut history gives the mix it was built with, and a cut
  recorded before this stays unlevelled. Migration 0039 adds
  `transcript_segments.loudness_lufs`, `libraries.dialogue_lufs` and
  `cut_pieces.gain_db`; nothing existing is rewritten.
- **Redo transcripts with the model now chosen (ADR-0027).** Manage → AI
  models → Speech to text has "Redo transcripts with this model". **See
  what would be redone** counts the clips whose transcript was written by
  another model, their hours of sound and (once "Try it on a sample" has
  measured the speed) how long it should take, and changes nothing. **Redo
  them overnight** starts the run: it waits for the overnight window, gives
  the transcription worker ten clips at a time while its queue is empty, and
  stops when the window ends until the next night. Each old transcript is
  kept until its new one is saved, with the version raised; a clip that
  fails keeps the old one. Left alone: transcripts from a subtitle file,
  clips whose file is offline, and transcripts corrected by hand unless the
  box to include them is ticked. A redo is written by the model that was
  asked for or not at all: when the graphics chip is busy or local AI is
  paused, the run waits. No migration.
- **Speech to text on the graphics chip (ADR-0027).** The AI models page
  has a new section, **Speech to text**, with two settings: *Run speech to
  text on* (Automatic, Processor, Graphics chip) and *Model for the
  graphics chip*. On a Mac with Apple silicon the graphics chip runs an
  MLX build of Whisper through **MLX Whisper**, a third kind of software
  under "Software that runs models". A speech model is checked, approved
  and downloaded like every other model (same makers, converters and
  blocked lists), takes sound, and is never offered a role. It is used
  only inside the memory budgets: not while local AI is paused, not when
  the model is larger than the budget in force, and under Automatic not
  while the Looker or Editor has a model loaded that leaves no room. In
  each of those cases, and whenever MLX Whisper fails on a file, the
  processor transcribes it as before; nothing waits for the overnight
  window. The section says which engine the next file would get and why.
  **Try it on a sample** runs that engine on the first minute of the
  newest clip with sound and reports the time, the speed against the
  clip's length and the memory; a speech model's own **Test** does the
  same for that model. A transcript records which engine, version, model
  and build wrote it. An install that changes nothing transcribes exactly
  as it did; NVIDIA installs still use the card. Not yet run on a Mac.
- **Proxies on the Mac's media engine.** `h264_videotoolbox` at constant
  quality 60 (`FRAMEFOUND_PROXY_VIDEOTOOLBOX_QUALITY`, 1-100; 0 keeps the
  CPU encoder). Until now the media engine was detected and not used.
  NVIDIA and CPU proxies are unchanged.
- **`framefound ops ingest_times`** (also `framefound ops benchmark
  ingest`): how long each ingest stage took on a batch of files, by
  library, folder, capture day, catalogued window or a list of files such
  as a sort log. Median, p95, slowest and total for each stage, and for
  proxies, transcription and shot analysis how that sits against the
  footage's own length. Read from the job records; it changes nothing.
  This is the "before" measurement for the speed work.
- **System page: Update button.** Manage → System now checks for a newer
  release, lists what it would bring, and runs the update (`framefound
  update`: backup, pull, rebuild, restart) from a button, for
  administrators. The update runs as its own program so that it survives
  restarting the server that started it; the page says "restarting" while
  the server is away and shows the end of the update's log if it fails.
  Native (Mac) installs only; a container install says how it is updated.
  Audit log: `system.update_started`. API: `GET /system/update`, `POST
  /system/update/check`, `POST /system/update`.
- **System page: Ingest times.** The `ingest_times` report as a form and
  tables on Manage → System (library, day shot, folder, optionally the
  three slowest files for each stage). API: `GET /system/ingest-times`.

- **Glossary for each library.** A library keeps a list of the names its
  people say, each with the wrong spellings it has been heard as (library
  page → Glossary; `PATCH /libraries/{id}` `glossary`). Speech recognition
  is given the names before it listens (as hotwords, so they apply to the
  whole recording and not only its first 30 seconds), and the known
  mis-hearings are replaced in what it writes. "Add found names" offers
  the list kept for the library (GELCO's is built in), the names on its
  lower-third graphics (`Graphics/LT_*.png`) and, from the command, the
  folders inside a folder you name. Migration 0038.
- **Fixing the transcripts a library already has.** "Check existing
  transcripts" on the same section (or `framefound ops glossary --library
  GELCO`) reports what the glossary would change, counted by spelling with
  examples; "Change these transcripts" (`--apply`) makes the change. What
  the recogniser wrote is kept beside every changed line
  (`transcript_segments.heard`). Subtitle files somebody wrote are not
  touched. Audit log: `glossary.applied`. API: `GET
  /libraries/{id}/glossary/suggestions`, `POST
  /libraries/{id}/glossary/fixes`.
- **`correct_transcript`** (MCP, `tag` scope; `POST
  /assets/{id}/transcript/corrections`): one correction to one file's
  transcript, reported first and made with `apply`. It can be kept to one
  moment and can add the pair to the glossary. A transcript corrected by
  hand is not replaced when the file is transcribed again.
- **Word timestamps.** Each word's start and end are stored with its
  segment (`transcript_segments.words`) for transcripts made from now on.
  Nothing reads them yet: trimming selects to the gaps between words comes
  with the loudness work.

### Fixed (2026-12-13) — December fixes, phase 2: what the first measurements on the Mac mini found
- **Whisper builds whose pages do not say what they were made from.**
  `mlx-community/whisper-large-v3-turbo` and every
  `Systran/faster-whisper-*` were refused: a converter's build has to name
  a model from an approved maker, and those pages name none. FrameFound
  now knows these builds by name (`local_models/policy.py`,
  `KNOWN_BUILDS`): the two converters' plain Whisper conversions, each
  mapped to the `openai/whisper-*` it is made from. The maker is still
  asked about, so `openai` must be on the makers list, and what a page
  does say always wins. No converter became a maker. The names were
  written from the hand-back and from memory: Hugging Face cannot be
  reached from where this was built.
- **A build MLX Whisper cannot open is refused before it downloads.**
  `mlx-community/whisper-large-v3-turbo-fp16` passed every check, then
  failed to load: its weights are `model.safetensors`, and MLX Whisper
  opens `weights.safetensors`. Check now says so.
- **Installs, downloads and comparisons no longer wait behind folder
  reviews.** They were queued at the reviews' own priority, and a review
  only gives way to something more urgent. Work asked for on the AI models
  page is now priority 3 (reviews are 5, tests 0).
- **"Try it on a sample" listens to a clip somebody speaks in**: the
  newest video whose transcript has eight lines or more, and only then the
  newest clip with sound. A box beside the button takes the address of
  one clip's page instead (`POST /local-models/speech/test` accepts an
  optional `asset_id`). For the processor it loads the model first and
  reports that time apart (`load_seconds`), so the speed is the
  listening alone.
- **Built-in memory budgets are 16 GB by day and 24 GB overnight** (were
  8 and 20). Only an install that has never saved its sharing settings
  sees the change; one that has keeps what it saved, so on the mini set
  them under AI models → Sharing this Mac.

### Added (2026-12-13) — December fixes, phase 2: correcting and redoing one clip
- **Correct a transcript on the clip's page.** Above the transcript,
  **Correct** turns each line into a box; the time beside it plays that
  moment. A line is saved when you leave it. What the engine wrote is kept
  beside it ("First written as"), the line keeps its times, and the
  subtitle file is rewritten. `PUT
  /assets/{id}/transcript/segments/{segment_id}`. `GET
  /assets/{id}/transcript` gains each line's
  `id` and `heard`, and `corrected_at` and `reference_kept`.
- **Listen again**, beside it: one clip's transcript is made again by
  whichever engine the settings give the next file. A transcript corrected
  by hand asks first (`POST /assets/{id}/transcript/redo`, 409 until
  `include_corrected`).
- **Corrections outlive a redo.** When a corrected transcript is replaced,
  its lines are kept as the clip's reference (`transcript_references`,
  migration 0042, additive). The comparison reads corrected transcripts
  and kept references alike, so a clip can be corrected once, redone with
  a new model, and still be compared against.
- **Read what each engine wrote.** The comparison now keeps each engine's
  words for each clip beside your corrected words (the first ten minutes;
  `GET /local-models/speech/compare/heard`). The page's regular refresh
  still carries the figures alone.

### Added (2026-12-13) — December fixes, phase 2: search models, and a comparison on your catalogue
- **Search models are added on the AI models page.** A new kind, **ONNX
  Runtime** (`onnx-search`), beside MLX-VLM, llama.cpp, MLX Whisper and
  faster-whisper. It takes ONNX builds of models that put pictures and
  words in one space (CLIP, SigLIP 2 and the like), through the same
  makers, converters and blocked check and the same licence check as every
  other model. Its program is the ONNX Runtime FrameFound already has:
  Install under Software downloads nothing and records the version.
- **Two `.onnx` files are now downloaded,** and only those:
  `onnx/vision_model.onnx` and `onnx/text_model.onnx`. Every other
  `.onnx` (quantised copies, a single combined file) is still left out,
  and each of the two is checked to begin as an ONNX file before it is
  kept. A build that keeps its numbers in a separate `.onnx_data` file is
  not taken yet.
- **AI models → Search → Compare search models on your catalogue.** The
  model search uses now and every installed search model prepare the same
  sample of up to 1,000 pictures and are searched for your approved tags
  (a tag on three files or more) and up to 40 of the Looker's captions.
  For each: the share of the right files in the first 10 and 20, with
  typed tags apart from tags that began as a suggestion; the time for
  1,000 pictures; the memory held; and the size the whole catalogue's
  index would be. "Copy the table" gives it as Markdown for
  `docs/benchmarks.md`. Nothing is written to the catalogue and search
  keeps using the model it uses. `GET` and `POST
  /local-models/search/compare`; audit log `local_models.search_compared`.
- **Cancelling a comparison stops the model being measured** before its
  next picture, and the job ends only when it has stopped. The model
  search uses now is loaded before its pictures are timed, as the others
  are. A model that loads but refuses what it is fed is listed as left
  out, with what it said, and the rest go on.
- **A search model's Test** prepares the newest picture and one sentence
  and reports the time and memory. A search model waits for the memory
  budget in force like any other model, in the Test and in the comparison.
- Not in this part: filling a second index and switching search to
  another model. `FRAMEFOUND_VISION_MODEL` is still read by nothing.

### Added (2026-12-13) — December fixes, phase 2: the Speaker, and one local voice
- **A third role, the Speaker** (ADR-0029, first of its four parts). A
  script goes in and a WAV in a generated voice comes out, made on this
  machine. Nothing is sent anywhere and no paid service is called.
- **A sixth kind on the AI models page, Kokoro (ONNX Runtime)**
  (`kokoro-onnx`). It takes ONNX builds of Kokoro-82M (Apache-2.0)
  through the same makers, converters and blocked check and the same
  licence check as every other model. Its program installs under Software
  into its own environment. One `onnx/model*.onnx` file and the English
  voice files (`voices/*.bin`, American and British) are downloaded; each
  voice file is checked for its size and shape before it is kept.
- **AI models → Speaker.** Choose the model, the voice and the speed.
  **Try it on a sample** reads a short script and reports the time it
  took and the memory it used, with the sound to listen to. **Read it
  aloud** takes a script (up to 20,000 characters), a name and a library,
  and writes `<output folder>/Narration/<name>.wav`. No file is replaced:
  a second file of the same name becomes `<name> (2).wav`. If the
  library's folder cannot be written, the file is kept on the FrameFound
  server and the page says where.
- **Every file is marked as a synthetic voice, and the mark cannot be
  turned off.** In the WAV itself (its comment, software, artist and date
  fields name the model, its build and the voice) and in FrameFound (a new
  table, `spoken_audio`: engine, model and build, voice and its licence,
  script, speed, date, who asked). The page lists what has been read with
  a "Synthetic voice" badge beside each, and plays a file only while it
  still carries its mark.
- A reading waits for the memory budget in force like any other model.
- API: `GET /local-models/speaker`, `PUT /local-models/speaker/settings`,
  `POST /local-models/speaker/speak`, `GET
  /local-models/speaker/spoken/{id}/audio`. Audit log:
  `local_models.speaker_changed`, `local_models.spoke`, `speech.written`.
  Migration `0043`.
- Not in this part: placing a reading on a timeline and marking the
  timeline and its exports; the pronunciation list; cloud voices under a
  budget; the listening test; voice cloning. A reading written into a
  library's output folder is not yet shown as synthetic on a clip's own
  page if a scan catalogues it; that mark comes with the timeline part.

### Added (2026-12-13) — December fixes, phase 2: a reading under a rough cut, marked on the timeline
- **`build_rough_cut` takes `narration`** (ADR-0029): the name of a
  reading the Speaker made, or its id. The file is laid whole on a third
  audio track from the first frame. Its clip is named
  "Synthetic voice: <file>" and carries a marker saying it is a synthetic
  voice, what made it, and to set the platform's disclosure; a timeline
  cannot be written with a reading and without that mark. The reading is
  not fitted to the picture: the answer gives both lengths, the sequence
  is as long as the longer, and the editor decides. Existing calls are
  unchanged, and a timeline without a reading is byte for byte what it
  was.
- **Kept with the cut.** Cut history records which reading lies under a
  cut (migration 0045, one nullable column), so downloading the cut again
  for another computer brings the reading with it, with that computer's
  path. The cut's page shows a "synthetic voice" pill, and the record of
  each export names the reading.
- A reading that was kept on the FrameFound server because the library's
  folder could not be written, and a "Try it on a sample" reading, are
  refused in words: no editing computer could open them.
- A narrated timeline still comes back, unrecorded, when cut history
  cannot be written; before, that failure lost the whole export.
- Not built yet: a reading under selects or a local draft; choosing where
  on the timeline it starts; the mark on a clip's own page when a scan
  catalogues a reading's file. Not verified: Premiere and Resolve have
  not opened a timeline with the third track (Mac check 23).

### Added (2026-12-13) — December fixes, phase 2: names said the way the glossary says
- **One list for a library's names, in both directions** (ADR-0029). A
  glossary line can end with `| say: …`, how the name sounds:
  `Ley = Lee | say: Lay`. Transcription goes on using the spelling and
  the heard-as spellings exactly as before; the Speaker reads the
  respelling wherever the name appears in a script, as whole words,
  whatever the capitals, longer names first ("Brian Ley" before "Ley").
  The script is kept as written in the record; the job's result lists
  what was said differently.
- **AI models → Speaker** lists, before a script is sent, the names the
  chosen library's glossary will have said differently. The library
  page's Glossary box explains the `| say:` part and keeps it through a
  save.
- The glossary API's entries gain an optional `say_as`; entries without
  one are stored and returned as they were, so existing callers and the
  MCP tools are unchanged. No migration.
- A name that ends in an abbreviation's full stop ("George E. Ley Co.")
  no longer takes the end of the sentence with it when it is respelled:
  the stop is kept where a new sentence follows.
- Not built yet: phoneme spellings (a respelling in letters is all a
  line holds), and a per-voice list. Whether "Lay" makes Kokoro say Ley
  right is for the ear on the Mac (Mac check 22).

### Added (2026-12-13) — December fixes, phase 2: search can read a second index, with a way back
- **AI models → Search → Use this index for search** (ADR-0028, the third
  of its three steps, for search). Once a second index has every frame,
  search and "more like this" can be switched to read it: the query is put
  into numbers by that index's own model and compared only with that
  index's vectors. Vectors from two models are never compared.
- **Go back to the built-in model** is at once. The built-in model's
  vectors are still made for every new file, whatever search reads, so
  they never fall behind. The index is kept and goes on taking new files.
- **Only a complete index that is taking new files can be switched to.**
  The page says why when it cannot: not complete, stopped, its model
  removed or no longer approved, or its fast lookup not built. An index
  search is reading cannot be stopped.
- **If the chosen index stops being readable** (it or its model was
  removed, the model's maker was blocked), search reads the built-in
  vectors and the page says so in red, with the reason. Search never
  answers "nothing found" because of a switch.
- **Try it on a sample:** type a search of your own; the built-in model
  and each index that has vectors answer it one after the other, with the
  measured time to word the search, the time to find the nearest, the rise
  in the server's memory, and the pictures found. It changes nothing, and
  a model loaded only for the try is let go of after it.
- **Fast lookup on PostgreSQL.** When a fill completes it builds a
  nearest-neighbour index over that index's rows (HNSW, cosine, built
  without blocking writes). The search query is written to match it.
- **Not changed, on purpose:** tag suggestions, shot descriptions, rooms,
  listings and slideshows keep reading the built-in vectors with the
  built-in model. Their cut-offs were measured on that model's scores and
  would be wrong on another's. Moving them is a separate decision.
- **Removed:** `FRAMEFOUND_VISION_MODEL`, which nothing read. A line left
  in `framefound.env` is ignored.
- API: `POST /local-models/search/index/{id}/use`, `POST
  /local-models/search/index/built-in/use`, `POST
  /local-models/search/index/try`. The state answer gains `using`,
  `using_built_in`, `using_problem`, and each index `in_use` and
  `not_ready`. Audit log: `local_models.search_switched`. No migration:
  the choice is one stored setting.
- When the index search was switched to cannot be read (its model was
  removed, say) and search has fallen back by itself, the page still
  offers **Stay with the built-in model**, which forgets the switch.
  Before, the choice could not be cleared and came back with the model.

### Added (2026-12-13) — December fixes, phase 2: a second search index, filled in the background
- **AI models → Search → A second search index** (ADR-0028, the second of
  its three steps). An installed search model makes a vector for every
  frame search covers, in a table of its own, beside the vectors search
  reads. **Search is not changed:** it goes on using the model it uses.
  Switching to a complete index is the next part.
- **Start it now or tonight.** It is a job on the local AI lane, behind
  anything a person is waiting for, and it stops between batches of 64
  frames when the memory budget in force no longer fits the model or
  something more urgent is queued, to go on from where it was.
- **The estimate is said before it starts** and kept beside the progress:
  the time and the size come from Compare them, when it has measured that
  model. With no comparison there is no estimate and the page says so.
- **Stop filling** keeps what was made. **Go on filling** makes only what
  is missing. A frame whose picture is gone or cannot be read is tried
  once and counted on the page; a model that refuses what it is fed fails
  the fill and writes off no frame.
- **New files are added as they arrive** while an index is filling: after
  a file's frames are prepared for search, a top-up is queued. A stopped
  index takes none.
- Removing the model keeps its vectors; the page says to add the same
  build again to go on. The index is joined to the re-added model by its
  maker's name and revision, since a re-added model is a new row.
- A complete index that was stopped can be told to **Take new files
  again**.
- A file that arrives while a fill is finishing is not missed: when the
  only fill for an index is already running, one more is queued behind it.
- API: `GET` and `POST /local-models/search/index`, `POST
  /local-models/search/index/{id}/stop` and `/resume`. Audit log:
  `local_models.search_index_started`, `_stopped`, `_resumed`. Migration
  `0044` (two new tables, `search_indexes` and `frame_vectors`).
- Not in this part: search reading the new vectors, the nearest-neighbour
  index over them, rebuilding tag prototypes, and removing an index.

### Fixed (2026-12-11) — December fixes, phase 1: timelines, capture times, new footage, health
Written and tested on Linux, with SQLite and stand-in files: nothing below
has run on the Mac, against the share, or been imported into Premiere.
What can only be checked there is listed, in the order to do it, in
docs/testing/2026-12-11-december-fixes-mac-checks.md. Decision: ADR-0025.
Catalogue changes: migration 0037.
- **A high-frame-rate clip imports at its real length.** A ten-second
  piece of a 59.94 fps drone clip arrived in Premiere twenty seconds long,
  because Premiere doubles the in and out of a `<clipitem>` that says
  `timebase 60`. Every FCP7 file FrameFound writes (rough cuts, selects,
  local drafts, the web and panel bin exports) now declares such a clip
  at the rate it is edited at, as Premiere writes it itself: 59.94 in
  29.97, 50 in 25, 47.952 in 23.976 (the rate itself is halved while it
  is 47.5 or more, so 119.88 and 120 give 29.97 and 30, 100 gives 25, and
  a phone's averaged 59.4, 60.6 and 49.3 give 30, 30 and 25). A clip is
  NTSC only when its file is: 59.95 is a 60 FALSE file and a 30 FALSE
  clip. Only the `<file>` keeps the true rate. Fixtures for hand import:
  `apps/server/tests/fixtures/fcp7/59.94_in_29.97.xml`, `50_in_25.xml`,
  `47.952_in_23.976.xml`.
- **Frames are counted, not worked out.** `assets.frame_count` holds the
  number of frames the container says it has (ffprobe's `nb_frames`),
  read when a file is probed. It is stored only when it agrees with the
  video stream's own length (within 1.5 frames), is no more than
  2,147,483,647 and the picture starts within half a second of the
  file's start. Files trimmed without re-encoding, fragmented MP4s,
  damaged tables, Matroska and transport streams have no count, and cuts
  use their duration. A clip's length in a timeline comes from a stored
  count, and no out point passes the last real frame, unless: the clip
  has a variable or off-nominal frame rate, the count is more than 1.5
  frames above duration times rate or under half of it, or there is no
  frame rate. A clip whose sound runs past its picture is cut to its last
  picture frame. Duration times rate landed a frame short on several
  drone clips, and some cuts ended past the end of their file.
- **`build_selects` takes the sentence being said.** A moment's `at_s`
  can be any time inside the sentence; it was snapped to the sentence
  before. An `at_s` up to 0.05 s before a sentence's start takes that
  sentence. A transcript cue that holds two sentences gives the first for
  a time at its start. With `query` and `moments` together, the query
  only places a spoken moment that has no `reason` of its own and sits at
  a cue's start; a moment with its own `reason` is taken at the time
  given. Where the transcript has no full stop, a pause over 1.5 s ends
  the sentence. Sentence rules: names are told from the transcript's own
  mid-line capitals; a line ending on to, with, for, from, by or than
  carries on; "no." and "I." end a sentence unless "No." is before a
  figure or the letter is an initial in a name; an ellipsis before "I" or
  after a word like "and" does not end a sentence. The same builder is behind **Send to Premiere** on the
  search page and `POST /panel/export/selects`.
- **One marker for each moment in a select.** Moments of one clip close
  enough to overlap still become one select, and each now keeps its own
  marker at its own time, on the bin clip and in the sequence. Their
  comments were glued into one marker.
- **`search_media` gives where the sentence starts.** For a transcript
  match `at_ms` is the start of the sentence that says the query, not the
  start of the cue, and the compact line prints it to the millisecond
  with trailing zeros dropped (`@44.01s`, `@12s`). That time can be
  passed to `build_selects` as it is.
- **A moment `build_selects` cannot honour is refused** (MCP tool error;
  HTTP 400 on `POST /api/v1/selects` and `POST /api/v1/panel/export/selects`):
  `in_s` without `out_s` or the reverse, an `at_s` at or past the clip's
  end, an `at_s` outside the range given. Each of these used to build
  something wrong without saying so.
- **Canon capture times were five hours early.** A capture time is now
  placed by the file's own offset where it states one; else, where the
  container marks the time as UTC, as real UTC for a camera known to
  write it (DJI, Apple) or a file that names no camera; else as a wall
  clock in the zone set for its folder, or the library's **time zone**,
  daylight saving included (ADR-0025). A Canon writes its wall clock
  into a field the container calls UTC, so its clips sorted five hours
  ahead of the drone's, fell outside date filters and had "night" for
  light. In a library with no zone set, a time without an offset is
  still read as UTC; a file that states its own offset is placed by it
  there too, and more of those offsets are read than were (one after a
  fraction of a second used to be dropped). One exception with no zone
  set: a file with both a container time and an XMP or EXIF CreateDate
  that has no offset is now read from its container, and can move
  (ADR-0025). An offset on the XMP copy of DateTimeOriginal is used when
  the EXIF copy has the same digits and no offset. A date within two days
  of 0001-01-01 or 9999-12-31 is a clock never set: no capture time.
  Folder and camera names in capture-time rules are compared without
  regard to case or to how accents are stored; the same name in two forms
  is refused as listed twice. The rule that placed each
  file is kept (`assets.captured_rule`: `offset:-05:00`, `utc`,
  `zone:<zone>` for the library's zone, `folder:<zone>` for a folder's,
  `no-zone`) with the clock's own digits (`captured_wall`). Files
  already catalogued keep the time they have until
  `framefound ops fix_capture_times` is run.
- **A date without an offset means local time** in `find_shots` and
  `find_media`: `captured_after="2026-12-10T15:00:00"` is 3 pm in the
  library's time zone, and the answer says which zone was used ("Capture
  dates without an offset were read as America/New_York time."). A
  library with no zone is read as UTC, and the answer says that too. A
  bare date is the start of that day in the library's zone, for both
  bounds: for the whole of the 10th pass `captured_after` 2026-12-10 and
  `captured_before` 2026-12-11, and the answer says so when
  `captured_before` is a bare date. The `captured` column of `find_media`
  and `search_media` is the day in the library's zone (UTC where none is
  set); `captured_at` in a verbose answer is the UTC moment.
- **`find_shots` says which filter left nothing.** An empty answer names
  the first filter that turned every shot away and what the shots do
  have ("captured_after 2026-12-11 left 0 of 16 analysed shots in scope.
  They were captured 2026-12-10 09:00:00 to 16:30:00 America/New_York.").
  The advice to run the backfill is given only when no clip in scope has
  been analysed; offline footage and a folder name that matches nothing
  have sentences of their own. A capture window with no room (a bare
  `captured_before` on or before `captured_after`'s day) gets the call
  that was meant, and an empty window says how many clips inside it are
  online but not analysed yet.
- **New footage is catalogued without Scan now.** Each library has **hot
  folders** (`libraries.hot_folders`, **To Sort** unless changed) that
  the scanner lists every three minutes, between the batches of a scan
  too, and feeds into the usual wait for a copy to finish. A file-system
  watcher cannot be relied on for this: a network share does not tell
  the server what another computer copied onto it. A hot folder that
  cannot be entered or listed is skipped and the others are still
  listed. A file dated ahead of the server's clock is catalogued on two
  unchanged looks. Log lines `scanner.hot_folders`, `hot.offered`,
  `hot.folder_problem`, `hot.folder_ok`,
  `stability.dated_ahead_of_clock`.
- **A file too fresh for a scan is not left for the next one.** A scan
  hands a file that changed in the last minute (an empty file, the last
  five) to the watch queue, which looks every few seconds and catalogues
  it once two looks ten seconds apart agree: in any folder, for folder
  scans and scheduled scans alike. The watch queue no longer reprocesses
  an unchanged file that a scan catalogued or a job re-bound first
  (`watcher.processed` with action `known`). Folder-prefix queries in
  the scanner are exact on both databases.
- **A scan that hits an error is recorded as failed**, with the reason
  and "Scan again to carry on"; a scan is never left "running" and no
  scanner restart is needed. Log lines `scan.crashed`, `scan.abandoned`.
- **A folder named like a storage marker hides nothing.** A store is
  marked by a file. A folder called `.framefound-incoming`,
  `.framefound-proxy-store`, `.framefound-bulk-store` or
  `.framefound-data-store` is ignored as a hidden folder and no longer
  keeps the scanner out of its parent.
- **An empty file is reported, not skipped.** A zero-length file nothing
  has touched for five minutes is catalogued as **damaged** ("zero
  length", log `scan.zero_length`). It was left out of the catalogue for
  ever, with no word to anyone. A real copy over the same name is read
  as a changed file and processed.
- **A file moved before its jobs ran is found.** A job whose file is not
  where the catalogue says looks through the same library for a file of
  that name, size and partial hash before calling it missing, takes the
  new path and goes on (log `relocate.rebound`). The search has a budget
  (20 seconds or 3,000 folders), runs on the server's workers only, and
  finds a moved file, not a renamed one: the next scan finds those, as
  before. A stage skipped because the file was not reachable is queued
  again when the row is bound to its new path by a scan, the watch queue
  or a later job, the proxy stage included, so **Reprocess** is not
  needed after such a move (`relocate.stages_queued_again`).
- **Damaged files are found when they arrive.** The metadata stage checks
  a new or changed file (`processing/integrity.py`): zero length, a
  video or audio file cut short or without its `moov` atom, a file
  nothing can read as what its name says, uncompressed sound in an AIFF
  or WAV file (`.aif`, `.aiff`, `.wav`) shorter than its header claims, a
  picture that does not begin like one. An MP4 or MOV with one short box
  after a whole index (`moov`) and whole picture data (`mdat`) is let
  pass when the probe read the clip's streams. Such
  a file gets `assets.damaged` (the reason) and `processing_status`
  `damaged`; every stage skips it ("Damaged file, not processed: …")
  except the metadata stage and the content hash check, and a fresh copy
  clears it. A damaged editing proxy is never paired with its original
  and is un-paired if it was; a fresh copy is paired by the next scan. Files already catalogued are not
  checked again. Knowingly not caught, because no check for them is
  certain: a cut MKV, AVI, MP3 or transport stream, a fragmented MP4
  that stops early, an MP4 cut in a padding box that sits between two
  `mdat` boxes, a photograph cut off part-way down, RAW and HEIF stills,
  Blackmagic RAW.
- **A stage that fails on everything is reported.** A stage whose last
  five files all failed, or that failed on more than half of at least
  ten files in 24 hours, raises an alert with the error (ids, paths and
  numbers taken out, so the same fault groups) and the fix where one is
  known (PyAV 19; a full disk). It is counted in files, not attempts,
  and a retry of a file that had already failed before the stage last
  worked does not count towards "in a row". It clears after five files
  in a row succeed, unless the new files after them are mostly failing
  (five or more, over half). Stages are judged for each library as well
  as over all, and thumbnails for each kind of file; the alert names the
  part ("Transcribing speech is failing in GELCO", "Making thumbnails is
  failing for videos"), one alert a stage at most. With no known fix it
  says "No fix is recorded for this error." and, for stages other than
  thumbnails and proxies, "The Processing page lists the newest
  failures." Every transcription failed for a month and the only sign
  was a list on the Processing page.
- **A sound-only file with a video extension** (a voice memo `.mp4`, a
  sound-only `.mov`) gets a waveform and no thumbnail, and no longer
  counts as a failed thumbnail. Blackmagic RAW is left out of this rule.
  The scanner's sweep asks such a file for its waveform, once, and no
  longer queues it for a thumbnail on every pass.
- **A folder that leaves the share takes only its own files with it.** A
  folder named `Pete_Dye` that was renamed or removed marked the files of
  a neighbour named `Pete Dye` missing as well, until the next scan.
- **A catalogued file being copied over during a scan** is no longer
  marked missing by that scan. It is counted as too fresh and read again
  when the copy has settled.
- **A file replaced in place loses its old frame count**, so a count from
  the shorter file it replaced cannot cut the new one short.
- **A selects reel built from a search** leaves out a match that falls
  after the end of a clip's picture (sound that runs on) and says so in
  its note. It used to stop the whole reel with an error.
- `fix_capture_times` holds no database transaction open while it reads
  files from the share.
- `overview` names a library whose share is not mounted, and
  `processing_status` counts the files the last scan left as too fresh.

### Added (2026-12-11) — December fixes, phase 1
- **Timelines are written to a file.** `build_rough_cut` and
  `build_selects` write the XML to a file and answer with the path, on
  the server and on the profile's computer, and a short summary. With a
  token that has the `export` scope (**Allow export** on the Security
  page) the file goes into the library's **output folder** (`_framefound`
  at the library's root, or `libraries.output_folder`), or where
  `output_path` says: another folder or file name inside a library. A
  token without `export` writes nothing into a library: its file is kept
  under `<data folder>/outputs/<library>/` and `output_path` is refused.
  A read-only account gets the XML in the answer and no file, and its
  `output_path` is refused. `return_xml: true` returns the XML in the
  answer and writes no file, unless `output_path` is passed too. Nothing
  is overwritten: a taken name gets ` (2)`, ` (3)`. In `output_path`, a
  folder name starting with a dot is refused; a new folder's name is
  cleaned for Windows and the answer says what it was named; line
  breaks, tabs and Windows device names are refused. When the share
  cannot be written no `.xml` is left on it, the file is kept under
  `<data folder>/outputs/<library>/`, and the answer gives the cause and
  a next step that fits it (full disk, no free name, name too long, link
  loop, share away, not writable). Audit event `timeline.written`, also
  for a file kept in the data folder for a token without `export`
  (`fallback: true`); none when `return_xml` alone is used. docs/mcp.md
  has the detail.
- **A library's output folder cannot have a folder name that starts with
  a dot**, or one of FrameFound's storage marker names: the server
  answers 422 and the Libraries form says so before saving.
- **`find_shots` takes `fields`**: the names of what each shot should
  carry, for an answer between the one-line form and `verbose`. The
  answer is text lines only, with no structured content: a first line
  naming the fields (`20 of 24 shots | id | start_s | …`), then one line
  a shot, values divided by ` | `, `-` for an empty value, subjects as
  names with the strongest first.
- **MCP tool `scan(library, folder=None)`** queues a scan of a library
  or of one folder, behind a new panel-token scope, `scan`. The scope is
  the box **Allow starting scans** on Security → Panel tokens, off for
  every kind of token unless ticked. The token must also belong to an
  admin account, checked on every call; the refusal says which of the
  two is missing. In the web chat panel an admin can start a scan after
  a yes; anyone else is told an admin can press **Scan now**. `overview`
  gains `can_scan`. Audit event `library.scan_requested`.
- **MCP tool `processing_status(library=None, folder=None, limit=10)`**:
  files in each state, work still to do, the queues, failing stages,
  damaged files, the last scan and the newest arrivals grouped by what
  they still wait for. It also checks that each library's folder can be
  read (2 seconds at most) and says when a share is not mounted. The
  answer aims at 2 KB at the default limit and at most about 4 KB with a
  higher one; when the arrivals do not all fit, the last line says how
  many were left out and how to ask. Failing stages, damaged files and
  scans are never cut. A damaged file that has been deleted or moved is
  no longer listed. Read scope. `overview` gains `health`: one line for
  each failing stage and one for each library whose share is not
  mounted. A fix shared by several failing stages is given once.
- **Scan one folder.** `POST /libraries/{id}/scan` takes an optional
  `{"folder": "To Sort"}`; a scan row has a `folder` (`scans.folder`),
  and a folder's scan marks files missing only inside that folder. The
  **Scan now** button still scans the whole library.
- **Web.** Processing shows a card for each failing stage above the
  queue tiles and a **Damaged files** section (file, size, first seen,
  what is wrong; the newest 50). A failing stage is also an alert at
  the top of every page. Libraries has **Time zone and folders** for
  each library: time zone, hot folders, output folder, and the
  capture-time rules shown read-only. Security → Panel tokens has
  **Allow starting scans**, which says it works only for an admin's
  token, and new words for **Allow export**. The Libraries pill reads
  "originals read only". `GET /system/processing` gains `stage_health`
  (each entry with `where`: "in GELCO", "for videos" or ""), `damaged`
  and `damaged_total`; `GET /system/alerts` gains `fix` (the known fix
  or "No fix is recorded for this error.", no longer part of `detail`);
  `PATCH /libraries/{id}` takes `time_zone`, `capture_time_rules`,
  `hot_folders` and `output_folder`, and refuses `null` (422) for the
  fields that cannot be empty: send `[]` to turn hot folders off, `{}`
  for no capture-time rules, `""` to turn proxy pairing off. A save on
  the Libraries form that does not reach the server says "Could not
  reach the server; nothing was saved."
- **`framefound ops fix_capture_times`** (`python -m
  framefound.ops.fix_capture_times`): places the capture times of files
  already catalogued by the rules above, and works out the sun and the
  light class again for the shots of every clip that moves. Reports
  first, by camera, with the rule each camera's files get and why;
  `--apply` stores. `--library` (required), `--zone` (for a library that
  has none yet; `--apply` stores it on the library), `--folder`,
  `--camera`, `--limit`, `--all`, `--reread`, `--relight`. Audit event
  `capture_times.fixed`. `--apply` keeps a record of every capture time
  it replaces: a new CSV under `capture_times` in the data directory,
  `<library>-<UTC time>.csv` (path, old_utc, new_utc, rule), never
  overwritten, named after the "Stored:" line and in the audit row
  (`record`). If it cannot be written nothing is stored and the exit
  code is 1. `--reread` also opens files of rows with no capture time
  and gives them one. Positions lent to files with no GPS, cuts
  already built and what a local model wrote are not redone
  (docs/location.md).
- **`framefound ops frame_counts`** (`python -m
  framefound.ops.frame_counts`): fills `assets.frame_count` for videos
  catalogued before it existed, one header read a file. Reports first;
  `--apply` stores, 200 files a commit, so a run cut short keeps what it
  stored. `--library`, `--limit`, `--after FILE` (carry on after the last
  file a limited run asked). Never changes a count that is already
  there. Audit event `frame_counts.filled` (`count_not_kept`, and
  `interrupted: true` for a run cut short).
- **Settings**: `FRAMEFOUND_HOT_FOLDER_SECONDS` (180; held between 120
  and 240), `FRAMEFOUND_RELOCATE_SECONDS` (20) and
  `FRAMEFOUND_RELOCATE_MAX_DIRS` (3000; 0 in either turns the search for
  a moved file off), `FRAMEFOUND_RELOCATE_REMEMBER_SECONDS` (300).
- **Migration 0037**, additive, no row rewritten: `libraries.time_zone`,
  `capture_time_rules`, `hot_folders` (default `["To Sort"]`, for
  existing libraries too) and `output_folder`; `assets.frame_count`,
  `damaged`, `captured_wall` and `captured_rule`; `scans.folder`.
- **Dependency**: `tzdata>=2024.1`, the time-zone database, because the
  slim container images carry none.
- **Docs**: docs/mcp.md (a "use this instead of" line for every tool,
  the new tools, what a refusal says, answer sizes), ADR-0025,
  docs/testing/2026-12-11-december-fixes-mac-checks.md (the checks
  still to make on the Mac), docs/mac.md (After the December fixes
  update; New footage and timelines; Capture times and frame counts),
  docs/storage.md (Timelines in a library), docs/architecture.md (How
  new files are noticed), docs/location.md (After capture times are
  corrected), docs/data-model.md, docs/panels.md (the `scan` scope,
  and the one file a token with `export` can now cause to be written),
  docs/threat-model.md (that one write), docs/chat.md, README.md, the
  roadmap entry of 2026-12-11, and `.env.example`.

### Changed (2026-12-11) — what an existing caller can notice
- **`build_rough_cut` and `build_selects` no longer return the XML by
  default.** The answer is short text with the path of the file that
  was written; a caller that read `xml` from the answer must pass
  `return_xml: true`, or read the file. `return_xml: true` alone writes
  no file. A token of a read-only account still gets the XML in the
  answer, since it may not write a file. The chat panel passes
  `return_xml` itself, so its download works as before; a build from the
  panel writes no file anywhere.
- **A timeline lands in a library only for a token with `export`.**
  Scopes are set when a token is made, so Claude's connector needs a new
  token with **Allow export** ticked for timelines to reach the share.
- **`captured_before` with a bare date still stops at the start of that
  day** (`find_shots`, `find_media`); what changed is whose midnight it
  is: the library's, not UTC's. For the whole of the 10th pass
  `captured_after="2026-12-10"` and `captured_before="2026-12-11"`. And
  once a library has a time zone, every date without an offset is read
  in it instead of as UTC.
- `search_media` prints a hit's time to the millisecond with trailing
  zeros dropped (`@16.14s`, `@12s`; it was `@16.1s`, `@12.0s`), and for a
  transcript match the time is the sentence's start, not the cue's.
- An empty `find_shots` answer reads differently (see Fixed), for anyone
  matching on its text.
- A selects answer carries `at_s` and `markers` for each select, and a
  select made of several moments has several markers where it had one.
- FCP7 files count a high-frame-rate clip's in, out, duration and
  markers in the editing rate's frames, for anything that reads those
  files.
- A zero-length file is now in the catalogue (as damaged) instead of
  absent, and `processing_status` on an asset can be `damaged`.
  **Reprocess** on a damaged item runs the metadata stage only, which
  looks at the file again and queues the rest if it is whole. The mark
  is cleared only when the file could be read at that moment and nothing
  is wrong with it: if the share or ffprobe fails then, the file stays
  damaged, and Reprocess is pressed again when the share is back.
- A file that was moved while its jobs waited is no longer flagged
  missing at once; its job can take up to the search budget longer.

**After updating**, in this order (docs/mac.md, "After the December
fixes update", has each step):
1. `framefound update` brings the release, and migration 0037 runs as
   FrameFound starts. Nothing else is needed for new footage to arrive
   from **To Sort**, for damaged files and failing stages to be
   reported. Timelines reach the share once Claude's token has **Allow
   export** (step 4).
2. Set each library's **time zone** (Libraries → the library → **Time
   zone and folders**), and check its hot folders. Until a zone is set,
   a capture time or a date filter without an offset is still read as
   UTC there.
3. Run the two ops tools, report first, and `--apply` only when the
   owner says so: `framefound ops frame_counts --library <name>`, then
   `framefound ops fix_capture_times --library <name>`.
4. Make a new Claude token, signed in as an admin, with **Allow export**
   ticked so that timelines are written into the library, and **Allow
   starting scans** ticked if Claude should use `scan`. Existing tokens
   do not gain a scope; revoke the old one.

### Fixed (2026-12-01) — transcription failing on PyAV 19
- Every transcription failed with "open() got an unexpected keyword argument
  'metadata_errors'": PyAV 19 removed that argument, and faster-whisper
  (1.2.1, the latest) still passes it while allowing any `av>=11`. The `ai`
  extra now holds `av>=11,<19`; `framefound update` installs 18.1.1 in
  place of 19.
- **`framefound ops requeue_transcripts`** (`python -m
  framefound.ops.requeue_transcripts`): queues transcription again for
  audio with no transcript, which the scanner's sweep gives up on after
  three failed turns. Reports first; `--apply` queues. `--library`,
  `--first <folder glob>` (to the front of the queue), `--only`, `--media`,
  `--limit`. Leaves alone clips heard with no speech, files offline, not
  processed yet or being transcribed now, and paired proxies; will not
  queue while the transcribe queue still holds messages. Audit event
  `transcripts.requeued`.

### Added (2026-11-14) — after the mini's first update
- **`framefound panel`**: the Premiere panel as a `.ccx`, in
  `~/FrameFound/premiere-panel/FrameFound-<version>.ccx`. Double-clicked,
  Creative Cloud installs it (Window → UXP Plugins → FrameFound); no UXP
  Developer Tool. `framefound install` and `update` make one for each new
  panel version and say to double-click it (docs/panels.md).

### Changed (2026-11-14) — after the mini's first update
- **Proxies on Apple's media engine: a refused file goes to the CPU.**
  The media engine is asked with `-allow_sw 0` (never Apple's software
  encoder), and a file it refuses is made with libx264 instead. The
  quality is the `FRAMEFOUND_PROXY_VIDEOTOOLBOX_QUALITY` setting (see the
  December entry above), not a separate constant.

### Fixed (2026-11-14) — after the mini's first update
- **Premiere panel 0.4.1: the manifest's `host` is an object.** As a list,
  Creative Cloud refused the `.ccx` ("Couldn't install plugin… Error code
  -4"). Packaging now refuses the list form.
- **`framefound update` skipped new extras on the first update to a release
  that adds one.** The update that runs is the old release's code, and it
  installed the package with its own (old) list of extras before handing
  over, so the first update from before #44 left out `chat` (`anthropic`)
  and the chat panel had nothing to call Claude with. `framefound install`,
  which every update hands over to, now installs the package with the new
  release's own list (`installer.install_packages`).
- **Tailscale on a Mac read "not answering" while the app was connected.**
  The app's binary acts as the app, not its command line, without a
  terminal, and the API runs as a launchd agent; it is asked with
  `TAILSCALE_BE_CLI=1`. Failures are logged with the exit code, stderr or
  timeout (`tailscale.app_failed`).
- **Free space on large NAS shares** (Storage page, `doctor`, move checks,
  model downloads): a 20 TiB share read as 3,915 GB. macOS's `statvfs` has
  32-bit block counts; free space is read with `statfs` there
  (`storage/space.py`).
- **Storage page:** the old-copies sentence is never shown without its
  folder ("…still in ." right after a move, not reproduced).

### Measured (2026-11-14) — a model's memory on the mini
- **Test's memory figure matches Activity Monitor.** On the mini, Test
  reported 9.2 GB for Gemma 4 12B (`gemma-4-12B-it-OptiQ-4bit`) and 5.7 GB
  for Gemma 4 E4B (`gemma-4-e4b-it-4bit`); Activity Monitor showed the
  `python` process at 9.08 GB and 5.58 GB. MLX-VLM's `peak_memory` is in GB,
  as believed, and reads about 0.1 GB high, the safe side for a budget.
  E4B peaked at 6.6 GB in a comparison. The model server listens on
  127.0.0.1 only (`lsof`, port 54806).


### Added (2026-11-14) — local AI models, the Claude chat panel, bulk storage on the NAS
Nothing below has run with a real model, on a Mac, or against the real
Claude API; model answers in the tests come from a stand-in
(docs/local-models.md).
- **Bulk storage, a folder per kind** (docs/storage.md): proxies, renders,
  exports, basemaps, backup copies and the model library each live in a
  subfolder of one bulk folder, or anywhere of their own. A **Storage**
  page and `framefound storage` / `framefound storage move <kind> <folder>`
  move one kind at a time (copy, check, switch; never a delete), with
  Remove old copies and **Make the missing proxies again**
  (`POST /storage/proxies/rebuild`). `framefound install --store <folder>`,
  `FRAMEFOUND_BULK_DIR`.
- **Chat panel with Claude** (docs/chat.md): **Ask Claude** on every page;
  the connector's tools run on the server as the signed-in user, with the
  page's context; streaming turns; tag decisions, paid reviews and folder
  reviews ask first (`chat.tool_approved` / `chat.tool_declined` in the
  audit log); **Stop**; the monthly budget checked before every request
  (ledger purpose `chat`); pictures on by default with a per-conversation
  switch; **Chat model** on Security. `/api/v1/chat`, migration 0031.
  Panel-only tools `local_cut_draft` and `start_folder_review`; the
  external connector does not gain them.
- **AI models page** (Manage → AI models, Mac install; docs/mac.md, ADR-0023):
  check a Hugging Face model before downloading (publisher, source,
  licence, files, size, memory, runtime), download, resume, remove; the
  **Looker** and **Editor** roles, copied to this Mac first when the
  library is on a share; **Test**; the software that runs models (MLX-VLM,
  then llama.cpp) installed, updated and rolled back from the page; day and
  overnight memory budgets, the overnight window, Pause, Unload now; makers,
  converters and blocked publisher lists (44 blocked built in); a sealed
  Hugging Face token; recent activity. `/api/v1/local-models`, migration
  0032. New Mac services `model-server` and `worker-local-ai` (queue
  `local_ai`); `FRAMEFOUND_RUNTIMES_DIR`; `framefound doctor` local-AI lines.
- **Compare** (AI models › Compare models; ADR-0024): a frozen sample from
  finished cuts' shots, a folder, a listing or an earlier comparison; one
  `compare_model` job per model; answers side by side with agreement
  against decided tags and used shots given as counts; the owner's
  decision and an optional "Make it the Looker". Nothing reaches the
  catalogue. `/api/v1/local-models/compare`, migration 0033.
- **Looking** (docs/local-models.md): **Review with AI** on a folder or
  library, Start now or Tonight, clips made ready first, Cancel keeps what
  was looked at; a per-library "Look at new footage with AI" switch; tag
  suggestions of origin `local` with the moment in the clip; a caption and
  0–100 score per photograph and shot. Browse gains a **Folders** view and
  a viewer; reviews show on Processing; an item's page shows what the
  model saw and a clip's page lists its **Shots**. Search ranks by the
  score (±10% at most) and matches "AI caption"; listing culling and
  `find_shots` (`min_score`, `order="score"`) use it. `/api/v1/looks`,
  `GET /assets/{id}/shots`, migration 0034.
- **Colour** (docs/video-looks.md): a **Look card** on each clip (the
  model's suggestion, the learned look, no change), Suggest a look for a
  clip or a folder, Adjust with eight sliders, a `.cube` LUT (33 or 65
  points) or a folder's as one zip; on a listing, **Ask the local model**
  for straightening, sky, caption and file name, applied with auto-edit
  mode `local`. `/api/v1/clip-looks`, `/listings/{id}/local-edit`,
  migration 0035.
- **Rough cuts from the local Editor**: a **Cuts** page (`/cuts`, one line
  per family of versions) and a page per cut with its shots, Compare of
  two versions, Download for Premiere for any path profile, Draft again,
  Delete this version and Ask Claude to review. **Draft a cut** from the
  Cuts form, Search's ticked clips, a clip's page or a folder in Browse.
  `build_rough_cut` takes `parent` to keep a revision beside the cut.
  `/api/v1/cuts`, job `draft_cut`, migration 0036 (versions, provenance,
  `sent_at`, piece notes, `cut_drafts`).
- **llama.cpp** as a second runtime for GGUF builds, from GitHub's pinned,
  checksummed release archive, by version or daily build; the Check lists
  a repository's builds and suggests one; a model on llama.cpp not yet
  compared asks "Make it the Looker anyway?" before a role.
- `framefound update` backs up the catalogue first and stops if the backup
  fails; `framefound update --skip-backup`.
- `framefound doctor`: `locale` and `rsync` lines.
- `GET /cuts` pages with `offset` and `more`.
- Demo mode for review on any machine (`FRAMEFOUND_LOCAL_AI_DEMO=1`, made-up
  answers, ignored on a real install) and a dev seed for every new page
  (`seed_dev.py`, `--local-ai-only`).
- Docs: docs/chat.md, docs/local-models.md (now the guide as built),
  docs/video-looks.md, ADR-0023, ADR-0024; docs/mac.md gains Updating,
  Bulk storage and Local AI models.

### Changed (2026-11-14)
- `framefound ops shots backfill` with no `--library` does every library
  in turn.
- The viewer from Tags (← →, Y / N, Esc) is the one viewer on People,
  listings and slideshows too; People opens a clip at the moment the face
  appears.
- Every page has its own browser-tab title instead of plain "FrameFound".
- The shot search, cut history and rough-cut writer moved out of the
  connector into `framefound/nle/`, so `ops.shots import-cut` and the
  Cuts API work without the `mcp` extra; connector answers are unchanged.
- An update git refuses ends with a plain message naming the files edited
  on this Mac, instead of `git failed (exit 1)`; an edit is never discarded.
- Answering a tag suggestion and Re-learn no longer wait on the queue.
- Storage lists the model library like any other kind (no longer
  "Reserved"); Basemaps says where its maps are kept.
- The Manage menu works from the keyboard.

### Fixed (2026-11-14)
- **Mac install:** Homebrew's rsync is installed beside macOS's older one;
  the `framefound` command is in place before the database and services
  start; every service starts with `LC_ALL`/`LANG` `en_US.UTF-8`, so
  Postgres starts as a background service.
- A nightly backup whose copy to the NAS fails (full or dropped share) is
  kept on the Mac and says so, instead of failing.
- A folder review could ask about the same clip again and again and never
  finish ("20 of 8") when a clip had shots on record but no ready
  shot-analysis file. Such a clip is made ready like any other, and if it
  never becomes ready it is looked at shot by shot from the shots on
  record. A review never asks the same model about an item twice and its
  count never passes its total; an answer that did not count shows as
  "could not be looked at" with a plain sentence, and the answer and its
  tag suggestions are kept.
- Applying a listing's local edits leaves out a photograph whose
  suggestion was made again after you looked, and says how many.
- The Draft a cut folder picker counts clips in sub-folders; a draft from
  footage holding more than 20,000 shots is refused in plain words, from
  the page and the chat panel alike.
- Sampled search frames are written whole or not at all.
- Send to Premiere from a search result found by its AI caption starts at
  the matching shot, instead of at 0 s.
- `ops.shots backfill --inline` drops a shot's old AI look when the shot's
  boundaries change, and no longer stops after one clip fails.
- The model server refuses a model whose llama.cpp program was deleted with
  a sentence, instead of an internal error; Compare holds back a model
  whose software is not installed.
- A model download that drops reports the amount actually kept.
- Slideshows: Render while the queue is down no longer leaves a slideshow
  stuck at "queued", and a finished video stays playable.
- A clip's page says why a clip will not play instead of showing a dead
  player; Develop on a phone puts the photograph above the sliders.
- Listings: Add photos › Search finds photos by tags and captions, not
  only file names; a quick local Apply says when it has finished.
- Tailscale on a Mac: the Security card reads the Tailscale app's real
  state and shows the Mac app's steps.
- Review with AI says what was already looked at by kind ("6 photographs
  and 2 clips (6 shots)") instead of a count like "12 items" for 8 files,
  and its progress names its unit ("4 of 4 photographs and shots").
- Counts read as English ("1 person", "1 tag").
- A folder review whose model could never run as things stood (a
  llama.cpp model before llama.cpp is installed) crashed while ending
  itself and stayed "active" for ever; it now ends "failed" with the
  reason at once. Review with AI and the chat panel now refuse such a
  model up front (409), as Compare does, and the dialog shows it as not
  available with a link to Software that runs models.
- Review with AI: after a review ends, "See what is left here" no longer
  keeps the old "Also look again at …" sentence; a count left by an older
  build is never shown as "N of M" with N past M.
- A clip that cannot play here: its shot buttons no longer say "Play",
  and the Look card no longer mentions a player that is not there.

### Added (2026-11-11) — FrameFound as a program on a Mac
- **Native macOS install** (docs/mac.md, ADR-0022):
  `infrastructure/mac/install.sh` and the `framefound` command
  (`framefound/native`). Every service runs as a launchd agent in the login
  session — no Docker — from one folder, `~/FrameFound`.
  Commands: `install`, `status`, `start`, `stop`, `restart`, `open`,
  `doctor`, `logs`, `update`, `backup`, `restore`, `proxies`, `migrate`,
  `ops`, `uninstall`.
- **A separate, movable proxy store**: `FRAMEFOUND_PROXY_DIR`,
  `framefound proxies move <folder>`, `framefound proxies rebuild`
  (`python -m framefound.ops.proxy_store`). A store that is away pauses
  proxy generation instead of failing it, and the media endpoint answers
  503 "not connected" rather than 404. The System page lists the store.
- **`framefound migrate --from user@host`**: moves a container install's
  catalogue, settings and derived files to a native install and rewrites
  library roots.
- `REDIS_PASSWORD` (optional; set by the native install).
- `jobs.worker` (migration 0030) and a **Machines** section on the
  processing page; recent failures name their machine.
- Workers on another machine, as an unpackaged option
  (docs/remote-workers.md): `FRAMEFOUND_ROOT_MAP`, hand-back of jobs a
  remote worker cannot do, `python -m framefound.ops.worker_check`,
  `docker-compose.remote-workers.yml`.
- VideoToolbox detection for proxies (used once its quality setting is
  chosen), `FRAMEFOUND_ONNX_PROVIDER=coreml`, `FRAMEFOUND_MODELS_DIR`.

### Changed (2026-11-11)
- Listing exports, slideshow renders, object removal, AI edits, basemaps and
  training pairs moved from the `media` queue to a new `exports` queue,
  consumed by `worker-media` as before; `media` is now proxies alone.
- The scanner skips any folder that holds a FrameFound store marker, so a
  proxy or data store placed on a library's share is never catalogued.

### Security (2026-11-10)
- Next.js 15.5.22 → 15.5.29: fixes three critical remote-code-execution
  advisories (CVE-2026-75604, GHSA-2464-fhr4-w9xw, GHSA-2xp9-vwfh-vxw4)
  that failed the web image scan.

### Fixed (2026-11-10)
- Backend type check passes under SQLAlchemy 2.0 and 2.1 alike (CI resolves
  2.1; the VM image is pinned to 2.0).
- The Google Drive key box's placeholder no longer looks like a service
  account key to the image's secret scan.
- MCP `decide_tags` and `start_api_review` take the short ids that
  `find_media` and `search_media` print, like every other tool.
- `contact_sheet` reads a `find_shots` line's time range from its own field,
  so a clip named `2026-11-03_course` no longer seeks to 2026 s.

### Added (2026-11-09) — shot intelligence for editing
- Motion analysis per video, from the proxy (never the original), on the
  `frames` queue after the proxy: block phase correlation and an affine fit
  in numpy (no new dependency), camera and subject motion separately, a
  10 Hz motion track (derivative kind `motion`), and **shot windows** —
  move (static, pan, tilt, push-in, pull-out, orbit, rise, descend, lateral
  glide, top-down drift), direction, speed, subject energy, and smoothness
  per playback speed (25–800%). Start/middle/end stills per window.
- Light per window: sun elevation from GPS (or the folder's photographs')
  and capture time with the NOAA formula, as night / blue hour / golden
  hour / low, mid, high sun; and the measured look (overcast or direct,
  warmth). Framing and subjects from CLIP against a vocabulary kept as data
  (golf-course construction built in; JSON files in `<data_dir>/vocabularies`).
  Descriptors, not tags: nothing enters the review queue.
- MCP: `find_shots` (filter windows across a library by folder, dates, move,
  smoothness at a speed, timeline length at that speed, energy, light,
  subjects, already used; flags slow motion that would duplicate frames),
  `contact_sheet` (one JPEG of up to 24 moments, or start/middle/end strips),
  `recent_cuts` (shot count, average length, speed, move, light and subject
  mix of the last cuts). `get_scenes` lists each scene's windows.
- Cut history: `build_rough_cut` records every cut it builds (new `client`
  and `record` parameters); `python -m framefound.ops.shots import-cut`
  reads an FCP7 XML timeline into history.
- `python -m framefound.ops.shots backfill` (with `--make-proxies` for a
  library whose proxies are off, and `--inline` to time it), `describe`,
  `inspect`. The scanner's visual sweep re-queues videos with a proxy and no
  motion track. Migration 0028 (`shot_windows`, `cuts`, `cut_pieces`).

### Changed (2026-11-09)
- MCP list answers are compact by default: `find_media`, `search_media` and
  `find_shots` return one line per item with an 8-character id and only the
  fields that hold something — no signed URLs, server paths or suggested
  tags unless `verbose` or `fields` asks. Every tool accepts the short id.
  The REST API, web UI and panels are unchanged.

### Added (2026-11-06)
- Send selects to Premiere: one FCP7 XML with a bin of the source clips (a
  marker at each moment, its comment the sentence said, the tag or
  `visual: <query>`) and a `<title> selects` sequence of the moments with
  1 s handles. Soundbites widen to whole sentences (≤ 20 s), pictures to
  their detected shot (≤ 8 s, ±3 s without scene data), photos hold 4 s;
  overlapping moments merge; search or shooting order. MCP tool
  `build_selects`, *Send to Premiere* on the search page,
  `POST /panel/export/selects` (`export` scope). ADR-0021.
- The web FCP7 bin export (`POST /tags/export/fcp7`) takes `profile` and
  writes workstation paths, like the panel's.
- `fixtures/premiere/subclip-probe.xml`: import it to learn whether Premiere
  takes FCP7 in/out clips as subclips.

### Changed (2026-11-06)
- Premiere proxies (`Proxies/<stem>_Proxy.<ext>`, a per-library
  `proxy_pattern`) are paired with their original instead of catalogued:
  out of search, Browse, tagging, the review queues and the processing
  sweeps, and decoded in the original's place for frame sampling and scene
  detection. A proxy with no original stays an asset. Migration 0029;
  existing rows: `python -m framefound.ops.pair_proxies` (report), then
  `--apply`. Tag decisions on a proxy move to its original.

### Added (2026-11-05, night)
- Bulk tag review on the Tags page: down-to-here, shift-click ranges,
  select all, a pinned Yes / No / "yes to these, no to the rest" bar and
  Y / N / Esc keys. `POST /tags/{id}/decide` answers many suggestions in one
  request and re-learns the tag once; `decide_tags` on the MCP connector.

### Changed (2026-11-05 QA, security and UI review)
- Search: one fused, ranked *Best matches* list (tag, picture, speech,
  name) with reasons, the moment to open and the matched video frame;
  natural sentences match transcripts (any-word top-up) and tags inside the
  query; transcript hits ranked by relevance, not time; one row per asset in
  visual search; a Photos/Video/Audio filter; offline files excluded;
  pgvector iterative scan for filtered searches; trigram indexes on file
  names (migration 0026); cached query embeddings.
- Tagging: new media is scored against learned tags on arrival, and every
  tag is re-learned nightly; a relaxed bar for well-taught tags; rejections
  veto look-alikes instead of locking a tag; videos judged on their best
  three frames; domain prompt templates; per-tag caps on unanswered
  suggestions.
- Transcription: retries counted per queueing (one bad night no longer
  gave a file up for good); every audio stream mixed before Whisper; speech
  kept unless both doubtful and silent, known invented phrases dropped;
  "no speech" recorded and shown, legacy no-speech clips re-heard (migration
  0027); `transcript_state` on the asset; `GET /assets/{id}/subtitles`
  (SRT/VTT); Reprocess re-transcribes; Redis visibility timeout 12 h; a file
  that keeps killing the worker is given up after three deaths.
- Clients: Lightroom and Premiere choose this computer's path profile on
  first run; profiles must fit their platform; Mac `install-dev.sh`.

### Added (2026-11-05)
- MCP video tools for Claude Cowork: `path_profiles`, `get_media_files`,
  `get_transcript`, `get_scenes`, `build_rough_cut` (FCP7 XML sequences for
  Premiere and Resolve), `view_media(ts_ms=)`, and `profile`/`media_type`
  on the search tools. Working Claude Desktop config for Windows and macOS.

### Security (2026-11-05)
- Cloudflare Tunnel visitors were classified as LAN, bypassing the
  public-access switch: tunnel traffic now enters on Caddy `:8081`, marked.
  **Point the tunnel at `http://caddy:8081`.**
- argon2 off the event loop; per-address sign-in limit (not for shared
  addresses); sky uploads are images only and served inert, CSP on `/api/*`;
  inpaint mask size cap; frame-grab caps; disabled users' tokens refused;
  read-only tokens cannot write; admin-only paid review over MCP; the
  geocoding key kept out of logs.

### Changed (2026-10-14 review)
- Server performance: the alerts banner probes shares off the event loop,
  in parallel, with a timeout and a 30 s cache (one hung CIFS mount froze
  the whole API for 59 s); the photo editor decodes and colour-manages a
  photograph once per editing session instead of on every slider notch;
  Showcase no longer sends 21,000-parameter `IN` lists or copies every
  embedding into Python objects, and encodes its prompts once; `GET /people`
  fetches covers in one query and honours the chosen cover; the session row
  is written about once a minute rather than on every request; derivatives
  carry `ETag`/`Last-Modified` and answer 304; nearest-asset, similar-media
  and folder queries order, de-duplicate and filter in SQL before the limit;
  pgvector searches set `hnsw.ef_search` so a library filter cannot starve
  the result; indexes for Browse's default order and the jobs table
  (migration 0024); the scanner's visual repair sweep runs every 30 minutes
  instead of 5 and face clustering is queued only when faces changed.
- Security: `/api/docs` is not served to the internet; the second-factor
  endpoints share the login rate limiter; the `readonly` role is enforced.
- Panels: see [docs/panels.md](docs/panels.md) ("2026-10-14 — review") —
  Premiere panel 0.4.0, Lightroom plugin 0.7.0, `GET /panel/me`, name
  matches before visual hits.
- Web, 2026-10-15 sweep by eye: listing detail fits a phone (rail below the
  grid) and photos reorder with ← → buttons as well as drag; the top bar
  drops the address before the nav overflows; the alert banner is a title
  on phones; face review on touch; plurals; clearable Showcase fields.
  `FRAMEFOUND_API_PROXY` lets the Next dev server forward `/api` to a local
  API, and `infrastructure/scripts/seed_dev.py` seeds a catalogue to look at.

### Added
- **Claude as a client (2026-11-05).** An MCP connector at `/api/mcp`
  (`framefound/mcp`, ADR-0020): Claude Code or Claude Desktop connects with
  a panel token and can find media by tag, search, look at thumbnails,
  propose tags and record the operator's decisions. Panel tokens gain the
  `mcp` host label and a `tag` scope; Claude's tags are suggestions, never
  facts. See [docs/mcp.md](docs/mcp.md).
- **A second opinion under a budget.** "Review with Claude" on the Tags page
  (and a nightly sweep, off by default) sends thumbnails of untagged media to
  the Claude API and queues what an admission policy admits. One ledger
  (`ai_usage`, migration 0025) records every call FrameFound makes to the API
  — reviewer, auto-edit, naming — and a **monthly budget** on the Security
  page is enforced from it before each call. `asset_tags.origin` says who
  suggested a tag (clip / claude / mcp) and the review queue shows it.
- **Tailscale in one button.** The api container reads the host's Tailscale
  socket (`/var/run/tailscale`, read-only) and the Security page shows the
  real state with a single *Sign in to Tailscale* button that opens the
  sign-in page, then the addresses to bookmark once the server joins.
- **Security page rework**: a plain-language checkup with a fix button per
  line, a jump bar to four sections, a QR code for two-factor setup, readable
  device names, and the own-domain/Cloudflare modes under *Advanced*.
- **Showcase by capture date**: a *Taken between* window (with quick picks)
  limits the ranking and the place list to what was shot in it.
- Tailscale: the Security page's card shows the connector's tailnet address,
  and [docs/remote-access.md](docs/remote-access.md) now has the full
  out-of-office recipe (VM install, `tailscale serve` HTTPS, Proxmox subnet
  router).
- Slideshow rendering: propose a themed selection, review it, render an MP4.
  Ken Burns per still, theme colour grade, crossfades, optional operator-supplied
  music. `slideshows` table (migration 0013), `/api/v1/slideshows`, and a
  Slideshows page. Assembled from per-slide pieces and stitched with the concat
  demuxer, so peak memory does not grow with the length of the slideshow —
  see [docs/video-generation.md](docs/video-generation.md) for the measurements
  that ruled out the single-filter-graph design.
- Manage → Basemaps page: download, size and delete for offline map regions.
  The API already existed; only the UI was missing.
- Milestone 0: repository scaffolding, architecture docs, ADRs, threat model,
  Docker Compose stack definition, backend and frontend skeletons, CI pipeline.

- Autocomplete on tag entry and person naming. Typing surfaces what already
  exists, so a second "power broom" tag or a fourth person called "Dad" can be
  merged at the moment of creation rather than discovered later. Naming a
  person offers a **Merge into** action per match.

- Editing panels for Adobe Premiere Pro (UXP) and Lightroom Classic (Lua SDK),
  plus the `/api/v1/panel` surface they share and scoped, revocable **panel
  tokens** managed under Security. Results carry a path already translated for
  the workstation through the `path_mappings` profiles, which had existed since
  Milestone 2 with nothing consuming them. See [docs/panels.md](docs/panels.md).

### Fixed
- Face thumbnails showed unrelated content. Faces are detected in *sampled
  frames*, but the grid cropped from the asset's thumbnail — a different
  picture — so any face found partway through a video showed whatever was at
  that spot in an unrelated frame (161 of 307 faces on the reference install).
  Compounding it, `object-fit: cover` cropped the tile before the box maths
  applied. Crops are now cut server-side from the correct frame; nothing is
  stored, they are computed per request.
- Faces below 40px are no longer embedded. ArcFace upscales to 112×112, so a
  seven-pixel face produced an embedding that was almost entirely
  interpolation and quietly polluted every cluster it joined.
- FFmpeg's thread cap reached only the decoder. `-threads` is a per-file
  option, so inserting it before `-i` left x264 running one thread per core on
  every proxy transcode while the setting appeared to be in force — measured at
  810 MB against 470 MB once actually applied.
