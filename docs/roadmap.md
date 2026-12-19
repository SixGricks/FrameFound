# Roadmap & MVP Backlog

Versioning: SemVer. MVP = end of Milestone 8 ≈ v0.9; v1.0 after beta feedback.
Each milestone maps to a GitHub Milestone; items become issues at milestone start.

### 2026-12-19 — Built: People, mixed groups, one face a picture, birthdays

Asked for by the operator on 2026-12-19: unnamed groups held several
people with no way to tell who a group was about, children were mixed up
with each other and with a cousin years older, and two faces in one
picture were given to one person. Built: a base face for every unnamed
group, "No" that takes a face out and groups it, "Split by person", a
re-check that takes back doubles, stale guesses and mixed groups before it
places anything, and a birthday per person that rules out pictures from
before it and compares a child to how they looked that year. Details in
the changelog. The same day the operator said no to typing birthdays
("Get context from images"), so the age a face looks is now read by the
face pack's age model, each person's birth year is worked out from their
own pictures, and a face that looks years off the age the person was is
not matched to them. To measure on the real catalogue: how far off the
model is on small children.

### 2026-12-19 — QA: a system pass, with findings sorted for later phases

The operator asked for "a system qa test noting errors for future
phases". A whole install (PostgreSQL, Redis, worker, scanner, web) was
run on Linux with 28 files made for the purpose, then copied up to
45,000 photographs for speed. Nothing was fixed in the pass. The full
record, with what could not be tested there (anything that needs a
model, the Mac, Premiere or Google), is
[testing/2026-12-19-system-qa.md](testing/2026-12-19-system-qa.md).

**The findings that matter most.**

- Places stops working once the places it shows hold more than 32,767
  photographs, and takes seconds per visit well before that. The tests
  cannot catch it because they run on SQLite; CI has no PostgreSQL job.
- A preview of a cut with music plays without the music, and in the
  timeline a clip's picture and its own sound are not linked (not yet
  seen in Premiere).
- A new install has no first-run page: the first administrator can
  only be made by hand, though three guides describe a wizard.
- A part that is not installed (exiftool, an AI part) fails silently
  or as a logged crash, and "Reprocess" does not read a file's details
  again once it is installed.

**Proposed order** (no phase after 4 is written yet): the scale
findings first, in the next phase; the wrong-result ones with the next
work on cuts and processing; setup and CI in beta hardening (M8); the
polish list in one pull request on a quiet day.

### 2026-12-19 — Built: People shows named people first

The operator, 2026-12-18: "the possibly the same person area is just
showing 1 million of them, and it makes it so I can't actually get to
real people. I want it to show real named people first, followed by
large groupings getting smaller, and then possibly the same. That is
the lowest priority."

**What changed.**

- The page order is now Named, then "Who is this?" (unnamed groups,
  largest first), then the re-check card and "Possibly the same
  person". The re-check card moved down with the pairs because it is
  what makes them; that placement is this entry's choice, not the
  operator's words.
- The list of people was the hundred largest groups of any kind. On a
  catalogue with thousands of unnamed groups a named person with a few
  faces was not among them, so the page could not show them at all.
  `GET /people` now puts named people first, and the page asks for the
  named list (up to 500) and the unnamed list separately.
- Unnamed groups come a hundred at a time with "Show the next 100
  groups". "Possibly the same person" opens with five pairs and "Show
  all".

**Not done.** Named people are ordered by how many faces they have, not
by name. More than 500 named people would need paging there too.
Checked in a browser against 6 made-up named people, 260 unnamed groups
and 50 pairs; not checked on the Mac.

### 2026-12-19 — Built: the tagging and tag review cleanup

The operator's worst pain on 2026-12-16 was "Tagging and not having
Next": a tag's queue emptied and the screen sat there. The cleanup was
planned as five pieces and chosen on 2026-12-18. "Built" means written,
tested and tried in a browser on a demo catalogue: **it has not been
used on the Mac's catalogue**, and the demo has no previews, so how the
pictures look at size is unseen.

**What it does.**

- **Next tag.** An empty queue moves on to the next tag with suggestions
  waiting and says so; `]` and `[` step at any time.
- **Review on its own screen**, `/tags/review`, with the Tags table left
  as a table.
- **Undo and Answered.** Each set of answers can be undone, and every
  earlier answer for a tag can be changed. Undo puts back only what the
  press itself changed, so an answer given elsewhere meanwhile stays.
- **Housekeeping.** Rename, merge, delete; sort, search, only waiting;
  "Why these suggestions?".
- **Review by picture**, `/tags/review/pictures`: one picture, all its
  suggested tags, filtered by library, folder or source.
- **A QA pass** over all of it: a phone layout, counts that say when a
  queue is longer than what is shown, and fixes from review.

**Measured** on a made-up catalogue of 60,000 files on Linux with
SQLite, not on the Mac: the Tags table's counts took about 120 ms, and
the index added in migration 0053 cut the waiting count on a 270,000-row
table from 114 ms to 39 ms.

- **Bulk tagging.** Tick pictures on Browse or Search and put one tag
  on all of them, or take it off; the tag re-learns once.

**Not built.** The folder filter on review by picture is a plain list, with no
type-to-find. The per-tag review has no source filter.

**Where.** `apps/web/src/app/tags/`, `lib/tagReview.ts`,
`lib/tagTable.ts`, `lib/pictureReview.ts`; `api/v1/tags.py`. Guide:
[tagging.md](tagging.md), "Using it".

### 2026-12-19 — Built: Google Drive, a guided setup (first piece of the connection plan)

The operator asked on 2026-12-16 for a friendlier way to connect Google
Drive and liked the recommendation: keep the service account, make the
setup guided, and add "Sign in with Google" beside it later. This is
the first half. "Built" means written and tested against a made-up
Drive: **no real shared drive was read from here**. The only thing
tried against Google itself was a made-up key, which Google refused and
the page reported as such.

**What it does.**

- **Numbered steps** on Security, each with a link to where it is done
  in Google Cloud, including turning on the Drive API (the old card left
  that out) and what to do when Google refuses to create a key.
- **The key is a chosen file**, checked before it is sent; pasting is
  still there.
- **Test connection**: one token, then the shared drives and the folders
  shared one by one. Each failure has its own sentence and points at the
  step that fixes it.
- **Invite once**: the address with a Copy button, and the advice to add
  it to the shared drive rather than folder by folder.
- **A folder browser** on the Drive page and for training folders.
- **Shared drives fixed**: every organizer call now passes
  `supportsAllDrives`, and listings ask for shared-drive items.

**To check on the Mac.** Run Test connection with the real key; open the
"Intel Auctions" shared drive in the browser; preview one shoot there.
Whether the old fault was real is settled by that preview.

**Not built.** Sign in with Google (the second half of the plan), and
listing delivery to Drive.

**Where.** `integrations/gdrive.py`, `api/v1/gdrive.py`,
`components/GdriveCard.tsx`, `components/DriveFolderBrowser.tsx`,
`lib/driveSetup.ts`.

### 2026-12-18 — Built: music under a cut, on linked left and right tracks (brief item 12)

The line left over from the lost brief: "stereo music written as two
linked left and right tracks". A rough cut refused sound files, so
there was no music in a cut at all and the line could be read two ways.
The operator chose on 2026-12-18: **a music file under the cut**.
"Built" means written and tested, nothing more: **the file has not been
opened in Premiere**, and whether Premiere shows the pair as one linked
stereo clip is exactly what check 36 is for.

**What it does.** `build_rough_cut` takes `music`, the id of a sound
file in a library, and `music_gain_db`, its level.

- The song is laid from the first frame on two more audio tracks after
  the clips' own: its left channel on one, its right on the next.
- The two are **linked**, each naming the other, so Premiere should
  select, move and trim them as one clip.
- It stops where the picture stops, or where the song does if sooner.
- With no level given it plays as recorded and the answer says so; -18
  is a usual place to start under speech.
- **Cut history keeps it** (which song, what level), so downloading the
  cut again from the Cuts page has it, and `revise_cut` carries it to
  the next version, or swaps it when given another.
- A song that has since left the catalogue is left out; the cut still
  opens.

**Not in this part.**

- No ducking under speech, no fade at the end, no cutting on the beat.
  One song, from the start, at one level.
- A reading from the Speaker keeps the track it had; the music goes
  after it.
- The preview from "Watch it" has no music.
- The Cuts page does not show which song a cut has, and the local
  Editor never picks one.
- Each clip's own two sound tracks are still not linked to its picture.
  That was the other reading and it was not chosen.

**Where it lives.** `nle/fcp7.py` (`Music`), `nle/roughcut.py`,
`nle/shotlist.py` (`record_cut`), `mcp/video.py`, migration `0052`
(`cuts.music_asset_id`, `cuts.music_gain_db`, both nullable). Tests:
`tests/test_music_bed.py`.

### 2026-12-18 — Built: `revise_cut` (phase 4, part 7)

Item 7 of "Phase 4, written without the December brief", below, and the
last of the seven. "Built" means written and tested, nothing more: **it
has not been used on a real cut.** Tests ran on Linux, on SQLite.

**What it does.** A tool for Claude. A cut that is in cut history is
changed by naming only what changes, instead of sending every piece to
`build_rough_cut` again:

- **drop** a piece,
- **trim** its in, its out or both,
- **swap** it for another clip,
- **add** a piece after one (or first),
- **move** a piece to another place.

The pieces are read from history, the changes are applied, and the
result is built exactly as `build_rough_cut` builds a cut: the same
file, the same checks, the same short answer, with a line saying what
was changed. It is kept as the **next version** beside the cut it came
from, so the Cuts page shows both and Compare works on them. Nothing is
overwritten.

Called with no changes, it lists the cut's pieces with their numbers,
which is what a change names. A piece keeps its number whatever the
other changes do, so "drop 3, trim 4" means the cut's own third and
fourth pieces.

**What it refuses, each in a sentence, building nothing:** a piece
number the cut does not have, two changes to one piece, a trim that
leaves no length, a swap or add with no clip, dropping every piece. A
piece whose clip has left the catalogue is left out and named.

**Not in this part.**

- **Nothing in the web app.** The Cuts page has no drop or trim
  buttons; revising is by asking Claude (the chat panel has the tool).
  The local Editor's "Draft again" is unchanged.
- **Dialogue levels are worked out again** for the whole cut, not
  carried over piece by piece.
- **Speed is not revised**: a cut's pieces are written at 100%, as
  `build_rough_cut` writes them.
- A reading from the Speaker under the cut is carried over whole; it is
  not refitted to the new length.
- "Add" was not in the roadmap's list (drop, swap, trim, reorder). It
  is here because a revision that cannot add is half a tool.

**Where it lives.** `nle/revise.py`, `mcp/video.py` (`revise_cut`, and
`_build_and_save`, which `build_rough_cut` now shares). Tests:
`tests/test_revise_cut.py`. No migration.

### 2026-12-18 — Built: black is not a shot (phase 4, part 6)

Item 6 of "Phase 4, written without the December brief", below.
"Built" means written and tested, nothing more: **it has not run on the
Mac or on real footage.** Tests ran on Linux on made-up frames. The two
thresholds are reasoned, not measured.

**What it does.** A stretch of a clip with no picture (the lens cap on,
a fade to black, a camera left running in a bag) is no longer offered as
a steady static shot.

- **Found when a clip is analysed**, from the brightness and contrast
  the motion pass already measures twice a second, so nothing more is
  decoded. A frame is black when it is both dark and flat. A night shot
  is dark but has lights in it, so it is kept.
- **Black ends a shot**, as a hard cut does. A clip that opens on a
  capped lens gives one black window and then its shots, instead of one
  window that starts on black. Black shorter than a second is treated as
  a transition and ignored.
- **`find_shots` and the local Editor's shot list leave black windows
  out**, and `find_shots` says how many. A contact sheet of one clip
  still shows every window of it, black included: it shows the clip as
  it is.
- **`build_rough_cut` says so** when half or more of a piece lies on
  black, naming the piece. It still builds: the editor decides.
- The clip's black stretches are kept in its motion track file.

**Clips already analysed.** A window that is black all through is left
out at once, with nothing to run: its stored brightness and contrast
say so. A clip that only starts or ends on black keeps its old window
until it is analysed again (`framefound ops shots backfill --redo`,
with `--folder` to do one shoot). I did not make every clip count as
out of date, because that would re-analyse the whole library.

**Not in this part.**

- **The Looker still looks at black windows.** Skipping them would save
  model time and is a small follow-up; it touches the counts on the
  Models page, so it is not slipped in here.
- **Nothing in the web app.** The clip page does not mark a black shot.
- No migration: the mark lives in the window's stored look.
- Not found: a white flash, a frozen frame, colour bars, or a clip that
  is very dark but not flat.

**To measure on the Mac (check 34):** whether real lens-cap and fade
footage falls under the thresholds (brightness under 0.06 and contrast
under 0.04, both on a 0 to 1 scale), and whether any night footage is
wrongly dropped.

**Where it lives.** `media/black.py`, `media/motion.py` (`windows`,
`track`), `nle/shotlist.py` (`scan_shots`, `pieces_on_black`),
`nle/roughcut.py`, `mcp/shots.py`. Tests: `tests/test_black.py`.

### 2026-12-18 — Built: a finished Premiere timeline recorded from the Cuts page (phase 4, part 5)

Item 5 of "Phase 4, written without the December brief", below.
"Built" means written and tested, nothing more: **it has not been given
a real Premiere export.** Tests ran on Linux, on SQLite, on hand-written
timeline files.

**What it does.** Cuts → "Record a finished Premiere timeline", under
the list. Choose a library and the .xml file Premiere exports (File,
Export, Final Cut Pro XML). The page says what it would record before
anything is recorded: the title, how many pieces were found in the
library and how long they run, and the clips it would leave out by
name. "Record in cut history" then adds it to the list as an imported
cut, dated by the file, and its shots count as used in `find_shots` and
`recent_cuts`.

This is what `framefound ops shots import-cut` has done from Terminal
since phase 1, with a look first and without Terminal.

**What it refuses.** A file that is not an FCP7 XML timeline, one with
no video clips, a timeline none of whose clips is in the library chosen
(it asks whether the library is right), and a timeline already in
history under the same title with the same pieces (it links to that
cut). A read-only account cannot import.

**Not in this part.**

- **Clips are matched by file name**, and by the timeline's path where a
  name is in two folders. A clip renamed after it was cut is not found.
- **Speed changes are not read.** Every piece is recorded at normal
  speed, as the command line does.
- **Only video tracks.** Music, titles and nested sequences are not
  recorded.
- **It is always a first version** of a cut of its own. Recording a
  Premiere revision as the next version of a cut already here is not
  offered.
- No Final Cut Pro X (.fcpxml) and no Premiere project files.
- Nothing for Claude: no MCP tool takes a file.

**Where it lives.** `nle/cut_import.py`, `POST /cuts/import` in
`api/v1/cuts.py`; web `components/CutImport.tsx`, `lib/cutImport.ts`.
Tests: `tests/test_cut_import.py`, `apps/web/tests/cutImport.test.mjs`.
No migration.

### 2026-12-18 — Built: a cut you can watch, with captions and name lines (phase 4, parts 3 and 4)

Items 3 and 4 of "Phase 4, written without the December brief", below.
"Built" means written and tested, nothing more: **it has not run on the
Mac or on a real cut.** Tests ran on Linux with ffmpeg 6 on made-up
test patterns.

**What it does.** A version of a cut can be rendered into one MP4 and
watched on its page, without opening Premiere.

- **Cuts → a cut → "Watch it" → Render a preview.** The worker encodes
  each piece from the clip's search copy (the proxy), with the cut's in
  and out, speed and volume, and joins them. 1280x720, 30 frames a
  second, straight cuts. The page says how many pieces are done and
  plays the file when it is finished.
- **Captions** (a tick box) burns in what is said, from the transcript
  lines inside each piece.
- **Name lines** (a tick box) puts a person's name lower left for a few
  seconds the first time a line named under Who is talking (phase 3,
  part 6) is heard in a piece.
- **`render_cut`** is the same for Claude: the first call starts the
  render, the next says how far it is. No model reads anything, so it
  costs no tokens.

**What it refuses, by name.** A clip with no search copy yet (the
answer names the clip), more than 150 pieces or 15 minutes, and
captions or names on a machine whose ffmpeg was built without libass.
A clip no longer in the catalogue is left out and listed.

**Not in this part.**

- **Not an export.** Proxy quality, no transitions, no music bed, no
  reading from the Speaker under it. The Premiere timeline is still the
  way to finish a cut.
- **No titles, logos or lower-third designs.** "Graphics" stops at a
  plain name line. If the brief meant more, that is a further step.
- **Pieces whose speed was changed play silent.**
- **One preview per version.** Rendering again replaces it. Deleting the
  version deletes its preview.
- **The state is kept as files** beside the video
  (`<data>/renders/cuts/`), not in the database, so there is no
  migration. A render nobody has heard from in 45 minutes is called
  stopped.
- No link to send to somebody outside: the file is served to a signed-in
  browser only.

**To measure on the Mac:** how long a real 60-second cut takes, whether
the Mac's ffmpeg has libass (check 32), and whether the caption size
reads well on real footage.

**Where it lives.** `media/cut_render.py`, the `render_cut_preview`
task (queue `exports`), `api/v1/cuts.py` (`/cuts/{id}/render`),
`mcp/render.py`; web `components/CutPreview.tsx`, `lib/cutRender.ts`.
Tests: `tests/test_cut_render.py`, `tests/test_mcp_render.py`,
`apps/web/tests/cutRender.test.mjs`. No migration.

### 2026-12-18 — Built: `find_quotes` and quote digests (phase 4, part 2)

Item 2 of "Phase 4, written without the December brief", below. "Built"
means written and tested, nothing more: **it has not run on the Mac or
on a real interview.** Tests ran on Linux, on SQLite, on a made-up
transcript.

**What it does.** Two tools for Claude, for a token that can read.

- **`find_quotes`** gives whole spoken sentences that say the words
  asked for, or that a named person said, or both. Each is one line: the
  clip, the in and out in seconds, how long it runs, how loud it is, who
  said it, and the words. The in and out are the cut points stored in
  phase 2 (in the gaps either side of the words), so they go to
  `build_rough_cut` as they are. A transcript line that holds two
  sentences gives two.
- **`quote_digest`** skims a shoot: for each clip with speech, how many
  sentences and seconds are said, who by where lines are named, and its
  few strongest sentences.

This is where the cut points and the names from "Who is talking" were
waiting to be used, and it closes the gap left in phase 3, part 6:
`said_by` is the filter by who said it.

**What "strongest" means.** A rule, not a reading: a whole sentence,
about six seconds long, starting with a capital and not with "um" or
"so". No model is asked. It ranks a dull complete sentence above a
brilliant broken one, so the digest is for deciding which clips to look
into, not for choosing lines blind. The tools say so in their answers.

**Not in this part.**

- **A digest written by the local Editor model.** If the brief meant
  that, it is a second step on top of this one; the sentences and their
  cut points are what such a model would be handed.
- **Nothing in the web app.** These are Claude's tools. The clip page
  shows the same sentences only as transcript lines.
- **`said_by` finds only lines somebody named** under Who is talking.
  Until names are put on real clips it finds little, and it says so.
- Matching is by word, not by meaning: "crew" finds "crews", not
  "team".
- `get_transcript` still gives cues without names or cut points.

**Where it lives.** `media/quotes.py`, `mcp/quotes.py`. Tests:
`tests/test_quotes.py`. No migration.

### 2026-12-18 — Built: the sort planner (phase 4, part 1)

Item 1 of "Phase 4, written without the December brief", below. "Built"
means written and tested, nothing more: **it has not run on the Mac or
on a real To Sort folder.** Tests ran on Linux, on SQLite; the Libraries
page was driven once in a browser against made-up files.

**What it does.** For each file waiting in a library's hot folders (To
Sort unless changed) it says which folder the file belongs in, from where
files like it already are, and why in one line: "6 of 6 FC8482 files shot
at the same place are in Jacobs Creek/2026/Drone."

- **The evidence, strongest first:** the same course outline (part 5 of
  Phase 3), then within 750 m of files already sorted, then no position
  but the same camera on the same day.
- **Its own kind.** A drone file follows the drone files there, not the
  photos shot beside them: the same camera where it has been there
  before, the same kind of file (video, photo, sound) otherwise.
- **Last year's folder, for this year.** When the only neighbours are
  from another year and their folder has the year in its path, the year
  is swapped: `Ledgerock/2025/Drone` becomes `Ledgerock/2026/Drone`,
  marked "new folder" when nothing is in it yet.
- **Not sure is said.** When fewer than half of the neighbours agree the
  folder is still suggested, marked "not sure". Nothing to go on is said
  too, with the reason.
- **It moves nothing.** FrameFound does not change originals. Move the
  files on the share and the catalogue follows them, as it has since
  "sort a file before it is processed".

**Where to find it.** Libraries → a library → **Sort plan**, with a
sheet to download; `sort_plan` for Claude (a token that can read is
enough); `GET /libraries/{id}/sort-plan`.

**Not in this part.** No model is asked: it is counting, on purpose, so
the reason can be checked. It does not read file names or what is in the
picture, so a first visit to a new place gets no suggestion. It does not
rename files. Moving them for you is not built and would need the
standing rule about originals changed first.

**Where it lives.** `media/sort_plan.py`, `api/v1/libraries.py`,
`mcp/ingest.py`, `components/LibrarySortPlan.tsx`. Tests:
`tests/test_sort_plan.py`, `tests/test_mcp_sort_plan.py`,
`apps/web/tests/sortPlan.test.mjs`.

### 2026-12-18 — Planned: Phase 4, written without the December brief

The operator asked for Phase 4 on 2026-12-18, on the same pull request as
Phase 3. The roadmap names Phase 4's items in one line ("The sort
planner, quote digests and `find_quotes`, `render_cut`, captions and
graphics, cut-history import, black detection, then `revise_cut`") and
the brief that said what each meant is lost. Below is what I take each to
mean, how sure I am, and the order. **Correct any of these and the item
changes.** "Local jobs" I read as: work the Mac does by itself, with no
Claude tokens spent.

1. **The sort planner.** *Reading: a guess, but a useful one.* **Built
   2026-12-18 (above).** Says where each file in To Sort belongs. Reports;
   moves nothing.
2. **Quote digests and `find_quotes`.** *Reading: fairly sure.* **Built 2026-12-18 (above), by rule, no model.** Today
   Claude finds a quote by searching transcripts and then reading them,
   which costs tokens. Scope: `find_quotes` returns whole spoken
   sentences that match, each with the clip, the cut points already
   stored (phase 2), how loud it is, and who said it where a name is on
   the line (phase 3, part 6), short enough to choose from without
   opening a transcript. A "digest" I take to be one short entry per
   interview: who speaks, how long, and its strongest few lines, so a
   whole shoot can be skimmed. First pull request: `find_quotes` and a
   digest made by rule (longest clean sentences), no model. Open: whether
   the digest was meant to be written by the local Editor model.
3. **`render_cut`.** *Reading: fairly sure.* **Built 2026-12-18 (above).** A rough cut is an XML file
   for Premiere today; nobody can watch it without opening Premiere.
   Scope: render a cut from cut history to one MP4 on the Mac with
   ffmpeg, from the proxies, as a preview to watch or send. Not a
   finished export: proxy quality, straight cuts.
4. **Captions and graphics.** *Reading: half a guess.* **Built 2026-12-18 (above): captions and name lines only.** Scope: on a
   rendered preview, burn in the captions from the transcript, and a
   name line under a speaker where the line has a name. "Graphics" may
   have meant more (titles, logos); the first pull request stops at
   captions and name lines.
5. **Cut-history import.** *Reading: fairly sure.* **Built 2026-12-18 (above).** `framefound ops shots
   import-cut` already records a finished Premiere timeline in cut
   history, from the command line. Scope: the same from the Cuts page
   (choose an XML file, see what it would record, record it), so cuts
   made before history began count as "used".
6. **Black detection.** *Reading: fairly sure.* **Built 2026-12-18 (above).** Clips that start or end
   on black, or with the lens cap on, are offered as shots today. Scope:
   find black stretches when a clip is analysed, keep them, and leave
   them out of `find_shots` and of cuts.
7. **`revise_cut`.** *Reading: fairly sure.* **Built 2026-12-18 (above).** Scope: change a cut that is
   in cut history without building it again from nothing: drop a piece,
   swap one, trim one, reorder. Writes a new XML beside the old and a new
   row in cut history that names the one it came from.

Also waiting, from the brief's item 12 and moved here on 2026-12-12:
stereo music written as two linked left and right tracks. It goes after
item 7 unless the operator wants it sooner. **Built 2026-12-18 (above)** as a
music file under the cut, the reading the operator chose.

Each item is its own commit on the pull request, with its own roadmap
entry saying what was and was not built.

### 2026-12-18 — Built: who is talking, offered from who is on screen (phase 3, part 6)

Item 2 of "the rest of Phase 3, written without the December brief",
below, built on my reading of "speaker names". "Built" means written and
tested, nothing more: **it has not run on the Mac or on a real
interview.** Tests ran on Linux, on SQLite; the clip page was driven once
in a browser against a made-up clip.

**What it does.** On a clip's page, the transcript has a **Who is
talking** button. It lists the lines, and beside a line it offers a name
where one named person was alone on screen while the line was said.
**Yes** puts the name on the line, **No** says the person on screen is
not the one talking and the offer is not made again, and a chooser names
anybody else seen in the clip. **Yes, on all of them** answers every line
still on offer for one person. A named line reads "Brian Ley: ..." in the
transcript from then on.

**Nobody listens to the voice.** The offer is a guess from the picture,
and the person in the picture is often not the person talking (an
interviewer off camera, a voice over course footage). So:

- An offer is never stored and never shown as a name when reading. Only
  a line somebody answered carries a name.
- The rule is strict. Every sampled frame during the line must show that
  one named person and nobody else. Frames are sampled 5 to 60 seconds
  apart, so many lines have none inside them; then the sample before the
  line and the sample after it must both show that person alone, each
  within 30 seconds. Two people, an unnamed face, a sample with nobody
  in it, or nothing near enough: no offer.
- The name is read through the person, so renaming or merging follows.
  Undoing a merge puts the names back, except on lines changed since.
  Forgetting a person takes their name off every line.

**Not in this part, said plainly.**

- **No voice model.** Telling two voices apart is a new model and has to
  pass the AI models page's licence and maker checks first. Until then
  two people in one shot get no offer at all.
- **Search and the chat tools do not filter by who said it yet**, and
  the SRT and VTT downloads carry no names. The roadmap scope had the
  search filter in it; it is the next piece and is small once names
  exist on real clips.
- **Listening again replaces the lines, and the names go with them.**
- Whether offers from a face alone are right often enough to be worth
  the clicks is the open question from the plan. It is not answered
  here; Mac check 29 is how to answer it.

**Where it lives.** `media/who_spoke.py`, `api/v1/who_spoke.py`, two
nullable columns on `transcript_segments` (migration `0051`),
`components/TranscriptSpeakers.tsx`. Tests: `tests/test_who_spoke.py`,
`apps/web/tests/whoSpoke.test.mjs`.

### 2026-12-18 — Built: courses on the Places map (phase 3, part 5)

Item 3 of "the rest of Phase 3, written without the December brief",
below, built on my reading of "GPS course geofences". "Built" means
written and tested, nothing more: **it has not run on the Mac or on the
real catalogue.** Tests ran on Linux, on SQLite; the Places page was
driven once in a browser against made-up locations.

**What it does.** A course is a named outline on the map. Everything
located inside it is shown as that one place on **Places**, under the
name it was given, however the grouping-by-distance would have fallen:
two courses side by side stay two, and one course spread wide stays one.

- **Places → Courses.** Give an outline one of two ways: a circle round
  a place already on the map (choose the place, set how far out), or
  GeoJSON holding one polygon, pasted from a mapping site. **See what is
  inside** says how many located photos and clips the outline would
  gather, and how many of those another course already holds, before
  anything is saved. **Save course** is unavailable until that has been
  looked at. **Remove outline** takes the course away again.
- **Nothing is written on a photo or clip.** Places are worked out when
  the page is asked for, as they always were; an outline only changes
  how they are grouped and named. Removing it puts the map back exactly.
- Where two outlines overlap, the one made first keeps what is in both.
- An outline is refused, with the reason, when it is not a polygon, has
  fewer than 3 or more than 2,000 points, is more than 60 km across, or
  is a line. A circle may be 20 m to 30 km out.
- Adding and removing are for an administrator; anyone signed in sees
  the courses.

**Not in this part, said plainly.**

- **Drawing on the map.** The outline is a circle or a pasted file, not
  drawn by hand. The roadmap left open where outlines come from; these
  were the two that need no map library work.
- **A drone clip is still placed by its one stored position**, not by
  where it flew. The flight track is not kept per clip today.
- **Opening a course** still opens the pictures within a distance of its
  centre, as every place does, so a long thin course can show a
  neighbour's pictures or miss a far corner in that view. The count on
  the tile is by the outline and is right.
- Search, Showcase and the nearest-town name on a single picture do not
  use courses yet.

**Where it lives.** `media/geofences.py` (outlines, inside or not),
`media/places.py` `group()`, `api/v1/places.py` (`/places/courses`),
table `geofences` (migration `0050`), `components/Courses.tsx`.
Tests: `tests/test_geofences.py`, `apps/web/tests/courses.test.mjs`.

### 2026-12-18 — Built: a tag list for each library (phase 3, part 4)

Item 4 of "the rest of Phase 3, written without the December brief",
below, built on my reading of "a tag vocabulary for each library (brief
item 11)". "Built" means written and tested, nothing more: **it has not
run on the Mac or on the real catalogue.** Tests ran on Linux, on SQLite;
the Libraries page was driven once in a browser against a made-up
catalogue. Migration **0049**, one new table.

**What the owner can now do:**

- **Choose which tags are suggested in a library.** Libraries → the
  library → **Tags suggested here**. Untick the tags that have no place
  there (real-estate rooms in GELCO, say) and save. **Only the ones used
  here** ticks just the tags already put on something in that library.
- **Leave a library alone.** A library with no list is offered every
  tag, as before. **Go back to every tag** removes a list.

**What the list does** (`media/tag_vocabulary.py`):

- The learner offers a tag only in libraries that use it, both when new
  footage arrives and when it sweeps the catalogue for one tag.
- Claude's review is shown the picture's own library's tags, and a tag
  off the list that it proposes anyway is not written.
- The Looker and Claude through the connector are held to the same list
  when a suggestion is written, and are told "not one of this library's
  tags".
- A new word a reviewer proposes for a picture joins that picture's
  library's list, as a suggestion like any other.
- **It never limits you.** Tagging by hand, or saying yes to a
  suggestion, puts the tag on that library's list.
- **Nothing on a picture changes.** Tags already there stay, and
  suggestions already waiting stay in the review queue; the page says how
  many before you save.

**Not built:** the Looker is still *shown* one list for a whole run, so
on a run across libraries it can spend a guess on a tag that is then
refused. Search and the Tags page are not filtered by library. A batch of
Claude's review that spans libraries loses some of the saving from
sending the same list each time.

**To confirm with the operator:** that this is what brief item 11 meant,
and that a library with no list should use every tag.

### 2026-12-18 — Built: more than one look per person, as a trial (phase 3, part 3)

The third of the three pull requests planned on 2026-12-14, below.
"Built" means written and tested, nothing more: **it has not run on the
Mac or on the real catalogue, and it is off.** The plan says it ships
only if the accepted-and-refused figure improves on the mini's own
people; that can only be measured there, so this part ends at a checkbox.
Migration **0048**, one nullable column.

**What the owner can now do:**

- **Tick "Compare a face to the nearest of a person's looks"** on the
  People page's re-check card. A person's confirmed faces are grouped by
  look (an age, a beard, glasses, a profile), up to four, and a face is
  compared to the nearest look in place of the one average of them all.
  A merge then adds a look instead of blurring two.
- **Judge it.** The card says, for the last pass made each way, what
  share of the answered guesses were right. Leave it on only if that
  share is better with looks.
- **Untick it** to go back. Nothing is lost either way: looks are worked
  out from the confirmed faces each time a person is learned.

**How** (`looks_for` in `ai/people.py`): the first look starts from the
face nearest the person's average; a confirmed face under 0.45 like every
look so far starts another, up to four; a look with fewer than three
faces gives them to the nearest that has. A person with under six
confirmed faces, or with one look, keeps the one average. Each look has
its own match bar, learned as a person's bar is now, and a refusal counts
against every look. With the setting on, looks are used by the re-check
pass, by matching of newly detected faces, by "Find more of them", by the
guesses on a photograph, and for the order of the review queue.

**Not changed by looks:** merge suggestions still compare groups by
their averages. A refused face is still never given or offered to that
person, whichever look it is near.

**Known limit, not new:** a look's bar cannot go above 0.75, as a
person's cannot. A person whose confirmed faces all sit very close has a
bar pinned there with looks too.

**To confirm with the operator:** the three numbers (four looks, 0.45
apart, three faces) are reasoned, not measured.

### 2026-12-18 — Built: merge suggestions, and undoing a merge (phase 3, part 2)

The second of the three pull requests planned on 2026-12-14, below.
"Built" means written and tested, nothing more: **it has not run on the
Mac or on the real catalogue.** The tests ran on Linux, on SQLite, with
made-up face vectors; the page was driven once in a browser against a
made-up catalogue. Migration **0047**, which only adds three tables.

**What the owner can now do:**

- **Answer "Possibly the same person" on the People page.** Each pair
  shows both groups' faces, how alike they are and how many faces agree,
  with three answers: **Merge**, **Not the same**, **Later**. Nothing
  merges until Merge is pressed. An unnamed group that may be a named
  person comes first, then two unnamed groups, then two named people
  ("Stef" and "Stef Grick").
- **Say "Not the same" once.** It is remembered for the pair and follows
  either side into a later merge, so siblings are not offered again under
  a new id.
- **Undo a merge.** Every merge is now recorded, whether it came from a
  suggestion or from "Merge into" on a person's page. The person who was
  kept shows "Merged into this person" with **Undo merge** for each one.
  The person folded in comes back under the name and cover they had, with
  the faces that came with them.

**How a pair is found** (`ai/merge_suggestions.py`): the two groups'
references must be at least 0.5 alike, and at least half of each group's
own faces (two at least, where it has two) must match the other group's
reference at the usual bar of 0.42. Two groups with a face each in one
frame are never offered. The list is made again at the end of every
re-check pass that is applied, and the card's figures gain "Groups
that may be one person". A merge asks for the next pass, as a name does.

**What an undo does and does not put back:**

- Faces go back as they were at the merge. A guess confirmed *since* the
  merge goes back as a guess: it was confirmed for the merged person, and
  nobody has said which of the two that meant.
- A face refused since the merge, or moved to somebody else since, stays
  where it is. The page says how many stayed.
- An undo says "not the same" for the pair, so the next pass does not
  offer the merge that was just taken back.
- It is refused, with the reason, when somebody else now has the name
  that would come back.
- A merge *into* a person who is later merged into somebody else can no
  longer be undone, and "Forget this person" also deletes the record of
  merges into them and of their own merge (it holds their reference).

**Decided here, to confirm with the operator:**

- **The two bars (0.5 and half the faces) are set by reasoning from the
  match bar, not measured.** Too many poor pairs on the real catalogue
  means raising them; none at all means lowering them.
- **At most 200 pairs are kept** after a pass, best first.
- **"Not the same" and "Later" are open to every signed-in account**, as
  confirming a face is. Merge and Undo need an admin, as merging did.
- **A merge moves an unnamed group's faces in as unreviewed guesses.** It
  does not confirm them. This is what "Merge into" already did.

**Not built:** the list is not paged past 50 pairs on the page; "Not the
same" cannot be taken back from the page; a refusal carried into a merge
is not carried back out by an undo.

**Still to build in Phase 3:** the items scoped in the entry that
follows. More than one look per person is built as a trial (above).

### 2026-12-18 — Planned: the rest of Phase 3, written without the December brief

The December brief that named Phase 3's items cannot be found (asked
2026-12-18; it is not in the repository, its history or the project's
files). The operator said to build without it. So this is **my reading of
each item**, from the one line the roadmap kept ("Detections, log
footage, questions for the Looker, the ranker, a tag vocabulary for each
library (brief item 11), GPS course geofences, faces that learn, speaker
names") and from the code. Each says how sure the reading is. **Correct
any of these before it is built**; the three marked *a guess* are not
started until someone confirms them.

Already built: questions for the Looker (phase 2, part 9), and faces
that learn, items 1 and 2 (above).

1. **More than one look per person.** *Reading: certain; it is item 3 of
   the 2026-12-14 plan below.* **Built 2026-12-18 (above)** behind a setting that starts off,
   because the plan says it ships only if the accepted-and-refused figure
   improves on the mini's own people, and that can only be measured
   there.
2. **Speaker names.** *Reading: fairly sure.* **Built 2026-12-18 (above), without the search filter.** Transcript segments have a
   `speaker` column that nothing fills. Scope: say who is talking in a
   clip by using the people already named. A clip where one named person
   is on screen while words are said gets that name offered for those
   segments; the operator confirms or corrects it on the clip's page, and
   search and `find_quotes` can then filter by who said it. No voice
   model in the first pull request: telling two voices apart
   (diarization) is a new model and has to pass the AI models page's
   licence and maker checks first. Open: whether a name from a face alone
   is good enough to be worth offering, since the person on screen is
   often not the person talking.
3. **GPS course geofences.** *Reading: fairly sure.* **Built 2026-12-18 (above), without drawing by hand or flight tracks.** GELCO's work is
   golf courses and Showcase already groups by place. Scope: draw (or
   import) an outline for each course on the Places map; a photo or clip
   whose GPS falls inside one gets that course as its place, in place of
   the nearest-town name; a drone clip is placed by where it flew, not
   only where it took off. Reports first and changes nothing until
   applied, by the standing rule. Open: where the outlines come from
   (drawn by hand on the map, or a file).
4. **A tag vocabulary for each library (brief item 11).** *Reading:
   fairly sure.* **Built 2026-12-18 (above).** Tags are one list for the whole catalogue today
   (`tags.name` is unique). Scope: each library chooses which tags apply
   to it, so GELCO footage is not offered real-estate tags and the other
   way round. Suggestions, the review queue and the Looker's tagging use
   only the library's list. No tag is deleted or split: one tag can
   belong to several libraries. Open: whether a library with no list set
   uses every tag (my default) or none.
5. **The ranker.** *Reading: a guess.* Search fuses its lists with fixed
   weights (`search/ranking.py`). My guess is a ranker that learns those
   weights from what the operator opens, selects and exports after a
   search. The other reading is a ranker for which shots go into a rough
   cut. Not started.
6. **Detections.** *Reading: a guess.* The only detector today is for
   faces. My guess is object detection (machines, vehicles, flags, signs)
   so tags can point at a thing in the frame and counts are possible. A
   new model, so it goes through the AI models page's checks. Not
   started.
7. **Log footage.** *Reading: a guess.* Flat, log-encoded clips (D-Log,
   S-Log, C-Log) look grey to the tagger and to the light and look
   scores. My guess is: recognise a log clip when it is read, and judge
   and thumbnail it through the camera's standard conversion, leaving the
   file alone. Not started.

Order: 1, then 4 and 3 (no new model, clear outcome), then 2. **Items 5
to 7 are skipped for now, by the operator's word on 2026-12-18.**

### 2026-12-18 — Built: re-check faces (phase 3, part 1)

The first of the three pull requests planned on 2026-12-14, below, and the
first part of **Phase 3 (quality)**. "Built" means written and tested,
nothing more: **it has not run on the Mac or on the real catalogue.** The
tests ran on Linux, on SQLite, with made-up face vectors and blank frames.
Migration **0046**, which only adds a table and two columns.

**What the owner can now do:**

- **Press "Re-check faces" on the People page.** It works out what a pass
  would change and shows it: how many faces would join each named person,
  how many would be offered as suggestions, how many would join an unnamed
  group that is already there, how many new groups, and how many small
  faces would be set aside. Nothing changes until **Do it**. Progress shows
  on the page and outlives the tab.
- **See whether it is learning.** The card shows faces with a name (and
  the share), unnamed groups, loose faces, suggestions waiting and small
  faces set aside, each with what it was before the last pass, and how many
  of the last pass's guesses were accepted and refused.
- **Leave it alone.** The same pass runs five minutes after a review
  session goes quiet (a name, a merge, confirmations, accepted
  suggestions), and at 04:00 Eastern every night. By day it gives way to
  new footage: if the vision queue holds work, the pass is left for the
  night.
- **Run it from a terminal:** `framefound ops recheck_faces` reports,
  `--apply` does it.

**What a pass does** (`ai/face_recheck.py`):

- Every face that is nobody yet (loose, or in an unnamed group) is compared
  to every named person. At or above the person's own bar it joins them as
  an unreviewed guess; between the search floor and the bar it becomes a
  suggestion and does not move. An unnamed group left empty is removed.
- Loose faces that match nobody are compared to the unnamed groups that
  exist before a new group is opened. The scanner's grouping of new faces
  now does the same, and is no longer held to 2,000 faces a time.
- Faces under 40 pixels on their frame are never matched or grouped. A
  pass asked for by hand (the button, or the command with `--apply`) sets
  them aside as `source='small'`: in the database, in no group. The
  automatic passes leave them where they are, because setting aside cannot
  be undone from the review queue.
- A face the operator refused for a person is not given or offered to that
  person again. Two faces in one frame are never given to one person.
  Nothing is confirmed.

**Decided here, to confirm with the operator:**

- **A strong match joins a named person unreviewed** (the plan's default,
  and the rule a new detection already gets). It is a checkbox on the
  card: off, everything a pass finds waits as a suggestion.
- **Small faces are measured against the frame's picture as it is on disk
  now.** A face whose frame cannot be read is not judged small.

**Not built, from the plan's item 1:**

- The vector index on `faces.embedding`. The pass reads every candidate
  face into memory and compares with numpy; how long that takes at the
  mini's face count is not measured. To measure first, as planned.
- There is no way on the page to bring a set-aside face back into
  matching. Naming it from its photograph still works.

**Still to build in Phase 3:** see the two entries above this one.
### 2026-12-16 — Planned: a cleaner tagging and tag review UI

The plan as written on 2026-12-16. **Since built (2026-12-18):** Next tag
(#84), item 1 (#86), item 2 (#87) and item 5 (#88). Items 4 (#85) and 3
(#89) are open pull requests. Asked for by the operator: "The tagging and
reviewing tags process is clumsy. I want the UI on that cleaned up in a
future PR." The findings and the design are in
[tagging-review-ui.md](tagging-review-ui.md); read from the code, not yet
checked against a real review session. In short: the review queue opens
under the tag table, works one tag at a time, has three ways to answer
and no undo; tags go on one picture at a time; a tag cannot be renamed,
merged or deleted. Five pull requests, screens only, the learning
unchanged:

1. **Review gets its own screen**, with next tag, one way to answer, and a
   queue that refills. *Medium.*
2. **Undo, and a list of what was answered**, so a wrong No can be found.
   *Small to medium.*
3. **Review by picture and by shoot**, filtered by source and folder.
   *Medium.*
4. **Tag many at once** from Browse, Search and the viewer. *Medium.*
5. **Tag housekeeping**: rename, merge, delete; a table that sorts and
   searches. *Small to medium.*

The operator confirmed on 2026-12-16 that all of the points are felt, and
that the worst is "tagging and not having Next". So **Next tag** ships
first as a small pull request of its own, then item 4, then the rest.
**Still to confirm:** whether review is done
mostly at the desk or on a phone, and which phase this goes in.

### 2026-12-16 — Planned: a cleaner tagging and tag review UI

The plan as written on 2026-12-16. **All of it is since built** (2026-12-19
entry above): Next tag (#84), item 1 (#86), item 2 (#87), item 3 (#89),
item 4 (#85) and item 5 (#88). Asked for by the operator: "The tagging and
reviewing tags process is clumsy. I want the UI on that cleaned up in a
future PR." The findings and the design are in
[tagging-review-ui.md](tagging-review-ui.md); read from the code, not yet
checked against a real review session. In short: the review queue opens
under the tag table, works one tag at a time, has three ways to answer
and no undo; tags go on one picture at a time; a tag cannot be renamed,
merged or deleted. Five pull requests, screens only, the learning
unchanged:

1. **Review gets its own screen**, with next tag, one way to answer, and a
   queue that refills. *Medium.*
2. **Undo, and a list of what was answered**, so a wrong No can be found.
   *Small to medium.*
3. **Review by picture and by shoot**, filtered by source and folder.
   *Medium.*
4. **Tag many at once** from Browse, Search and the viewer. *Medium.*
5. **Tag housekeeping**: rename, merge, delete; a table that sorts and
   searches. *Small to medium.*

The operator confirmed on 2026-12-16 that all of the points are felt, and
that the worst is "tagging and not having Next". So **Next tag** ships
first as a small pull request of its own, then item 4, then the rest.
**Still to confirm:** whether review is done
mostly at the desk or on a phone, and which phase this goes in.

### 2026-12-16 — Planned: a friendlier Google Drive connection

Item 1 is built (2026-12-19, above), including the shared-drive flag;
items 2 and 3 are not. Asked for by the operator: "review how Google
Drive is connected and see if there is a more user friendly option." The
review, the six options compared and the sources are in
[google-drive-connection.md](google-drive-connection.md). Proposed for
**Phase 3 (quality)**. Two pull requests and two short tests, in the order
below.

**What is clumsy today** (read from the code, 2026-12-16; not tried
against Google): setup starts in Google Cloud console and ends with a key
file pasted by hand; nothing tests the connection; each folder is shared
with the service account and then pasted in as a link; and the organizer's
calls leave out the shared-drive flag that the training-pair listing has,
so it probably fails on folders in the "Intel Auctions" shared drive.

**1. The service account, guided.** *Size: small. One pull request.*

The way FrameFound signs in to Google stays as it is. Around it: numbered
setup steps with links and a file chooser for the key, a **Test
connection** button with a plain message for each failure, "add this
address to the shared drive once" in place of sharing folder by folder, a
folder browser on the Drive page and for training folders (a pasted link
still works), and the shared-drive flag on every organizer call with a
test that fails without it.

**2. Two tests, half a day each.** Whether a folder chosen in Google's
file picker under the narrow scope includes the files in it, and whether
FrameFound's services on the Mac can read Google Drive for desktop's
folder. Each could change item 3.

**3. Sign in with Google, beside the service account.** *Size: medium. One
pull request and an ADR; after 1 and 2.*

A "Connect Google Drive" button for people who will not handle a key
file, using a Google app the install registers itself. Clean for a
Workspace organization; for a personal Gmail account Google's rules make
it awkward (the report has the detail). It reuses the browser and test
button from item 1.

**Not planned:** one Google app published by FrameFound for every install
(Google requires a paid security assessment every year for it), and
rclone.

**To confirm with the operator:**

- Whether the organizer fails today on a shared-drive folder. One try on
  the mini answers it.
- Whether FrameFound may act as the operator's own Google account in item
  3. It could then see the whole Drive, not only the folders shared with
  it.

### 2026-12-16 — Researched and parked: connecting to InDesign

**Parked by the operator, 2026-12-16: "Forget InDesign for now." Not
scheduled in any phase; nothing is built or tested in InDesign.** The
research is kept for when it is picked up again. Asked for by the
operator: "review if FrameFound could connect with InDesign also." The
report is [indesign.md](indesign.md). It can, and the server side mostly
exists: a listing already comes back in order with captions and each
file's path on a named computer. If it is taken up, the order would be,
each small enough to stop after:

1. **Listings in the Claude (MCP) connector** (`list_listings`,
   `get_listing`), read-only. Claude then fills a brochure through the
   InDesign job runner already on the mini. *Size: small.*
2. **Labelled frames in templates,** so a fill is the same every time.
   Documentation only.
3. **An InDesign panel (UXP),** a third client of the panel API, only if
   1 is in regular use. Starts with a hello-world that settles the
   network permission problem left open on the Premiere panel.
   *Size: medium.*
4. **"Used in print",** read back from a document's links. A catalogue
   write from a client, so a separate decision and an ADR first.

Not planned: Adobe's cloud InDesign APIs (enterprise only, files leave
the network), InDesign Server, IDML written by the server, CEP.

### 2026-12-16 — Researched: a local model for the chat panel, with Claude when needed

Research and a recommendation only; nothing is built or measured. Asked
for by the operator: "consider if a local AI model could run the chat and
only call for Claude when necessary." The report is
[local-chat.md](local-chat.md). Proposed for **after Phase 3**, as its own
small phase.

- **Finding:** a local model can take the look-up questions (one or two
  read-only tool calls); the long jobs (cuts, selects, judging pictures,
  bulk tag decisions) stay with Claude. No automatic test for "necessary"
  is reliable, so hand-over is by fixed rules and a button, and asks
  before anything is sent.
- **The aim is to save money** (the operator, 2026-12-16), so the cheap
  Claude comes first and a local model only if it would still pay.
- **Now, no code:** note the month's `chat` spend, then set the chat
  model to Haiku 5.5 (already offered; one fortieth of Opus 5.5 to read).
- **1. Keep the budget true on Haiku.** *Small. One pull request.*
  `ai/spend.py` learns Haiku 5.5's dearer rate above 100,000 tokens.
- **2. Opus only when needed.** *Small to medium. One pull request, only
  if Haiku falls short.* Anthropic's advisor tool, or an "Ask Opus"
  button.
- **3. Look at the ledger again; a local model only if it would pay.**
  Measure Gemma 4 12B and gpt-oss-20b on stored questions first (*small*),
  then a local conversation with "Hand to Claude" (*medium to large, an
  ADR first*). Automatic hand-over by rule last, on figures.

### 2026-12-14 — Planned: faces that learn from naming and merging, a re-check pass, and merge suggestions

Items 1 and 2 are built (2026-12-18, above); item 3 is built as a trial that is off until measured. Asked for by the operator: "it doesn't learn
as someone is named and merged. It should be able to reindex at points and
suggest merges of people." Proposed for **Phase 3 (quality)**, ahead of
speaker names, which lean on the same people. Three pull requests, in the
order below.

**Why it feels like it does not learn** (read from the code, 2026-12-14;
not measured on the mini):

- **Learning stops at the person's own page.** Naming, confirming and
  merging do recompute a person's reference face and match bar
  (`_relearn` in `api/v1/people.py`). Nothing then takes that better
  reference back to the faces already in the catalogue. Only a *newly
  detected* face is compared to named people (`detect_faces`); a face
  found last month is compared again only when the operator presses
  "Find more" on that one person, 120 faces a time.
- **Grouping never looks at the groups it already made.**
  `cluster_unassigned_faces` compares loose faces to each other, 2,000 at
  a time, and never to existing people, named or not. So each scan can
  open another unnamed group for somebody who already has five. The last
  count on record was 2,230 unnamed groups against 5 named people
  (2026-08-04).
- **Nothing compares one group to another.** The only merge prompt is
  typing a name that already exists. Two unnamed groups of the same
  person, or an unnamed group that is plainly a named person, are never
  offered.
- **One reference face per person.** It is the mean of every confirmed
  face. Merging "Brian in 2012" into "Brian in 2026" moves the mean to a
  point between the two that looks like neither, so a merge can make
  matching *worse*. Brian Ley's bar is already pinned at the 0.75 ceiling
  for this reason (noted 2026-08).
- **Two earlier plans were never built:** the background "Find more" for
  every named person, and clearing the faces under 40 pixels that still
  sit in groups (`future-features.md`, items 1 and 4). Both are folded in
  here.

**1. A re-check pass.** *Size: medium. One pull request.*

One job, "Re-check faces", that carries what was learned to the whole
catalogue:

- Every face that is nobody yet, or sits in an unnamed group, is compared
  to every named person. Above the person's own bar it joins them as an
  unreviewed guess, the same rule a new detection gets today. Between the
  search floor and the bar it becomes a suggestion and does not move.
  Rejections are honoured as now.
- Loose faces that still match nobody are grouped again, this time
  against the existing unnamed groups first, so a group grows instead of
  a twin being opened.
- Faces under 40 pixels are set aside: kept in the database, out of
  groups, references and suggestions. Nothing is deleted.
- **When it runs:** after a name or a merge, and after a batch of
  confirmations (held back a few minutes so a review session triggers one
  pass, not fifty); once in the overnight window; and from a **"Re-check
  faces" button on the People page**, with progress and no terminal. It
  runs on the processor and yields to ingest during the day.
- **It reports first.** The button shows what a pass would change (faces
  that would join each person, suggestions, groups that would grow, small
  faces set aside) and changes nothing until confirmed. The automatic
  passes only attach unreviewed guesses and make suggestions, both
  undoable from the review queue. The same job is an ops command with
  `--apply`, by the standing rule.
- **Measured before and after each pass,** on the page: unnamed groups,
  loose faces, the share of faces with a name, suggestions waiting, and
  how many of the last pass's guesses the operator accepted or refused.
  That last figure is how we know whether it is learning.
- A vector index on `faces.embedding` if the pass takes more than a few
  minutes at the mini's face count. To measure, not assume.

**2. Merge suggestions.** *Size: medium. One pull request, migration
included.*

A "Possibly the same person" list on the People page: two groups side by
side, their best faces, the score, and three answers: **Merge**, **Not
the same**, **Later**.

- **How a pair is scored:** how close the two groups' references are,
  backed by how many of their individual faces agree, so one lucky pair
  of faces cannot propose a merge.
- **Never in the same picture.** Two groups whose faces appear together
  in one frame are two people, and are never offered. This is the
  strongest evidence available and costs one join. The same rule also
  stops the re-check pass attaching two faces in one frame to one person.
- **Order:** unnamed group into a named person first (most useful, least
  risky), then unnamed with unnamed, then two named people (a duplicate
  such as "Stef" and "Stef Grick").
- **"Not the same" is remembered,** per pair, in a new table, and carried
  along when either side is later merged, so a refused pair is not
  offered again under a new id. Siblings are the case.
- **Suggesting never merges.** Only the operator's answer moves faces,
  as with face suggestions today.
- **A merge can be undone.** Today the merged group's row is deleted and
  the merge cannot be reversed. Each merge is recorded (which faces came
  from where, their state before), with an "Undo" on the person's page.
- Refreshed by the re-check pass; an accepted merge triggers the next
  pass, which is the learning loop asked for.

**3. More than one look per person.** *Size: small to medium. One pull
request; needs 1 for its measurements.*

A person keeps up to a handful of reference faces instead of one mean:
their confirmed faces are grouped by look (age, glasses, beard, profile)
and a new face is compared to the nearest. A merge then *adds* a look
instead of blurring two. The match bar is learned per look, and a
rejection still excludes the face for the whole person. Judged on the
accept/refuse figure from item 1: it ships only if that figure improves
on the mini's own people.

**Unchanged:** every name is typed by the operator; nothing leaves the
Mac; no face crops are stored; "Forget this person" is still a real
delete; turning faces off stops detection and suggestions and keeps the
names. The detector and recogniser (SCRFD and ArcFace) stay as they are:
the gaps above are in what happens after detection, and a new face model
would have to pass the AI models page's licence and maker checks first.

**To confirm with the operator:**

- Whether a strong match may join a named person unreviewed (today's rule
  for new detections, and the default above), or whether everything found
  by a pass should wait as a suggestion.
- Phase 3 placement and the order above.

### 2026-12-12 — Planned: speech-to-text choices, a new search model, and text-to-speech

Plan only; nothing is built. Three items, in this order. Decisions are
drafted as ADRs [0026](adr/0026-one-rule-for-every-kind-of-model.md),
[0027](adr/0027-speech-to-text-engines.md),
[0028](adr/0028-search-model-switch-over.md) and
[0029](adr/0029-speaker-role-and-synthetic-audio.md), all *Proposed*.

**Ground rules for all three** (ADR-0026):
- **No models from Chinese labs,** and nothing fine-tuned from, initialised
  from or built on one. The makers / converters / blocked check of the AI
  models page (`local_models/policy.py`) is extended to speech-to-text,
  search and text-to-speech models; today it covers Looker and Editor
  models only, and Whisper and CLIP download outside it.
- **The licence must allow commercial use** (client work and a YouTube
  channel that earns ad revenue). The preflight reads the licence and
  refuses research-only and non-commercial ones.
- **Mac mini first** (Apple silicon, 32 GB). The Docker/NVIDIA path keeps
  working: every engine has a processor fallback that runs there.
- **One memory budget.** Anything on the Apple GPU shares unified memory
  with the Looker and Editor, so it goes through the same gate, budgets
  and overnight window. The operator gives the budgets as 16 GB by day and
  24 GB overnight; the code's defaults are still 8 and 20
  (`local_models/schedule.py`), so either the Mac's settings were raised
  on the page or the defaults need changing. To confirm.
- **Settings in the web UI,** not only `framefound.env`, each with a
  **"Try it on a sample"** button that reports the measured time and peak
  memory.

**Candidates, checked 2026-12-12** (from model cards and licence tags, not
yet from each licence's full text; none has run on the mini):

| Candidate | For | Licence as found | Standing |
|---|---|---|---|
| Whisper large-v3-turbo, small(.en), medium(.en) (OpenAI) | Speech-to-text | MIT | In. Maker `openai` is not on the makers list yet |
| distil-large-v3.5 (Hugging Face distil-whisper) | Speech-to-text, English | MIT | In. Maker to add |
| Parakeet TDT 0.6B (NVIDIA; MLX port) | Speech-to-text, English | CC-BY-4.0 on Hugging Face; NVIDIA's own page names its open model licence | Evaluate. Settle which licence applies; CC-BY needs a credit line |
| Voxtral Realtime 4B (Mistral) | Speech-to-text | Apache 2.0, open weights | Evaluate only if a Mac build exists |
| Voxtral Mini Transcribe V2 (Mistral) | Speech-to-text | No open weights found; API only | Out as a local engine. It would send audio off the Mac at a price per minute |
| SigLIP 2 base, so400m (Google) | Search | Apache 2.0 | In. `google` is already a maker |
| Perception Encoder Core L (Meta) | Search | Apache 2.0 | Evaluate. No ONNX export from Meta; a third-party one exists. Maker `facebook` to add |
| MobileCLIP2 S2/S4 (Apple) | Search | `apple-amlr`, reported as research only | **Out unless the licence text says otherwise** |
| Kokoro-82M (hexgrad) | Text-to-speech | Apache 2.0 | Evaluate. The maker is one person, not an organisation, and is not on the makers list |
| Chatterbox (Resemble AI) | Text-to-speech, cloning | MIT | **Likely out:** its README credits CosyVoice and S3Tokenizer, which come from a blocked lab. The rule refuses anything built on one |
| macOS built-in voices | Text-to-speech fallback | macOS licence: system voices for "personal, non-commercial use" | **Out for anything published or delivered.** At most a scratch voice that never leaves the Mac |
| Voxtral TTS (Mistral) | Text-to-speech | CC BY-NC weights | Local: out. API: optional, under the budget |

**1. Speech-to-text: better models, and a choice of processor or graphics
chip** (ADR-0027). *Size: medium. Part of Phase 2, replacing its "MLX
transcription provider" line; two pull requests.*

Today: faster-whisper (CTranslate2) on the processor at int8. The Mac's
`framefound.env` sets `FRAMEFOUND_WHISPER_MODEL=base`, below the code's
default of `small`. CTranslate2 cannot use the Apple GPU, so "graphics
chip" on the Mac means an MLX engine.

- **"Run speech-to-text on: Processor / Graphics chip / Automatic."**
  Processor is faster-whisper int8. Graphics chip is MLX on Apple silicon,
  or CUDA float16 on an NVIDIA host. Automatic uses the graphics chip when
  the AI memory budget has room and falls back to the processor while the
  Looker or Editor holds it, so transcription never waits for the night.
- **A model setting:** base, small(.en), medium(.en), distil-large-v3.5
  (English) and large-v3-turbo (multilingual). Parakeet and Voxtral
  Realtime join the list only if they pass the table above and the
  measurement below. An engine that gives no word timings is out, because
  selects cut on words.
- **Measured on the operator's own clips:** a sermon, an outdoor interview
  or drone clip with wind, and a GELCO field video. Every engine × model
  pair: word error rate against a hand-corrected transcript, speed (×
  real time) and peak memory. The table goes in
  [benchmarks.md](benchmarks.md). The before figures come from
  `ingest_times` (already built).
- **"Redo transcripts with the new model"** for each library. It reports
  first (how many clips, estimated hours from the measured speed), then
  runs overnight. The old transcript stays until the new one is saved.
  Clips whose transcript was corrected by hand are left alone unless
  asked for.
- **One transcript format.** Both engines write the same segments and
  word timings, so `build_selects`, search and everything else that reads
  a transcript cannot tell which engine ran. `model_name` on the
  transcript says which did.
- Shares the Phase 2 glossary: the same names go to either engine as its
  prompt and are applied after decoding.

**2. Search: replace the 2021 CLIP model** (ADR-0028, building on
ADR-0017 and data-model.md). *Size: medium to large; three pull requests
(the test, the second index and re-embed, the switch and the setting).*

Today: `ai/embeddings.py` hard-codes `Xenova/clip-vit-base-patch32`
(512 dimensions) through ONNX. `FRAMEFOUND_VISION_MODEL` was in
`config.py` and `.env.example` and nothing read it; it was removed on
2026-12-13, when the choice moved to the page.

- **Candidates:** SigLIP 2 (base and so400m) and Perception Encoder Core
  L; MobileCLIP2 only if its licence turns out to allow commercial use.
  For each: an ONNX or CoreML build from an approved publisher, the
  licence, and the makers list.
- **A search-quality test on the operator's own catalogue.** Approved
  tags and captions are the queries; for each model, whether the right
  items come back (recall@10 and @20), the time to embed 1,000 images,
  and the size of the index. Tags that began as a CLIP suggestion favour
  the old model, so the test says how many of its queries came from tags
  typed by hand.
- **A setting to choose the search model.** Before anything starts it
  estimates the time for the whole catalogue from the measured rate. The
  re-embed runs in the background, overnight first, into a new vector
  column for that model family. The old index keeps answering until the
  new one is complete; then search switches over, and the old column is
  kept so there is a way back. Going back first fills the old column for
  files added since, and switches only when it is complete. Tag prototypes and anything else stored as
  a CLIP vector are rebuilt as part of the same switch.

**3. Text-to-speech (new)** (ADR-0029). *Size: large; four pull requests
(the Speaker role and one local voice, timeline placement and the
synthetic mark, the pronunciation list, cloud providers under a budget).
Voice cloning is a fifth, and only if a candidate passes.*

Why: narration for videos the operator does not appear in (the planned
automated "PA Farm and Land" YouTube reports and listing videos), and
scratch voice-over for rough cuts in Premiere and for slideshows.

- **A "Speaker" role** next to the Looker and Editor. A script goes in
  and a WAV comes out, written to the library's output folder and
  optionally placed as an audio track on a rough-cut or selects timeline.
- **Local first:** Kokoro-82M if its maker is approved. Chatterbox and
  the macOS voices are in the table above as likely out. Cloud providers
  (ElevenLabs, OpenAI, Mistral) are optional and opt-in, behind a monthly
  budget on the existing spend ledger, as the chat panel is.
- **Voice cloning** only from recordings of voices the operator has the
  right to use (their own, or a licensed voice), with a consent note
  stored alongside the voice. No voice without a note can be used.
- **Generated audio is marked synthetic** in the file's metadata and in
  FrameFound, so a post can carry YouTube's altered or synthetic content
  disclosure when it is needed.
- **A pronunciation list for each library** (township names, auction
  terms, local family names), kept with the speech-to-text glossary of
  Phase 2: one list of names, with a spelling for transcripts and a
  pronunciation for speech.
- **A listening test:** the same three scripts read by each candidate,
  for the operator to rate.

**Open, for the operator:**
1. **Chatterbox.** Rule it out, or decide that crediting and reusing a
   blocked lab's speech tokenizer is not "built on" one. Recommended:
   out. That leaves no local voice-cloning candidate.
2. **macOS voices.** Drop them, or keep one as a scratch voice whose
   files are marked "not for publishing". Recommended: drop; Kokoro is
   small enough to be the fallback.
3. **MobileCLIP2.** Out unless Apple's licence text allows commercial
   use. Recommended: out.
4. **Publishers to approve** before any of this installs: makers
   `openai`, `distil-whisper`, `facebook`, `mistralai`, `hexgrad` (an
   individual) and `ResembleAI` if Chatterbox stays; converters `Systran`
   (the faster-whisper builds in use today) and whoever packages the ONNX
   builds (`Xenova` today, `onnx-community`, `timm`).
5. **Parakeet's licence** and, if it is CC-BY-4.0, where the credit goes.
6. **Languages.** If any footage has Spanish in it (GELCO crews), the
   English-only models (the `.en` sizes, distil-large-v3.5, Parakeet v2)
   are wrong for that library, and the model becomes a setting for each
   library.
7. **The memory budgets:** 16 and 24 GB as given, against defaults of 8
   and 20.
8. **The reference material:** which three clips, who hand-corrects the
   three transcripts (it has to be a person), and the three scripts for
   the listening test.
9. **Cloud text-to-speech:** its own monthly budget, or a share of the
   chat panel's. And whether cloning through a cloud provider, which
   uploads the voice recordings, is acceptable at all.
10. **Redoing transcripts:** whether hand-corrected clips are skipped
    (recommended) or redone and the corrections applied again.

### 2026-12-12 — Built: glossary, corrections and word timestamps (phase 2, part 2)

The transcript half of Phase 2 that needs no new speech-to-text engine.
"Built" means written and tested on Linux with a stand-in for speech
recognition: **nothing here has run on the Mac, and no real recording has
been transcribed with a glossary yet**, so the three spellings the brief
asks for (MVI_5249 "George E. Ley Company", MVI_5248/5249 "Mallick",
MVI_5219 "Corey") are not confirmed.

- **Glossary.** Each library keeps the names its people say with the wrong
  spellings each has been heard as. The names go to speech recognition as
  hotwords; the mis-hearings are replaced in what it writes. GELCO's list
  is built in and offered by "Add found names", with the names on its
  lower-third graphics. The heard-as spellings in that list are guesses
  until the December interviews are checked against it.
- **Existing transcripts.** The library page and `framefound ops glossary`
  report what the glossary would change and change it on request. What was
  heard is kept beside each changed line.
- **`correct_transcript`.** One correction to one file, reported first.
  A transcript corrected by hand is not replaced by transcribing again;
  whether "Redo transcripts with the new model" should carry hand
  corrections across is still open (item 1 of the 2026-12-12 plan).
- **Word timestamps** are stored for new transcripts. Existing transcripts
  get them when they are redone.
- **Memory budgets** are not changed in code. The operator chose 16 GB by
  day and 24 GB overnight for the Mac mini; those are set on the AI models
  page (Sharing this Mac), where they are stored for that install. The
  built-in defaults stay 8 and 20 GB, which smaller machines and the
  containers rely on.

Decided on 2026-12-12 for the rest of Phase 2: English only, so
English-only models may be a library's default; NVIDIA Parakeet is
measured in the benchmark but cannot become a default until its licence
text has been read; brief item 12 (stereo music as linked L/R tracks)
moves to Phase 4.

**Still to build in Phase 2:** reading each new file once, the choice of
processor or graphics chip and of model (the MLX engine), the benchmark on
the operator's own clips, loudness for each segment with selects trimmed
to word gaps, and hot-folder files worked on first.

### 2026-12-12 — Built: one read of each original (phase 2, part 3)

A new video was read from the share three times, by three stages queued
side by side: proxy, transcript, frames. Now the proxy pass is the one
read. The same ffmpeg run writes the 16 kHz speech track to local disk;
transcription and frame sampling are queued when it ends, and read the
speech track and the proxy. On the Mac the proxy is made on the media
engine at constant quality.

- Only the ingest of a new file is chained. A proxy made later (the
  sweeps, Reprocess, the shot backfill) writes no speech track and queues
  nothing, so no file is transcribed twice.
- Without a proxy (no room, proxies off, Blackmagic RAW, a codec ffmpeg
  lacks) frames and transcription read the original as they always did.
- Transcription of a new video now starts after its proxy instead of
  beside it. On one Mac the two were competing for the same share anyway;
  the measurement on the Dec 10 batch will say what it does to the time
  from "copied in" to "searchable by what was said".
- **Not measured.** Written and tested on Linux against real ffmpeg with
  the CPU encoder. The media-engine quality (60) has not been seen on real
  footage, and no before/after times exist yet: the "before" has to be
  read on the Mac (Manage → System → Ingest times) before this is
  installed.

### 2026-12-12 — Built: new footage first (phase 2, part 4)

Files in a library's hot folders, and in any folder named `Interview`,
are worked on ahead of everything else waiting in the same queue. The
metadata stage marks them; each stage passes the mark to the stages it
starts. Ordinary work is sent one priority step behind, and the broker
hands a worker the earlier step first.

- Checked against a real Redis through Celery: three ordinary jobs queued
  first, then a hot one and one started by a hot job; the worker received
  the last two first. Celery's own "inherit the parent's priority" setting
  does not work once a default priority is set, so FrameFound does it.
- The metadata stage itself is not moved up (it is what finds out where
  the file is). It is seconds per file; behind a first scan of a large
  library a new file would still wait for it.
- The folder names are fixed (`Interview`, `Interviews`, any capitals).
  Making them a library setting is small if another name is wanted.
- The Looker's ingest job is one job per library and is not reordered by
  this. Not run on the Mac.

### 2026-12-12 — Built: speech to text on the graphics chip (phase 2, part 5)

The AI models page has a **Speech to text** section: where it runs
(Automatic, Processor, Graphics chip) and which MLX Whisper model the
graphics chip is given, with a sentence saying which engine the next file
would get and why, and **Try it on a sample** (time, speed against the
clip's length, memory). ADR-0027 has the rules as built.

- MLX Whisper is a third kind of software on the page. A speech model is
  added and checked like any other; it takes sound and is never offered
  as Looker or Editor. Before this, a Whisper build would have been
  accepted by MLX-VLM "with a caveat" and offered as the Editor.
- To use it: add `openai` to the makers (Approved publishers), install
  MLX Whisper (Software), add `mlx-community/whisper-large-v3-turbo`
  (Add a model), choose it under Speech to text, press Try it on a
  sample. Parakeet is not offered: MLX Whisper runs Whisper builds only,
  and its licence question is still open.
- The transcription worker asks which engine for each file, so a change
  on the page applies from the next file with no restart.
- Nothing here has run on a Mac. Not known until it does: whether the
  build of the model on Hugging Face has safetensors weights (older
  Whisper conversions have `.npz`, which the page refuses), the real
  memory and speed, and how MLX Whisper behaves on music beds without a
  voice detector.
- Still the env file's: the processor's own model
  (`FRAMEFOUND_WHISPER_MODEL`). It moves to the page with the benchmark.

### 2026-12-12 — Built: redo transcripts overnight (phase 2, part 6)

Under Speech to text on the AI models page: **See what would be redone**
(a report that changes nothing) and **Redo them overnight**. The run waits
for the overnight window, hands the transcription worker ten clips at a
time while its queue is empty, and carries on the next night if the window
ends first. A transcript is replaced only when its new one is saved; one
corrected by hand is left unless the owner ticks the box to include them;
one from a subtitle file is never redone. A redo is written by the model
asked for or not at all, so a busy graphics chip never means a transcript
quietly made again by the processor's smaller model.

This is the way to hear MVI_5249, MVI_5248 and MVI_5219 again without the
terminal: choose the model, Try it on a sample, then redo the library (or
use Reprocess on one clip).

- Not run on a Mac, on PostgreSQL or against the real queue.
- The estimate needs one "Try it on a sample" by the same model; without
  one the report says so instead of guessing.
- A redo reads each original's sound from the share again (the local
  speech track is only kept until a clip's first transcript).

### 2026-12-13 — Built: loudness per segment, and dialogue levelled in cuts (phase 2, part 7)

The December brief, part 4.3: on 10 December the new bites measured about
-18 LUFS and the ones already in the piece about -22, and each was matched
by hand.

- Every transcript segment keeps its integrated loudness (ITU-R BS.1770,
  from ffmpeg's EBU R 128 meter, gated so a pause does not pull a sentence
  down). It is read from the proxy's sound on local disk, after the clip is
  transcribed; a clip transcribed earlier is measured the first time a cut
  uses it, over the stretch that cut needs, and the answer is kept.
- `build_selects` and `build_rough_cut` set a clip level on each piece
  where speech fills at least half of it, bringing that speech to the
  library's dialogue level. The level is Premiere's own "Audio Levels"
  filter in the FCP7 XML, so the editor sees and changes it as any clip
  volume. It stops at +12 dB, which is as far as a clip's level goes; the
  answer says when a piece needed more.
- The dialogue level is a setting of each library on the Libraries page
  (-22 LUFS to start with; an empty box turns levelling off).

- Not opened in Premiere or Resolve: the filter is written as Premiere
  writes it in its own exports, from memory of that format. Mac check 12
  is the test.
- The proxy's sound is the original's first audio stream as stereo. A clip
  whose speech is on a later stream (a lav on stream 2) is measured, and
  levelled, by its first stream.
- The level is one number for the piece. Nothing is compressed or limited,
  and no file is changed.

### 2026-12-13 — Built: cut points in the gaps between words (phase 2, part 8)

The other half of the brief's part 4.3: "in/out points snapped to word gaps
with natural pre/post-roll. On Dec 10, silencedetect failed against outdoor
wind and traffic; RMS envelopes worked."

- Each transcript segment keeps a cut-in and a cut-out: 0.12 s before its
  first sound and 0.2 s after its last, or half the gap where the next line
  is closer than that.
- Where the sound starts is read from the proxy's RMS level every 20 ms,
  against the quietest tenth of the three seconds either side. So it is
  relative to the background, whatever the background is. Within 0.3 s of
  the transcript's word time; where the sound cannot say (a wall of noise,
  a word nowhere near), the transcript's time stands.
- `build_selects` uses them for the ends of a spoken select, and uses word
  times to split two sentences that share a segment.
- `build_rough_cut(snap_to_speech=true)` moves a given in or out point into
  the gap when it is within 0.6 s of a line's start or end. It is off unless
  asked for: the times a caller gives are the times it gets.

- Tested on synthetic sound only (a tone over pink noise). Not tried on the
  10 December interviews, on wind, or on a Mac. Mac check 13 is the test.
- The pre-roll, post-roll and thresholds are constants in
  `media/cutpoints.py`, not settings. If the bites come out tight or loose
  on real footage, those are the numbers to change.
- The transcript tools do not show the cut points yet; Phase 4's
  `find_quotes` and `get_transcripts` are where they belong.

### 2026-12-13 — Built: fewer questions for the Looker (phase 2, part 9)

The brief's part 2.4: "Skip near-duplicate shots (pHash over the shot's
middle frame), and send one strip (start, middle, end) per shot instead of
separate frames where the model allows it."

- A shot's middle still is fingerprinted (the dHash the duplicates page
  uses) when the Looker is shown it, and kept on the look. A later shot of
  the same clip whose middle still is within 6 of 64 bits of one the model
  answered about takes that answer. It is recorded as a look of its own
  that names the shot it came from, counted as looked at, and counted
  apart ("2 shots showed the same picture as a shot already looked at and
  took its answer").
- The comparison is always with a look the model gave, never with a copy,
  so a slow pan is measured from a frame the model saw.
- Within one clip only. Two takes of the same frame are two clips, and
  which is better is the reason to look at both.
- A setting on the AI models page, on by default.
- The second half was already so: a shot has been one question carrying
  its start, middle and end stills since the Looker was built ("Pictures
  shown for each shot": 3 or 1). Nothing to change there. Joining the
  three into one image would save tokens on some models and is not built:
  whether a model reads a strip as well as three pictures has to be
  measured on the Mac first.

- Tested with a stand-in for the model, on drawn pictures. Not run on the
  Mac or on the 10 December interviews: Mac check 14.
- The time-left estimate for a review still counts every shot as a
  question, so it reads high for interviews.
- 6 bits is the figure `media/phash.py` calls "visually near-identical".
  If shots that differ are being skipped, or shots that match are not,
  that is the number (`looking/store.py`, `SAME_PICTURE`).

### 2026-12-13 — Built: compare speech to text on corrected clips (phase 2, part 10)

The brief asks for minutes per clip and accuracy on the 10 December
interviews against the old provider. The measurement can only be made on
the mini, so what is built is the button that makes it: AI models → Speech
to text → **Compare on your corrected clips**.

- The reference is the operator's own correcting: the three newest clips
  whose transcript has `corrected_at` set and whose proxy is on this
  machine, the first ten minutes of each, at least 30 words.
- Each engine hears the same sound with the library's glossary as hints,
  and the glossary's replacements are applied to what it wrote, both as
  at ingest: the score is of the transcript the operator would get.
- Word error rate is substitutions, omissions and additions over the
  reference's words, compared without case or punctuation. The commonest
  twelve mistakes are kept for each engine, which is where "Ley" and
  "Mallick" show.
- Engines: the processor's model, then each installed MLX Whisper model.
  One that cannot run now (MLX Whisper not installed, over the budget for
  this hour) is listed with the reason and not run. One that fails on a
  clip is listed with what it said and skipped for the rest.
- Speed is start to finish for every engine, loading the model included
  when it was loaded for that clip. The MLX engine loads its model for
  each clip; the processor keeps its model, so only its first clip after
  a restart pays for loading.
- A line still being said at ten minutes is in neither the reference nor
  the sound: the sound stops where that line starts.
- Before each listen on the graphics chip the budget for the hour and the
  pause are checked again. A model that may no longer run is left out
  with the reason, and what it had scored so far is not shown.
- Nothing is written to the catalogue. The result stays on the page until
  the next comparison.

Two things to read the table with:

- A transcript counts as corrected when any word of it was. The words
  nobody checked are still the first engine's, so that engine starts
  ahead. For a fair figure, read the first ten minutes of each of the
  three clips against the sound before comparing.
- Parakeet is not in the table: MLX Whisper runs Whisper builds only, and
  nothing else that could run it is installed through the page.

- Tested with stand-ins for both engines. Not run on the Mac, on a real
  model or on the 10 December interviews: Mac check 15 is to correct
  MVI_5249, MVI_5248 and MVI_5219, press the button, and copy the table
  into `docs/benchmarks.md`.

### 2026-12-13 — Built: the processor's speech model on the page (phase 2, part 11)

The processor's Whisper size was only in `framefound.env`
(`FRAMEFOUND_WHISPER_MODEL`), and faster-whisper fetched it itself on
first use, past the publisher lists. DJ chose the full route: the
processor's model is a model like any other.

- A new kind, **faster-whisper**, beside MLX-VLM, llama.cpp and MLX
  Whisper (`local_models/kinds.py`). It takes CTranslate2 builds of
  Whisper and exactly the files faster-whisper reads.
- Its program is the faster-whisper in FrameFound's own environment.
  Installing it under Software fetches nothing: it records the version,
  and any other version than FrameFound's own is refused.
- **Model for the processor** under Speech to text. "Built in" is the
  size in `framefound.env`. The chosen model is given to the processor,
  to an NVIDIA card, and to the processor when it stands behind the
  graphics chip. One chosen model is loaded at a time.
- It is not held to the memory budgets. Those are for the graphics chip,
  and the processor is what runs when they say no; a model that had to
  wait for a budget could not be that. Its memory is reported by "Try it
  on a sample" and by the comparison, as the whole worker's.
- The comparison lists every installed processor model once, beside the
  graphics chip's.
- The format rule changed, narrowly: see the changelog entry "One `.bin`
  is now downloaded" and `local_models/files.py`.
- Containers have no AI models page, so there the setting stays in the
  environment, as every local-model setting does.

- Tested with stand-ins: no real CTranslate2 model was downloaded or
  loaded, here or on the Mac. Mac check 16: allow `Systran` as a
  converter, add `Systran/faster-whisper-large-v3`, install faster-whisper
  under Software, choose it, Try it on a sample, then run the comparison.
- The header check was written from CTranslate2's own source for the
  format (version, then the model kind "WhisperSpec"), not tried on a
  real file. If a real build is refused as "not a CTranslate2 Whisper
  model", that check is the place to look.

### 2026-12-13 — Built: fixes from the first measurements on the mini (phase 2, part 12)

Parts 1 to 11 were merged and the mini updated on 13 December. The first
measurements there finished one of four: Try it on a sample. The hand-back
named seven problems; this part is those.

| Found on the mini | What changed |
| --- | --- |
| `mlx-community/whisper-large-v3-turbo` and every `Systran/faster-whisper-*` refused: no `base_model` on the page | The two converters' plain Whisper conversions are known by name and judged by the OpenAI model they are made from. No converter became a maker |
| The one MLX build with a `base_model` downloaded and would not load | A build without `weights.safetensors` is refused at Check |
| Installs, downloads and Try it waited behind folder reviews | Work asked for on the page is priority 3; reviews are 5 |
| Try it listened to 31 seconds of music | It prefers the newest clip whose transcript has eight lines or more |
| The processor's 146 seconds included loading 1.5 GB | The load is timed apart |
| No screen to correct a transcript against the sound | **Correct**, on the clip's page |
| Redo could not be aimed at a clip, and skipped corrected ones | **Listen again**, on the clip's page; the corrected words are kept as the clip's reference |
| The comparison kept counts, not words | It keeps what each engine wrote; "Read what each engine wrote" |

Also in this part: the built-in budgets are 16 GB by day and 24 GB
overnight, as DJ chose.

- Not tried on a Mac, on PostgreSQL or with a real model. The known build
  names were not checked against Hugging Face, which cannot be reached
  from here: Mac check 17 is to press Check on each.
- Existing tests changed: the suite pins the old 8 and 20 GB figures in
  `tests/conftest.py`, because some forty tests place models between
  them; one new test reads the real defaults. One assertion in
  `test_speech_engine.py` follows the new refusal wording.
- Not done, from the same hand-back: the "Making thumbnails is failing"
  alert counting 137 empty files in `_src_failed_copy`; the eleven
  transcribe failures "Invalid argument" before the update (not seen
  since); GELCO has no time zone set (a setting).

**Still to build in Phase 2:** the new search model and text to speech
(DJ, 13 December: both belong to Phase 2), then the phase report, which
needs the measurements from the Mac.

### 2026-12-13 — Built: search models on the page, and a comparison on the catalogue (phase 2, part 13)

The first of the three steps of ADR-0028 (the test; then the second index
and the re-embed; then the switch and the setting).

- A fifth kind, **ONNX Runtime** (`local_models/kinds.py`, `OnnxSearch`),
  so a search model passes the publisher and licence check like every
  other model. Today's CLIP model is still fetched by name on first use,
  outside that check; it joins when search can be switched.
- `ai/embeddings.py` gained `OnnxSearchProvider`, which runs a model from
  the library. It assumes nothing about the model: the picture's size,
  crop, mean and spread come from its `preprocessor_config.json`, the
  padding of its words from its tokenizer files, and the names of what it
  is fed and what it gives from the ONNX files.
- `ai/search_benchmark.py` is the comparison: a fixed sample (tagged files
  first, then the rest in a fixed order), one frame a file, searched for
  approved tags and the Looker's captions. A job in the local AI lane
  (`search_compare`), started and read on AI models → Search.
- Described, not prescribed: the page gives the table and the caveat
  about suggested tags. It names no winner.

- Tested with stand-ins only. ONNX Runtime and the tokenizer are not in
  the build machine's environment, so no ONNX file was loaded and no real
  picture or sentence was prepared. The first real model is Mac check 18,
  and three guesses are the places to look if it fails: the names of the
  model's outputs (`image_embeds`, `text_embeds`, `pooler_output`, else
  the first two-dimensional one), padding for SigLIP (to the length in
  `tokenizer_config.json`), and the two file names.
- The name of a SigLIP 2 ONNX build was not checked against Hugging Face.
- Memory is the whole worker's peak, reported only when the model raised
  it, as for the processor's speech model.

**Still to build in Phase 2:** the second index and the switch (ADR-0028
steps 2 and 3), the rest of text to speech (below), then the phase
report, which needs the measurements from the Mac.

### 2026-12-13 — Built: the Speaker and one local voice (phase 2, part 14)

The first of the four parts of ADR-0029.

- A sixth kind, **Kokoro (ONNX Runtime)** (`local_models/kinds.py`,
  `KokoroOnnx`), and a third role chosen on AI models → Speaker (model,
  voice, speed), each with "Try it on a sample".
- `ai/speaker.py` reads a script; the model runs in its own program
  (`ai/kokoro_child.py`, started with the kind's Python), so its
  libraries are not loaded into FrameFound. `ai/synthetic_wav.py` writes
  and reads the mark in the WAV. A reading is a job in the local AI lane
  (`speak`), gated by the memory budget.
- The WAV goes to `<output folder>/Narration/` through the same writer as
  timelines (`nle/output.py`), which never replaces a file and falls back
  to the server's own folder when the share is away.
- The `spoken_audio` table is the record of every generated file.

- Kokoro was run here from the files on the kokoro-onnx project's GitHub
  release: a 6.7 second sentence in 1.7 seconds, about 0.4 GB at its
  peak, on a Linux build machine. **Not run on a Mac, and never through
  the AI models page with a real download:** Hugging Face cannot be
  reached from here, so the file layout of the ONNX build
  (`onnx/model*.onnx`, `voices/*.bin`), its pipeline tag and its licence
  field are from memory. Mac check 19 is where that is found out.
- **For the operator to decide before it installs:** the maker `hexgrad`
  (one person, not an organisation) and the converter `onnx-community`
  have to be on the lists. Kokoro's program turns words into sounds with
  eSpeak NG (through `phonemizer`), which is GPL-3.0: it is installed
  beside FrameFound in the program's own environment and run as a
  separate program, not built into FrameFound, and its licence does not
  reach the audio it helps make. Only the American and British voices are
  offered.
- A reading in a library's output folder may be catalogued by a scan as a
  sound file like any other; the catalogue does not yet show it as
  synthetic. That, and the mark on timelines and exports, is the next
  part.

**Still to build for text to speech:** timeline placement and the mark on
timelines, exports and the clip's page; the pronunciation list shared
with the glossary; cloud voices under a budget; the listening test.
Cloning only if a candidate passes the publisher rule.

### 2026-12-13 — Built: a reading under a rough cut, marked on the timeline (phase 2, part 18)

ADR-0029's "can be placed as an audio track on a rough-cut timeline" and
"marked on any timeline or export that includes it", for rough cuts.
`build_rough_cut` takes `narration`, a reading's name or id. The reading
is one mono clip on a third audio track from the first frame, named
"Synthetic voice: <file>", with a marker that says what made it and asks
for the platform's disclosure. The writer has no way to place a reading
without the name and the marker. Cut history keeps the reading's id
(migration 0045), a re-download carries it with the right path, the cut's
page shows a pill, and the export's audit record names it.

Describe, don't prescribe: the reading is not trimmed, stretched or
slid to fit the picture. The answer says how long each is.

**Checked here:** tests for the track, the name and marker, the sequence
length, the picture's tracks being unchanged, the path on a Mac and a PC
profile, re-download, the newest of a name, every refusal, the API field
and the tool's answer and audit record. Full suites as in the pull
request. Migration 0045 ran on the PostgreSQL in the build container.

**Not verified:** no editing program has opened one of these files. The
third track is written the way the first two are, but whether Premiere
and Resolve import a mono WAV clip with no declared sample rate cleanly
is Mac check 23.

**Still to build for text to speech:** a reading under selects and local
drafts; the mark on a clip's own page if a scan catalogues a reading;
cloud voices under a budget; the listening test. Cloning only if a
candidate passes the publisher rule.

### 2026-12-13 — Built: names said the way the glossary says (phase 2, part 17)

ADR-0029's pronunciation list, shared with the glossary. A glossary entry
may carry `say_as`, written on the library page as
`Ley = Lee | say: Lay`. Hearing is unchanged: the spelling primes
transcription and the heard-as spellings are replaced in what it writes.
Speaking is new: before the Speaker reads a script for a library, every
whole-word appearance of a name that has a `say_as` is replaced by it,
longer names first. The record keeps the script as written; the job's
result lists each replacement. The Speaker section shows the same list
before the script is sent. A "Try it on a sample" reading has no library
and is read as written.

**Checked here:** server tests for the line syntax both ways, merging,
refusals, the replacement rule, and a Speaker run whose engine received
the respelling while the record kept the script; web tests that a save
from the page keeps `say:` and that the preview follows the server's
rule. Full suites as in the pull request.

**Not verified:** nothing ran on the Mac, and no real voice has read a
respelling. Whether a respelling in plain letters is enough for Kokoro,
or whether it needs phonemes, is Mac check 22.

**Still to build for text to speech:** timeline placement and the mark
on timelines, exports and the clip's page; cloud voices under a budget;
the listening test. Cloning only if a candidate passes the publisher
rule.

### 2026-12-13 — Built: search can read a second index, with a way back (phase 2, part 16)

The third step of ADR-0028, for search and "more like this" only.

- `ai/search_space.py` decides which vectors search reads: the built-in
  model's (`frames.embedding`) or one complete second index's
  (`frame_vectors`). The choice is one stored setting, `search_index_id`,
  read at every search, so a switch takes effect at the next search in
  every process with no restart. `api/v1/search.py` asks it in two places:
  text search and "more like this".
- When the chosen index cannot answer, search reads the built-in vectors
  and the page says why. It never finds nothing because of a switch.
- The nearest-neighbour index is an expression index over one search
  index's rows (`(vector::vector(N))`, `WHERE search_index_id = ...`),
  because the column has no length of its own. It is built when a fill
  completes, without blocking writes. The query writes the same
  expression and puts the index's id into the statement as a literal, so
  PostgreSQL can see at planning time that the partial index applies.
- "Try it on a sample" runs one search against any index and returns the
  time to word it, the time to find the nearest, the rise in the server's
  peak memory, and the hits.
- `FRAMEFOUND_VISION_MODEL` is removed from `config.py` and `.env.example`.

**Checked on a real PostgreSQL 16 with pgvector 0.6 in the build
container** (not the Mac's PostgreSQL): migrations 0001 to 0044 run; the
fill's save path writes 4,000 vectors into the length-less column; the
expression index builds and is reported valid; the planner uses it for
the search query; switched search and "more like this" return the same
top five as a brute-force comparison. The suite itself still runs on
SQLite with a stand-in model.

**Three departures from the ADR, to be confirmed:**

1. *Tagging is not switched.* The ADR says "search and tagging read the
   new column". Tag thresholds, the room classifier's floor and the shot
   descriptions' confidence cut-offs were all measured on the built-in
   model's scores. A model trained differently (SigLIP 2 scores are much
   lower for the same match) would make them wrong without any error
   showing. So they stay on the built-in model, and moving each is its own
   piece of work with its own measurement.
2. *The built-in vectors are always kept up to date*, not only when "keep
   both" is chosen. That is what the unswitched features read, and it
   makes the way back instant. The cost is the built-in model's time per
   new file, as today.
3. *A switched search loads the index's model's words half into the
   server process*, as the built-in model's is today, outside the local
   AI lane: a search cannot wait in a queue. "Try it on a sample" measures
   what that costs before switching. A try of an index search is not
   reading is refused while local AI is paused or the model does not fit
   the budget in force.

**Not verified:** nothing ran on the Mac. No real search model has
answered a query here: the query side was a stand-in, so a real SigLIP 2
export's text half (its inputs, its padding) meeting real stored vectors
is Mac check 21. The page section was not looked at in a browser. The
container's pgvector is 0.6; the Mac's version decides whether the
iterative scan the existing search uses applies to the new index too.

**Still to build for the search model:** removing an index from the page;
a "switch by itself when complete" choice; moving tag suggestions, shot
descriptions and rooms to a second index, each with its own measurement,
if the comparison on real footage says it is worth it.

### 2026-12-13 — Built: a second search index, filled in the background (phase 2, part 15)

The second of the three steps of ADR-0028.

- Two tables: `search_indexes` (one row for one installed search model)
  and `frame_vectors` (one frame's vector in one index). The vector column
  has no fixed length, because a model's vectors are as long as that model
  makes them. `frames.embedding` is not touched.
- `ai/search_index.py` is the fill: batches of 64 frames in a fixed order,
  saved after each batch, so stopping loses at most one batch and going on
  repeats nothing. "Complete" is counted each time it is asked, never
  stored. The job kind is `search_fill`.
- The processing pipeline asks for a top-up after it embeds a file
  (`processing/tasks.py`), so the new model stays inside the local AI lane
  and its memory budget; the pipeline's own worker never loads it.
- A departure from the ADR's wording, to be confirmed: the ADR says "a new
  vector column and index for the model family". This is a table, not a
  column on `frames`, so that no model's vector length is fixed by a
  migration and nothing is added to the table search reads.

- Tested on SQLite with a stand-in model. **Not run on PostgreSQL:** a
  `vector` column with no length is allowed by pgvector, but migration
  `0044` and the first real fill are Mac check 20.
- **No nearest-neighbour index is built yet.** An index over a column with
  no fixed length has to be written to match the query that uses it, so it
  comes with that query in the next part. Until then nothing reads these
  rows, so nothing is slow.
- The speed of a real model on the Mac's GPU is unknown; the estimate is
  only as good as the comparison it comes from, which samples up to 1,000
  pictures.

Step 3, for search, is the entry of 2026-12-13 "search can read a second
index" above.

### 2026-12-11 — Built: December fixes, phase 1

Phase 1 of the December brief ("fix what broke in December") is built:
its bugs 1 to 10, timelines written to a file in place of the
conversation, `fields` on `find_shots`, and two new tools for Claude,
`scan` and `processing_status`. "Built" means written and tested, nothing
more: **nothing here has run on the Mac or against the share, and no
timeline it writes has been imported into Premiere.** The tests ran on
Linux, on SQLite, with files made by ffmpeg and a clock moved by hand.
How to use it: [mcp.md](mcp.md#which-tool-for-what) for Claude's side,
[mac.md](mac.md#new-footage-and-timelines) for the Mac. Decision:
ADR-0025 (how a capture time is placed). Migration **0037**, which only
adds columns. What can only be checked on the Mac, in the order to check
it: [testing/2026-12-11-december-fixes-mac-checks.md](testing/2026-12-11-december-fixes-mac-checks.md).

Not deployed. No service on the mini has been restarted and nothing has
been run on the live catalogue; both wait for the owner.

**What the owner can now do:**

- **Import a high-frame-rate clip at its real length.** A clip shot at
  59.94, 50 or 47.952 fps is written the way Premiere writes one itself:
  at the rate it is edited at (29.97, 25, 23.976), with only the file's
  own entry at the true rate. A ten-second piece of a 59.94 drone clip no
  longer arrives twenty seconds long. This is one rule in the timeline
  writer, so selects, rough cuts and drafts all follow it.
- **Out points that stop at the last real frame.** The number of frames a
  clip really holds is counted when it is read and kept where it agrees
  with the picture's own length, and no in or out point is written past
  it. A file with no trustworthy count (trimmed without re-encoding,
  fragmented, variable frame rate) is cut by its duration. Clips already in the catalogue get theirs from
  `framefound ops frame_counts`.
- **Selects that take the sentence being said.** `build_selects` takes the
  sentence being said at the time asked for, wherever in the sentence
  that time falls; on 10 December it took the sentence before on two
  clips. The answer gives the in and out it took. When two moments of one
  clip run into each other, the select keeps one marker for each, at its
  own time, with its own words.
- **Timelines on the share, not in the conversation.** `build_rough_cut`
  and `build_selects` write the `.xml` into the library's output folder
  (`_framefound` at the top of the library unless the library names
  another) and answer with where it is, on the server and on your
  computer, and a line for each select. That needs a token with **Allow
  export**; without it the file is kept in FrameFound's data folder on
  the server and nothing is written into the library. Nothing is
  overwritten: a name that is taken gets ` (2)`. In the tests the answer for 29 selects went
  from about 236,000 bytes to about 3,300.
- **Canon clips at the time they were shot.** A camera that writes its
  own clock's time, as the Canon does, is placed in the library's time
  zone (Libraries → the library → **Time zone and folders**), or in a
  folder's zone when a trip crossed one. The drone, which writes real UTC,
  is left alone. So the light of a shot, the order clips sort in and the
  date filters agree with the day. New files follow the rule once the
  library has its time zone; `framefound ops fix_capture_times` reports,
  then corrects, the files already there.
- **Dates the way you say them.** `captured_after="2026-12-10"` means that
  day in the library's time zone. A bare date is the start of that day
  for both bounds, so for the whole of the 10th pass `captured_after`
  2026-12-10 and `captured_before` 2026-12-11; the answer says so. When
  `find_shots` finds nothing it says which
  filter left nothing, how many shots there were before it, and what is
  there. `fields` chooses what comes back for each shot.
- **New footage arrives by itself.** Each library has **hot folders**,
  **To Sort** unless you change it. The scanner lists them every three
  minutes, so a file copied in from another computer is in the catalogue
  inside five minutes with nobody pressing **Scan now**. Claude can also
  ask for a scan of a library, or of one folder, with `scan`, once its
  token has **Allow starting scans** ticked and was made by an admin
  account. An admin can do the same from the chat panel, after a yes.
- **Sort a file before it is processed.** Moving a file out of To Sort
  while its proxy or transcript was still waiting used to break those
  jobs. The worker now looks through the library for the same file under
  the same name (same size, same first and last megabyte), takes the new
  path and carries on. A stage that had already given up on the file is
  queued again once it is found, so **Reprocess** is not needed.
- **See what is happening, and what is failing.** `processing_status`
  tells Claude what has arrived, what each file still waits for, what is
  queued, and what is wrong (under 2 KB for a folder of 150 files in the
  tests). A stage that fails five files in a row, or more than half of a
  batch of ten or more, puts an alert at the top of every page and a card
  on Processing, and says so in `overview`: the stage (and the library or
  kind of file, when only that part is failing), the counts, the error
  they share, and the fix where one is written down. The
  transcription failure that nobody saw in November would have shown
  this way.
- **Know which files are damaged.** An empty file, or one cut short by a
  copy that stopped, is catalogued as **damaged** with the reason, listed
  on Processing and in `processing_status`, and left alone by every later
  stage. A good copy over the same name is read again by itself.

**What was decided:**

- **How a capture time is placed (ADR-0025).** By the offset the file
  states, when it states one; else by what its camera is known to write
  (Canon its own clock, DJI and Apple real UTC; a library can name
  others); else as a wall clock in the folder's or the library's time
  zone. The time as the file wrote it, and the rule that placed it, are
  kept on every file, so a change can be explained and put back.
- **Hot folders are listed on a timer; they do not wait to be told.** A
  network share does not promise to report what another computer copied
  onto it. Why the 142 files of 10 December went unnoticed is not
  settled: a library's watcher is off unless it was switched on (only a
  library made by mounting a drive on the Storage page starts with it
  on), and whether macOS reports another computer's copy on this share
  has not been tested. Hot folders work either way.
- **A timeline goes to the library's own output folder.** The brief asked
  for "the project folder the profile maps to". A profile holds one folder
  for each library and knows nothing of projects, so the default is a
  folder in the library, and `output_path`, or the library's Output
  folder setting, names a project's folder when that is wanted.
- **Starting a scan is a permission of its own, and for admins.** It is
  off unless ticked when a token is made, an existing token does not gain
  it, and it works only for an admin's token, checked on every call. The
  chat panel has it when the signed-in account is an admin, and asks
  first.
- **Writing a timeline into a library needs `export`.** A token without
  **Allow export** writes nothing into a library; its timeline is kept in
  FrameFound's data folder. The library's own `read_only` setting is not
  consulted; the Libraries pill reads "originals read only".
- **A read-only account writes no file.** Its token gets the XML in the
  answer, as before.
- **Reports first.** The two new ops tools print what they would change
  and change nothing without `--apply`.
- **Counted in files, not attempts.** A stage is failing when its last
  five files all failed, or more than half of at least ten in 24 hours,
  and is clear again after five in a row succeed, unless the new files
  after them are mostly failing. A retry of a file that had already
  failed does not count towards "in a row".

**Also done:**

- The Processing page lists damaged files and failing stages; Libraries
  has the time zone, hot folders and output folder of each library;
  Security has the **Allow starting scans** box.
- `POST /libraries/{id}/scan` takes a `folder`, so a scan can read one
  folder and what is under it.
- Four settings for how often the hot folders are listed and how far a
  worker looks for a moved file ([mac.md](mac.md#new-footage-and-timelines),
  `.env.example`). The defaults need no change.
- Checks, on the final code, on Linux: ruff and mypy clean. The server
  suite on SQLite: 4,613 passed and 1 failed. The failure is an
  audio-level test
  (`test_transcription_qa.py::test_a_mic_and_its_safety_copy_do_not_clip`)
  that fails the same way on the commit before this work, on that
  machine's ffmpeg 6.1.1, so it is not from this change; it is still to
  be looked at. The web app's type check, its lint rules (ESLint run
  directly, not through `next lint`) and its 815 tests pass on the final
  commit. The production build passed when the pages were written and
  was not run again on the final commit.

**Needs the owner / not known yet:**

1. **Nothing has run on the Mac, against the share or in Premiere.** The
   three import fixtures (59.94 in 29.97, 50 in 25, 47.952 in 23.976)
   are to be imported by hand once, and a selects file of DJI_0059 from 4
   to 14 seconds should arrive ten seconds long.
2. **What the cameras really write is not known.** The rule for the
   Canon rests on two clips from one day. If the R8 turns out to state an
   offset of `+00:00`, its clips will not move until the library names it
   as a wall-clock camera; the report says so before anything is changed.
   The checks begin with `exiftool` on one clip from each camera.
3. **Migration 0037 runs on the real catalogue** at the mini's next
   `framefound update`. The test suite runs on SQLite, and the migration
   has its own test there (`tests/test_december_fixes_migration.py`,
   SQLite only): neither it nor the new queries have met the mini's
   PostgreSQL.
4. **Hand steps after the update**, one at a time
   ([mac.md](mac.md#updating) has each with what to look for):

   ```bash
   framefound update
   ```

   Then, in the web app, Libraries → GELCO → **Time zone and folders**:
   set the time zone to `America/New_York` and check that the hot folders
   box says **To Sort**. Then two reports, which change nothing:

   ```bash
   framefound ops frame_counts --library GELCO --limit 200
   ```
   ```bash
   framefound ops fix_capture_times --library GELCO --all > ~/gelco-capture-times-report.txt
   ```

5. **Two steps change the live catalogue, and wait for the owner's
   say-so:** the two commands again with `--apply`, the first without
   `--limit 200` and the second without the `> file` that would write
   over the report. After the capture times are corrected, positions
   lent to files with no GPS were matched by the old times and need
   matching again
   ([location.md](location.md#after-capture-times-are-corrected)); and
   every other library with a camera set to local time needs its own
   time zone and its own run.
6. **A new token for Claude**, made while signed in as an admin: Security
   → Panel tokens → **Claude (MCP connector)** with **Allow export**
   ticked, so that timelines land on the share, and **Allow starting
   scans** ticked if it should start scans. Revoke the old one.
7. **The page may say "Transcribing speech is failing" at once.** If the
   transcripts that failed before the PyAV fix of 2026-12-01 have not
   been queued again, the alert is true and stays until five in a row
   succeed. `framefound ops requeue_transcripts --library GELCO` reports,
   `--apply` queues; that is a backfill, so it waits for the owner too.
8. **Not measured.** How long a copy onto the real share takes to show
   (the five minutes is from the tests' clock), how long the frame counts
   and the capture-time report take over the share, and how long a worker
   takes to find a moved file there.
9. **Brief item 12 is not built and is in no phase.** Stereo music is
   still not written as two linked left and right tracks; the brief's
   order of work does not place it. It needs a place before it is
   forgotten.

**Next** (not built; one pull request each, in the brief's order):

- **Phase 2: speed and transcripts.** Reading each new file once, the
  MLX transcription provider (planned in full on 2026-12-12 as item 1,
  above: a choice of processor or graphics chip, a choice of model, and
  redoing a library's transcripts), a glossary with corrections, word
  timestamps, loudness, and hot-folder files worked on first.
- **Phase 3: quality.** Detections, log footage, questions for the
  Looker, the ranker, a tag vocabulary for each library (brief item 11),
  GPS course geofences, faces that learn from naming and merging
  (planned 2026-12-14, above) and speaker names.
- **Phase 4: local jobs.** The sort planner, quote digests and
  `find_quotes`, `render_cut`, captions and graphics, cut-history import,
  black detection, then `revise_cut`.

### 2026-11-14 — Built: local AI models, the Claude chat panel, bulk storage on the NAS

Every phase of the 2026-11-12 plan below is built, on the server and in the
web app. "Built" means written and tested, nothing more: **nothing has run
with a real model or on a Mac**, and the chat panel has not yet talked to
the real Claude API. Every model answer in the tests comes from a stand-in.
How to use it: [local-models.md](local-models.md) (one status line per
phase), [chat.md](chat.md), [storage.md](storage.md#bulk-storage-a-folder-per-kind),
and the AI models page in [mac.md](mac.md#local-ai-models). Decisions:
ADR-0023 (models and the software that runs them are managed from the UI)
and ADR-0024 (Compare measures agreement with decisions already made, not
quality). Migrations **0031–0036**.

The Mac install happened first in the end: FrameFound was installed on
the mini and the catalogue migrated on 2026-11-13, and that Mac is now
the production server. It runs the release before this work, so all of
it reaches the Mac with its first `framefound update` — which needs the
hand steps below.

**What the owner can now do:**

- **Keep everything bulky on the NAS (S1).** One folder holds proxies,
  slideshow videos, listing exports, basemaps, backup copies and the model
  library, each kind in its own subfolder and movable on its own. The new
  **Storage** page (and `framefound storage`) shows where each kind lives
  and whether its drive is connected, moves one kind at a time (copy,
  check, switch — never a delete), removes old copies only when asked, and
  can make missing proxies again. The database, thumbnails and frames stay
  on the Mac. `framefound install --store <folder>` sets the folder at
  install.
- **Ask Claude from any page (C1).** **Ask Claude** in the top bar opens a
  chat panel that runs the connector's tools on the server, as the person
  signed in, and knows the page, folder or selection on screen. Deciding
  tags, a paid review and a folder review wait for a yes; Stop hangs up at
  once; the monthly budget is checked before every request; pictures are
  on by default with a switch per conversation; the model is chosen on
  Security. Conversations are private to each account.
- **Manage models from the UI (L1).** Manage → **AI models**: check a model
  on Hugging Face before downloading it (publisher, what it was built from,
  licence, size, memory), download it into the library, give the **Looker**
  and **Editor** roles, Test it on a picture, and install, update or roll
  back the software that runs it. Also there: day and overnight memory
  budgets, the overnight window, Pause, Unload now, the three publisher
  lists (makers, converters, blocked), a Hugging Face token that is never
  shown, and recent activity. Two new services on the Mac — the model
  server and a lowest-priority local-AI worker — and `framefound doctor`
  checks them.
- **Compare models on your own footage (L2).** AI models › Compare
  models: a sample from finished cuts' shots, a folder or a listing; every
  model sees the same frozen pictures; each column shows its answers and
  how often they agree with tags already decided and shots already used —
  counts, never a grade. The owner records which model looks, or "none
  yet". Nothing a comparison says reaches the catalogue.
- **Have the local model look (L3).** **Review with AI** on a folder or a
  library (from Browse's new Folders view or Libraries) says what is left
  to look at and about how long, then Start now or Tonight; clips are made
  ready first and Cancel keeps what was looked at. A per-library switch
  looks at new footage as it arrives. A look gives tag suggestions
  (labelled "local model" on Tags), a caption and a 0–100 score, used by
  Browse, Search (a nudge of at most 10%, and an "AI caption" reason),
  listing culling, `find_shots` and a clip's new Shots list. Reviews show
  on Processing; Claude can start one from the panel, always asking first.
- **Colour (L4).** A **Look card** on every clip: the model's suggestion,
  your learned look and no change side by side; choose, adjust with eight
  sliders, and download a `.cube` LUT for Premiere (or a folder's as one
  zip) — [video-looks.md](video-looks.md). On a listing, **Ask the local
  model** proposes straightening, whether the sky is worth replacing, a
  caption and a file name; Apply uses only the ones ticked, and nothing
  leaves the building.
- **Draft rough cuts (L5).** A **Cuts** page lists every rough cut, one
  line per family of versions. Draft a cut from a brief and a folder, from
  clips ticked in Search, from a clip's page, from a folder in Browse, or
  by asking Claude in the chat panel; every shot is checked before the
  timeline is written. Versions sit side by side with Compare; Download for
  Premiere works for any computer; Ask Claude to review keeps Claude's
  better version beside the draft. A local draft marks its shots as used
  only once it is downloaded.
- **A second runtime (L6).** llama.cpp runs GGUF builds, installed from
  GitHub's checksummed release archive. The Check lists a repository's
  builds and suggests one; a model on llama.cpp is asked about once before
  it gets a role, until Compare has seen it.

**Also done:**
- The three faults from the first Mac install: Homebrew's rsync is
  installed beside macOS's older one, the `framefound` command is in place
  before the database starts, and every service starts with a UTF-8 locale
  (Postgres would not start without one). `doctor` gains `locale` and
  `rsync` lines; an update that git refuses names the edited files in the
  way and never discards them.
- `framefound update` backs up the catalogue first and stops if that
  fails (`--skip-backup` to skip it). A nightly backup whose copy to the
  NAS fails — a full or dropped share — is kept on the Mac and says so.
- `framefound ops shots backfill` with no `--library` does every library.
- Every page names itself in the browser tab. The viewer from Tags now
  opens on People, listings and slideshows too, and People opens a clip at
  the face.
- A folder review that never ended (its count passing its total, e.g.
  "20 of 8") is fixed. A clip with shots on record but no ready
  shot-analysis file is made ready like any other; if it never becomes
  ready, it is looked at shot by shot from the shots on record, never from
  one still. A review never asks the same model about an item twice, and
  its count never passes its total. The backfill run on the Mac on
  2026-11-13 writes the shot-analysis file before the shots, so it could
  not have caused this.
- A final QA pass across every page fixed what it found (CHANGELOG,
  Fixed 2026-11-14).
- Checks, on the final code: ruff and mypy clean; the server suite
  3,811 passed locally on SQLite (the one failure is the known
  Windows-only slideshow path test); web lint, type check, 747 tests and
  the production build pass. Not deployed.

**Needs the owner / not known yet:**

1. **Nothing has run with a real model or on a Mac.** Every model answer
   in the tests comes from a stand-in. How well the models tag, score,
   grade and cut this footage, and how long they take, is unknown until
   they run on the mini. Compare on Brookside is how to find
   out; the measured "which model looks" (or "none yet") is still to come.
2. **The chat panel has not yet had a conversation with the real Claude
   API.** The first one is the test.
3. **Migrations 0031–0036 run on the real catalogue** at the mini's first
   `framefound update`. Several queries (`cast(created_at, String)`, the
   `made_at` comparisons for listing proposals) have only run on SQLite,
   never on PostgreSQL.
4. **The mini's first update runs the old update code**, which does not
   back up and stops on the hand edit made during the install. Once, one
   command at a time ([mac.md](mac.md#updating) has the detail):

   ```bash
   framefound backup
   ```
   ```bash
   git -C ~/FrameFound/src stash
   ```
   ```bash
   framefound update
   ```

   If the update succeeded (it ends `FrameFound is running:`):

   ```bash
   git -C ~/FrameFound/src stash drop
   ```

   If it failed with `framefound: git failed (exit 1)` (the release never
   arrived), do not restart FrameFound or the Mac; put the edit back
   instead:

   ```bash
   git -C ~/FrameFound/src stash pop
   ```

   If it got further (it ends `framefound: uv failed` or with a message
   from the new release), do not `stash pop`: run `framefound update`
   again and drop the edit once it succeeds ([mac.md](mac.md#updating)).

   Later updates back up on their own (`--skip-backup` to skip). After it,
   set the bulk folder on the Storage page and move each kind that already
   has files, and add every NAS share to Login Items so libraries are not
   offline after a restart.
5. **44 publishers are blocked out of the box.** Read the list once on the
   AI models page. No model from a Chinese lab is suggested anywhere; the
   blocked list refuses them and anything built from them.
6. `/storage/proxies/rebuild` (Make the missing proxies again) may be slow
   on a large catalogue.
7. ~~`videotoolbox_proxy_args()` is left for the owner~~ — filled
   2026-11-14 (below): proxies are made on the media engine.
8. Backup-before-update has only been tested on Windows, never on a Mac.
9. Other API handlers still call the queue directly and can hold a request
   for about 5 s when the queue (Valkey) is down; production keeps it up.
   Tag answers and Re-learn no longer do.
10. Smaller unknowns, first seen on the mini: whether macOS runs the unpacked llama.cpp program; a
    `.cube` loaded in Premiere. A clip's Shots list shows the sampled frame
    nearest each shot until the server serves a shot's own still.

**Since, on the mini (2026-11-14):**

FrameFound #44 runs on the mini; `framefound doctor` is all ok on schema
0036 apart from the proxy encoder line, now fixed. Measured there:

- **The memory a Test reports is right.** Test said 9.2 GB for Gemma 4 12B
  and 5.7 GB for E4B; Activity Monitor showed the `python` process at
  9.08 GB and 5.58 GB. The figure is in GB and about 0.1 GB high, the safe
  side for a budget. E4B peaked at 6.6 GB in a comparison, so a longer
  question with pictures costs it about a gigabyte more than a Test; still
  inside the 8 GB daytime budget. The 12B still does not fit by day: the
  page goes by the larger of the estimate (10.1 GB) and the measured
  figure, so about 11 GB by day would give it a daytime slot.
- **The model answers only on this Mac.** `lsof` shows every FrameFound
  port on 127.0.0.1, the model server's 54806 included.

Fixed from the first real update and setup (one PR):

1. **The Premiere panel installs from a `.ccx`.** Creative Cloud refused a
   `.ccx` of the panel with error -4 because the manifest's `host` was a
   list; it is an object now (panel 0.4.1). `framefound panel` packages it
   into `~/FrameFound/premiere-panel/FrameFound-<version>.ccx`, and install
   and update make one for each new panel version and say to double-click
   it ([panels.md](panels.md#installing-the-premiere-panel)). Not yet
   re-checked: a UDT developer load of the changed manifest.
2. **The first update from before #44 skipped the chat panel's package.**
   The update that ran was the old release's, and it installed with the old
   list of extras before handing over, so `anthropic` was never installed
   (a second `framefound update` put it right). The new release's install
   now installs with its own list.
3. **Tailscale "not answering" with the app connected.** The app's binary
   chooses between being the app and the command line by looking for a
   terminal's variables, and the API, a launchd agent, has none: it is now
   asked with `TAILSCALE_BE_CLI=1`. Every failure is logged
   (`tailscale.app_failed`: exit code, stderr, timeout). Not yet seen on
   the mini; the Terminal output of `Tailscale status --json` was not in
   the report.
4. **NAS free space** read 2,035 GB free of 3,915 GB where `df` says 10 Ti
   of 20 Ti: `statvfs` on macOS has 32-bit block counts. Read with `statfs`
   now (`storage/space.py`), everywhere free space is read.
5. **"Old copies from the last move are still in ."** right after a move.
   Not reproduced (three moves in Chromium on the seeded catalogue showed
   the folder at every step); the sentence is no longer shown without a
   folder. If it happens again, the answer of `GET
   /api/v1/storage/kinds` at that moment says which side it is.
6. **Proxies on the media engine.** 3,074 waited at about 175 an hour on
   libx264. `h264_videotoolbox` on the media engine (`-allow_sw 0`),
   libx264 for a file the media engine refuses.

### 2026-11-12 — Planned: local AI models, a Claude chat panel, and bulk storage on the NAS

Plan only; nothing is built. Full design: [local-models.md](local-models.md).

**The goal:** open-weight models running on the mini at no per-use cost
that tag video and photographs, grade them (score each shot *and* suggest a
colour grade) and draft a rough cut — chosen and managed from the UI, with
new models and the software that runs them updated from the UI, no PR and
no console. Alongside: a chat panel with Claude in the web UI, and bulk
storage kept on the NAS.

**Decided 2026-11-12:**
- Grading means both scoring and colour.
- The local model drafts a cut; Claude is an optional second opinion under
  the existing budget.
- **No Chinese models.** Approved makers start as US organisations (Google,
  Ai2, NVIDIA, Apple); where the software that runs a model comes from is
  not restricted.
- Models are added from the UI from approved publishers.
- Gated downloads (Cosmos Reason 2) are a last resort.
- Overnight is **21:30–05:30**.
- A folder can be reviewed on request, for older footage.
- Photographs as well as video.
- Bulk storage goes on the NAS wherever it can: a `Framefound` folder on
  the Photos drive.
- A chat panel with Claude, shown pictures by default.

**The five candidates, checked 2026-11-12** (none has run on the mini):

| Model | Ready on the mini? | Role it is headed for |
|---|---|---|
| Gemma 4 E4B (Google) | Yes — MLX-VLM, about 6 GB | Looking: tags, scores, colour. Fits beside Adobe |
| Gemma 4 12B (Google) | Text yes; pictures patchy on MLX | Assembly (it reasons over the shot list as text) |
| Molmo2-O-7B (Ai2) | No Mac-ready build that avoids running repository code | Watch list |
| Nemotron 3 Nano Omni 30B (NVIDIA) | No MLX build; GGUF exists; about 17–18 GB | Overnight only, after the second runtime |
| Cosmos Reason 2 8B (NVIDIA) | No MLX build of the 8B; GGUF exists; gated | Back of the queue: gated, and built for robotics |

**How it is designed:**
- Models are shown the three stills FrameFound already keeps per shot (or a
  photograph's preview), plus the measured facts, so any picture-reading
  model can do the job.
- Two roles, one model each, assigned in the UI: a **Looker** (pictures →
  tags, caption, score, colour numbers) and an **Editor** (text → a cut).
- The programs that run models (**runtimes**: MLX-VLM first, llama.cpp
  second) are installed, updated and rolled back from the UI, in their own
  folders, so a new model never needs a FrameFound release.
- An **"AI models" page**: installed, add (with a preflight), test, compare
  side by side, remove, runtime versions.
- **Three publisher lists**, edited in the UI: *makers* (who trained it),
  *converters* (who packaged it for the Mac: mlx-community), and *blocked*
  (the main Chinese labs, pre-filled; it wins over the other two). A
  conversion must name a maker's model as its source.
- **Safety:** weights only, never code from a model's repository; every
  download pinned to a revision; loopback only; everything a model says is
  a suggestion (tags → review queue, cuts → drafts, colour → a proposal).
- **Adobe first:** a daytime memory budget (8 GB) and an overnight one
  (20 GB, 21:30–05:30); one model loaded at a time; its own lowest-priority
  lane.
- **Review with AI** on any folder or library: shows what has not been
  looked at, queues missing proxies and shot analysis first, estimates the
  time, and runs now (daytime model) or tonight (larger model).
- **Photographs:** the same tags, captions and scores; the score joins the
  existing culling suggestions; listing auto-edit gains a `local` mode
  (straightening, sky decision, caption, file name) with tone still from
  the learned look.
- **Chat panel:** Claude in the web UI with the connector's existing tools
  run on the server, aware of the folder or clip on screen, changes
  confirmed before they happen, under the existing monthly budget. It does
  not depend on the local models or the mini.
- **Storage in two classes:** fast on the Mac (database, thumbnails,
  frames, models in use) and bulk on the NAS (proxies, renders, exports,
  basemaps, the model library, backup copies), each kind movable on its own
  from a Storage page.

**Phases, in the order recommended** (each judged before the next):
- **S1** — NAS bulk store and Storage page. Best done before L0, so the
  migration puts files where they will live.
- **L0** — the Mac install running and the catalogue migrated. *Not started.*
- **C1** — chat panel with Claude. Independent; can be built at any time.
- **L1** — model manager, MLX-VLM runtime, Gemma 4 E4B and 12B added from
  the page. Done when a model added in the UI answers a Test button.
- **L2** — Compare, on a sample of Brookside shots: is any model good
  enough at looking? A measured yes or no.
- **L3** — looking: at ingest for new footage and photographs, and Review
  with AI on a folder for older material.
- **L4** — colour: a LUT for Premiere per clip; the `local` mode for
  listing photographs. Judged by eye against the learned look.
- **L5** — assembly: a local draft rough cut, and "Ask Claude to review"
  through the chat panel.
- **L6** — second runtime (llama.cpp), opening overnight Nemotron Omni;
  Cosmos Reason 2 only if a gap remains.

**Settled with the operator 2026-11-12** (nothing left open):
- The bulk store is a `Framefound` folder on the NAS's Photos drive
  (`/Volumes/Photos/Framefound` on the mini). The mini's own disk is
  assumed to have room; bulk still goes to the NAS.
- The chat panel shows Claude pictures by default, with a switch to turn
  them off.
- Memory budgets start at 8 GB by day and 20 GB overnight.

**If the mini is installed before S1 is built:** create `Framefound` on the
Photos drive and install with
`--proxies "/Volumes/Photos/Framefound/proxies"` — the same place S1 will
use, so nothing has to move later.

### 2026-11-11 — FrameFound installs on the Mac mini as a program

The 2012 Mac Pro's limits (no AVX, x264 and Whisper on Westmere cores) are
what hold FrameFound back, and the always-on Mac mini (Apple silicon, 32 GB)
already did FrameFound's heavy lifting by hand. Two things were built the
same day. First, workers on the mini against the VM — which worked on paper
but needed an SSH key, a tunnel, an NFS export, an autofs mount and a path
map, and was judged convoluted. Then the simpler answer, which is the plan
now: **FrameFound runs on the mini itself, natively, and the VM retires.**
Guide: [mac.md](mac.md); decision: ADR-0022. Google Drive as a storage
driver and local vision/LLM models for pre-assembly are separate items
after the move.

- **Native install** (`framefound/native`, `infrastructure/mac/install.sh`).
  Each compose service is a launchd agent in the login session: Postgres
  (Homebrew's, with pgvector, own cluster on a loopback port), Valkey (with
  a password), API, web, Caddy, scanner, scheduler, four worker lanes and an
  hourly backup check. Everything lives in `~/FrameFound`; no secret is
  ever in a plist. Heavy lanes run below Adobe in priority.
- **One command, `framefound`**: `install` (safe to re-run), `status`,
  `start/stop/restart`, `doctor`, `logs`, `update`, `backup`, `restore`,
  `proxies`, `migrate`, `ops <tool>`, `uninstall`.
- **Proxies have their own store.** `FRAMEFOUND_PROXY_DIR` — the NAS now, an
  external drive later with `framefound proxies move <folder>` (copies,
  checks, switches; never deletes). The store carries a marker: nothing is
  written without it, a missing store pauses proxies like a full disk,
  the player says "not connected" rather than "missing", and the scanner
  never catalogues inside a marked folder. `framefound proxies rebuild`
  remakes missing proxies and refuses to run with the store unplugged.
- **Migration in one command.** `framefound migrate --from user@host` copies
  derived files while the old server runs, stops its app, moves the
  catalogue, copies the delta, rewrites library roots (`/media/x` →
  `/Volumes/x`) and carries the secret key. It refuses before changing
  anything if a library has nowhere to go, the checkout is older than the
  old server, a catalogue is already here, or the proxy store is away.
  The old server is left intact (`docker compose up -d` undoes it).
- **Backups** in the same archive format as `manage.sh backup`, nightly,
  with an off-machine copy (`FRAMEFOUND_BACKUP_COPY_DIR`); `doctor` warns
  until that is set.
- **Also from today, kept:** `jobs.worker` (migration **0030**) and a
  Machines section on the processing page; the `exports` queue for the
  operator's own jobs (consumed by `worker-media` in both installs);
  `FRAMEFOUND_MODELS_DIR`; VideoToolbox detection and
  `FRAMEFOUND_ONNX_PROVIDER=coreml`, both opt-in, the second gated by
  `doctor --parity`; remote workers as an unpackaged option
  ([remote-workers.md](remote-workers.md)) — the Mac worker kit itself was
  removed.
- Checks: ruff and mypy clean; the suite passes locally. **Nothing has run
  on a Mac**: launchd, Homebrew's Postgres, the web build and the migration
  commands are exercised only through their argv lists. Expect the first
  install to turn something up. Not deployed; the VM is untouched.

**Needs the operator** (in order; all in [mac.md](mac.md)):
1. On the mini: Homebrew installed, NAS connected, `ssh
   framefound@192.168.1.193` working (`ssh-copy-id` once).
2. `git clone … ~/FrameFound/src`, then
   `bash ~/FrameFound/src/infrastructure/mac/install.sh --proxies "/Volumes/<share>/FrameFound Proxies"`.
3. `framefound doctor`, then `framefound migrate --from framefound@192.168.1.193`.
4. Point the Premiere panel, the Lightroom plugin and Claude's connector at
   the mini; set `FRAMEFOUND_BACKUP_COPY_DIR`; set the Mac never to sleep.
5. The steps that were waiting on a VM deploy now run here instead (the
   restored catalogue is brought from the VM's schema to head on first
   start, so the VM itself needs no further deploy):
   `framefound ops pair_proxies --apply`, then the shots backfill.
6. Optional: choose the proxy quality on the media engine
   (`videotoolbox_proxy_args` in `processing/ffmpeg.py`); try
   `framefound doctor --parity` for CoreML.
7. When satisfied, on the VM: `docker compose down`.

**Known gaps on the Mac:** no BRAW decoder (Linux build), the Security
page's Tailscale button and the drive-management page (Linux-only), public
HTTPS / Cloudflare Tunnel modes.

### 2026-11-10 — proxy pairing and selects brought up to date with shot intelligence

PR #41 (2026-11-06 entry below) merged with `main` after PR #42 landed
first. Both features are kept whole; where they meet:

- **Migrations:** shot intelligence keeps 0028; proxy pairing is now
  **0029** (`down_revision` 0028). A database at 0027 runs both on start.
- `get_scenes` uses the shared scene grouping from the selects work *and*
  lists each scene's shot windows.
- **Paired proxies stay out of shots too.** `find_shots` and
  `ops.shots backfill` apply `catalogued()`, so a Premiere proxy analysed
  before it was paired is never offered as a shot, and `--make-proxies`
  does not make a proxy of a proxy.
- `build_selects` takes the short ids the compact answers print, like every
  other tool.
- The connector lists 21 tools (both sides' additions; the docs table and
  `test_mcp`'s pinned list agree); the changelog keeps both entries, newest first.
- Checks: `mypy framefound` clean under SQLAlchemy 2.1.8 and 2.0.51; ruff
  check and format clean; local suite 1190 passed (the one failure is the
  known Windows-only slideshow path test); VM gate 1185 passed, 13 skipped.
  Not deployed.

**Needs the operator** (in order): deploy (migrations 0028 and 0029 run on
start); then the shot-intelligence steps (2026-11-09) and the proxy-pairing
steps (2026-11-06) below — run `pair_proxies --apply` *before* the shots
backfill, so the backfill never spends a night on proxies.

### 2026-11-09 — shot intelligence for editing (motion, light, shot type, cheaper looking)

Asked for after the Brookside Quick 30 for GELCO, cut through the connector
on 11-09: most of its time and tokens went on work FrameFound should do once
at ingest — optical-flow scripts on the Mac to score drone clips for shake
(twice, when Rev 1 was not smooth enough), a jq-trimmed 100-item
`find_media`, a dozen `view_media` calls and hand-made ffmpeg contact sheets,
and telling an orbit from a push-in or ordering by time of day by eye.
**Design rule: describe the footage, never prescribe a style.**

- **Motion per shot**, from the proxy only, on the `frames` queue after the
  proxy (`analyze_motion`): 24-block phase correlation and an affine fit in
  numpy (no OpenCV), camera and subject motion separately, a 10 Hz motion
  track as a derivative, and **windows** — move, direction, speed, subject
  energy, and smoothness *per playback speed* (25–800%), with the timeline
  length and a duplicate-frames flag computed per query from the source and
  sequence frame rates. Stills at each window's start, middle and end.
- **Light and shot descriptors**: NOAA sun position from GPS and capture
  time (a clip without GPS borrows its folder's photographs' position; the
  Brookside drone clips have none), the measured look (overcast or direct,
  warmth), framing and golf-construction subjects from CLIP against a
  vocabulary kept as data. Not tags; nothing enters the review queue.
- **Cheaper looking**: `find_media`, `search_media` and the new `find_shots`
  answer in compact lines (20 shots in under 2 KB), short ids everywhere;
  `contact_sheet` puts up to 24 moments, or start/middle/end strips, in one
  image; `get_scenes` lists each scene's windows.
- **Variety**: `build_rough_cut` records every cut; `recent_cuts` summarises
  the last ones (shot count, average length, speed, move, light and subject
  mix); `find_shots` flags or skips windows already used;
  `ops.shots import-cut` brings in a timeline cut before history existed.
- Migration 0028 (`shot_windows`, `cuts`, `cut_pieces`).
  `python -m framefound.ops.shots backfill | describe | import-cut | inspect`.
- **The Brookside check passes, on the real clips.** Decoded once from the 4K
  originals on the VM (read-only, nothing deployed): at 50% every window
  Rev 1 used and DJ found not smooth enough scores below every window Rev 2
  kept — 0495 0.40 and 0598 0.58 against 0.72–0.93 (on just the pieces'
  own seconds, 0.62–0.66 against 0.82–0.95). What separates them is shake in
  the band that slowed down lands where the eye sees it: 0.00010–0.00011 of
  a frame width against 0.00004–0.00007, a fifth of a pixel at 1080p. The
  ordering is the raw measurement's; only the scale that maps it to 0–1 was
  set from these ten clips. An exact sub-pixel pan scores ≥ 0.99 at every
  speed tested, so it is not estimator bias on the faster clips. And
  "smooth golden-hour orbits that hold 6 s at 50%" finds 0619 (the clubhouse)
  and 0633 (the sunset) — Rev 2's two golden orbits.
- **What real footage corrected.** Synthetic tests alone had the shake scale
  ten times too lenient; a slow "roll" term measured perspective and yaw in
  forward flights, not the horizon (DJI gimbals hold it), so roll now counts
  only as shake; hesitation ignores steady speed ramps; subject energy no
  longer reads a forward flight's perspective as a busy subject; measured
  warmth is not a golden-hour signal (Brookside's golden clips measured
  cooler than its 11° ones — autumn leaves); Brookside is on Cape Cod
  (41.73 N, 70.59 W, from 219 located photos), not where a guess put it.
- Throughput ([benchmarks.md](benchmarks.md)): 1.3–1.5× real time from 1080p
  proxies on two Westmere cores; making GELCO's proxies from 4K is the long
  pole (an overnight job per course).
- Server suite: 1146 passed locally; the four failures are the known
  Windows/local ones (`test_compare`, `test_training_pairs`, the slideshow
  path test, and one transcription test that only runs with the bundled
  ffmpeg build) — none in code this change touches. Not deployed; GELCO has
  no shot windows until the steps below run.

- GitHub CI (2026-11-10, PR #42) was red on `main` too, from two causes
  this branch now fixes. **backend**: 11 mypy errors only under the
  SQLAlchemy 2.1 / newer redis that CI resolves; the VM's pinned image
  passed, so the gate missed them. Fixed to pass on both: explicit
  `is not None` narrowing on rows the query already filters, and
  `[no-untyped-call, unused-ignore]` on the four `aioredis.from_url` calls.
  **docker-build (web)**: Trivy blocked Next.js 15.5.22 (three critical
  remote-code-execution advisories), now 15.5.29; and it read the Google
  Drive card's placeholder (`{ "type": "service_account", … }`) as a leaked
  key, now reworded. Lint, typecheck and build pass locally. Codex's review
  found two real gaps, both fixed with tests: the bulk tag tools refused the
  short ids the compact answers print, and `contact_sheet` could read a
  dated clip name as the shot's time range. The last red test,
  `test_compare` (also `test_training_pairs`), was unstable ranking of tied
  greys in `compare.descriptor`; the fix already sat on the unmerged
  Premiere proxy-pairing branch (96156f7) and is copied here hunk for hunk,
  with the CI fixes above matched to that branch's byte for byte, so the
  fixes the two PRs share merge cleanly in either order.

**Needs the operator** (in order): deploy (migration 0028 runs on start);
proxies and analysis for Brookside, then Conestoga —
`docker compose exec worker-media python -m framefound.ops.shots backfill
--library GELCO --folder "Brookside Country Club" --make-proxies`; import
the Brookside cut — `docker compose exec api python -m framefound.ops.shots
import-cut "/media/gelco/Brookside Country Club/2026/Premiere/Brookside
Quick 30 - Finished Work - Rev 2.xml" --library GELCO`; then from Claude
Desktop, the two queries and `recent_cuts` on GELCO.

### 2026-11-06 — Premiere proxies paired; selects to Premiere

Asked for: stop cataloguing Premiere's proxies as footage, and hand Premiere
editable selects from a search — never a rendered video. ADR-0021.

- **Proxies are paired, not catalogued.** `Proxies/<stem>_Proxy.<ext>` beside
  an online original (a per-library `proxy_pattern`, any case, any video
  extension) keeps its row with `proxy_of_id` and leaves search, Browse,
  tagging, the review queues, People, Places and every processing sweep. A
  proxy with no original stays an asset and is released again if its original
  goes. Scans pair as they go and a rescan changes nothing. Frame sampling and
  scene detection decode the paired proxy instead of the 4K original when
  FrameFound has no proxy of its own. Migration 0029 (written as 0028;
  renumbered when shot intelligence took 0028 on main first).
- **Existing rows** (33 in GELCO, one tag suggestion among them): `python -m
  framefound.ops.pair_proxies` reports per library with sample pairs and
  their wrong proxy dates; `--apply` links them in one transaction. Tag
  decisions follow the footage to the original. Nothing is deleted.
- **Selects.** One FCP7 XML: a bin of the clips with a marker at each moment
  (the sentence said, `tag: …`, `visual: <query>`), and a `<title> selects`
  sequence of the moments with 1 s handles clamped to the clip. Whole
  sentences up to 20 s for speech, the detected shot up to 8 s for pictures
  (±3 s without scene data), 4 s for a photo; overlaps merge; search or
  shooting order; named `<Course> <date> – <reason>`. Built on `fcp7.py`
  (now a `<project>` with a bin and sequence sharing file ids). MCP
  `build_selects`, *Send to Premiere* on the search page (tick rows, pick
  the computer's profile), `POST /panel/export/selects`. The web bin export
  takes a profile too.
- **Not confirmed: subclips.** No way to check Premiere's FCP7 subclip import
  from here; markers plus the string-out ship, and
  `fixtures/premiere/subclip-probe.xml` answers it in one import.
- **Part 0:** the VM was already on `main` (1f9e721) and its MCP server lists
  all 17 tools; the Mac mini's Claude client was holding a tool list from
  before the 2026-11-06 00:50 UTC rebuild. `manage.sh update` pulls
  registry images this VM does not use, so it is not the update path here.
- Seen in the browser on the seeded catalogue: ticked a photo and a drone
  clip, Send to Premiere produced `golf course selects.xml` at `Y:\` paths with
  the tag on each marker; the bar wraps at 375 px. Migration 0028 (now 0029) up, down,
  up on SQLite. Golden XML for a 29.97 interview with 23.976 drone, clamped
  handles and a merge, at Windows and Mac paths.
- **Needs the operator:** a Mac mini path profile for GELCO (none exists;
  Libraries → GELCO → path profiles), the backfill, and the import in
  Premiere.

### 2026-11-05 (night) — bulk tag review

Asked for: a way to review tag suggestions in bulk.

- **The Tags page answers many at once**, the way face review already did:
  the queue is strongest first, so **↑ down to here** draws the line,
  **shift-click** takes a range, **Select all** takes the queue; a bar pinned
  to the foot of the screen answers the selection — **Yes**, **No**, or
  **Yes to these, no to the other N** — and **Y / N / Esc** work from the
  keyboard. The whole queue is listed (up to 200), not the first sixty.
- **One request, one re-learn.** `POST /tags/{id}/decide` takes lists to
  accept and reject. Answering tile by tile queued a re-learn per answer —
  and since this evening a re-learn scores the whole library, so a sixty-tile
  queue was sixty library passes. Only suggestions still waiting change;
  anything answered elsewhere in the meantime, or tagged by hand, is left
  alone and reported as skipped.
- **Claude can too:** `decide_tags` on the MCP connector records many answers
  on one tag ("yes to all of these except the third") with the same rules.
- Reviewed adversarially (three reviewers, three skeptics a finding): four
  confirmed, all fixed. The "still waiting" check and the write are one
  conditional `UPDATE` (reading first let an answer made at the same moment
  elsewhere be overturned); a single Yes no longer wipes a bulk selection
  being built; shift-click anchors on a file, not a position that shifts as
  tiles leave; a slow answer cannot land on the next tag opened; Esc that
  closes the Manage menu no longer clears the selection.
- Seen in the browser on the seeded catalogue: down-to-here then **Y**
  confirmed four and they left the queue; shift-click then **N** rejected a
  range of three; a single Yes kept a three-tile selection; nothing wider
  than 375 px. Server suite green (1088; VM gate on lint, types and the tag
  and MCP suites). Docs: [tagging.md](tagging.md) "Answer them in bulk",
  [mcp.md](mcp.md).

### 2026-11-05 (evening) — QA, security and UI review; video for Cowork; every talking clip transcribed

Asked for: a QA, security and UI review; faster, better search for client
photos and video; tags that say what is in a picture; MCP good enough for
Claude Cowork to find footage and make videos from it; every video with
talking transcribed and linked to its video; and the whole thing natural
from both the Windows PC and the Mac Mini.

**How it was done.** Four read-only reviews (security; search and tagging;
transcription; Windows/Mac), each finding re-read in the code before
anything changed; the fixes; then an adversarial review of the whole diff —
seven reviewers, every finding put to three skeptics told to refute it (26
of 31 survived, most of them defects in *this* change, all now fixed and
re-reviewed). A UI pass in the browser on the seeded catalogue at 1280 and
375 px. Server suite 1074 green locally (bar the three Windows-only path
tests); the search SQL, both new migrations and their downgrades run on a
throwaway PostgreSQL 16 + pgvector on the VM.

**Search — finding the shot for a client**
- **One ranked list.** Tag, picture, speech and name hits are fused (the
  RRF code existed and nothing called it) into *Best matches*, each with why
  it matched, the moment to open at and, for video, the matched frame
  rather than the poster. A clip matched by tag *and* picture *and* speech
  now outranks one that tops a single list.
- **Natural sentences work.** "someone saying starting bid" ANDed every
  word and found nothing; an any-word pass now tops up, ranked. Transcript
  hits were ordered by *timestamp*, not relevance — now `ts_rank_cd`.
  "drone shot of a white farmhouse" finds the tag *farmhouse* (tags inside
  the query, on word boundaries).
- **One long clip no longer fills the page:** one row per asset at its best
  frame, before the limit. A **Photos / Video / Audio** filter, offline files
  excluded everywhere, and pgvector's iterative scan so a filtered visual
  search is not starved. Trigram indexes for file-name search (migration
  0026), the query embedding cached, and "visual search failed" no longer
  shown as "still indexing".

**Tagging**
- **New media is scored on arrival** against every learned tag (it only
  happened when someone pressed Re-learn), plus a nightly re-learn of every
  tag (02:40).
- A tag with ≥5 confirmed examples can reach the top 10% of the library,
  not only the top 1%; **one rejection no longer locks a tag** (a candidate
  is vetoed only if its nearest judged neighbour is a rejection); videos are
  judged on their three best frames, not the mean of 240; a tag's words are
  read through real-estate, drone and farm-auction phrasings.
- The review queue is bounded: at most 60 unanswered suggestions per tag
  from a library pass, 120 counting arrivals. The learner's guesses no
  longer take a picture out of the Claude reviewer's pool.

**Transcription — every talking clip, linked to it**
- **One bad night used up a file's every turn**: each Celery retry wrote a
  failed row, and three rows was the give-up count. Now counted per queueing.
- **Every audio track is heard** — lav mics on stream 2+ were never
  transcribed; tracks are mixed (with a limiter) before Whisper.
- **Real speech is kept**: a cue is dropped as invented only when it is
  *both* doubtful and probably silent (an auctioneer over a generator was
  being thrown away), a bid chant is no longer dropped as a "loop", and the
  phrases Whisper invents over music ("thank you for watching") are.
- **Every clip says where it stands:** speech, no speech, queued, failed,
  or off — on the asset page and in the API. "No speech" is now recorded, so
  a re-run that hears nothing clears old words. Clips the old code heard
  nothing in are marked (migration 0027) and given one more listen by the
  sweep. **SRT and VTT downloads** beside each transcript; **Reprocess**
  re-transcribes; long runs are no longer redelivered every hour (Redis
  visibility timeout 12 h); a file that kills the worker stops after three
  deaths; the clip being transcribed is not queued again.

**MCP — Claude Cowork making videos** ([mcp.md](mcp.md), "Making a video")
- Five new tools: `path_profiles`, `get_media_files` (the original's path
  *on this computer* plus a signed 1080p proxy), `get_transcript` (every
  timed cue), `get_scenes` (shot ranges with pictures), and
  `build_rough_cut` — an FCP7 XML **sequence** Premiere and Resolve open as
  a timeline, linked to the originals through that computer's profile,
  frame-accurate over long pieces. `view_media` can look at a frame by time;
  `search_media` takes `media_type` and `profile`.
- The Claude Desktop config in the docs did not connect on either OS
  (`mcp-remote` refuses plain http; Windows splits the header). Fixed, with
  both config file locations and the Mac `npx` path note.

**Windows and Mac**
- Lightroom and Premiere pick **this computer's** profile on first run (the
  Mac was handed the PC's `Y:\` paths and reported every file unreachable);
  the Premiere picker labels each profile's OS; Lightroom's "can't open"
  advice is Mac-specific on a Mac; a Mac `install-dev.sh` for the panel.
- A profile's path must fit its platform (`/Volumes/…` for a Mac); an old
  mismatched row still loads, flagged, instead of breaking the editor.

**Security** (each with a test)
- **High: the public-access switch did nothing for Cloudflare Tunnel
  visitors** — Caddy rewrote their address to the tunnel container's, so
  they were "LAN". Tunnel traffic now enters on its own Caddy port, marked;
  **point the tunnel at `http://caddy:8081`** ([remote-access.md](remote-access.md)).
- Password hashing moved off the event loop (a sign-in flood froze the API);
  email-rotation spraying is limited per address, except where an address
  is shared; a sky upload could be stored as HTML and run as an admin
  (images only now, served inert, and a CSP on `/api/*`); a 170-megapixel
  mask could OOM the API; frame grabs are capped per video and by free
  space; a disabled user's panel tokens stopped working; read-only tokens
  cannot write; only admins start a paid Claude review over MCP; the Google
  key no longer reaches the logs.

**UI, seen in the browser:** best matches with reason chips and timecodes,
the media filter carried in the URL (Back included), transcript states and
SRT/VTT links on the asset page, nothing wider than 375 px. Not reachable
locally: real visual search, real transcription, the Premiere and Lightroom
clients — those need the VM and the workstations.

**Needs the operator**
1. Deploy (`git pull && docker compose up -d --build`; migrations 0026 and
   0027 run on start).
2. If the Cloudflare Tunnel is used: point its public hostname at
   `http://caddy:8081`.
3. Add a **Mac Mini** path profile for each library (`/Volumes/<share>`),
   then reload the Lightroom plugin and the Premiere panel on the Mac
   (`bash apps/panel-premiere/install-dev.sh`).
4. In Claude Desktop on each computer, the config from mcp.md, then ask
   Cowork for a rough cut.
5. Once deployed, check that search uses its indexes on the real catalogue
   (read-only; look for `Bitmap Index Scan on ix_transcript_segments_text_fts`
   or similar and `ix_assets_filename_trgm` rather than `Seq Scan`):

   ```bash
   cd ~/framefound && docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
   EXPLAIN ANALYZE SELECT id FROM transcript_segments
    WHERE to_tsvector('english', text) @@ websearch_to_tsquery('english', 'starting bid')
    ORDER BY ts_rank_cd(to_tsvector('english', text), websearch_to_tsquery('english', 'starting bid')) DESC
    LIMIT 40;
   EXPLAIN ANALYZE SELECT id FROM assets WHERE filename ILIKE '%DJI_04%' LIMIT 40;
   SQL
   ```

### 2026-11-05 — Claude as a client (MCP), tag review under a budget, Tailscale in one button, Security page rework, Showcase by date

Asked for three things: an MCP so Claude can call in and ask for media by
tag; Claude reviewing media and proposing tags so the tagging model keeps
learning — through the connector and through the Anthropic API with a hard
ceiling; and FrameFound reachable over Tailscale from outside the office.

**What shipped** (ADR-0020, [docs/mcp.md](mcp.md)):

- **The connector**, inside the API at `/api/mcp` — one more surface on the
  one image, behind the same Caddy route, public-access gate and tailnet as
  the web UI. Eleven tools: `overview`, `list_tags`, `find_media` (tags
  all/any, type, library, capture dates), `search_media` (the same hybrid
  search the browser runs: tags, visual, transcripts, names, merged and
  ranked), `get_media`, `view_media` (the thumbnail itself, so Claude can
  look), `review_queue`, `propose_tags`, `decide_tag`, `api_review_status`,
  `start_api_review`. Every result carries a signed preview link built from
  the address the caller used, valid twelve hours.
- **Authentication is the panel token**, now with a *Claude (MCP connector)*
  host and a `tag` scope. The scope promise grew by exactly one catalogue
  write — suggestions and relayed decisions — and the test that guards the
  vocabulary says so in words. A read-only account's token cannot tag. The
  SDK's OAuth was not used: FrameFound already has a credential that is
  listed and revoked on the Security page.
- **Claude's tags are suggestions.** `propose_tags` writes `suggested` rows
  marked `origin = "mcp"`; the learner's are `"clip"`, the API reviewer's
  `"claude"`; the Tags page shows which. They become examples only on the
  operator's yes — on the page, or in chat via `decide_tag`, which re-runs
  the learner.
- **The API reviewer**: "Review with Claude" on Tags, `start_api_review`
  from the connector, or a nightly sweep (off by default) send the thumbnail
  FrameFound already made — nothing is read from an original — for pictures
  with a thumbnail and no tag or suggestion of any kind, newest first. The
  tool is offered with a strict schema, not forced (current models 400 on a
  forced `tool_choice`), the rules and vocabulary are cache-marked, and the
  answer passes `tag_review.admit()` — the operator's decision point, with
  conservative defaults (50% for a vocabulary match, 75% for a new word,
  three words, six per picture).
- **One ledger, one cap.** `ai_usage` records every call FrameFound makes to
  the Claude API with the token counts the API reported — reviewer,
  auto-edit, naming — priced from a dated table (now in `ai/spend.py`; the
  bake-off tool imports it, so its dollars and the Security page's agree).
  The **monthly budget** on the Security page (default $5) is checked before
  each call and a run that would cross it stops and says so; auto-edit got
  the same check. Zero pauses everything without removing the key. The
  reviewer defaults to Haiku 5.5: about $0.0004 a picture, so the default
  budget covers roughly ten thousand.
- **Tailscale.** The code already detected tailnet arrivals and shipped a
  sidecar; what was missing was the recipe and the connector's address. The
  Security card now shows `…/api/mcp` once the tailnet address is learned,
  and [remote-access.md](remote-access.md) has the three routes: Tailscale in
  the VM (recommended; `tailscale serve` for a real certificate), the
  Proxmox host as a subnet router (also reaches the NAS and the Proxmox
  console; the app then sees a LAN address rather than a tailnet one), or
  the sidecar with `COMPOSE_PROFILES=tailnet`.

**Measured:** 47 new tests — the connector is exercised by a real MCP client
over the real streamable-HTTP transport, in process, against the same SQLite
app the API tests use (gate, scopes, every tool, the signed link opening
without a session); the reviewer against a mocked API (request shape, answer
cleaning, admission, a run that writes suggestions and the ledger, the cap
stopping the second call, an account error stopping the run); the ledger's
arithmetic. The local suite is green bar the three Windows-only path tests.

**Also in this push** (asked the same day):

- **Tailscale is installed on the VM** (1.104.5, `--hostname framefound`,
  `--operator=framefound`), and the Security page signs it in with **one
  button**. The api container mounts the host's `/var/run/tailscale`
  read-only and talks to tailscaled's local API (`ddns/tailscale_local.py`):
  status, addresses, and "give me a sign-in link". The button opens
  Tailscale's sign-in page; the card turns green with the bookmarkable
  addresses (`http://framefound:8080`, the full `.ts.net` one, and the MCP
  address) once the server joins. Nothing in it can take the host *off* the
  tailnet. A refusal names the fix (`tailscale set --operator=…`).
- **The Security page, reworked for the owner rather than a sysadmin**: a
  checkup at the top — one sentence per thing (outside access, internet
  exposure, two-factor, devices and tokens, Claude spend), green or amber,
  each with the button that fixes it — then a sticky jump bar to four
  sections: *Access from away*, *Signing in*, *Devices & tokens*,
  *Connected services*. Two-factor setup shows a **QR code** (and an
  "open in the app" link on a phone) instead of a 32-character key; device
  rows read "Chrome on Windows" instead of a user-agent string; the own-domain
  and Cloudflare modes moved under *Advanced*, the kill switch did not.
  `qrcode-generator` (MIT, no dependencies) is the web app's first runtime
  dependency beyond Next and React.
- **Showcase by capture date**: *Taken between* two dates (whole days,
  inclusive; quick picks for last 30 days, this/last month, this/last year).
  Photographs and video frames outside the window are never ranked, the
  place list narrows to the courses actually shot in it, and an empty window
  says so. Undated photographs are left out once a window is set.

**Needs the operator:**

1. Press **Sign in to Tailscale** on the Security page and sign in (the
   server cannot sign itself into your account). Then install Tailscale on
   the phone/laptop with the same account. Optional: MagicDNS + HTTPS
   certificates in the admin console and `sudo tailscale serve --bg 8080`.
2. Rebuild `~/citest`'s `ff-dev` image with the `mcp` extra, or the gate
   needs the `pip install --user mcp` step (the connector tests skip without).
3. On Security: the monthly budget; a *Claude (MCP connector)* token; paste
   the printed `claude mcp add` command on the laptop.

**Not done, by design:** claude.ai's browser connector needs a public URL and
OAuth — a possible later step as Tailscale Funnel plus an OAuth layer over
panel tokens. Video is reviewed from its poster frame only. The admission
policy is a function to edit, not a setting on a page, until a second
library shows what the knobs should be.

### 2026-10-15 — UI sweep, by eye this time

Yesterday's web findings came from reading code. This pass ran the app
locally — the API on SQLite, Next's dev server proxying it, a seeded
catalogue of three libraries, 66 generated assets, faces, tags and two
listings (`infrastructure/scripts/seed_dev.py`; the recipe is in
CONTRIBUTING.md) — and walked every page at 1280 px and at 375 px in the
desktop app's browser pane, clicking the flows that write: a slider in the
editor (preview renders), Add photos, the Showcase search (the "no visual
search on this server" card), the tag review round, the Manage menu.

What it found and fixed:
- **Listing detail on a phone was unusable**: the 250 px sticky rail sat
  beside a grid crushed to one 130 px column, labels and buttons cut off.
  The rail now drops below the photographs under 900 px (classes instead
  of inline styles). Gallery order was drag-only, so impossible on a phone:
  each photo has **← →** buttons (always on touch, on hover or keyboard
  focus otherwise) that reorder through the same call as a drag.
- Between about 900 and 1100 px the signed-in address wrapped onto three
  lines beside a nav that had already scrolled *Listings* and *Showcase*
  out of sight; the address is hidden at that width and the phone nav
  fades at its right edge to say it scrolls.
- The alert banner's paragraph took a third of a phone's screen on every
  page; on phones only the title and *Details →* show.
- On touch, the face-review "down to here" control covered the match
  percentage; it now sits under the tile, and the "shift-click for a
  range" hint is hidden where there is no shift.
- "1 groups waiting for a name"; a thumbnail's date wrapping mid-value;
  Showcase's number fields could not be cleared (a cleared field now sends
  the default).

Seen and left: the nav row on a phone still scrolls rather than wraps
(wrapping costs a third row); the Edit/Remove/←/→ row is tight at 375 px;
the Libraries page prints a long root path as one unbroken line; Processing
and System on a machine without a queue say "queue unreachable" per card,
which is correct and loud. Not reachable locally: Showcase results, the
AI edit run, Drive, remote-access modes — those need the real server.

One thing worth knowing about the sweep itself: the pane was hidden while
it ran, which freezes CSS animations, so every grid rendered at opacity 0
(the tiles' `rise` animation never reached its end). Not an app bug — a
visible window finishes it in 0.4 s — but it is why the screenshots were
taken with animations disabled.

## Where things stand — 2026-10-14 (system review: performance, web, panels)

Asked for: a systematic look at performance, the web UI and both Adobe
clients. Done as four parallel code reviews (server performance, web UI/UX,
the two panels against their API, and the twelve items the September review
left open), each finding re-read in the code before anything changed, and set
against what production actually did — the database's own statistics, the
API and scanner logs, and timings taken inside the running containers.

**What production said first.**
- **All three shares were unreachable for about fifteen hours on 10-13**
  (06:26 to about 22:00). Every scan in that window failed as *unmounted* and
  nothing was flagged missing: September's guard worked. Nobody was told,
  which is the push-alert item below, now with a second outage behind it.
- **The API froze for 59 seconds on 10-12.** `/system/alerts`, which every
  page polls, read the CIFS mountpoints with `os.scandir` on the event loop;
  one hung share held every request (`api.event_loop_blocked` in the log).
- **The scanner's five-minute maintenance pass was the database's largest
  consumer**: 187 million index probes each on `frames` and `derivatives`
  and 39,000 full scans of `assets` in ten weeks, for a race that the sweep's
  own one-hour grace period already keeps away. Face clustering was queued
  268 times a day for the same 828 loose faces that never cluster.
- **A Celery task's setup costs 0.09 s, not the "~3 s" the code claimed**
  (measured in the worker container: engine 1 ms after the first, first
  connection 85 ms). The "persistent worker loop" refactor the comment
  argued for is not worth its risk; the dead batch task it justified is gone.
- **Thirty days of traffic: 50 thumbnails and 44 frame grabs.** The operator
  used the system for the GELCO batches and little else; the web findings
  below matter for the next session more than for load.
- The Docker build cache is back to **54.6 GB reclaimable** (26.6 at the
  last review).

### What the review fixed

Every fix below has a test in `tests/test_review_2026_10.py` (24 of them)
or an existing suite; each fails against the code as it was.

**Server — performance**
- `/system/alerts` and `/system/health` probe the shares in worker threads,
  in parallel, with a 10 s timeout and a 30 s cache; a share that does not
  answer is reported as unreachable rather than waited for.
- The photo editor decodes and colour-manages a photograph **once per
  editing session** (a per-asset cache of the 1600 px base), and the JPEG
  decoder is asked for a quarter of the pixels; every slider notch used to
  re-read the 45 MP original from the share and run the ICC transform at
  full size. `_original_path`'s stat moved off the event loop.
- Showcase: the face-count and thumbnail lookups were `IN (<every id>)`
  lists of 21,000 parameters — asyncpg refuses more than 32,767, so Showcase
  would have stopped working outright in about fifteen months. Joined on
  the same scope instead. Embeddings come back as plain floats
  (`tolist()`), not 512 numpy scalars each; the ~40 prompt vectors are
  encoded once per provider instead of per search (1.4 s a search); the
  near-duplicate test is one matrix product instead of a Python loop.
- `GET /people` fetched covers one query per person (100 round trips a
  page); one window query now, and the operator's chosen cover is finally
  honoured on the list and detail pages (only the typeahead honoured it).
- Every authenticated request — fifty thumbnails on a Browse page — rewrote
  the session row and committed. The expiry is written once it has drifted
  a minute. (The first version of this fix lost the write to an autoflush;
  the test caught it.)
- Derivatives and frames carry `ETag` and `Last-Modified`, answer 304, and
  cache for a day; the frame endpoint and the scenes strip stop loading
  512-float embeddings they never read.
- pgvector searches set `hnsw.ef_search` for the transaction: the index
  yields 40 rows before any filter, so a library holding a fifth of the
  frames got eight hits for a limit of 25. "More like this" de-duplicates
  per asset *before* the limit (DISTINCT ON over the nearest frames).
- `/assets/near` orders in SQL (it took the box's first limit×4 rows in
  arbitrary order and sorted those); `folders/assets` is a LIKE prefix
  match (it loaded every image row of the library — 20,000 — to keep
  seventy, and lost folders past the 20,000th); listing curation measures
  sharpness on the local thumbnail instead of the original over the share.
- Places clustering runs off the event loop. Visual search asks "is anything
  indexed" with one row, not a count. `detect_faces` reads two columns for
  the rejected set, not whole rows.
- Indexes (migration 0024): `assets.first_indexed_at` for Browse's default
  order; `jobs (task_name, asset_id)` and `(task_name, started_at)` for the
  sweeps, whose `settled()` is now a correlated NOT EXISTS. The visual
  repair sweep runs every 30 minutes instead of 5; clustering is queued only
  when the loose or total face counts changed since the last request.
- Drive folder listing stops at the first page that proves the folder is
  over the cap (it paged a 20,000-image folder to count it).

**Server — the twelve items from September.** All twelve were still open;
none of the fourteen commits since had touched them. Eleven are fixed:
`/people` covers; name and tag suggestions (an unordered LIMIT before the
ranking); similar-asset de-duplication; `/api/docs` and `/api/openapi.json`
are refused from the internet; the TOTP start/confirm/disable endpoints
share the login rate limiter (a stolen cookie could guess six-digit codes at
full speed); the `readonly` role is enforced at the one place every route
passes through (51 write routes accepted it; self-service under `/auth/`
stays open); `index_visual_batch` deleted; sky uploads apply the recipe's
name rule (a sky could be added and never chosen); `reorder` refuses
repeated ids and renumbers 0..n-1; 16-bit *greyscale* TIFF/PNG scale instead
of clipping to white (`media/pixels.py`); Drive listing paging. The twelfth
— 369 BRAW clips without a duration — needs the decoder build, below.

**Panels** — [docs/panels.md](panels.md) "2026-10-14 — review" has the
detail. Server: name matches rank before visual hits and offline files are
left out (Lightroom's path diagnostic was showing another photograph's
paths); `hit_ms` and `matched` on results; `GET /panel/me`; the grab race.
Premiere 0.4.0: thumbnails fetched once, timeouts, the real reason when a
direct import fails, profiles listed once per workstation, the XML named
after the search, the token's scopes on the connection line, manifest
version matching the build. Lightroom 0.7.0: Search adds one photograph at a
time and files the results in a collection, a failed grab reports the
server's reason, the paths diagnostic matches the filename exactly, listing
captions are written to Lightroom, a 60 s search timeout for the model's
first load, Test connection names the token. `copy_panel.py` removed; the
token committed in `docs/testing/2026-07-31-panel-first-run.md` (revoked
the day it was made, never used) redacted.

**Web**
- The shell keeps the known session and alerts across page mounts, so a
  navigation no longer blanks the page and re-asks `/auth/me`; alerts
  refresh once a minute while the tab is visible.
- Browse keeps every filter, the sort and the page in the URL: Back returns
  to the page you left, and the Libraries page's `?library=` link works. A
  failed request is shown as one, not as "No assets match".
- Copy buttons work over plain HTTP (the recommended LAN and tailnet access):
  a fallback copier, and the token/secret/path buttons say whether it worked.
- The editor saves before Previous/Next/back and warns on close with unsaved
  changes; "Apply to whole listing" asks first, with the count.
- Security: one action at a time (double clicks submitted codes twice);
  switching to a public mode asks first. Revoking a token and deleting a
  slideshow ask first.
- A session that expires returns to the page it expired on after sign-in.
- `color-scheme: dark` and `accent-color` (native selects, sliders and
  checkboxes rendered in light UA chrome); the Autocomplete list had an
  undefined background token and floated transparent; prose links are
  visible; the face-review "down to here" control is visible on touch
  screens and selection carries `aria-pressed`; pager buttons are labelled.
- Processing and System stop polling while hidden and clear a stale error;
  pages set the tab title; Search runs once per query instead of twice;
  Storage no longer says "Nothing mounted yet" while loading; Enter creates
  the empty listing the dropdown promises; a Showcase picture that failed to
  load no longer sticks for every later pick.

### Checked and dismissed
- The per-task engine refactor (measured above).
- The new 16-bit TIFF frame grabs: Pillow opens 16-bit *RGB* TIFF as 8-bit
  RGB, so only single-channel 16-bit files were ever clipped.
- Three tests fail on this Windows machine and not on the VM
  (`test_compare`, `test_slideshow_pipeline`, `test_training_pairs`): path
  separators in the tests, not the code.

### Found, not yet fixed
- Server: auto-edit decodes each photograph two to three times a run;
  `suggest_for_tag` loads all 38k frame embeddings into Python per tag edit;
  face clustering is pure-Python O(faces × clusters); `detect_faces` rebuilds
  each person's prototype array per face; no trigram index for filename
  search; the scanner rewrites `last_verified_at` on every unchanged asset
  each scan; `search_folders` still scans 20,000 paths; slideshow theme
  vectors are re-encoded per propose.
- Web: the shell still mounts per page (a route-group layout would carry
  the session once); request failures still read as "nothing yet" on Tags,
  Libraries, Places, People, Duplicates and Slideshows; listing detail does
  not fit a phone and reordering is drag-only; Showcase's number fields
  cannot be cleared; 2FA enrolment shows the secret but never a QR code; a
  place view is capped at 200 with no "of N"; Autocomplete's duplicated ids
  and missing `aria-activedescendant`; PlaceMap stacks a zoom control per
  re-cluster; several inline-padded buttons are under 24 px on touch; the
  listing "Add photos" panel is blank while a folder loads; the editor
  re-fetches the whole listing on every Prev/Next.
- Panels: transcript hits as Premiere markers (`fcp7.Marker` is waiting);
  a bin per search; downloading the proxy when no profile applies; "Reveal
  in Explorer"; thumbnails and per-place sub-collections in Lightroom's
  Search; `io.open` on a non-ASCII folder name on Windows; a `null` inside a
  JSON array makes a hole in the decoder; the Lua SDK stub harness was never
  committed.

### Needs the operator
1. `manage.sh prune` — 54.6 GB reclaimable — and the weekly schedule the
   September entry asked for.
2. Backups still live only on the data disk.
3. Premiere: with the panel connected, narrow `manifest.json`'s `domains`
   to the server and run one import; `importFiles` has still never executed.
4. BRAW durations: add a frame-count flag to the locally built
   `braw-decode` (`infrastructure/braw/build.sh` already patches it), set
   `duration_s` in `probe_braw`, re-probe the 369 clips.

### Next up (replaces the 2026-09-24 list)
1. Push alerts for share-down, backup-stale and disk-full — two outages now.
2. The operator items above, and the 2026-11-05 ones (Tailscale on the VM,
   the deploy, the `ff-dev` rebuild, a Claude token).
3. Listing delivery to Drive; draft listings from new shoot folders.
4. Postgres in CI and a browser smoke test per page (the web findings above
   were all invisible to `tsc` and ESLint).
5. The "found, not yet fixed" lists, web first — the route-group layout
   fixes the most at once.
6. claude.ai's browser connector: Tailscale Funnel plus an OAuth layer that
   issues tokens bound to panel tokens — only if the laptop clients turn out
   not to be enough.
7. (2026-11-09) Shot windows for GELCO, course by course, starting with
   Brookside and Conestoga (the 2026-11-09 entry's operator steps); then the
   Premiere XML fixes held out of that change — frame rate (the clip items
   declare 30 for 59.94 files), stereo music, speed per cut and extra
   tracks in `build_rough_cut`.

## Where things stand — 2026-09-24 (system review)

**The NAS was unmounted for 39 days and nothing said so.** On Aug 16 the VM
rebooted onto a kernel that unattended-upgrades had installed without
`linux-modules-extra`; the CIFS mounts use `iocharset=utf8`, which needs
`nls_utf8` from that package, so all three failed at boot (`mount error(79)`)
and `nofail` let the machine carry on. Search and thumbnails kept working from
the data disk, which is exactly why it looked healthy. Everything that needs an
original — new shoots, listing previews, auto-edit, exports, object removal —
has been impossible since. The daily GELCO scan walked the empty mountpoint,
flagged 7,162 assets missing and reported success; the health check measured
the VM's own root disk under the library's name and said "ok"; the three
Intel libraries did report "unreachable", to a System page that never
rendered that field. No backup had been taken since the M8 drills on Jul 30.

Fixed in code today (details in the dated entry below): scans refuse an empty
mountpoint and flag it `unmounted`; nothing flags files missing while a share
is down; a banner on every page names any unreachable library, a stale
backup, or a full disk; a `backup` service writes a nightly archive; and
`manage.sh doctor` checks the host for exactly this failure. The review also
found and fixed ~30 unrelated bugs across the pipeline, the listing vertical,
the catalogue and the web UI.

### Needs the operator — the fixes code cannot make

1. ~~Restore the shares~~ — **done 2026-09-24 20:08 UTC**: modules installed,
   shares remounted. The 20:00 GELCO scan failed as *unmounted* (the new
   guard, instead of flagging 7,164 files missing); the 20:08 rescan brought
   7,332 back with 166 new, and Intel 2026 found 1,315 shoots added since
   August.
2. ~~Rescan and set schedules~~ — done the same evening.
3. **Copy backups off the machine.** The new service writes to the data disk,
   which protects against a failed root disk and nothing larger.
4. **Prune the build cache** (`manage.sh prune`, 26.6 GB reclaimable) and put
   it on a weekly schedule; it regrows by ~30 GB between prunes.

### 2026-09-28 — the GELCO calendar brief, through Showcase, into Lightroom by course name

Brian Ley's brief (George E. Ley Co.) sets rules for a 12-month calendar:
- 13 courses;
- mostly finished work, crew in at most 4 months, construction in 1–2;
- one company group photo;
- strong light, healthy turf, nothing unattractive, landscape for print;
- drone and ground views mixed;
- a season on each pick.

The operator wanted every course's top 8 in **one** listing, with Lightroom
file names that say the course. It is all built into Showcase:

- **Only these places.** A picker of the libraries' places. Photos in
  collection folders are placed by GPS, as before.
- **Looking for:**
  - the finished work;
  - a crew in a scenic setting: a face detected, or a clear CLIP margin (the
    loose one admitted a clubhouse and empty tees);
  - dramatic construction;
  - a company group photo: three or more faces, ranked by how many.
- **Scoring, from the brief:**
  - golden-hour or blue-sky light rewarded, flat grey penalised;
  - brown turf, bare patches, debris and porta-johns penalised;
  - people prompts that catch a close-up. A hooded worker with no face
    detected had passed as "nobody".
- **Drone and ground mixed.** When none of a course's options is a
  ground-level view, the best one clearing the floor takes the last slot
  (Pete Dye's pond, Cherry Valley's fairway).
- **Tags:** season from the capture date; drone or ground from the camera
  (DJI or Hasselblad, else ground).
- **One listing, many searches.** "Add every option" or "Add the chosen",
  to a new listing or one already started.
- **Files named by place:**
  - a showcase listing (`listings.file_naming = "place"`, migration 0022)
    names each file `ledgerock-03-fall-drone`, numbered within its course
    and kind across searches;
  - captions read "LedgeRock — Fall · Drone · July 2023";
  - the zip export uses the same names.
- **Lightroom plugin 0.5.0: "Copy them into a folder, named as FrameFound
  names them".** Lightroom cannot rename a file, and FrameFound never renames
  an original. So each photo (its RAW when there is one) is copied to
  `Pictures\FrameFound\<listing>\` under its name and added from there. A
  copy from an earlier run is kept, never overwritten.

**What the library held, judged by eye on contact sheets:**
- Eight courses have finished stills: North Fork, LedgeRock, Pete Dye,
  Edgewood, Cherry Valley, Chambersburg, Mount Kisco, Hudson National (5
  clear the floor).
- **Five do not.** Honey Brook, Stonewall, Madison, Commonwealth and Lehigh
  have stills only of crews and machines. Their finished work is in 4K
  drone video: Honey Brook at sunset, Stonewall's layout, Madison's
  fairways. Getting frames into the listing and Lightroom is next.
- **No posed company photo exists.** The nearest are candid: the crew on golf
  carts at Chambersburg, the company event tent, lunch at Hudson National.
- **Wilmington:** no folder, and no GELCO photo within 20 km of it.
- The LedgeRock folder had been renamed: it reads `LedgeRock` now.

**The shortlist is made:** listing "GELCO Masterpiece Calendar — shortlist",
75 photographs.
- **Finished work (61):** 8 each from North Fork, LedgeRock, Pete Dye,
  Edgewood, Cherry Valley, Chambersburg and Mount Kisco, and 5 from Hudson
  National.
- **Left out:** Honey Brook's and Commonwealth's only finished-looking
  stills. One shows bare dirt, the other a crane truck.
- **Crew (4):** Hudson National's crew on the green above the river (two
  framings), Honey Brook raking in golden light, Edgewood's crew in a
  bunker.
- **Construction (7):** Hudson National's earthwork with the river behind,
  Cherry Valley's excavator, North Fork's fairway rebuild, bunker liners at
  Edgewood and LedgeRock, Stonewall's bunkers.
- **Company photo (3):** all candid.
- **Checks:** all 75 source files open from the PC, and 8 have a DNG twin.
- **To do:** frames from the drone video of the five courses with no
  finished stills.

**Batch 2** (the operator wanted another batch, none repeated):
- **New in Showcase:** "Leave out photos already in a listing". A next
  batch never offers an earlier batch's photo, nor a near-copy of one: a
  drone shoots the same view seconds apart. Its file numbers carry on from
  the earlier batches (`north-fork-country-club-09` after `-08`).
- **The listing:** "GELCO Masterpiece Calendar — batch 2", 34 photographs,
  chosen by eye from 55 offered. None is shared with batch 1, and no file
  name clashes.
- **Finished work (23):** North Fork 8, Pete Dye 5, LedgeRock 3,
  Chambersburg 3, Cherry Valley 2, Edgewood 2.
- **Also:** crew 2, construction 8, company photo 1.
- **Left out on review:** a parking lot, a mower, trucks, brown turf, bare
  dirt, the crane again, and variants of batch 1's crew and tent shots.
- **Running thin:** Mount Kisco has nothing left above the floor, and
  Hudson National only crew shots. A third batch will be thinner still.

**Batch 3, and video frames.** The finished stills were used up: batch 3
from stills alone offered two new good ones, the rest being photos turned
down in batch 2. The drone video had not been touched: every course has
some (LedgeRock 451 clips), and it holds the only finished work of five
courses. So Showcase now has **"Include video frames"**:
- Every video's keyframes are ranked with the stills through the same gates.
  They already have embeddings and frame images in the catalogue.
- A 4K frame (8.3 MP) passes where a still needs 12. Frames are marked down
  (`FRAME_PENALTY` 0.85), so stills are preferred as the brief says.
- One frame per video.
- A listing item can be a frame (`listing_items.frame_ms`, migration 0023).
- The panel's `/panel/grabs/{video}/{ms}` (export scope) grabs it full size
  from the original with ffmpeg, reading only.
- **Grabs are 16-bit TIFFs.** The clips are 10-bit HEVC, and a JPEG grab
  kept 256 of 1,024 levels at about quality 75, which would band a sky.
  Each is about 22 MB, cached in `data/grabs/`.
- Plugin 0.6.0 downloads each grab under its name
  (`madison-01-spring-drone-video.tif`) and imports it.

**"GELCO Masterpiece Calendar — batch 3":** 50 photographs, chosen by eye
from 107 offered. None is shared with batches 1 and 2.
- **Finished work (40), 37 of them video frames:**
  - **First time in any batch:** Honey Brook (sunset over the pond, a
    bunker at dusk, a spring fairway), Madison (striped fairways under blue
    sky), Stonewall's layout, and Lehigh.
  - **The rest:** more LedgeRock golden hour, Edgewood's fountain pond,
    North Fork in autumn.
- **Crew (3), construction (7).**
- **Company photo:** nothing new worth adding; there is no posed team photo.
- **Left out on review:** a porta-john, houses and a road, parked cars,
  the crane, brown turf, an upside-down frame, and near-repeats.
- **Grabs:** all 44 are made on the server, 16-bit 3840×2160, 1.1 GB, about
  6 s each. So the import only downloads.
- **Commonwealth still has nothing finished:** its stills and video are the
  pump-station removal and a crane.

### 2026-09-26 (late) — up to 20 Showcase options a place, where the photographs earn it

The operator wanted more than 8 options from courses with many great
photographs. The limit is now 20 ("Options per place"). Asked for 20 across
GELCO, the scores tracked quality closely:
- North Fork's eighteenth option still scored 1.25, above most courses' best.
- Edgewood's options were good down to about 0.75. Below that they were sand
  edging, drainage work, a crew, and dusk frames too dark to print.

**The rule:** after its best photo, a place offers only options scoring at
least 0.75 (`OPTION_FLOOR`, in standard deviations above the library's
average). Live, for 14 courses: North Fork and LedgeRock offer 18, Pete Dye
and Cherry Valley 15, Edgewood 9, Pocono Farm 6, Trump National 3 and
Tamarack 1. Thin courses stay short instead of padded, and every place still
shows its best.

Each card now says "3 of 18". A 20-place, 20-option search takes 9.4 s.

### 2026-09-26 (night) — a batch of listings into Lightroom; the Showcase picker redrawn

**Many listings at once.** The operator wants 30 listings of 8 photos (240)
edited together in Lightroom. The plugin (0.4.0) menu item is now **Import
FrameFound listings…** and does that in one run:
- a checklist of the newest 200 listings, with Select all; last run's ticks
  come back;
- each listing goes into its own collection under FrameFound. Two listings
  with the same name get their dates added;
- every collection imported is shown at once, so the whole batch is one grid:
  Ctrl+A, then Sync Settings in Develop;
- a progress bar that can cancel between listings, keeping what was done;
- one summary covering every listing.

Verified against SDK stubs under Lua 5.1, including the batch cases. It has
still not run inside Lightroom.

The operator reported the plugin listed in Plug-in Manager but with no trace
of it anywhere else in Lightroom. Its items were declared only as Library-module
menu items, which appear under Library → Plug-in Extras and only in the
Library module. Plugin 0.4.1 also declares them under File → Plug-in Extras,
which is there in every module.

The first run inside Lightroom then failed with "attempt to call method
'scroll_view' (a nil value)". The SDK's control is `scrolled_view`, and
the Search dialog had the same typo. The test stubs accepted any control
name. They now accept only the SDK's real ones and reproduce that exact
error. The other catalogue calls were checked against Adobe's API reference.
`findPhotoByPath`'s second argument is undocumented, so a failed lookup now
falls back rather than stopping the import.

**Showcase picker.** The chosen photo now sits large and whole, in its own
proportions, with the place's candidates in a carousel beneath it (‹ › to
step). The old layout had alternates beside the pick, and the pick's
thumbnail was never constrained, so it spilled over them.

A static copy with real GELCO photos was checked at desktop and phone widths.
That check caught a bug before release: the carousel's
`scrollIntoView` also scrolled the page, so the page opened at the last card.
The carousel now scrolls only sideways.

### 2026-09-26 (evening) — Showcase grades sky, crews and machines; listings open in Lightroom

**Grading.** The operator noted that the best calendar photos usually show
sky, though not always. Each candidate was judged by eye on contact sheets
of the whole GELCO library:

- **Sky is now a bonus, measured in pixels.** It is the share of the frame
  that is smooth sky joined to the top edge, blue or overcast grey. Under 3%
  scores nothing, 12% or more scores fully, and over 65% scores nothing (a
  blank white frame measured 97%). CLIP could spot a frame with no sky at
  all, but scored a band of sky above the trees much like none.
- **The bonus is never a gate.** LuLu and Trump National still lead with
  overhead shots.
- **Crews, golfers and machines are gated**, measured against the empty
  course rather than "an empty landscape". Above the cutoffs nearly every
  frame had a crew, golfers or tractors in it. The clean ones caught (a
  Madison green, a Forest Gate tee) are an accepted loss.
- **Tried and rejected: LAION's aesthetic predictor** (MIT, a linear head on
  the stored CLIP embeddings). Its 20 favourite GELCO photos were mostly crew
  portraits.

Result: the 14 leaders and their 28 alternates contain no people and no
equipment. Horizon shots replace overhead ones where a course has them
(Cherry Valley, Mount Kisco, Moselem Springs). Three weak alternates remain:
a fresh-sod edge, a distant development and a sprinkler. Thumbnails are now
read in parallel: a search takes 5.4 s, down from 8.0 s, while reading 50%
more of them.

**Lightroom.** The Lightroom Classic plugin (0.3.0) has a new menu item,
**Library → Plug-in Extras → Import FrameFound listing…**:

- Adds a listing's photos by reference into **Collections › FrameFound ›
  <listing>**.
- Uses the RAW twin when the camera wrote one (a drone DNG keeps the sky
  highlights a print needs).
- Reuses photos already in the catalogue.
- Is backed by two new panel endpoints, `GET /panel/listings` and
  `/panel/listings/{id}`.

The plugin's pattern-based JSON reading is replaced by a real decoder.
Patterns handed Windows paths back still escaped (`Y:\\GELCO`).

Lightroom (cloud) has no by-reference import, so for it the route is the
full-size export. Path profiles for GELCO (`Y:\`) and Intel (`X:\`) were
added to "DJ's PC (Windows)" to match the PC's mapped drives. About 10% of
GELCO JPEGs (359) have a DNG twin.

Verified: pytest, plus the plugin under Lua 5.1 against SDK stubs (see
docs/panels.md). **Not yet run inside Lightroom.**

**Needs the operator:**
- **Rename `LedgeRock ` on the GELCO share.** The name ends in a space, and
  Windows cannot open it by any path, so its 640 photographs are unreachable
  from the PC. The scanner follows the rename by content hash. The plugin now
  names this cause instead of asking whether the drive is connected.
- In Lightroom: reload the plugin (Plug-in Manager), then run the import once.

### 2026-09-26 — closing the editing gap: training pairs, and a RawTherapee engine

The plan agreed after the operator judged FrameFound's editing "much worse"
than Fotello's has three parts:
1. Better input from the camera (the operator's to change).
2. A proven open-source engine.
3. A model trained on the operator's own before/after pairs.

**Camera settings found in EXIF.** The R8 + RF14-35 at 14 mm had these
settings, which explain the dim corners and the muddy brightening:
- peripheral illumination correction **off**
- Auto Lighting Optimizer **Strong**
- Highlight Tone Priority **off**
- rooms shot at up to −2⅔ EV and ISO 800
- JPEG only (no CR3 all year)

**Pair collection is live** (`training/pairs.py`, nightly). Finals are each
shoot's MLS / Edited / Fotello Edited photos: from the NAS catalogue, and
from Google Drive once its service account is shared into the Intel
Auctions drive and the folder is set under Security → Drive → Training
folders. Drive shoots are matched to NAS shoots by name, with dates and
house numbers required to agree. Pairs are matched by name or content, and
each records its framing. The manifest is append-only.

First pass, NAS only: **147 pairs** from Davis Rd (70) and Dupont Blvd (77),
all matched by name. Mean alignment confidence was 0.9, and 33 finals had
been cropped or lens-corrected. Everything on the Drive (about 750 a month)
starts flowing once the service account is set up.

**RawTherapee prototype** (headless, 9 s a photo on this CPU, its own
container). FrameFound writes a per-photo profile:
- exposure from the photo's own brightness
- white balance measured on near-white surfaces only (wood panelling
  counted as "neutral" turned rooms cyan)
- shadows and highlights, halo-free local contrast and Fattal range
  compression, used hard only when something is blown
- corner brightening for 14 mm, and calmer saturation indoors

It is clearly better than FrameFound's slider engine: no halos, and tile
texture recovered in the Smyrna bathroom. Ceilings and wood still differ
from MLS. A blind A/B set is in the Drive folder for judging.

### 2026-09-26 — Showcase: GELCO's calendar picks

GELCO (golf course construction) asked for about 14 masterpiece landscape
photographs from different courses, showing finished work rather than
construction. **Showcase** (new page in the nav) ranks a library from what
the catalogue already stores:

- **Quality and finish**: CLIP zero-shot margins, "award-winning
  photograph" vs "documentation photo", and "pristine finished golf course"
  vs "excavators, bare soil, tractors on the grass".
- **A finish floor at the library's 75th percentile**: in a construction
  company's library, the average photo is the work itself.
- **Print fitness**: 12 MP or more, landscape, no wider than 1.85:1 (which
  rules out 360° "tiny planets"), and brightness checked on the thumbnail.
- **No people**: detected faces, or CLIP's "person in frame".
- **One per course**: courses come from the top-level folders, merged by
  name and GPS. Copies filed under "Social images" or "Photo Exports" are
  placed by GPS (North Fork's best shot was filed under LuLu) or left out,
  and the same frame is never offered for two courses.
- **Alternates**: several per course, so swapping a weak pick is one click.

Across 4,281 GELCO photos it returns courses led by North Fork, Edgewood,
Pete Dye, LedgeRock, Cherry Valley, Mount Kisco and Trump National, most of
them drone shots. "Make a listing" turns the chosen set into a listing. Its
export is what gets sent: files named after each course, a Photo Index,
contact sheets to choose from, and a new **Full size** option for print.

Known limit: small machines seen from a drone (tractors, a crew's truck)
still get past CLIP now and then, so one course's pick needed swapping.
Judging by eye with the alternates is part of the design.

### 2026-09-25 (afternoon) — the live test, and runs that say what happened

**901 Smyrna Rd was the first real listing through the learned look.** It was
not one of the seven training shoots. Measured against the 72 photos that
went to MLS:

| Method | ΔE |
|---|---|
| Untouched | 12.6 |
| Preset | 11.0 |
| **Saved auto-edit** (learned look + Sonnet) | **8.0** |
| Learned look alone | 7.7 (closest on 62 of 70) |
| Best possible sliders | 5.4 |

The sheets are in the Drive folder `Claude outputs/Fotello bake-off
2026-09-25/901 Smyrna Rd - your auto-edit vs MLS`.

**The run itself went wrong in two ways, both fixed** (migration 0021).
- A second press started a second run beside the first.
- At about 12:27, every API call from both runs came back 400 for a minute.
  48 photos failed with no reason recorded. Most likely the account's credit
  ran out and then refilled.

Now:
- The API's own error message is kept and shown.
- Busy responses are retried.
- Account-level refusals (credit, key, model) stop the run at once.
- The run lives on the listing: a second press is refused, a reload shows
  it, and it ends with a line saying what it did.

**Fotello's real cost is $220/month** (Ultimate, 10 listings of up to 75
photos, all used most months: ≈ 750 photos, ≈ $0.29 each; renews Oct 17).
Its API is partner-plan only (50+ listings a month).

**Correction, same day: FrameFound's own editor is not a Fotello
replacement.** The ΔE numbers above (8.0 on Smyrna) are colour averages. At
full size, side by side, the edits are clearly worse: blown whites and halos
in the bathroom, grey dim ceilings, over-saturated exteriors. The operator
saw it first.

The realistic automated alternative is **Autoenhance.ai at ≈ $232/month**:
documented API, full-size output, unproven on these shoots. Next step is a
free trial on one shoot, judged by eye against Fotello. General image
models (OpenAI, Gemini, Grok, via OpenRouter or direct) all redraw the frame
and top out at 2–17 MP, so they are not the base editor. Cloudinary,
re-reviewed on request (first reviewed Aug 5), is ≈ $89–99/month and
automatable. But its Enhance adjusts the whole photo like our sliders, with
no window pull or verticals. A generative-edit transfer was tried and
dropped. Full chart:
[ai-editing-models.md](ai-editing-models.md).

### 2026-09-25 — squashed skies, and the bake-off tool

**Replacement skies were squashed.** The sky photograph was resized to
exactly width × 1.5·height, whatever its shape; a 1.9:1 sky in a 4:3 drone
frame lost half its width (reported on 475 Cocalico Rd). It is now scaled
evenly, and fitted to the sky *area* (top of the frame to the skyline), so
the clouds and horizon glow you chose sit above the roofline, not behind the
house. Relight now reads the sky that shows, not the cropped-away parts.

**Bake-off tool** (`python -m framefound.ops.bakeoff`): pairs originals with
the finals that shipped (by name, or by picture content for SEO-renamed
sets), renders the preset and each model's recipe, fits the sliders directly
to the final (the engine's ceiling), and reports colour distance, measured
API cost, and one side-by-side sheet per photo. Nothing in the catalogue
changes. Auto-edit now also records the API's token counts per run, caches
its instructions, and supports Opus 5.5 / Fable 5.1, which refuse forced tool
calls and always think; they get the tool offered, with a strict schema and
low effort.

**The bake-off: 429 shipped photos, 7 shoots** (full write-up:
[ai-editing-models.md](ai-editing-models.md)). Fotello's own finals were
Davis Rd and Skook; the other five were your shipped sets from the Drive.

Mean colour distance from what shipped (lower is closer):

| Method | ΔE |
|---|---|
| Untouched | 15.0 |
| Sonnet 5 | 13.3 |
| Preset | 12.7 |
| Opus 5.5 | 11.6 |
| **Learned look** | **9.3** |

The learned look edits each photo the way the most similar shipped photos
were edited. It is local and free, and was scored on shoots it hadn't seen.
It is closest on 226 of 429 photos. Fable 5.1 is no better than Opus at
three times the price.

Shipped with this entry:
- Auto-edit takes its tone from the installed look (429 examples) and keeps
  the model for naming, straightening and the sky flag.
- The preset's white balance no longer reads a lawn as a green cast (Davis
  Rd: 18.1 → 12.3).
- The Security page picks the model.

API cost, measured: Sonnet $0.0070 and Opus $0.0109 per photo, about
$21–33 a year at 3,000 photos. The whole bake-off cost $9.72. The
side-by-side sheets are in the Drive folder `Claude outputs/Fotello
bake-off 2026-09-25`.

### 2026-09-24 (night) — the freeze, and the Fotello batch package

**"The system seems to have frozen."** It had: Slideshows > Propose compared
up to 4,000 photos pairwise in pure Python, on the API's only event-loop
thread, so every page hung while it ran. It is now one matrix product (~0.7 s
for 4,000 real photos in production, 1,217 near-duplicates collapsed, with
results pinned against the old loop) in a worker thread. Curation, theme
scoring and room labels had the same pattern and are vectorised too. A
**loop watchdog** now logs the blocking stack whenever the API stalls for
more than 5 s, and the alert banner reports the stall. The same push fixed
the Listings index, which failed on Postgres (`min(uuid)` exists only on
SQLite), and raised the worker from 4 to 8 GB after OOM kills.

**Canon `.HIF` photos were invisible.** They are the R8's HEIF mode, and 347
Intel photos were never catalogued because the extension was not on the list.
They are now; thumbnails decode through the ffmpeg fallback.

**The listing export is now the Fotello batch package.** The
photo-organizer skill's hand work before each paid batch (SEO file names,
"Photo Index.md", contact sheets) comes out of the export (migration 0020):
AI captions and slugs ride along with auto-edit or come from a naming-only
run; `NN-{slug}-{address-suffix}.jpg` names; `_index/` holds the index as
Markdown and CSV plus the sheets; a Names & index table edits it all, and a
rename marks the zip out of date. The case for replacing Fotello, and the
other paid services FrameFound can and cannot take over, is in
[future-features.md](future-features.md#2026-09-24--where-framefound-can-replace-paid-services).
Measured: 53 shoots in 2025, 53 so far in 2026. 130 Davis Rd (72 photos sent
to Fotello, 70 returned) is the benchmark for the bake-off.

### 2026-09-24 (evening) — the Intel share as one library

The operator asked for `/intel` as a single library instead of three
sub-folder libraries (2026, Breeze Video, PROMO VIDEO). Neither obvious route
is safe: deleting the old libraries cascades away every embedding, face,
transcript, listing and edit on ~9,700 assets, and adding `/intel` beside them
catalogues every file twice. `python -m framefound.ops.merge_libraries
/media/intel --name Intel` re-parents instead — every asset keeps its id, and
with it all its work, while its path gains the old folder as a prefix
(`2026/09-22 - …/IMG_1.jpg`). Intel 2026 is the library kept (its id,
settings and history survive; excludes are the union, the schedule the most
frequent). Planning is read-only; `--apply` is one transaction.

The first scan of `/intel` then catalogues what no library covered: `2025`
(8,829 files, 144 GB), `2024` (757), `Sort` (512), `Outback fencing` (277) —
roughly doubling the Intel catalogue, about a day of background processing.

**Done 21:30–21:49 UTC.** Plan and apply ran with the scanner and workers
stopped and a pre-merge dump beside the nightly backups; every sampled path
and all 379 listing photos resolved afterwards. The scan of `/intel`: 21,753
files seen, 10,376 new, 0 moved, so **Intel is now 21,807 assets** in three
libraries instead of five. It also flagged 58 files missing — Premiere render
previews under `Breeze Video/Adobe Premiere Pro Video Previews`, catalogued
only because Breeze Video lacked the `Adobe Premiere*` exclude every other
Intel library had. Nothing the operator made is attached to them; they are
left flagged rather than deleted until the operator says otherwise.

Found on the way: a scanner restart mid-scan left the scan "running" for good,
blocking every later scan of that library, scheduled or pressed. Interrupted
scans are now re-queued at startup.

### Measured state — 2026-09-24

| | |
|---|---|
| Assets | **25,618** — 21,419 images · 3,111 videos · 1,088 audio, in 5 libraries |
| Visual search coverage | 37,929 frames; 591 visual assets had none (152 photos: sampling raced the thumbnail; 439 videos, 407 of them BRAW) — the new repair sweep refills them once the shares are back |
| People | 2,236 clusters, **5 named** |
| Tags · slideshows | 9 · 0 |
| Listings | 12 (2 exported), 8 photo edits, 0 object removals — all Aug 4–5 |
| Drive organizer | shipped Aug 11, never configured |
| AI auto-edit | key configured |
| Last backup | Jul 30 (until the backup service's first run) |
| Disks | root 43% · data disk 1% · Docker build cache 31.9 GB |
| Logins since Aug 11 | a handful; last Sep 10 |

### Plan and scope — the review's view

The plan in this file is a record of a system growing fast and well: M0–M8
done, M9 started, a real-estate vertical built in eight days that measurably
matches the operator's own published listings. The code is careful, the
comments explain their reasons, the tests are real. What the review found is
not a code-quality problem. It is a **fit** problem, and it has three parts.

1. **Breadth has outrun use.** Most of what has shipped has not been used
   since it shipped: slideshows (built, 0 rendered), the Premiere and
   Lightroom panels (written Jul 31, never run in their hosts), the Drive
   organizer (never configured), object removal (0 uses), tags (9). People
   was the exception — until it too stopped. The August plan said "features
   that ride momentum beat features that open a new front"; the vertical
   opened the biggest front yet, and then the outage cut it off two weeks
   in.
2. **Nothing tells the operator anything.** A self-hosted system used a few
   times a month needs to *push* bad news. Today it waits to be looked at —
   the banner added today helps only when someone opens a page. A 39-day
   silent outage is the proof.
3. **The real workflow lives next door.** Brochures, mailers, the Lancaster
   Farming and Obertaul ads, and photo organizing already run as Claude skills
   over Google Drive and Canva. FrameFound's listing pipeline does the part
   those tools cannot — pixels, order, room labels, curation — but it hands
   nothing to them: the export is a zip, and the Drive organizer only renames
   folders that exist. The two systems overlap (the photo-organizer skill
   sorts and renames the same folders) instead of chaining.

**Recommendation: narrow before widening.** Treat the next month as
reliability plus one loop, and let "1.0" mean that loop in daily use:

- **One loop:** NAS shoot → listing (auto-edit, sky, curation) → *delivered*
  into the property's Drive folder, ordered and named, where the brochure and
  mailer skills pick it up. The delivery half is the piece the August Drive
  decision deferred; it turns two overlapping tools into a chain.
- **Push alerts** for share-down, backup-stale and disk-full (e-mail or a
  phone notification), plus off-machine backup copies — the service account
  the Drive organizer uses could hold them.
- **Freeze breadth** on the catalogue side except where it serves that loop
  (capture-date repair, bracket fusion). Decide the panels explicitly: run
  them in Premiere and Lightroom this month, or park them.
- **Test against what production runs.** CI uses SQLite; production is
  Postgres. Add a pgvector service to CI for the API tests, and a browser
  smoke test of every page — the Drive page shipped without its navigation
  and passed an HTTP-200 check.

### Next up (replaces the list below dated 2026-08)

1. Operator actions above (shares, rescans, backup copies, cache).
2. ~~Fotello bake-off~~ **done 2026-09-25**: learned look ΔE 9.3 vs Opus
   11.6 across 429 photos (entry above). Remaining step is yours: auto-edit
   the next listing, compare it with Fotello's result, and stop the batches
   if it holds. After that: lens-profile correction (Lensfun) for the ~29%
   of finals Fotello re-frames.
3. Listing delivery to Drive: the export writes the package (photos, Photo
   Index, sheets) into the property's folder, where the brochure skill reads
   it. The organizer's manifest makes it undoable.
4. Draft listings from new shoot folders (scanner-triggered).
5. Push notifications for the alert banner's conditions, plus "draft ready".
6. Postgres in CI; a browser smoke test per page.
7. ~~Bracket fusion~~ deprioritised: the R8 shoots single exposures (AEB
   off), so there are no brackets to fuse. Window pull and highlight recovery
   carry the interiors.
8. The review's remaining findings (listed at the end of the section below).
9. 58 Premiere render previews in Intel are flagged missing. Delete them only
   when you say so.

### 2026-09-24 — what the review fixed

Evidence first: production data (jobs, scans, logs, usage) and five parallel
code reviews, every finding re-traced before acting — three were false
positives and are recorded as such. Each fix below has a test; 22 of the new
tests were run against the old code and fail there.

**Outage and operations**
- Scans treat an empty mountpoint as unreachable (`unmounted`, scan failed
  with the reason) instead of flagging every asset missing; a directory the
  walk could not read no longer counts as deleted
  (`storage/reachability.py`, shared by everything below).
- Scheduled scans are measured from the last *attempt*: a failed scan was
  due again on the next 5-second tick — latent until the fix above made
  failures honest. A library whose share returns is rescanned within
  minutes.
- Tasks, the watcher and the new repair sweep never flag an asset missing
  while its share is down.
- Health reports an empty mountpoint as unreachable (it measured the root
  disk), drops the permanent "Database unreachable" false alarm, and reports
  backup age; `/system/alerts` feeds a banner on every page; the System page
  finally shows volumes.
- Nightly `backup` service (same archive as `manage.sh backup`), and
  `manage.sh doctor` / `prune`. Deployment docs name the kernel-module
  prerequisite.

**Pipeline**
- Stills are sampled *after* their thumbnail: enqueued together, sampling
  won the race and quietly succeeded with nothing — 152 photos outside visual
  search, faces and listing room labels.
- BRAW and other undecodable video take one frame from their poster (407
  BRAW clips had none). A maintenance sweep re-queues any asset left without
  thumbnail, frames or vectors, bounded and attempt-capped.
- A lost enqueue no longer turns a successful extraction into
  `metadata_failed`; a wedged BRAW decoder is killed instead of leaked.

**Listing vertical**
- The editor preview now colour-manages like the export (one loader for
  preview, export, auto-edit, sky check and object removal) — AdobeRGB photos
  previewed duller than they shipped.
- A zip that no longer matches its listing (reorder, relabel, edit, removal)
  is marked out of date and refused, via a fingerprint of the export's inputs
  (migration 0019).
- Auto-edit: the first failing photo ended the whole run (an expired-object
  read after rollback), it judged the original instead of the object-removed
  version, and overlapping runs silently dropped edits. The progress display
  could never see a run finish, and on a re-run counted everything done at
  once.
- Wide objects are padded square for LaMa instead of squashed; a racing
  removal request returns 409 instead of 500; the Drive manifest is written
  before the old one is removed; the Drive page has its navigation and
  sign-in guard (shipped without them on Aug 11).

**Catalogue, security, web**
- Duplicates listed the *smallest* savings (ascending order before the
  limit). Browse paging had no tiebreaker over 500-row runs of identical
  timestamps. Person pages counted faces on the page, not the person. Covers
  survived their face moving to someone else. FCP7 exports mangled Windows
  and UNC paths (clips imported offline). Panel media URLs were unsigned, so
  panels could never preview.
- `X-Forwarded-For` is read right-to-left past trusted hops — not exploitable
  behind today's Caddy, which discards client headers, but spoofable the day
  an appending proxy is put in front.
- A session that expires mid-page returns to sign-in instead of failing every
  button; a failed map-script load is retried on the next visit; Libraries
  can set a rescan schedule.

**Checked and dismissed:** Prev/Next in the editor carrying inpaint marks and
old recipes across photos (Next 15 remounts the page per `assetId` — verified
in its source); the `X-Forwarded-For` bypass as an active exploit (above).

**Found, not yet fixed:** `GET /people` fetches covers one query per person;
name/tag suggestions limit before ranking; similar-asset search de-duplicates
after its limit; `/api/docs` is reachable whenever public access is on; TOTP
confirm/disable skip the login limiter; the `readonly` role is never
enforced; `index_visual_batch` is dead code; sky uploads accept names recipes
reject; `reorder` accepts duplicate ids; 16-bit TIFFs are mis-scaled by
`convert("RGB")`; Drive listing pages the whole folder before the size cap;
369 BRAW clips still have no duration (ffprobe cannot read it; the SDK can).

## Snapshot — 2026-07-29

Milestones were not completed strictly in order: deployment happened early
(which surfaced eleven real bugs), and backup/restore was pulled forward
because a production install without it is negligent. What follows reflects
reality rather than the original sequence.

### Done and running in production

| Milestone | State | Notes |
|---|---|---|
| **M0** Architecture | ✅ | 10 accepted ADRs, threat model, licence inventory |
| **M1** Foundation | ✅ | auth, migrations, queues, CI/release, health checks |
| **M2** Indexing | ✅ | 15,774 assets across 4 libraries incl. the 18 TB GELCO share |
| **M3** Proxies & previews | ✅ | thumbnails, posters, H.264 proxies, signed URLs |
| **M4** Transcription | ✅ | faster-whisper + VAD, sidecar import; a retry sweep now catches work that fails and is forgotten |
| **M5** Visual search | ✅ | CLIP ViT-B/32 via ONNX, pgvector HNSW, similar-assets |
| **M6** Web UI alpha | ✅ | search, browse, asset detail, places, storage, tags, dashboards |
| **M7** Remote access | ✅ | 2FA, sealed secrets, DDNS, kill switch, sessions, Tailscale enrolment |
| **M8** Hardening | ✅ | backup/restore, image scanning + SBOMs, benchmarks, failure drills (9/9) |
| **M9** Editorial handoff | 🔶 started | panel tokens, `/panel` API, Premiere UXP + Lightroom Lua clients written (untested in-host) |

### Measured state of the production install — 2026-07-29 17:45 UTC

| | |
|---|---|
| Assets indexed | **15,774** across 4 libraries |
| — GELCO (18 TB share) | 6,820, scan complete |
| — Intel 2026 / Promo / Breeze | 8,954 |
| Thumbnails ready | 10,694 and climbing |
| Located — EXIF | 4,510 (up ~600 as GELCO metadata lands) |
| Located — inferred | 264, across 67 places |
| Transcripts | 29, backlog re-queuing after the retry-sweep fix |
| Geocode cache | 0 rows — no Google keys configured, by choice |
| Queues | metadata 5,042 · vision 1,749 · transcribe 18 — all draining |

### In progress

- **GELCO processing** — scan complete at 6,820 assets; metadata, thumbnails
  and embeddings are draining now, with location inference to follow. First
  library at real scale, and the honest benchmark for everything after.
- **Transcript backlog** — the retry sweep is feeding the 40 assets that
  failed on the old permission fault back through, 25 at a time.

### Needs attention

- **RESOLVED: the scanner never called face clustering.** `_cluster_new_faces`
  was defined and had passing tests; `await _cluster_new_faces(db)` appeared
  nowhere in the loop. Two earlier "fixes" — removing a queue-busy guard and
  threading observer setup — were both real improvements and neither was the
  cause, because the code was never reached.

  The insertion had been made with a Python string replace anchored on a block
  that no longer matched the file, and `.replace()` silently does nothing when
  its anchor is absent. Verification then checked the wrong thing: that the
  function existed, not that it was called.

  `tests/test_scanner_wiring.py` now parses the loop and asserts every
  maintenance sweep is named in it, plus the inverse — a `_requeue_*` or
  `_cluster_*` coroutine that nothing calls fails the suite. Checked to fail
  with the call removed.

- **21 damaged files, 127 GB** — found by the QA sweep, not a FrameFound bug.
  All fail with "moov atom not found": recordings interrupted before the camera
  finished writing the container. They will not open in Premiere either. One is
  125 GB (`Brian Job and Promo/2023 11 21 Camera 2`), fifteen are DJI drone
  clips, and four are 24–48 byte stubs. Repair tools sometimes recover this;
  FrameFound now says so instead of reporting a generic failure.

- **80 failed derivatives.** Four are the 1–2 GB TIFF panoramas that exceed
  the worker's 1.27 GB memory limit (waiting on the RAM upgrade, and now
  reported honestly as running out of memory). The rest are mostly DJI MP4
  proxy failures and the BRAW proxies deferred until a GPU exists — worth a
  pass to confirm nothing else is hiding in there.
- **The "5.2 MB/s share" was a single-stream figure, and it was not the
  constraint.** Three parallel readers pull **17 MB/s** from the same NAS.
  Timeouts throughout the codebase are still sized against 5.2 MB/s, which is
  merely conservative rather than wrong, but the belief that frames was
  IO-bound sent tuning in the wrong direction for a while — see the frames
  entry below.

### Hardware upgrade complete — 2026-07-31

6 GB → **58 GB RAM** and a 2.4 TB second disk. Full detail and the measured
numbers in [storage.md](storage.md); the parts that change decisions:

- **Neither disk is faster for random reads** (326 vs 315 IOPS), so Postgres
  stayed on `sda`. The plan had said to move it if the new drive won; it did
  not. `/data` moved to `sdb`, root went 30 GB → 36 GB free.
- **Both disks are ~320 IOPS at ~50 ms** — spinning-rust territory. Worth
  knowing before blaming software for a slow query.
- **Container limits rewritten** against real memory. `worker-vision` now sits
  at 2.2 GB in normal use, which it could never have reached under the old
  1200M ceiling — that limit was silently shaping behaviour, not just guarding
  it.
- **Postgres tuned** for the first time (shared_buffers 128MB → 2GB). pgvector
  HNSW search measures 3.2 ms warm median at a 99.9% buffer cache hit rate.
- **Frames: 60 -> 1,080 jobs/hour, and the diagnosis was wrong twice.**
  Raising concurrency moved the bottleneck off the share and onto CPU, at which
  point the obvious answer ("it's the network") was no longer true — measured
  mid-run, worker-media was pegged at 405% of a 4-core cap with the host 67%
  idle and iowait at 1.1%.

  Two changes, measured separately. First, the scene-detect guard weighed
  duration but not resolution, so a two-minute 4K drone original with no proxy
  got a complete decode over SMB — about three minutes each, to find no cuts at
  all, because an aerial shot is one continuous take. Gating on pixels too took
  it to 330/hour. Then raising the CPU cap 4 -> 6 took it to 1,080/hour, at
  which point the container sits at ~507% of 600% and is no longer capped.

  Backlog went from roughly ten days to about thirteen hours.

**Follow-up found while verifying:** `delete_slideshow` is admin-only and
destructive but writes no `audit_log` entry, unlike session and panel-token
revocation. A deleted slideshow currently leaves no trace of who removed it.

### 2026-07-31 — new library, and the basemap actually draws

**Grick Family Storage** added: the `Grick Family Storage` share on
SixGricksServer (the same NAS as the other shares), mounted read-only at
`/mnt/media/family`, scanned to completion at **9,392 files**. The catalogue is
now **25,349 assets**. Excludes `#recycle`, `@eaDir` and `ha_backup_home` — Synology
plumbing and Home Assistant backups, none of it media. It ships with a path
profile for `W:\`, so the Premiere and Lightroom panels can hand back a path
that opens on that machine.

**The retried derivatives mostly worked.** Of 42 requeued after the memory
upgrade, **40 succeeded** — failures fell 101 → 61. The remaining 61 are the
59 that were never retried (38 BRAW proxies waiting on a GPU, 20 genuinely
damaged files) plus 2 real failures. The theory that most of those were the
memory ceiling rather than bad files held up.

**A downloaded basemap now draws a map.** Reported as "no map on Places
despite a downloaded basemap", and it was not a configuration slip — the
feature was half-built. Downloading an archive and *using* one were two
unconnected settings with nothing linking them, and underneath that FrameFound
served no style JSON at all, so switching the provider by hand would not have
helped either. MapLibre cannot render a `.pmtiles` file without a style.

Tiles are now unpacked server-side and served as ordinary `{z}/{x}/{y}` vector
tiles. The alternative, the `pmtiles://` protocol, needs a second JavaScript
library from a CDN before a single tile can be read — an odd dependency for a
feature whose selling point is working without the internet. "Use this map" on
the Basemaps page wires Places to it in one click.

Labels are deliberately absent: they need font glyphs, which means hosting a
few megabytes of PBFs or fetching them from someone else's server, and the
second would undo the promise. Rivers and roads are what a photograph needs
behind it.

### Geocoding without Google — the options

Asked directly, so recorded here. Reverse geocoding ("which town is this
photograph in") has three self-hosted shapes, and the cheapest is the one that
fits this project:

1. **A local place dataset, no service at all.** GeoNames publishes
   `cities500` (~10 MB) and richer sets up to a few hundred megabytes:
   name, country, admin region, population, coordinates. Loaded into the
   Postgres that already exists, a nearest-neighbour lookup answers town,
   county and state offline, in microseconds, with no new container. This
   covers essentially everything a photo catalogue asks of a geocoder and is
   the **recommended** route.
2. **The basemap already downloaded.** Protomaps v4 carries a `places` layer
   with named settlements, so the Pennsylvania archive on disk *already*
   contains the answer for that region. Neat, and worth considering as a
   refinement, but reading it means querying vector tiles rather than a table.
3. **Nominatim or Photon** — the real OSM geocoders, both self-hostable and
   both a genuine service: Nominatim wants PostGIS and a heavy import, Photon
   wants Elasticsearch. Either would give street-level addresses, which is
   more than "where was this" needs, and both contradict the no-extra-service
   posture that made PMTiles the right basemap choice.

Google stays what it is today: optional, off, and one provider among several.

### 2026-08-01 — the "230 processing" counter, and what it hid

Reported as a hung counter. Nothing was hung: all 230 assets had failed
deterministically, been retried to exhaustion, and had nowhere to go.

**872 of 876 failures were one error.** ExifTool writes the literal string
`undef` for a tag it cannot read — even under `-n` — and `probe.py` copied
every mapped value straight into a `FLOAT` column:

    invalid input for query argument $16: 'undef' (must be real number, not str)

The other four were the same mistake from the opposite side: `fmt["duration"]`
raises `KeyError` on a container without one, and the suppressor there listed
only `TypeError` and `ValueError`, so the entire traceback message was
`'duration'`. Every probed field is now coerced at the boundary, and anything
that will not coerce is **dropped rather than defaulted** — a missing aperture
is honest, an aperture of 0.0 is a lie that gets believed.

**Why it read as progress.** `processing_status` is set on the way in and only
cleared on success, so a failure leaves it at `processing` forever and the word
comes to mean both "in flight" and "died and nobody noticed". Failures now
reach a terminal status the UI already had a label for. Re-queued: **230 → 1**,
and the one is genuinely running.

**1,132 orphaned job rows.** Separately, jobs sat in `running` indefinitely —
699 `index_visual_batch`, 229 `generate_derivatives`, 165 `transcribe_asset`,
some three days old — because the process that would have written an outcome
was gone. A sweep now closes them as **`abandoned`** rather than `failed`:
nobody observed a failure, and recording one would invent a verdict. Registered
in `REQUIRED_SWEEPS`, so the wiring test fails if it is ever defined and not
called.

**The People page was showing the wrong hundred.** It ordered by
`Person.face_count`, which counts *confirmed* faces only, so all 2,205 unnamed
clusters tied at zero and the first hundred came back in planner order. That is
the exact inverse of the triage the page exists for. Now ordered by real group
size.

One incidental trap worth remembering: a comment line beginning `# type:` is a
PEP 484 type comment. mypy parsed the prose after it and reported "Invalid
syntax" on a line that is visibly just a comment, while ruff and CPython both
accepted the file.

### 2026-08-04 — system review

**The build cache filled the root disk to 80%.** 70 GB of Docker build cache
from repeated image builds — the 2.4 TB data disk sat at 1% while root
quietly climbed. Pruned keeping 8 GB of recent layers; root is back to 25%
(73 GB free). The real fix is a scheduled prune or a disk gauge on the
dashboard; silent growth to full is currently the default.

**The People loop is being used, hard.** In three days of operator time:
Stef Grick 95 → 835 confirmed, DJ Grick 0 → 498, five named people total.
The remaining unnamed work is 2,230 clusters, but the leverage is uneven —
the 27 clusters of 20+ faces hold 958 faces, while 1,127 tiny clusters hold
2,661. The People page ordering already surfaces the big ones first.

**"1,554 assets invisible to visual search" was mostly by design.** It
decomposes: 1,080 audio files (frames are not a thing audio has), 407 BRAW
(decode waits on the GPU), and only **~67 real gaps** — 33 jpg, 30 mp4, a few
strays — worth requeuing. The headline number was technically true and
practically misleading.

**All 62 failed derivatives are now attributed**: 38 BRAW proxies gated on
the GPU, 22 damaged-file posters/waveforms, 1 no-frame video, 1 BRAW decode
failure. Nothing else was hiding in there; the "worth a pass" item is closed.

**Transcription coverage is 116 of 3,052 videos** — plausibly correct (b-roll
has no speech to find, and VAD skips it) but unverifiable, because a
correctly-skipped video and a never-attempted one look identical. Worth
recording the skip verdict per asset.

Future work now lives in **[future-features.md](future-features.md)** — a
reviewed plan grounded in these numbers, split Now / Next / Later.

### 2026-08-04 — real-estate vertical: spike measured, listing export shipped

Phases 0–1 of [real-estate-editing.md](real-estate-editing.md) are done.
The spike settled the open hardware question with numbers: sky segmentation
runs at **0.77 s/image** on the Westmere Xeons (CPU-viable today) and LaMa
inpainting at **18.3 s per 512px tile** (a queued batch step until the GPU,
exactly as scoped). Both execute correctly through the same AVX-free
onnxruntime path CLIP uses.

**Listings shipped end-to-end**: migration 0016, a 15-room zero-shot
classifier over embeddings the catalogue already stores, canonical
walk-through arrangement with drag-to-reorder and per-photo overrides, and
an export task that writes `01_front_exterior.jpg …` into a zip — EXIF
orientation fixed, ICC flattened to sRGB, sized to 3840px/q85 by default.
Room labels are suggestions until confirmed, videos stay out of the photo
zip, and an unreadable file is skipped *by name* while the numbering closes
ranks. Deleting a listing audits who did it.

**2026-08-11: the organizer reached Google Drive.** The classify-order-
rename workflow now runs against folders that live in Drive, with the photos
staying put: a service account the operator shares folders with (JSON key
sealed on Security, presence-only API), catalogue-first classification (a
shoot that exists on the NAS is labelled from its stored embeddings — zero
pixels move; unknown files fall back to embedding Drive's own thumbnail
locally), propose-then-approve renames in place via metadata patch, and a
manifest in the folder that makes **Undo last organize** one click.
Re-running a sorted folder strips old prefixes instead of stacking them,
unconfident files are left untouched and listed, and both apply and undo
land in the audit log. Manage → Drive. Details in real-estate-editing.md.

**2026-08-11, catching up the log — interior quality v2 had shipped after
the previous entry:** the window-pull/shadows illumination map was rebuilt
on an edge-aware guided filter (integral-image box means, O(N)), which
ended the "dark mask floating over the window" look the operator called
out — lifts and pulls now hug real edges. Sky selection became visual: a
thumbnail picker on the listing rail and in the editor instead of a name
dropdown.

**2026-08-06, continued: live-testing feedback, six fixes same session.**
Per-photo auto-edit progress (spinner → ✓ per tile, n/m on the button);
six farm/rural room categories for the Lancaster market; the sky matte
rebuilt for trees (soft probability matte, erode-then-feather, luminance
keying so branches survive) plus global relight harmonisation; listing
controls moved to a right rail with export size/quality finally exposed;
and curation — near-duplicate detection over stored embeddings plus a
sharpness ranking, guarded so no room loses its last photograph. Bracket
fusion (enfuse) moves up the queue after the operator caught frames that
deserved a merge. Details in real-estate-editing.md.

**2026-08-06: parity measured against the operator's own published work.**
Eleven photographs from a live intelauctions.com gallery paired with their
NAS originals by filename. Brightness parity is exact (engine 113.0 vs
published 113.2); chroma reaches 84% of the published push; the visible gap
on overcast shots turned out to be sky replacement, not colour. The tuned
values live as `develop.LISTING_PRESET`, and the auto-edit flow now takes a
sky choice and works with or without an API key — folder in, near-final
photos out, operator tweaks last. Full numbers in real-estate-editing.md.

**2026-08-05, evening: the operator's field test came back.** Three findings
from real use, all addressed the same day: listings now build from **shoot
folders** (search the address, tick the photos, direct children only so an
MLS/ sibling folder cannot double a shoot); the develop engine gained
**auto-WB neutralisation** (measured on the photo's own likely-neutral
surfaces, bounded so a sunset survives) and **large-radius local contrast**;
and **AI auto-edit** landed — Claude vision reads a 768px preview per photo
and returns slider values, the engine renders them locally at full
resolution. Key sealed on the Security page, presence-only in the API,
photos leave only when the button is pressed. Eight licensed Adobe Stock
skies were named and installed into the sky library. Reviewed on request:
Cloudinary (wrong tool), Imagen AI API (strong; proposed as a premium
backend — see real-estate-editing.md). Reference target recorded: the
professionally-edited MLS finals of 5096 Old Philadelphia Pike.

**2026-08-05, later: object removal shipped (Phase 4).** Brush over the
object in the editor, press Remove; LaMa runs crop-around-the-mask at 512
on the media queue (~20-40 s per region, measured), and the result becomes
the photograph's new base — every recipe renders on top, in preview and
export alike. Removals are a versioned chain with newest-only undo, the
painted mask is kept as provenance of exactly which pixels are invented,
and a mask over half the frame is refused: it removes objects, it does not
repaint scenes. The original never changes.

**2026-08-05: the two Fotello gaps named in the quality review closed the
next morning** — *Straighten* and *Verticals* geometry sliders (rotate with
inscribed-crop, projective keystone; no black corners, output size stable)
and a single-frame *Window pull* (blurred-luminance local tone compression:
the window darkens as a region, its internal detail keeps contrast). All
three live in the same recipe, so batch apply and export honoured them from
the first minute. Bracket fusion stays on the list as the ceiling for
sensor-clipped panes. Incidentally verified: the VM rebooted mid-session
and all twelve services returned unattended on their restart policies.

**Phase 3 shipped: sky replacement.** SegFormer segmentation through the
proven AVX-free ONNX path, a deterministic compositor (cover-fit, feathered
join, bounded relight toward the sky's tone), and an operator-supplied sky
library — FrameFound ships no skies and fetches none. The sky choice lives
inside the develop recipe, so versioning, batch apply and export support
came free; under 2% detected sky the composite is a silent no-op, which is
what makes batch-applying one look across a listing safe for the hallway
photos. A quality review against Fotello is recorded in
[real-estate-editing.md](real-estate-editing.md): global correction and sky
are at or near parity for exteriors; the visible gaps are window pull
(needs bracket fusion) and vertical correction (small, next).

**Phase 2 shipped the same day: the develop editor.** Non-destructive
colour correction as append-only recipe versions (migration 0017) — eight
sliders plus bounded auto-levels, rendered by one Pillow/numpy engine that
serves both the interactive preview and the export, so what the operator
saw is what the zip contains. "Apply to whole listing" writes one look
across a shoot in a gesture. Originals are never written; revert deletes
recipes, which were never pixels. In passing this surfaced a real bug:
`embed_text` raised a raw `ModuleNotFoundError` on servers without the ai
extra, so creating a listing would have 500'd instead of degrading.

### Still worth attention

- **59 capture dates are impossible** (12 in the future, 47 before 1990). EXIF
  garbage that will mis-order any chronological slideshow. A repair queue is
  sketched in future-features.md.
- **390 videos still have no duration** after re-extraction.
- **~67 assets genuinely missing frame rows** (see above) — requeue them.
- **DJ Grick's threshold is 0.325**, near the 0.30 floor: weakest confirmed
  0.345, zero rejections. His first recorded rejection will tighten it.

### Next up

1. **Make a slideshow.** The render pipeline is built and measured; the
   Rainforest Falls VBS material is the first real test of whether the
   *selection* picks well, which is the part no test can answer.
2. **Tag the things you care about.** The mechanism is proven — one DJI aerial
   produced 52 correct suggestions out of 60. It gets useful once real tags
   exist.
3. **Inference tuning** (#34) against places you can verify.
4. **Load the panels in their hosts.** The Premiere UXP panel and the
   Lightroom Classic plugin are written and their server side is tested, but
   neither has been run inside its application — see [panels.md](panels.md).
   That first run is the remaining unknown.
5. **M9 remaining**: marker export from transcript hits, so a search result
   lands on the frame rather than the file (`fcp7.Marker` is waiting for it).
6. **Fixture corpus** (#26) — needs real RAW/HEIC samples.
7. **Next 16 upgrade** as its own piece of work (PRs #8/#11 held together).

### Design decisions taken (2026-07-30)

| Question | Decision |
|---|---|
| Slideshow theming | CLIP selection + styling presets + generated title cards. **Not** generative motion on the photos. |
| Face review | Confirm before it counts |
| Render output | VM data directory |
| Slideshow music | Operator supplies licensed tracks |

### In progress — face recognition

**Two bugs found by looking at production rather than trusting green tests:**
`detect_faces` existed, was tested, was deployed, and nothing ever called it —
0 faces after a full pass. Then once wired, the SCRFD decoder read bounding
boxes out of the keypoint tensors and found zero faces in the entire library
without erroring once. Both fixed; the decoder now has 13 tests written
against the model's real output shapes.

**A third, reported by looking at the People page:** the grid was full of
random objects. Not a detector fault — those faces average 0.73 confidence —
but a display one, wrong twice over. Faces are detected in *sampled frames*,
and 161 of 307 came from frames partway through a video, while the tile cropped
from the *asset's* thumbnail: a different picture entirely. Underneath that,
`object-fit: cover` had already cropped the tile before any box maths applied.
Crops now come from the API, cut out of the correct frame. Nothing is stored —
they are computed per request, so the promise that there is no second copy of
everyone's face still holds.

The same look turned up a quality problem: the smallest accepted boxes were
0.013 × 0.038 of the frame, about seven pixels across, and ArcFace upscales its
input to 112×112. Those embeddings were interpolation rather than identity, and
they were polluting clusters. Detection now requires 40px as well as a minimum
frame fraction. **Existing faces below that are still in the database** — a
re-detect would clear them, and is worth doing once the frames backlog drains.


**On by default**, per the operator's decision, with a real off switch. Landed
so far: the `people`/`faces` model, SCRFD + ArcFace via ONNX (the same AVX-free
path as CLIP, so it runs on the Westmere Xeons), greedy clustering, and
per-person thresholds derived from corrections. 16 tests on the grouping logic.

API landed (naming, confirm, reject, merge, forget — 13 tests), and the People
page with it.

**Review at the scale the catalogue actually produces.** The first review UI
asked for one click per face, which is fine for a dozen and absurd for what
production held: Stef Grick alone had 295 unreviewed faces against 95
confirmed. Two things were wrong underneath the clicking.

The queue was *sorted by detection score* — the detector's confidence that the
box contains a face at all, which says nothing about whose face it is. A
ranked-looking grid in effectively random identity order has no boundary to
draw a line at, so there was no prefix worth confirming in bulk and the
operator was forced through it one at a time. Sorting by similarity to the
person gives the grid a single yes/no boundary, and "down to here" turns the
whole queue into one gesture. Confirmation sends the *similarity* rather than
the face ids, so it settles the faces below the fold too — the page holds 600,
the queue may hold more, and a bulk action that silently covered only what was
loaded would be worse than one that refused.

The second gap was that nothing ever went *looking*. Clustering compares a face
only to the group it landed in, so its own near-misses sit in other groups
forever and no amount of confirming reaches them. `POST /people/{id}/discover`
scans every face that is nobody yet — 855 loose plus 6,727 across 2,235 unnamed
clusters — against the person's prototype, which `_relearn` has already
sharpened from each confirmation. Each sweep is better than the last, which is
the learning loop the operator asked for.

**A suggestion deliberately does not move a face.** Reaching across the whole
catalogue means offering faces out of clusters that belong to nobody yet; if
rejecting one left it attached to the person it is *not*, careful review would
destroy data. So the suggestion rides alongside on `faces.suggested_person_id`
and only *accepting* moves anything — and that FK is `SET NULL`, because
`CASCADE` would make "forget this person" delete every face the system had
merely wondered about. Refusals are kept and fed back to `_relearn` as
negatives: a face the search ranked highly and the operator still rejected is
the most informative negative there is, and it is exactly the case a threshold
learned only from cluster members never sees.

**Sorting by a column is only a fix if the column is populated.** It was not.
A face that joined when its *cluster* was named had never been compared to
anybody, so it carried a NULL score — all 295 of Stef Grick's unreviewed faces,
which is to say the entire case this work exists to fix. `_relearn` now
re-scores a person's faces whenever it recomputes their prototype, which is
also the only honest moment to do it: every confirmation moves the prototype,
so a score from three corrections ago is stale. That closed a hazard in the
page too — confirming a prefix sends the boundary face's similarity as a bar,
and an unscored boundary sent 0, which every pending face clears.

Measured after the operator ran it: Stef Grick 95 → 510 confirmed, the 295
queue and 120 discovered faces cleared in a handful of gestures, emptying five
unnamed clusters. 81% of those 510 sit at 0.65+ similarity and only six below
0.50, so the bulk path is not buying speed with accuracy.

Known limitations:
- One suggestion slot per face, so a face refused for one person is not offered
  to another. At 7,582 candidates and 120 per sweep the collision rate is
  negligible; a second slot is not worth a migration until it bites.
- **Brian Ley's grouping contradicts itself** — weakest confirmed face at 0.09
  similarity against rejections up at 0.73, which pins his threshold to the
  0.75 ceiling. Confirmed before any ranking existed. Worth re-reviewing now
  that the queue can be sorted; the ranking makes the bad ones obvious.
- `faces.embedding` has no HNSW index, so a sweep sequentially scans the
  candidate pool. At 7,582 that is sub-second and the filter would defeat the
  index anyway. Revisit if the pool reaches six figures.

Design notes worth keeping:
- **No zero-shot start.** A tag bootstraps from its own words because CLIP
  shares a space with text; "Brian" tells a face model nothing. So a person
  begins as an unnamed cluster and the operator supplies the name.
- **The threshold is a heuristic; the rejection record is the guarantee.** A
  face more similar than the 0.75 ceiling cannot be excluded by threshold
  alone, so rejections are stored per person and enforced explicitly. Two
  siblings are the case that forces this.
- **No face crops are stored.** The frame is already on disk and the box is
  enough to render a thumbnail, so the most sensitive data in the system is
  not duplicated.
- **Nothing leaves the machine.** No pre-trained identity set, no external
  lookup, no network call at inference. Every name was typed by the operator.
- Turning it off stops detection and suggestion but does **not** delete the
  names already given; losing that work on a toggle would be its own bug.

### Recently landed

- **Two bugs the operator found, both real** — the Manage dropdown rendered
  inside `.navlinks`, which scrolls horizontally, so an absolutely-positioned
  panel was clipped to a 40px-tall row and invisible; and `worker-ai` consumed
  `transcribe` *and* `vision` at concurrency 1, so ~6,300 sub-second embedding
  jobs queued behind minutes-long transcriptions and processing looked stalled.
  Vision now has its own worker.

- **QA sweep** — twelve data-integrity checks over the live catalogue; eleven
  clean. The twelfth asked why 72 assets were `ready` with no thumbnail and
  found 21 damaged files (127 GB): recordings interrupted before the camera
  finished writing the container. FrameFound now names that plainly instead of
  reporting a generic failure — 20 of the 21 already updated.
- **Tags are searchable** — the QA sweep found the obvious hole: tagging
  existed but search did not know about it, which made a tag a label rather
  than a search feature. Tag hits now lead the search page (a tag is a human
  judgement; a filename or a CLIP score is a guess), Browse filters by tag from
  the URL, and confirmed tags are kept visually distinct from unreviewed
  suggestions everywhere they appear.
- **Nav split at ten items** — four "find" destinations stay visible; the six
  administrative ones moved behind one Manage menu with click-away, Escape and
  `aria-haspopup`.
- **M9 started** — [ADR-0019](adr/0019-premiere-panel.md): UXP over the
  deprecated CEP, with a browser handoff shipping first because it needs no
  Adobe SDK and serves Resolve and Final Cut too. FCP7 XML export is live.
- **M8 complete** — [benchmarks](benchmarks.md) measured on the real install,
  and `drills.sh` failure drills at 9/9 including a backup verified restorable
  by `pg_restore`.
- **Vector search 27x faster** (75.0 ms → 2.8 ms p50). The benchmark found it
  doing a Sort instead of an HNSW index scan; the cause was stale statistics
  after a bulk embedding run, not a missing index. The scanner now ANALYZEs on
  its maintenance tick.
- **The shell scripts were never executable** from a clone — all four committed
  mode 644, so backup had only ever worked for people invoking `bash manage.sh`.
  Found by drill 4 on its first run.
- **Learning tags** — tag a video "Power Broom" and the system finds the other
  power brooms. CLIP puts words and images in one space, so a new tag works
  zero-shot from its own name, then shifts toward the operator's examples as
  they accumulate. The match bar is derived per tag, not fixed: low enough to
  admit the weakest accepted example, high enough to exclude the closest
  rejected one. Removing a tag is stored as a *rejection*, so a wrong guess is
  never offered twice — every correction tightens the next round.
- **Tailscale enrolment** (#30) — guided setup on the Security page, an
  optional sidecar behind the `tailnet` profile, and a tailnet address that is
  *learned* from a request that actually arrived over it rather than assembled
  from configuration, so it cannot be shown wrong.
- **Storage management from the UI** (ADR-0018) — add and remove media and
  cache drives from a form, via a scoped mount helper that is off unless
  enabled.
- **UI/UX audit fixes** — keyboard focus was invisible app-wide (no
  `:focus-visible` anywhere, and `a { text-decoration: none }`); `--paper-faint`
  measured ~3.3:1 against the background, under WCAG AA for text that carries
  real information; the only layout breakpoint was for asset detail, so the
  8-item nav had no mobile behaviour. All three fixed, plus a skip link, touch
  targets, and `aria-current` on the active nav item.
- **Transcription retry sweep** — 555 jobs had failed on a models-directory
  permission fault, exhausted their Celery retries, and were never looked at
  again; the fault was fixed long before anyone noticed the backlog. The
  scanner now re-queues audio that never got a successful attempt, bounded
  and skipping files that have failed repeatedly.
- **Maps and location documentation** — [maps.md](maps.md) and
  [location.md](location.md), linked from the settings card itself.
- **GELCO library** — the 18 TB share added read-only, with Premiere scratch
  folders (previews, auto-save, captured-and-generated, #recycle) excluded so
  regenerable intermediates never enter the catalogue. Proxies off, matching
  Intel 2026.
- **Google Maps, opt-in** — a real basemap on Places and address lookup for
  clusters the folders cannot name. Two separate keys (browser, referrer-
  restricted; geocoding, server-side and IP-restricted), both sealed at rest
  and configured on the Security page. Off by default: enabling either sends
  data to Google. Geocoding results are cached in the database, and a place
  the folders already name is never looked up.
- **Place detail view** — a place opens as a library-style page with media,
  position-source and sort filters, and paging.
- **Places** (#34): 4,177 located assets clustered into 67 named shoots,
  named from folder structure rather than a gazetteer.
- **`/assets/near` was unreachable** — registered after `/assets/{asset_id}`,
  so FastAPI parsed "near" as a UUID. Never worked until now; no test had
  covered it.
- **Location inference**: 264 positions lent from GPS-bearing cameras to
  cameras that were on the same job. Anchors are EXIF-only, so no inferred
  position ever seeds another.
- **Cross-library move detection** and the watcher departure lane — see
  "Media that moves" below.
- **Duplicate detection** (#24) with on-demand full-BLAKE3 verification.
  Real result: ~3.5 GB reclaimable, 1.2% of the corpus.
- **Trusted-proxy client IP handling** — a client can no longer spoof a LAN
  address past the public-access gate.
- **Supply chain** (#19): both images scanned and SBOM'd on every push;
  releases scan before publishing and pin by digest. Caught a real CVE on
  its first run.
- **Large-image handling**: images over 192 MB scale through FFmpeg rather
  than Pillow, with timeouts derived from file size.

### Deliberately deferred

OIDC/SSO, multi-tenant permissions, mobile
apps, OpenSearch backend, Kubernetes, DaVinci/Lightroom integrations,
generative summaries, cloud storage drivers.

## Storage management from the UI (shipped)

Drives are added and removed from **Storage** in the UI. A media drive is
mounted read-only and can register a library and start a scan in one step; a
cache drive is writable and holds thumbnails and proxies, keeping generated
files off the system disk.

Mounting needs `CAP_SYS_ADMIN`, so it lives in a `mounter` sidecar that holds
that capability and drops every other one — never in the API, which terminates
untrusted requests. It sits behind a compose profile and is **off by default**:

```bash
docker compose --profile storage up -d
```

An install that never adds a drive from the UI never runs a privileged
container at all. Constraints and the reasoning behind each are in
[ADR-0018](adr/0018-mount-helper.md); the short version is cifs/nfs only,
targets confined under `/mnt/media` or `/mnt/cache`, options constructed
rather than accepted, argv with no shell, credentials via a 0600 file, media
always read-only, and validation repeated inside the helper because that is
the side holding the capability.

Mounts made this way are live immediately but do not survive a host reboot.
The UI returns the exact fstab line and says so, rather than silently writing
to the host's `/etc/fstab` — a larger privilege that was deliberately not
taken.

**Still open:** health-aware storage — disconnected-mount alerts, capacity
warnings, and per-library storage attribution on the System page.

## Automated video and slideshows (A/C started)

Design decisions taken with the operator:

| | |
|---|---|
| Theming | CLIP selection + styling presets + generated title cards. **No** generative motion on the photos themselves. |
| Face review | Confirm before it counts |
| Render output | The VM data directory |
| Music | Operator supplies their own licensed tracks |

**Landed so far:** `media/theming.py` (themes as data, not code — a church
running a different VBS next summer adds one without a deploy) and
`media/slideshow.py` (selection: near-duplicate collapsing, face coverage,
themed ordering). 16 tests.

The selection logic is where the value is. A good event slideshow is not a
clever transition, it is the right forty photographs out of four hundred with
nobody left out — so `select()` gives every required person their best frame
*first*, then fills, then re-sorts chronologically. Choosing on merit and
re-sorting afterwards is what lets a themed slideshow still tell the day in
order; picking chronologically first would mean the theme only influenced the
tail.

Low-scoring frames are pushed back rather than removed, so a thin day still
produces a slideshow instead of four photos.

**Now landed: the render itself.** `media/render.py` (filter graphs),
`media/pipeline.py` (orchestration), `render_slideshow` on the `media` queue, a
`slideshows` table (migration 0013), the `/api/v1/slideshows` surface and a
review-then-render UI. 38 render tests plus 6 on the thread cap.

The architecture was chosen by measurement, and the measurement overturned the
obvious design. One `filter_complex` over every still peaks at 792 MB for a
*single* slide against a 1000 MB worker limit, and a chained `xfade` is killed
at **any** length — four segments as readily as twenty-four — because each
later input's decoder buffers until its transition point. Batching the join
would not have helped.

What works instead: render each slide's body and each crossfade as separate
short clips (one and two inputs respectively), then stitch with the concat
demuxer under `-c copy`. Worst piece 302 MB, stitch 62 MB, and neither grows
with the length of the slideshow. Full numbers and the two FFmpeg traps that
cost an afternoon are in [video-generation.md](video-generation.md).

**A real bug fell out of the profiling.** `_with_thread_cap` inserted
`-threads` before `-i`, which configures the *decoder* — `-threads` is a
per-file option, not a global one. Every proxy transcode had been running x264
across all 12 cores with the setting appearing to be in force (810 MB against
470 MB once actually applied). Fixed, with tests pinning both positions.

Renders take about 7 s per photograph on CPU — roughly five minutes for a
forty-photo show — and pick up NVENC automatically once the GPU lands.

**Still to come:** title cards and interstitials, and a sharpness measure
(selection currently ties every candidate, so it falls through to theme score
and capture order).

## Automated video and slideshows — research

Full analysis in [video-generation.md](video-generation.md). The finding worth
recording here: **"AI video from photos" is two products wearing one name**, and
only one of them is dependable.

- **Deterministic renders** (Ken Burns, ordering, transitions, music, text) are
  pure FFmpeg, need no GPU, work on current hardware, and are reliable because
  nothing is invented. This is what an estate agent would actually put a
  client's name on, and it covers both listing videos and event slideshows.
- **Generative image-to-video** (SVD, LTX-Video, Wan 2.1, CogVideoX — all local,
  12–24 GB VRAM) is genuinely impressive and genuinely unsuited to property
  interiors: architecture must stay rigid and generative motion is loose with
  straight lines, invented space beyond the frame is a *disclosure* problem for
  a regulated listing rather than a quality one, and independently generated
  clips do not hold colour continuity across a 90-second edit. Estimated 3 in 10
  interior clips usable; better on exteriors and drone material.

Recommended sequence: build the deterministic renderer first (it is what makes
generative clips usable at all, by giving them somewhere to sit), then add
generative clips as an optional, reviewed, exteriors-only enhancement once the
GPU lands.

Event slideshows are the easiest win and lean on what already exists: capture
time for order, CLIP for collapsing near-duplicates, and **face coverage as a
constraint** so every named person appears — which is exactly what a church or
a family asks for and what a chronological cut misses.

## Maps — native, no extra service

Basemaps are now served by FrameFound itself. PMTiles puts a whole region in
**one file** addressed by HTTP range requests — the same mechanism already
implemented for video scrubbing — so a basemap is a download into the data
directory and an endpoint that serves byte ranges out of it. No tile server, no
extra container, nothing to keep alive on a host that is already
over-committed.

`GET /api/v1/basemaps` lists a short curated catalogue (Pennsylvania ~0.6 GB,
US Northeast ~2 GB, continental US ~12 GB) with what is installed; `POST
/api/v1/basemaps/download` extracts one on the `media` lane, to a `.part` file
renamed on completion so an interrupted transfer never looks like a usable map.
Once the file is there, nothing about the map leaves the network.

**Manage → Basemaps** now drives all of it: download, size, delete. It polls
only while an extraction is in flight and says plainly that `pmtiles` reports
nothing until it finishes, rather than showing a progress bar it would have to
invent. Pennsylvania was measured at 377 MB in 22 seconds.

Self-hosted vector tiles are the **recommended** basemap, and Google is one
option among three rather than the only one. Chosen on Security → Maps &
geocoding:

- **none** — the local scatter. Nothing leaves the machine.
- **maplibre** — MapLibre GL from a style URL you control. Point it at your own
  Protomaps file or OpenMapTiles server and no third party sees anything.
  No API key, no bill. See [maps.md](maps.md#self-hosting-tiles-recommended).
- **google** — Google's tiles, still supported for anyone who would rather not
  run a tile server.

Protomaps is the pragmatic route on this hardware: a regional `.pmtiles` extract
is one file served over range requests, with no tile server process to keep
alive on a host that is already over-committed on memory.

MapLibre is loaded at runtime from a configurable URL rather than bundled, so an
install with no internet can serve the library from its own origin and the map
makes no outbound request at all. That URL is validated to http(s) or an
absolute path, because it goes into a `<script src>`.

## Media that moves (mostly shipped)

A file that reappears at a new path with the same size and partial hash
re-binds to the existing asset, keeping its UUID, transcripts, thumbnails, and
embeddings (ADR-0010).

**Working now:**

- **Across libraries** — the lookup is global, not per-library. A clip dragged
  from `Intel 2026` to `Archive 2026` keeps its derived data and simply
  changes `library_id`. Before re-binding, the old path is stat'd: if the file
  is still there, this is a genuine duplicate, not a move.
- **Whole-folder reorganisation** — the watcher walks a moved directory's
  subtree, since watchdog reports the folder and says nothing about its
  contents. Each file then re-binds through the same content lookup.
- **Departures** — deletes and moves out of a watched tree flag their assets
  `missing` after a 60-second grace period and a confirming stat, instead of
  waiting for the next reconciliation scan. Nothing is deleted from the
  catalogue; a NAS that blinks must not take the catalogue with it.
- **Verification pass** — `POST /api/v1/duplicates/verify` runs full BLAKE3
  hashing on demand to confirm that files really are the same bytes.

**Still open:**

- **Across mounts and drives** — same content on a new NAS or a new share,
  including when a library root itself changes.
- **Re-linking after restore** — after `manage.sh restore` onto new hardware,
  reconcile the catalog against storage by content rather than by path.

Design note: all of this hangs off the existing `partial_hash` /
`content_hash` columns — no schema change was needed, and none is expected for
what remains.

## M0 — Product & architecture definition ✅

- [x] Architecture doc + diagrams · data model · ADR seed set (0001-0005)
- [x] Threat-model outline · license inventory · repo scaffolding · compose definition
- [ ] Backlog converted to GitHub issues; labels + milestones created
- **Definition of done**: docs above merged; `docker compose config` valid; API
  and web skeletons boot with health checks green; CI runs lint+tests on PR;
  a new contributor can go from clone → running skeleton via CONTRIBUTING.md
  in under 30 minutes.

## M1 — Repository & infrastructure foundation (v0.1)

- Compose stack boots end-to-end (pg + redis + api + web + caddy + workers)
- Alembic baseline migration; config system; structured logging
- Local auth: argon2id, sessions, roles, rate limiting, setup token, first-run wizard (admin creation)
- Health endpoints (`/healthz`, `/readyz`) for every service; system-health API
- CI: ruff/mypy/pytest, ESLint/tsc/vitest, docker build, Trivy scan, license scan
- GHCR publishing with version tags; Dependabot config

## M2 — Library indexing (v0.2)

- Library CRUD + path validation against allowlist; path-mapping profiles
- Recursive initial scan (bounded memory, progress, pause/resume, restart-safe)
- File-identity strategy (ADR-0010): size+mtime+partial hash; full BLAKE3 on demand; dedupe
- Stability detection for in-flight copies; watcher (watchdog) + periodic reconciliation
- Missing-mount detection → assets flagged `unmounted`, never deleted
- Metadata extraction: ffprobe, ExifTool, EXIF/GPS, camera fields

## M3 — Proxies & previews (v0.3)

- Image thumbnails + previews; video poster frames; waveforms (audio)
- 1080p H.264 proxies (CPU x264; NVENC when available); HLS or MP4 range streaming
- Derivative tracking, retention, regeneration; processing profiles v1
- Signed short-lived media URLs (ADR-0012); range-request streaming through API

## M4 — Transcription (v0.4)

- Audio extraction; faster-whisper provider (`TranscriptionProvider` interface)
- Language detection, timestamped segments, SRT/VTT generation
- Postgres FTS over transcripts; search API returns asset + timestamp
- Transcript panel in UI; click-to-seek

## M5 — Visual search (v0.5)

- `EmbeddingProvider` interface + OpenCLIP implementation
- Image embeddings; scene detection + duration-aware frame sampling; frame embeddings
- Text→image semantic query; related/similar assets; optional OCR stage
- Hybrid ranking: RRF over exact/FTS/vector (ADR-0011); quoted-phrase exact mode

## M6 — Web UI alpha (v0.6)

- Polished search page (unified box, filters, media-type toggles, match reasons)
- Asset detail: player with match/scene markers, transcript sync, metadata, paths + copy buttons
- Browse (folder tree mirroring NAS), processing dashboard, system health page
- Collections + saved searches; mobile-usable search/preview; attribution screen

## M7 — Remote access (v0.7)

- Remote-access wizard (4 modes); Caddyfile templating; public-HTTPS hardening
- Cloudflare DDNS adapter + sidecar (scoped token, IPv4/IPv6, error surfacing)
- Cloudflare Tunnel instructions/profile; Tailscale docs + detection
- TOTP 2FA, audit log, session management UI, "disable public access" kill switch

## M8 — Beta hardening (v0.8-0.9)

- Large-library benchmarks (target: 100k+ assets; publish measured numbers)
- Failure-mode drills: NAS disconnect mid-scan, worker OOM, power loss
- `manage.sh backup/restore` + documented full VM recovery; update workflow with
  preflight, migration backup, health-gated rollback (ADR-0014)
- Security review vs threat model; FFmpeg sandbox decision; pen-test checklist
- Proxmox deployment guide finalized (GPU passthrough, sizing, mounts)

## M9 — Adobe proof of concept (post-1.0 track)

- UXP vs CEP research (ADR-0015) → auth flow → search panel → proxy preview →
  import via path mapping → transcript→marker experiment

## Deferred beyond 1.0

OIDC/SSO, multi-tenant permissions, mobile
apps, OpenSearch backend, Kubernetes, DaVinci/Lightroom integrations,
generative summaries, cloud storage drivers.

## Hardware path — 2012 Mac Pro (5,1) as the primary host

Decision 2026-07-28: the production host is the owner's 2012 Mac Pro running
Proxmox (2× Westmere Xeon, no AVX; upgradeable RAM and GPU). Strategy: prove
each milestone on this box, upgrading components only when a milestone needs
them. Any GPU purchased carries over to a future host — no stranded spend.

| Phase | Hardware change | Unlocks | Risk |
|---|---|---|---|
| A (now) | none — 4 GB VM | M2 verified at scale; M3 thumbnails + CPU (x264) proxies, slow but correct | low |
| B | +RAM (DDR3 ECC is cheap; target 48–64 GB host → 16–24 GB VM, restore HA to 8 GB) | full-archive scans, real proxy concurrency, M3 done at production scale | low |
| C | +GPU (NVIDIA ≤225 W for the dual 6-pin aux budget; RTX 3060 12 GB is the reference pick) + VT-d passthrough | **NVENC proxy transcoding** (M3 gets fast with zero software fight — NVENC needs no AVX) | low-medium (MP5,1 passthrough is well-trodden but firmware-quirky) |
| D | same GPU, custom AI builds | M4 transcription: faster-whisper/CTranslate2 has runtime CPU dispatch and CUDA execution — expected to work without AVX, must be proven on-box | medium |
| E | same GPU, custom AI builds | M5 visual search: official PyTorch wheels **require AVX and will not load**; path is ONNX-exported CLIP on onnxruntime-gpu or a from-source AVX-free torch build | **high** — timebox it; if it stalls, M5 waits for a CPU-era upgrade and everything else still ships |

Standing caveats: PCIe 2.0 bandwidth (minor for inference), Westmere
single-thread speed (scans/transcodes are parallel, so throughput is fine),
and the AVX ceiling is permanent — a future platform swap is migration-by-
design (`manage.sh backup` → restore; GPU moves over).

## Major technical risks

| Risk | Exposure | Mitigation |
|---|---|---|
| pgvector HNSW performance at millions of frame vectors | search latency promise | benchmark at M5/M8; SearchBackend seam ready for OpenSearch/Qdrant |
| SMB/NFS watcher unreliability | missed/duplicate events | reconciliation scan is the source of truth; watcher is an optimization |
| FFmpeg/codec matrix (HEVC 10-bit, MXF, HEIC, RAW) | proxy failures on pro media | fixture corpus per codec; per-stage degradation, never total failure |
| GPU driver/CUDA/toolkit variance on user hardware | install failures | CPU is the default path; GPU strictly additive via overlay file |
| Whisper accuracy on domain audio (auctioneers!) | search quality | model-size setting per profile; user-corrected transcripts feed back into FTS |
| Adobe UXP API surface for panels still maturing | M9 slip | research-first ADR; core API designed panel-agnostic |
| One-VM resource contention (DB vs FFmpeg vs GPU) | perceived instability | queue segregation, concurrency caps, quiet hours (M2/M8) |
| Redis licensing drift | distribution clarity | pin BSD build or move to Valkey (tracked in licensing.md) |
