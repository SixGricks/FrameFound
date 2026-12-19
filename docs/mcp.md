# Claude as a client — the MCP connector

FrameFound exposes its catalogue to Claude through the [Model Context
Protocol](https://modelcontextprotocol.io): a small set of tools Claude can
call from Claude Code or Claude Desktop. Ask for "the drone shots tagged barn
from September", have Claude look at a batch of thumbnails and say what they
are, work through the tag review queue in conversation. Everything it does
goes through the same API, the same tags and the same previews the web UI
uses, so Claude and the browser never disagree about a result.

Two rules hold whatever Claude is asked:

- **Nothing writes to an original.** The connector reads the catalogue and
  the derived previews, and no tool changes, moves or removes a file in a
  library. One thing is added to a library, and only for a token that has
  the `export` scope (**Allow export** on the Security page): a timeline
  that `build_rough_cut` or `build_selects` built, as a new `.xml` file in
  the library's output folder or a folder named with `output_path`
  ([Timelines are written to a file](#timelines-are-written-to-a-file)).
  It never replaces a file that is already there and never touches an
  original. A token without `export` writes nothing into a library.
- **A tag Claude proposes is a suggestion.** It enters the same review queue
  as the learner's guesses, marked as Claude's, and becomes an example only
  when you say yes — on the Tags page, or in chat through `decide_tag`.

**Inside FrameFound itself.** The same tools are also behind a chat panel in
the web UI, with no token to make and nothing to set up on the workstation;
there, the tools that record a decision or start a paid review ask you
first. Where this install can run local models, the panel also has two
tools the connector does not: a draft from the local Editor
(`local_cut_draft`) and a folder review by the local Looker
(`start_folder_review`, which asks first too). See [chat.md](chat.md).

---

## Connecting

1. **Make a token.** Security → Panel tokens → *Which application?* →
   **Claude (MCP connector)**, name the machine, keep **Allow tagging**
   ticked if you want Claude to propose and record tags, and create it.
   Tick **Allow export** if the timelines Claude builds should land in the
   library's output folder on the share; without it they are kept in
   FrameFound's own data folder on the server. Tick **Allow starting
   scans** too if Claude should be able to have a folder read now with the
   `scan` tool; that box is off unless you tick it, and it works only for
   a token made by an admin account. A token's boxes are set when it is
   made and cannot be changed afterwards: to add one, make a new token
   and revoke the old one. The token is shown once; copy it.
2. **Point Claude at the server.** The address is wherever you reach
   FrameFound from that machine, plus `/api/mcp`:
   - on the office network: `http://<server>:8080/api/mcp`
   - from anywhere, over Tailscale: `http://framefound:8080/api/mcp` (or the
     `https://framefound.<tailnet>.ts.net/api/mcp` address once `tailscale
     serve` is on — see [remote-access.md](remote-access.md))

   The one-time token card on the Security page prints the Claude Code
   command with the right address and the token already in it:

   ```bash
   claude mcp add --transport http framefound http://framefound:8080/api/mcp --header "Authorization: Bearer ffp_…"
   ```

   **Claude Desktop (and Cowork in it)** has no field for a bearer header,
   so it goes through the small `mcp-remote` bridge. Install Node.js from
   nodejs.org first, then *Settings → Developer → Edit config*, which opens
   `%APPDATA%\Claude\claude_desktop_config.json` on Windows and
   `~/Library/Application Support/Claude/claude_desktop_config.json` on a
   Mac. The same block works on both:

   ```json
   {
     "mcpServers": {
       "framefound": {
         "command": "npx",
         "args": [
           "-y", "mcp-remote", "http://framefound:8080/api/mcp",
           "--allow-http",
           "--header", "Authorization:${AUTH_HEADER}"
         ],
         "env": { "AUTH_HEADER": "Bearer ffp_…" }
       }
     }
   }
   ```

   Three details in it are load-bearing:
   - `--allow-http`: `mcp-remote` refuses plain `http://` to anything but
     localhost without it. Drop it if you use the `https://….ts.net` address.
   - `Authorization:${AUTH_HEADER}` with **no space** after the colon, and
     the space inside the variable: Claude Desktop on Windows does not quote
     arguments, and `Authorization: Bearer …` arrives split in three.
   - On a **Mac**, Claude Desktop does not see your shell's `PATH`. If it
     reports `spawn npx ENOENT`, use the full path from `which npx` (for
     Homebrew, `"/opt/homebrew/bin/npx"`) as `command`.

   Quit Claude Desktop before you edit the file, and open it again
   afterwards. Claude writes the file again when it quits, so an edit made
   while it is open can be lost (seen on the Mac install).

   **claude.ai in a browser** (the "custom connector" in Settings) is not
   supported yet: it needs a server reachable from the public internet that
   speaks OAuth, and FrameFound deliberately has neither. That is a possible
   later step (Tailscale Funnel plus an OAuth layer over panel tokens) and is
   on the roadmap, not in the product.

3. **Say hello.** "What's in FrameFound?" — Claude calls `overview`, which
   names the libraries, says whether this token may tag (`can_tag`) and
   may start a scan (`can_scan`), and lists any processing stage that is
   failing now and any library whose share is not mounted (`health`).

---

## Making a video with Claude (Cowork)

Ask in plain words: "find the drone footage of the Ledgerock barn and the
part where the auctioneer talks about the starting bid, and make me a
sixty-second rough cut I can open in Premiere on this Mac." Claude:

1. calls `path_profiles` (or asks you) to learn which computer it is on;
2. finds clips with `search_media` (`media_type: "video"`), which ranks by
   tag, by what the footage looks like and by what was said, and gives the
   best moment in each (`at_ms`; a photo hit has none, as it has no
   moment). For a transcript match `at_ms` is where the sentence that says
   the query starts, and the compact line prints it in seconds to the
   millisecond with trailing zeros dropped (`@44.01s`, `@12s`);
3. reads `get_transcript` for the quote's exact cue times and `get_scenes`
   for clean b-roll ranges (one per detected shot), and looks at the shots
   it needs with `view_media(id, ts_ms=…)`, which hands Claude the nearest
   sampled frame as a picture. The signed `frame_url` links are for you:
   Claude Desktop fetches the web from Anthropic's side, which cannot reach
   a server on your network;
   For material to review rather than an edit — "selects of the
   superintendent talking about the mainline, for the Mac mini" — Claude
   calls `build_selects` with the query (or the moments it picked) and your
   profile: a bin whose clips carry a marker on each moment, the reason in
   its comment, and a sequence stringing the moments out with a second of
   handle either side. Premiere's `Proxies/…_Proxy` files never appear; the
   originals do;
4. calls `build_rough_cut` with the pieces and your profile. With a token
   that has **Allow export**, FrameFound writes the timeline to a file in
   the library's output folder on the share, and the answer says where it
   is: on the server, and as your computer opens it. Without it the file
   is kept in FrameFound's data folder on the server
   ([Timelines are written to a file](#timelines-are-written-to-a-file)).
   Claude does not have to save anything. *File → Import* in Premiere Pro,
   or *File → Import → Timeline* in DaVinci Resolve, opens it as a timeline
   whose clips point at the originals on your share — nothing is copied,
   and nothing needs relinking. Final Cut Pro (10/11) reads only FCPXML, so
   it opens the file only after a converter such as 7toX has turned it
   into one.

When Claude needs the footage itself (to cut, caption or check it), it
downloads the 1080p proxy from `get_media_files`; the full-quality originals
stay on the NAS and open through the share. Cowork can also open them
directly if you grant it the share's folder (`Y:\` on the PC,
`/Volumes/<share>` on the Mac).

Each computer needs a **path profile** for every library (Libraries →
the library → path profiles): `Y:\` or `\\nas\share` for Windows,
`/Volumes/<share>` for a Mac. FrameFound refuses a profile whose path does
not fit its platform.

---

## What Claude can do

| Tool | Does | Needs |
|---|---|---|
| `overview` | Libraries, tag and queue counts, what this token may do | read |
| `list_tags` | The vocabulary, with confirmed and pending counts | read |
| `find_media` | Media by tags (`all` or `any`), type, library, capture dates (a date without an offset is local time in the library's time zone, and the answer says which zone was used); newest first | read |
| `search_media` | Words → tags, visual search, transcripts, file names, merged and ranked; also captions a local model wrote, matched as "AI caption" | read |
| `get_media` | Everything the catalogue knows about one item, with signed preview links | read |
| `view_media` | The thumbnail (or a video's poster) itself, so Claude can look; with `ts_ms`, the video's sampled frame nearest that moment | read |
| `review_queue` | Suggestions awaiting your judgement, strongest first, by tag or by who suggested (clip, claude, mcp or local) | read |
| `propose_tags` | Queue tag suggestions for one item, marked as Claude's | tag |
| `decide_tag` | Record *your* yes or no on one tag for one item; the learner re-runs | tag |
| `decide_tags` | Record many answers on one tag at once ("yes to all of these except the third"); only suggestions still waiting change; the learner re-runs once | tag |
| `api_review_status` | The server-side reviewer: key, budget, what is left, last run | read |
| `start_api_review` | Have the server review a batch with the Claude API, under the budget (admin accounts only) | tag |
| `path_profiles` | Each computer's path profile (Windows PC, Mac) and where it sees each library | read |
| `get_media_files` | One item's original path on each computer, and signed links to its proxy, poster and captions | read |
| `get_transcript` | Every timed cue of what was said, optionally between two times | read |
| `correct_transcript` | Put a wrongly heard word or name right in one file's transcript. Reports the cues that would change; `apply: true` changes them. `at_s` keeps it to one moment; `remember: true` also adds the pair to the library's glossary (administrators only). What was heard is kept, and a corrected transcript is not replaced by a later re-transcription | tag |
| `get_scenes` | A video's shots as start/end ranges, one per detected cut, with the moments to pass to `view_media` (and a signed link for you), and each scene's shot windows as compact lines | read |
| `build_rough_cut` | Chosen pieces laid end to end as an FCP7 XML timeline for Premiere Pro or DaVinci Resolve (Final Cut Pro only via a converter such as 7toX), written to a file; the answer is the file's path and a short summary (with `export`: the library's output folder, or where `output_path` says; without: FrameFound's data folder on the server; `return_xml: true` returns the XML in the answer and writes no file); records the cut in cut history (`record: false` for a draft; `client` names who it is for; `parent` keeps it as the next version of a cut it revises; `narration` names a reading the Speaker made, laid whole on a third audio track and marked "Synthetic voice") | read; `export` to write into a library |
| `build_selects` | A search (or chosen moments) as selects for Premiere: a bin with a marker on each moment and a `<title> selects` string-out with handles, written to a file like a rough cut (`output_path`, `return_xml`); the sentence being said for speech, the detected shot for pictures; moments of one clip close enough to overlap share one select, with a marker each | read; `export` to write into a library |
| `find_shots` | Shot windows across a library — move, smoothness *at a playback speed*, timeline length at that speed, subject energy, light, subjects, already used — one compact line each; where a local model has looked at a shot, its 0-100 score (an opinion, labelled), with `min_score` and `order="score"` ([below](#a-local-models-score-on-shots)); `fields` picks what each shot carries; capture dates without an offset are local time in the library's time zone; an answer with no shots names the filter that left none | read |
| `contact_sheet` | One JPEG of many moments: find_shots lines, `(id, ts_ms)` pairs or one clip's windows; `strip` shows start, middle and end of each shot side by side | read |
| `recent_cuts` | The last cuts for a library or client: shot count, average shot length, speed, move, light and subject mix | read |
| `scan` | Have the scanner read a library now, or one `folder` of it (a path from the library's top, such as "To Sort"), instead of asking someone to press **Scan now**; the scan is queued and the answer comes at once | scan, on an admin's token |
| `find_quotes` | Whole spoken sentences that say the words asked for, or that a named person said (`said_by`), each with the in and out to give `build_rough_cut`, its length, loudness and speaker | read |
| `quote_digest` | A shoot's interviews at a glance: sentences and seconds said in each clip, who by, and a few sentences picked by rule | read |
| `revise_cut` | Change a cut in history by naming only what changes: drop, trim, swap, add or move a piece, each named by its number in the cut. Built as `build_rough_cut` builds it and kept as the next version. With no changes it lists the cut's pieces | read (Export to write into a library) |
| `render_cut` | Render a cut from history into one MP4 to watch on the Cuts page, from the search copies, with captions and name lines burned in when asked. Starts the render and, called again, says how far it is. Costs no tokens | read (not a read-only account) |
| `sort_plan` | Where each file waiting in a library's hot folders belongs, from where files shot at the same course or place (or by the same camera that day) already are; grouped by folder, with the reason. A report: nothing is moved | read |
| `processing_status` | What has arrived and what each file still waits for, for everything, one `library` or one `folder`: files in each state, work still to do, the queues, any failing stage with its error and fix, damaged files, the last scan, any library whose share cannot be read, and the newest arrivals | read |

`find_media` and `search_media` also take `profile` (adds `local_path`, the
original as that computer opens it) and `search_media` takes `media_type`
(`image`, `video`, `audio`).

**Answers are compact.** `find_media`, `search_media` and `find_shots`
answer with one short line per item — an 8-character id, the name, and only
the fields that hold something — instead of a JSON object carrying signed
links, server paths and suggested tags. Every tool accepts the short id.
`fields` picks the columns (`find_media`/`search_media`: id, filename, type,
library, captured, duration, size, tags, suggested, path, local_path,
preview_url, and for search matched, at, transcript); `verbose: true`
returns the full structure as before. `find_shots` has a `fields` of its
own, with other names ([Choosing shots](#choosing-shots)). Local paths
appear only when a `profile` is given. The `captured` column is the day in
the library's time zone (UTC where the library has none); `captured_at` in
a `verbose` answer is the moment in UTC. `build_rough_cut` and
`build_selects` answer with a few lines of text and write the timeline to a
file; `scan` and `processing_status` answer in plain text. Both builders
put a clip level on each piece that is mostly speech, bringing it to the
library's dialogue level (-22 LUFS unless the library says otherwise, off
when it has none), and say so in the answer: "Dialogue levelled to -22 LUFS
on 5 of 9 pieces (-4.5 to +3 dB)". It is a clip volume the editor can
change; b-roll and photos get none. `build_rough_cut` takes
`snap_to_speech: true` to move in and out points that are within 0.6 s of
a line of speech into the gap beside it (the answer counts the ones
moved); `build_selects` cuts spoken selects there already.
[How big the answers are](#how-big-the-answers-are) has the sizes. The web
UI and the panels are unchanged — they use the REST API.

Verbose results carry a signed link to the preview, valid for twelve hours,
built from the address you connected on — so a link Claude hands you opens
from the same place, without signing in, exactly as the panels' links do.

### Which tool for what

One line per tool: when to reach for it, and what it is better than.

- `overview` — first, once in a conversation: the libraries' names, what
  this token may do (`can_tag`, `can_scan`), any stage that is failing
  and any library whose share is not mounted.
  Use it instead of guessing a library's name, or calling a tool to find
  out whether it is allowed.
- `list_tags` — the vocabulary as it is spelled. Use it instead of guessing
  a tag: `find_media` refuses a tag that does not exist.
- `find_media` — when you already know the tag, type, library or dates.
  Use it instead of `search_media` when there are no words to search for:
  it lists, newest first, and ranks nothing.
- `search_media` — when you have words: what the footage shows, what was
  said, a file name. Use it instead of `find_media` for anything that is
  not already a tag, and instead of reading transcripts one by one to find
  who said something.
- `get_media` — everything about one item. Use it instead of `verbose` on
  a whole list when one item is the question.
- `view_media` — to look at one picture, or one moment of a clip (`ts_ms`).
  Use it instead of a signed link, which is for the person: Claude Desktop
  cannot open a link to a server on your network.
- `review_queue` — what is waiting for a yes or no. Use it instead of
  `find_media` with `include_suggested` when the question is "what do I
  still have to answer".
- `propose_tags` — Claude's own suggestion for an item. Use it instead of
  `decide_tag` whenever the person has not said yes or no themselves.
- `decide_tag` — one answer the person gave, on one item. Use it instead
  of `propose_tags` once they have answered.
- `decide_tags` — many answers on one tag in one call. Use it instead of
  `decide_tag` in a loop: the learner then re-runs once, not once for each
  item.
- `api_review_status` — the key, the budget and what is left. Use it
  before `start_api_review`, instead of starting a review to find out that
  it cannot run.
- `start_api_review` — the server reviews a batch, under the budget (admin
  accounts only). Use it instead of looking at hundreds of thumbnails one
  at a time with `view_media`.
- `path_profiles` — each computer's profile name and where it sees each
  library. Use it instead of guessing a drive letter, and pass the name as
  `profile`.
- `get_media_files` — one item's path on each computer, and links to its
  proxy, poster and captions. Use it instead of `get_media` when the file
  itself is wanted.
- `get_transcript` — every cue with its times. Use it instead of the
  excerpt `search_media` gives when you need to read around a line or
  choose between two takes of it.
- `get_scenes` — one clip's shots. Use it instead of `find_shots` when you
  already know the clip.
- `find_shots` — shots across a library or a folder, by move, smoothness,
  light, subjects and dates. Use it instead of `search_media` to choose
  b-roll by how the camera moves, and instead of `get_scenes` clip by
  clip.
- `contact_sheet` — many moments in one picture. Use it instead of
  `view_media` once for each shot.
- `build_selects` — material to review, with nothing in order yet. Use it
  instead of `build_rough_cut` when the editor will do the choosing, and
  instead of working out where a sentence starts and ends: give a time
  inside the sentence.
- `build_rough_cut` — an edit: the pieces, their order and their in and
  out are decided. Use it instead of `build_selects` then, and instead of
  writing timeline XML yourself.
- `recent_cuts` — what the last cuts were made of. Use it instead of
  `find_shots` with `exclude_used` when the question is about the cuts and
  not about which shots are still free.
- `scan` — to have a folder read now. Use it instead of asking someone to
  press **Scan now**. It needs an admin's token with **Allow starting
  scans**. Hot folders such as To Sort do not need it: they are listed
  every few minutes anyway.
- `processing_status` — whether new files have arrived, what each still
  waits for, which stage is failing and which files are damaged. Use it
  instead of `overview` (which has the counts and one line for each
  failing stage), instead of `find_media` to see whether a copy has
  landed, and instead of a second `scan` to see whether the first one
  worked.

### Capture dates

`find_media` and `find_shots` take `captured_after` and `captured_before`.

- A date or time **without an offset** (`2026-12-10`,
  `2026-12-10T15:00:00`) is local time in the library's time zone,
  daylight saving included. The zone is the one set for the library on the
  Libraries page, under **Time zone and folders**.
- A value **with an offset or `Z`** (`2026-12-10T15:00:00-05:00`) is taken
  as given.
- A **bare date** is the start of that day in the library's time zone,
  for both bounds. `captured_before="2026-12-10"` stops at the start of
  the 10th and takes in nothing shot on it. For the whole of the 10th pass
  `captured_after="2026-12-10"` and `captured_before="2026-12-11"`. The
  same date for both bounds is an empty window. Compared with the release
  before 2026-12-11, the only change to a bare `captured_before` is whose
  midnight it is: the library's, not UTC's.
- With no `library` named, each library's dates are read in its own zone.
- A library with **no time zone set** is read as UTC, as every library was
  before, and the answer says so.

The answer says how the dates were read, in one of these sentences:

```
Capture dates without an offset were read as America/New_York time.
Capture dates without an offset were read as UTC: Intel has no time zone set. Give an offset (2026-12-10T15:00:00-05:00), or set the library's time zone in its settings.
Capture dates without an offset were read in each library's own time zone: GELCO America/New_York; Intel UTC (no time zone set).
Capture dates without an offset were read as UTC: there is no library to take a time zone from. Give an offset (2026-12-10T15:00:00-05:00).
```

When `captured_before` is a bare date, the sentence gains a second one
that says where it stops:

```
Capture dates without an offset were read as America/New_York time. captured_before 2026-12-10 stops at the start of that day; pass 2026-12-11 to take in the 10th.
```

`find_media` with `verbose` answers with a JSON document and nothing
before it; there the sentence is a `note` key, present only when a date
had no offset. `find_shots` with `verbose` keeps its summary lines ahead
of the JSON.

Text that is not a date is refused with what would work: `'last
Tuesday' is not an ISO date; give one like 2026-12-10 or
2026-12-10T15:00:00`.

Two limits. The bounds are read in the library's own zone: a folder that
has a zone of its own in the library's capture-time rules does not change
them. And a filter is only as right as the capture times in the
catalogue: until `fix_capture_times` has been run for a library
([mac.md](mac.md#capture-times-and-frame-counts)), a camera whose clock was
read as UTC sits hours away from where it belongs.

### Timelines are written to a file

`build_rough_cut` and `build_selects` write the timeline to a file and
answer with a few lines of text. Until 2026-12-11 each call returned the
whole XML in the conversation, as text and again as structure, and Claude
then had to save it.

**Where the file goes** depends on what the token may do:

| The caller | With no `output_path` | With `output_path` |
|---|---|---|
| A token with `export` (**Allow export**), from an account that is not read-only | the library's **output folder** | the place it names, inside a library |
| A token without `export` | FrameFound's data folder on the server, `<data folder>/outputs/<library>/` | refused before anything is built |
| A token of a **read-only account** | no file: the XML is in the answer | refused before anything is built |
| The chat panel in the web app | no file: the timeline is a download in the chat ([chat.md](chat.md)) | refused before anything is built |

So Claude's connector token needs `export` for timelines to land on the
share. A token's scopes are set when it is made and cannot be changed, so
that means making a new token with **Allow export** ticked on the Security
page and revoking the old one. A token without `export` writes nothing
into a library.

The **output folder** is that of the library the first clip is in (for
selects, the first select): `_framefound` at the library's root, unless
the library names another folder (Libraries → the library → **Time zone
and folders** → Output folder). The file is named after the title:
`<title>.xml` for a rough cut, `<title> selects.xml` for selects.

**`output_path`** chooses another place, and needs `export`. It is a
folder, or a name ending `.xml`, inside a library, given as any of:

- a path on the profile's computer (`Y:\Projects\Dec 10`, with `profile`
  naming that computer);
- a path on the server (`/Volumes/GELCO/Projects/Dec 10`);
- a path relative to the library's root (`Projects/Dec 10`);
- a bare name (`Rough Cut v5.xml`), which goes to the output folder under
  that name.

Folders missing below the library's root are made. The root itself is
never made: when it is not there, the share is not mounted. The rules for
the names in an `output_path`:

- A folder name that starts with a dot is refused, also when that folder
  is already on the share: FrameFound keeps such names for its own
  storage, and the scanner skips a folder that holds one.
- A folder that is already there is used as it is spelled. A folder that
  has to be made is cleaned for Windows (`:`, `"`, `?`, `*`, `<`, `>` and
  `|` become dashes, a trailing dot or space is dropped), and the answer
  says what it was named: "The folder 'Day 1?' is named 'Day 1-': a share
  cannot hold it as typed."
- Refused, each with its own sentence: a folder name with a line break,
  a tab or another control character; a new folder or a file named like a
  Windows device (`COM1`, `NUL`, `nul.xml`); a new folder name with
  nothing left after cleaning.

**Nothing is ever overwritten.** A name that is taken gets a number:
`Rough Cut v5.xml`, then `Rough Cut v5 (2).xml`, then `(3)`. The answer
says so: "Rough Cut v5.xml was already there and was left as it is; this
one is Rough Cut v5 (2).xml."

**The short answer for a rough cut** (the paths here are examples):

```
Rough cut 'Ledgerock 60': 3 cuts, 26.5s. Recorded in cut history.
Sequence: 794 frames at 29.97 fps.
Written to /Volumes/Intel/_framefound/Ledgerock 60.xml
On Windows Desktop: Y:\_framefound\Ledgerock 60.xml
Import it in Premiere Pro (File > Import) or Resolve (Import > Timeline).
Cut id <the cut's id>, version 1.
```

That is: what was made and its length in seconds; the sequence's length in
frames and its rate; where the file is on the server; where it is on the
profile's computer (only when `profile` is given); how to import it; and
its place in cut history (`Not in cut history: recent_cuts will not list it.` for
`record: false`). Two more lines appear when they apply, each naming the
clips: `No path, so offline until relinked: …` and `Not on the share now,
so offline until it is back: …`.

When the profile has no folder for the library, there is no `On …` line
and no import line. The answer gives the next step instead:

```
Profile 'Windows Desktop' has no folder for GELCO, so there is no path to this file on that computer. Next: add a folder for GELCO to profile 'Windows Desktop' on the Libraries page, or pass output_path inside a library that profile has.
```

**For a token without `export`** the `Written to` lines and the import
line give way to one sentence:

```
Written to /Users/<you>/FrameFound/data/outputs/Intel/Ledgerock 60.xml. That is FrameFound's data folder on the server, not the library, because this token does not have Export. With a token made with "Allow export" ticked on the Security page, timelines go to the library's output folder instead. return_xml=true gives the XML itself.
```

**The short answer for selects** has the same first lines, then one line
for each select:

```
Selects 'Ledgerock': 2 selects from 1 clips, 6.8s before handles (1s each side).
Sequence: 322 frames at 29.97 fps (10.7s with handles).
Written to /Volumes/Intel/_framefound/Ledgerock selects.xml
On Windows Desktop: Y:\_framefound\Ledgerock selects.xml
Import it in Premiere Pro (File > Import) or Resolve (Import > Timeline).
# clip in-out at (seconds; at is the time asked for) | name
1 DJI_0042.MP4 30-33.25 at 30.5 | Ledgerock – Starting bid is ten.
2 DJI_0042.MP4 12-15.5 at 13 | Ledgerock – Look at that barn.
```

Each select's line gives its clip, the in and out that were taken, the
time that was asked for (one for each marker) and its name. That is the
place to check that each select took what was meant. `at` is the time as
it was sent, so for a search hit that the query placed on a later
sentence of its cue it can be before the in point. Files left out (not
on the share, or audio only) are named in the first line. A long list
gives up its names before its numbers: the names shorten to the reason,
then to nothing, and past that the list stops with `... and N more, not
listed here; the file has every one.`

**`return_xml: true`** returns the XML and the full structure in the
answer, as both tools answered before, with a `file` entry (`path`,
`local_path`, `fallback`, `note`, `library`). It writes no file, for any
token: `file.path` is null and `file.note` reads "Not written to a file:
return_xml gives the XML in this answer and writes no file." The one
exception is `return_xml: true` together with `output_path` (which needs
`export`): then the file is written and the XML is returned as well. It
is rarely needed.

**When the share cannot be written** (for a token with `export`). The
timeline is not lost, and the library's folder is not made somewhere it
should not be. No `.xml` is left on the share, not even a half one. The
file is kept on the FrameFound server under
`<data folder>/outputs/<library>/`, and the answer is this sentence in
place of the `Written to` lines:

```
Could not write to /Volumes/GELCO/_framefound: library folder is not reachable. The timeline is kept on the FrameFound server instead, at /Users/<you>/FrameFound/data/outputs/GELCO/Ledgerock 60.xml. Next: mount the share, then build it again; or call again with return_xml=true to get the XML itself.
```

The reason and the next step go together:

| The reason | The next step |
|---|---|
| the library folder is not reachable (or is empty though the catalogue holds files from it), or the folder is not there | "mount the share" |
| the disk is full (a quota counts too) | "free some space on that share, or pass an output_path in another library" |
| 500 files of that name are already there | "pass output_path with another file name" |
| a name in that path is too long for the disk | "pass output_path with a shorter folder name" |
| a link in that path points at itself | "remove or repair that link on the share, or pass another output_path" |
| a link in that path leads outside the library | "pass an output_path that is really inside the library" |
| the library's stored output folder has a name that starts with a dot | "change the library's output folder on the Libraries page to a name that does not start with a dot, or pass output_path" |
| FrameFound is not allowed to write there, it is mounted read-only, or part of the path is a file | "make that folder writable by FrameFound, or pass another output_path" |

When a write stopped part-way the reason adds what became of the file:
"the disk is full (the unfinished file was removed)", or the name of a
file that could not be removed. A retry does not pile up empty ` (2)`,
` (3)` files. If the server's own folder cannot be written either, no
file is written, the answer says so, and the XML is in the answer. The
**Docker install** mounts every library read-only, so there a timeline
always goes to `/data/outputs/<library>/`
([storage.md](storage.md#timelines-in-a-library)).

If FrameFound itself is stopped in the middle of a write, an empty
`<name>.xml` and a hidden `.<name>.<random>.part` file can remain in the
output folder. Nothing cleans them up later, and both are safe to delete
by hand.

A token that belongs to a **read-only account** writes no file: "Not
written to a file: this token belongs to a read-only account, which may
not write to the share. The XML is in this answer instead."

**High frame rates.** A clip shot at 59.94, 50 or 47.952 fps is written at
the rate it is edited at (29.97, 25, 23.976), which is how Premiere writes
such a clip itself; only the file's own entry keeps the true rate and the
number of frames the file holds. Before 2026-12-11 a ten-second piece of a
59.94 drone clip arrived in Premiere twenty seconds long. The rate is
halved while it is 47.5 or more, so a phone's averaged rate (59.4, 60.6,
49.3) is declared at 30, 30 and 25 on the clip. In and out points are held
inside the frames the file really has, where its count is kept and used
([mac.md](mac.md#capture-times-and-frame-counts)). None of this has
been imported into Premiere yet, and no file has been written to the
real share yet
([the checks](testing/2026-12-11-december-fixes-mac-checks.md)).

### Selects: the sentence, and one marker for each moment

`build_selects` takes a `query`, or the `moments` you chose (an id with
`at_s`, or with `in_s` and `out_s` together), or both.

- **A spoken moment takes the sentence being said at `at_s`.** Any time
  inside the sentence will do; the select runs from where that sentence
  starts to where it ends, however the transcript's cues are cut. An
  `at_s` up to 0.05 s before a sentence's start takes that sentence, so a
  time rounded to a tenth is safe.
- **The time `search_media` prints can be passed as it is.** For a
  transcript hit it is where the sentence that says the query starts.
- **A cue can hold two sentences.** A time at the cue's start means the
  first of them. With `query` and `moments` together, the query only
  places a spoken moment that has no `reason` of its own and sits at a
  cue's start (or up to 0.05 s before it): that one takes the sentence of
  the cue that says the query. A moment with its own `reason` is taken at
  the time given.
- **A moment that cannot be honoured is refused**, and one such moment
  fails the whole call. `in_s` and `out_s` go together. `at_s` must be
  before the clip's end. With a range, `at_s` must be inside it (the
  range's own in and out points are allowed). The refusals are in
  [When a tool says no](#when-a-tool-says-no).
- A pause longer than 1.5 seconds ends a sentence where the transcript has
  no full stop. `max_speech_s` (20 by default) caps how long one may run.
- The transcript has no word times yet, so inside a cue a sentence's start
  and end are worked out from its share of the cue's letters. The handles
  (`handles_s`, one second by default) are there to cover the difference.
  The rules that find a sentence's end are for English.
- **One marker for each moment.** Moments of one clip that are close
  enough to overlap become one select, and each keeps its own marker at
  its own time, on the bin clip and on the clip in the sequence. Nothing
  is dropped.
- What it shows, not what was said, takes the detected shot, up to
  `max_moment_s` (8 by default); a photograph holds for `still_s` (4).

With `return_xml: true` each select reports `name`, `filename`, `at_s`,
`in_s`, `out_s`, `reason`, and its `markers`. Each marker reports the time
asked for (`at_s`, as it was sent: for a search hit the query placed on a
later sentence it is the cue's start and can be before `in_s`), what was
taken for it (`in_s`, `out_s`), where the marker sits (`marker_s`), what kind of thing was taken (`took`:
`sentence`, `shot`, `range` or `photo`), the marker's comment (`reason`)
and, for a sentence, its words (`said`).

### Choosing shots

Every video with a proxy is analysed once at ingest (the `frames` queue,
after the proxy): the 1080p proxy is decoded at 320 px — never the original
— and split into **windows**, stretches where the camera keeps doing one
thing. Each window has:

- **move** — static, pan, tilt, push-in, pull-out, orbit, rise, descend,
  lateral glide, top-down drift — and the camera's direction and speed;
- **smoothness per playback speed** (25, 50, 100, 200, 400, 800%). Shake is
  judged where it lands on screen: jitter that ruins a shot slowed to 50%
  plays too fast to see at 400%, and a hesitation nobody notices at 100%
  becomes a stutter at 400%;
- **subject energy** (low, medium, high): what moves once the camera's own
  motion is taken out — a machine digging, a crew, water;
- **light**: the sun's elevation from the clip's place and time (the NOAA
  formula; a clip without GPS borrows its folder's photographs' position)
  as night, blue hour, golden hour, low/mid/high sun, and the measured look
  — overcast or direct, warmth, brightness — which catches haze and rain
  the sun's position cannot;
- **framing** (aerial or ground; top-down, oblique or near the horizon;
  wide, medium or close) and **subjects** (bunker, green, pump station,
  trench, machine operating …) from CLIP. Descriptors, not tags: none of it
  enters the review queue. The subject list is data — another client's
  vocabulary is a JSON file in `<data_dir>/vocabularies/`, applied by
  `python -m framefound.ops.shots describe` with no deploy.

**It describes; it never prescribes.** Nothing ranks a shot as good or bad
for an edit, and nothing assumes a look — not "sunset last", not "always
50%", not "drone only". find_shots returns what matches the filters you
give it; the edit's pace and music decide. One field is the exception, and
is labelled as one: [a local model's score](#a-local-models-score-on-shots).

Ask in plain words — "find smooth golden-hour orbits at Brookside that hold
6 s at 50%":

```
find_shots(folder="Brookside", moves=["orbit"], light=["golden"],
           at_speed=50, min_smooth=0.8, min_length_s=6)

1 of 1 shots at 50% (->timeline length) | id clip in-out move smooth energy light subjects
3f2a9c1e DJI_0639 2.0-14.0s orbit right smooth@50% .92 energy low golden green,bunker ->24.0s
```

`->24.0s` is how long the window runs on the timeline at that speed. A
window from a 29.97 source slowed to 50% in a 29.97 sequence is flagged
`dup` (every frame shown twice); `real_frames_only` leaves those out. A
window an earlier cut used is flagged `used`; `exclude_used` leaves those
out. (A draft the local Editor made counts as an earlier cut only once its
Premiere file has been downloaded from the Cuts page; Claude's cuts and
imported timelines count at once.) Then `contact_sheet(shots=[…the lines…])` shows them all in one image,
and `build_rough_cut` takes the id and an in/out inside the range.

**`fields`** picks what each shot carries, when the one-line form is not
what you need and `verbose` (about 1.5 KB a shot) is too much. Pass a list
of names and the answer is text lines only, with no JSON and no
structured content: a first line that names the fields, then one line a
shot with the values divided by ` | `.

```
find_shots(library="GELCO", folder="Coatesville",
           fields=["id", "start_s", "end_s", "caption", "score", "subjects"])

20 of 24 shots | id | start_s | end_s | caption | score | subjects
3f2a9c1e | 2.0 | 10.0 | A crew rakes a bunker beside the green. | 83 | green,crew working,cart
7b10d4aa | 0.0 | 6.5 | - | - | bunker
4 more: raise limit or narrow the filters.
```

An empty value shows `-` and keeps its place. Subjects are names, the
strongest first; their strengths are in `verbose` only. A field that is a
list or an object (`look`, `framing`, `speed_fit`, `used_in`) is printed
as compact JSON in its column, and a `|` or a line break inside a value is
replaced. The answer ends with the notes (how dates were read) and, when
the limit cut it, `N more: raise limit or narrow the filters.`

The names are `window_id`, `asset_id`, `id`, `filename`, `library`,
`path`, `local_path`, `captured_at`, `start_s`, `end_s`, `move`,
`direction`, `speed`, `smooth`, `smooth_by_speed`, `energy`,
`energy_score`, `light`, `sun_elevation`, `look`, `framing`, `subjects`,
`source_fps`, `speed_fit`, `used_in`, `score`, `caption`, `score_reason`,
`looked_by` and `made_up`. A name that is not one of them is refused, and
the refusal lists them. Naming fields is asking for them, so `verbose`
need not be passed as well.

**When nothing matches, the answer says which filter left nothing.** The
filters are counted in the order they are applied (capture dates, moves,
energy, light, then smoothness, score, length, sky, subjects, real frames
and already used), and the first one that leaves no shot is named, with
what the shots it turned away do have:

```
captured_after 2026-12-11 left 0 of 16 analysed shots in scope. They were captured 2026-12-10 09:00:00 to 16:30:00 America/New_York.
moves=orbit left 0 of 16 analysed shots in scope. Moves among them: static 12, pan 4.
moves=pan left 0 of the 4 shots that passed captured_after. Moves among them: static 4.
```

The words after the count vary with the filter: the capture range of
those shots in the library's zone, the moves, energy, light, sky or
subjects found among them, the smoothest of them, or the longest. The
count and the offer are given for every filter but `min_score`, which
keeps its two sentences
([below](#a-local-models-score-on-shots)).

An answer left empty by a capture date can end in one of two more
sentences. When `captured_before` is a bare date on or before the day
`captured_after` falls on, the window has no room, and the answer gives
the call that was meant:

```
captured_before 2026-12-10 stops at the start of that day, which is not after captured_after 2026-12-10. For the whole of the 10th pass captured_after 2026-12-10 and captured_before 2026-12-11.
```

When clips inside the window are online but not analysed yet, it says how
many: "3 clips inside that window are online but not analysed into shots
yet; processing_status shows what is still waiting."

Three other cases have sentences of their own:

- no clip in scope has been analysed yet: "No analysed shots match: none
  of the 3 video clips in scope has been analysed. Shot analysis needs a
  proxy (python -m framefound.ops.shots backfill); processing_status shows
  what is still waiting.";
- the footage is offline: "No shots: the 16 video clips in GELCO are
  offline (missing, or the share is away), and only footage that is online
  is listed. It comes back once the share is mounted and the library
  scanned.";
- no video has those letters in its path: "No video is catalogued in GELCO
  with "Lehigh" in its path. Check the spelling: …".

Before 2026-12-11 every one of these got the same advice to run the
backfill.

**Variety, on purpose.** Every `build_rough_cut` is recorded (title, date,
client, each piece with its in/out, speed and the window it came from).
`recent_cuts(library="GELCO")` summarises the last few — shot count,
average shot length, speed mix, move mix, light mix, subjects — so an
editor can choose something different rather than repeat the last video.
A timeline cut before history existed can be imported:
`python -m framefound.ops.shots import-cut "<timeline>.xml" --library GELCO`.

**Revising a cut.** `build_rough_cut` takes an optional `parent`: the id of
a cut this one revises, in full or the short id. The new cut is kept in cut
history beside it as the next version of the same family; neither replaces
the other, and
the answer's `version` and note say which version it became ("Kept as
version 2 beside the cut it revises."). Every recorded cut's answer also
carries its `cut_id` and `version`. The typical use is a draft the local
Editor made ([local-models.md](local-models.md)) that you have asked Claude
to review: **that draft's id is in the review request about it**, because
`recent_cuts` does not list a local draft whose Premiere file was never
downloaded. A finished cut's id is in `recent_cuts` with `verbose`. An id
that is not in cut history is refused, and the refusal names both places to
look.

**Getting a library analysed.** New video is analysed as its proxy is made.
For a library with proxies switched off (GELCO), proxies are made per
course when one is about to be edited:

```bash
docker compose exec worker-media python -m framefound.ops.shots backfill --library GELCO --folder "Brookside" --make-proxies
```

On the Mac install the same tool is `framefound ops shots backfill …`. Left
without `--library`, the backfill does every library in turn, by name;
`--folder` and `--limit` then apply inside each.

### A local model's score on shots

Where a model on this server — the Looker, chosen on the **AI models**
page ([local-models.md](local-models.md)) — has looked at a shot, its line
in `find_shots` ends with `score NN`: that model's 0-100 opinion of how
usable the shot is. It is an opinion, not a measurement, and it is labelled
everywhere it appears:

- The word comes after every measured word and before the local path, and
  ` made-up` follows it when the demo's made-up model said it rather than a
  real one.
- When any line shown has a score, the header adds
  `[score: a local model's 0-100 opinion]`.
- `verbose` adds `score`, `caption`, `score_reason`, `looked_by` and
  `made_up`. `looked_by` says which build and question said it:
  `<repo>@<revision>[/<variant>]#<prompt version>`, where the variant names
  one build of several in a repository (a quantisation such as Q4_K_M); a
  key too long to store ends in `~<digest>`.
- Only the model's current, successful look at the shot's exact times
  counts. A re-analysis that moves a shot's times drops its score until the
  shot is looked at again.

It is never the default order and never a filter unless you ask for it:

- `order="score"` puts the highest-scored shots first and the unscored
  last.
- `min_score` (0 to 100; anything else is refused) keeps only shots scored
  at least that, so it leaves out every shot no model has looked at. When
  that leaves nothing, the answer says which case it is: "No shot here was
  scored N or more by a local model. Lower min_score, or ask without it for
  the measured shots." or "No shot here has a local model's score yet, so
  min_score left out every one. Ask without min_score for the measured
  shots."

A shot nobody has looked at prints exactly as it did before scores
existed.

**The same looks reach two other tools.** `search_media` gains its weakest
reason, a match in a caption the model wrote, labelled "AI caption". A
score also moves a hit among the things that matched, by at most ten per
cent either way, so the better take of the same subject comes first; it
never makes anything match, and with no scores the order is what it was.
`review_queue(origin="local")` lists the tags such a model suggested
([tagging.md](tagging.md#suggestions-from-a-model-on-this-mac)). Culling a
listing uses the score as well, but that is **Suggest removals** on the
listing's page, not a connector tool
([local-models.md](local-models.md#photographs-as-well-as-video)).

*Where this stands (2026-11-13):* the connector reads a look wherever one
exists. Looks are made by a review of a folder, which only an
administrator can start, and by a library's switch for footage as it
arrives ([local-models.md](local-models.md#reviewing-a-folder-on-request)).
The connector has no tool that starts a review; FrameFound's own chat
panel has one, which asks first ([chat.md](chat.md#a-review-by-the-local-looker)),
and so do Browse and the Libraries page (**Review with AI**). All of it is
built and tested and has not yet run on a Mac or with a real model. Until
a review has run, no shot carries a score.

### New footage: `scan` and `processing_status`

**New files arrive by themselves.** Each library has **hot folders**: the
folders new footage is copied into, **To Sort** unless the library says
otherwise (Libraries → the library → **Time zone and folders**). The
scanner lists them every three minutes
(`FRAMEFOUND_HOT_FOLDER_SECONDS`, 180, held between 120 and 240),
whatever else it is doing, so a file copied in from another computer is in
the catalogue inside five minutes with nobody pressing **Scan now**. That
holds only while the library's share is mounted on the server. A file
still being copied is looked at again every few seconds and catalogued
once two looks ten seconds apart agree. Everywhere else in a library is
read by the scheduled scan, by **Scan now**, or by `scan`.

One limit of that wait: a copy that sets the file's full length first and
then stalls for more than ten seconds can be catalogued part-written. When
the copy ends the file's date changes, so the next hot-folder pass or scan
reads it again and any "damaged" mark is dropped.

**`scan(library, folder=None)`** queues a scan and answers at once; the
scanner starts it within a few seconds. `library` is a name or an id.
`folder` is a path from the library's top (`"To Sort"`,
`"Coatesville CC/2026"`), and the scan then reads only that folder and
what is under it; without it the whole library is read. Nothing on the
share is changed.

```
Queued a scan of GELCO / To Sort.
The scanner starts it within a few seconds. A file that has not changed for a minute is catalogued. One that changed more recently is looked at again every few seconds and catalogued once it has stopped changing.
processing_status shows what has arrived and what is being worked on.
```

Asked again while that scan is waiting or running, it queues nothing and
says so ("Nothing queued: a scan of GELCO / To Sort is waiting to
start."). When other scans are ahead of it, the second line reads "It
starts when the scan ahead of it finishes." A folder that is not there is
refused with the names of the folders that are. What the second line says
of a file that changed in the last minute holds for any folder, not only
hot folders, and for scheduled scans too: the scan hands such a file to
the scanner's watch queue and does not leave it for the next scan.

A scan that hits an error is recorded as failed, with the reason and the
next step; it is never left "running", and the scanner needs no restart.
`processing_status` shows one of these two texts on the last-scan line:

```
The scan stopped on an error before it finished. What it had already catalogued is kept. Scan again to carry on. The error: <the error's type and message, up to 200 characters>
The scan stopped before it finished, and the reason could not be saved at the time (the scanner's log has it). What it had already catalogued is kept. Scan again to carry on.
```

`scan` needs two things, both checked on every call: the **`scan`
scope**, which no token has unless it was asked for, and a token that
belongs to an **admin account**, as **Scan now** in the web app is for
admins.

1. Signed in as an admin: Security → Panel tokens → *Which application?*
   → **Claude (MCP connector)**.
2. Tick **Allow starting scans** (it is off each time the form opens).
3. Create the token and put it in the connector in place of the old one.
   A token that already exists does not gain the scope.

`overview` says whether the connection may start a scan (`can_scan`: the
scope and an admin's account). A caller that may not is told which of the
two is missing ([the words](#when-a-tool-says-no) are below), and nothing
is queued. The scan is in the audit log as `library.scan_requested`, with
the token's name.

**`processing_status(library=None, folder=None, limit=10)`** needs only
`read`. With nothing passed it covers every library; `library` narrows it
to one, and `folder` (a path from that library's top, with what is under
it) to one folder. `limit` is how many of the newest arrivals to list, up
to 50. It reads the catalogue, and it checks that each library's folder
can be read: one directory read for each library shown, with a limit of 2
seconds, so an answer can take up to 2 seconds longer when a share hangs.
The answer, in order:

- a first line with the files in each state, and how many are offline:
  `GELCO / To Sort: 4 files: 3 ready, 1 pending`;
- `Still to do, of the files already read:` proxies, transcripts and shot
  analyses, with how many failed last time. Thumbnails, frames and the
  visual index are not counted;
- `Queues, all libraries:` what waits in each queue, and `Running now`.
  If the queue cannot be reached it says so and does not guess;
- one line for each **failing stage** — the stage, how many files failed
  and since when, the error, and the fix where one is known — or `No stage
  is failing.` A fix that several failing stages share is printed once;
  the later ones end "Fix: the same as for Making thumbnails.";
- `Damaged:` how many files, then up to five, each with its short id,
  name, reason and size (`8b347c4b MVI_5243.MP4: zero length (0 B)`). A
  fresh copy over the same name is read again by itself. A damaged file
  that has since been deleted or moved is not listed; one on a share that
  is not mounted still is, and the same file put back is listed again;
- for each library, the last scan and what it found (ending `, N too
  fresh and being watched` when it passed over files still being copied),
  a scan waiting or running, and its hot folders. When the library's
  folder cannot be read, that takes the place of the hot-folder sentence:
  "GELCO cannot be read right now: Library folder is not reachable.
  Nothing new is picked up until the share is mounted on the server." A
  share that does not answer in time reads "GELCO could not be checked:
  its share did not answer within 2 seconds. Nothing new is picked up
  while the share is not answering; check that it is mounted on the
  server.";
- `Newest arrivals`, grouped under what each still waits for, one heading
  for each state:

```
Newest arrivals, 4 shown, each under what it still waits for | id file | catalogued
waits to be read:
  5d0c1e7a MVI_5252.MP4 | 2 min ago
waits for thumbnail:
  81b2f3c4 day 2/IMG_0412.JPG | 9 min ago
waits for proxy (failed), transcript, shot analysis:
  0a9e77d2 MVI_5218.MP4 | 31 min ago
waits for nothing:
  c4417b10 DJI_0027.MP4 | 3 h ago
```

"Waits for nothing" speaks for the thumbnail, proxy, transcript and shot
analysis only; frames and the visual index are not looked at file by
file. Damaged arrivals are under `damaged:`; the reason is in the
`Damaged:` list above. A sound-only file with a video extension (a voice
memo saved as `.mp4`) waits for no thumbnail: it gets a waveform.

The answer aims at 2 KB at the default `limit`, and at most about 4 KB
with a higher one. Only the arrivals are cut to fit: failing stages,
damaged files and scans are always given in full. When the arrivals do
not all fit, the last line says how many were left out and how to ask:

```
8 more left out to keep this answer short: ask again with a higher limit= (up to 50) or folder= for one folder.
```

With no library named the advice is `library= for one library`; when
none fits, the line begins "The 10 newest arrivals are left out to keep
this answer short".

**A failing stage** is one whose last five files all failed, or that
failed on more than half of at least ten files in the last 24 hours. It
is counted in files, not attempts. A retry of a file that had already
failed before the stage last worked does not count towards "in a row".
The alert clears once five files in a row succeed, unless the new files
after them are mostly failing (five or more, over half failed). A stage
is judged for each library as well as over all, and thumbnails for each
kind of file, and the alert names the part: "Transcribing speech is
failing in GELCO", "Making thumbnails is failing for videos". There is
one alert for a stage at most. The same line is in `overview` (`health`),
which also carries one line for each library whose share is not mounted;
the web app shows the alert at the top of every page and as a card on the
Processing page:

```
Transcribing speech is failing: 6 of 6 files failed in the last 24 hours, 6 in a row since 2026-12-10 14:02 UTC. Error: "open() got an unexpected keyword argument 'metadata_errors'". Fix: PyAV 19 removed an argument faster-whisper passes. Run `framefound update`: it brings the release that holds PyAV below 19 and restarts the workers. Then queue the backlog again, because the scanner stops retrying a file after three failed turns: `framefound ops requeue_transcripts --library <name>` reports, --apply queues.
```

Two errors have a fix written down: that one, and a disk below its
free-space floor. Any other error ends "No fix is recorded for this
error." and, for stages other than thumbnails and proxies, "The
Processing page lists the newest failures." (said once in an answer).

**A damaged file** is one found unusable when it is first read: zero
length, cut short, with no index a player needs (`no moov atom`), or not
readable as the kind of file its name says. It is catalogued so it can be
reported, and a fresh copy over the same name clears it. Every stage
skips it except two: the metadata stage, which looks at the file again,
and the content hash check that **Duplicates** uses. A file that was
already in the catalogue when this arrived is not checked until it
changes.

*Where this stands (2026-12-11):* built and tested on Linux, with SQLite
and stand-in files. None of it has run on the Mac or against the share
yet. The five minutes comes from a clock the tests move by hand, not from
a copy onto the real share, and the reasons a file is called damaged have
not been tried on a real camera's files
([the checks](testing/2026-12-11-december-fixes-mac-checks.md)).

### When a tool says no

Every refusal gives the reason and the next step, in words a person can
act on, and changes nothing. These are the real texts.

**A caller that may not start a scan.** `scan` needs **Allow starting
scans** ticked on the token and an admin's account, and says which is
missing. The box is not ticked, on an admin's token:

```
This token is not allowed to start scans: 'Allow starting scans' is not ticked on it. Signed in as an admin, make a new token on the Security page with 'Allow starting scans' ticked and connect with that one. Until then new files in a hot folder such as To Sort still arrive by themselves within a few minutes.
```

The box is not ticked, and the account is not an admin's:

```
This token is not allowed to start scans: it needs 'Allow starting scans' ticked and it has to belong to an admin account. Ask an admin to make a token on the Security page with 'Allow starting scans' ticked, or to press Scan now on the Libraries page. Until then new files in a hot folder such as To Sort still arrive by themselves within a few minutes.
```

The box is ticked, and the account is not an admin's:

```
This token has 'Allow starting scans' ticked but does not belong to an admin account, and only an admin may start a scan. Ask an admin to make the token on the Security page, or to press Scan now on the Libraries page. Until then new files in a hot folder such as To Sort still arrive by themselves within a few minutes.
```

In the web app's chat panel, where nobody holds a token, an account that
is not an admin's is told: "This account cannot start a scan from this
chat, because only an admin may start one. An admin can press Scan now on
the Libraries page. New files in a hot folder such as To Sort still
arrive by themselves within a few minutes."

A tagging tool without the `tag` scope answers likewise: "This token cannot write tags.
Create one on the Security page with the 'tag' scope (and not for a
read-only account) to propose or decide tags."

**An offline library** (`scan` while the share is away):

```
GELCO cannot be read right now: Library folder is not reachable. Nothing was queued. Check that the share is mounted on the server, then ask again.
```

When the folder is there but empty the reason reads "Library folder is
empty, but the catalogue holds 41,208 files from it — the network share is
almost certainly not mounted." A builder asked to write while the share is
away does not refuse: it keeps the file on the server and says where
([above](#timelines-are-written-to-a-file)).

**A filter that left nothing** is not a refusal, and `find_shots` answers
it the same way: the filter that turned every shot away, what the shots
do have, and so what to loosen ([Choosing shots](#choosing-shots)).

**A moment `build_selects` cannot honour** (the file name and the
numbers vary):

```
MVI_4964.MP4: in_s (20) was given without out_s. Give both to choose the range, or give at_s alone to take the sentence or the shot at that time.
MVI_4964.MP4: at_s (50) is outside the range given, 20 to 22s. Give an at_s inside the range, or leave at_s out and the marker goes at in_s.
MVI_4964.MP4: at_s (200) is at or past the end of the clip, which is 95s long. Give a time before that, inside the clip.
```

When `out_s` was past the clip's end, the second adds "(the clip ends at
60s)" after the range. Before 2026-12-11 each of these built something
wrong without saying so.

**`output_path` from a caller that may not write into a library** is
refused before anything is built. A token without `export`:

```
output_path writes the timeline into a library, and this token does not have Export. Nothing was built. Next: use a token made with "Allow export" ticked on the Security page; or call again without output_path to have the file kept in FrameFound's data folder; or pass return_xml=true to get the XML itself.
```

A token of a read-only account: "output_path writes the timeline into a
library, and this token belongs to a read-only account, which may not.
Nothing was built. Call again without output_path: the XML comes back in
the answer." The chat panel: "The chat panel does not write into a
library, so output_path cannot be used here and nothing was built. Call
again without output_path: the timeline is handed to the operator as a
download in this chat."

**A refused `output_path`** (a path that is in no library):

```
'/Users/dj/Desktop/Dec 10' is not inside a library, so nothing was written. Pass output_path as a folder, or a name ending .xml, inside one: GELCO is /Volumes/GELCO (Y:\ on Windows Desktop); Intel is /Volumes/Intel. A path relative to the library's root works too ('Projects/Dec 10'). Leave output_path out to use the library's output folder.
```

`build_rough_cut` checks the path before it builds, so a refused path
leaves no cut in cut history. The other refusals of a path say as much: a
path with `..` in it ("output_path must be a plain path inside the
library, without '..'; nothing was written. …"), a link that leads out of
the library, a link that points at itself ("… holds a link that points at
itself, so nothing was written. Pass a folder that is really inside
/Volumes/GELCO, or leave output_path out."), a name with nothing before
`.xml`, and a path that two computers' folders both match ("Pass
`profile` to say which computer the path is on."). A folder name that
starts with a dot:

```
'.cache' is a name FrameFound keeps for its own storage (the scanner skips a folder that holds one, and names starting with a dot are hidden), so nothing was written. Pass a folder whose name does not start with a dot, or leave output_path out for the library's output folder.
```

A relative folder with a colon in it, such as `v6: final`, is not
refused: the folder is made as `v6- final` and the answer says so.

The same holds for a name that is not known. A library: "No library called
'Gelko'. Libraries: GELCO, Intel". A folder given to `scan`: "No folder
'To Srot' in the library's top folder. Folders there: Coatesville CC, To
Sort. Nothing was queued. Give the folder's path from the top of GELCO, or
leave `folder` out to scan all of it." A folder given to
`processing_status` without its library: "A folder
is a path inside one library, so say which library 'To Sort' is in:
processing_status(library=..., folder=...). Libraries: GELCO, Intel".

### How big the answers are

Measured through the MCP client the tests use, on test libraries. Real
file names and captions are longer or shorter than the tests', so read
these as sizes of that test data, not as promises; no size has been
measured on the real catalogue or in Claude Desktop.

The builders, in bytes of the whole answer (its text, and its structure
when it carries one):

| Call | With the XML (`return_xml: true`) | By default |
|---|---|---|
| `build_selects`, 29 selects from 12 clips | about 236,000 | about 3,300 |
| `build_rough_cut`, 40 cuts | about 215,000 | about 500 |
| `build_selects`, 60 selects | not measured | under 4,096 |

`find_shots`, in bytes on the wire. `verbose` sends the shots a second
time as structure, so its whole answer is about twice its text. `fields`
sends text lines once, with no structure. The two `fields` rows are 20
shots shown of 24, with captions of 102 characters and three subjects
each; before the line form the same answers were JSON rows sent twice:

| Call | Whole answer | Before the line form |
|---|---|---|
| `find_shots`, 16 shots, `verbose` | 44,623 (text 23,485, about 1,468 a shot) | the same |
| `find_shots`, 20 of 24 shots, `fields` of id, start_s, end_s, caption, score, subjects | 3,369 | 9,622 |
| `find_shots`, the same shots, `fields` of caption, score, subjects | 2,866 | 7,742 |

`processing_status` aims at 2 KB at the default `limit` and stays under
4 KB with the highest (50). These figures were measured on 2026-12-11,
before the answer was grouped and cut to fit, and have not been measured
again:

| Call | Text | Whole answer |
|---|---|---|
| `processing_status`, a folder of 150 files, one damaged, one stage failing, `limit` 10 | 1,868 | 1,968 |
| `processing_status`, no arguments, on the same data (two libraries, 159 files) | 1,998 | 2,099 |

The first two builder rows are printed by
`tests/test_builder_output.py::test_an_answer_for_29_selects_or_40_cuts_is_under_4_kb`
(`pytest -s`), which also fails if either default answer reaches 4,096
bytes. They are rounded because the path of the test's temporary folder
is in every answer and in the XML, so the exact count moves with the
length of that path, by a hundred bytes or so. The left-hand column is
what both tools returned on every call until 2026-12-11, give or take the
new `file` entry. The 60-select row is asserted by the test after it, on
the answer's text, not printed. Sixty is not a ceiling: `moments` takes
up to 300, and `build_selects` holds the text of its short answer under
3,800 bytes by shortening its list of selects
([above](#timelines-are-written-to-a-file)). The `find_shots` and
`processing_status` figures are not printed by a test. The tests assert
limits, not these numbers:
`test_find_shots_dates_and_fields.py::test_a_fields_answer_is_sent_once_and_stays_under_four_kilobytes`
holds the six-field answer for 20 of 24 shots under 4,096 bytes and the
three-field one under 3,072, with no structured content;
`test_find_shots_filters.py::test_fields_cut_a_shot_down_to_what_was_asked_for`
holds a shot with those `fields` under 160 bytes and a `verbose` one over
1,200; and
`test_mcp_processing_status.py::test_the_answer_stays_under_2_kb_for_a_folder_of_150_files`
holds the text of the folder answer under 2,048 bytes at the default
`limit` and under 4,096 with `limit` 50.

### Two ways to get a second opinion

**In conversation** — "look at the last twenty untagged pictures and tell me
what they are." Claude calls `view_media` on each, proposes tags with
`propose_tags`, and you answer on the Tags page or by telling Claude, which
records it with `decide_tag`. This costs nothing beyond your Claude
subscription; the pictures go to Claude as small JPEG thumbnails, one per
call, only while you are asking.

**On the server** — "Review with Claude" on the Tags page, `start_api_review`
here, or the nightly sweep. FrameFound sends thumbnails to the Claude API with
the key on the Security page, and an admission policy decides which answers
are worth your time. Capped by the monthly budget on the same page, enforced
from a ledger of what every call actually cost, *before* the call that would
cross it. [tagging.md](tagging.md) has the details.

---

## Security

- **Authentication is a panel token**, the same credential the Premiere panel
  and the Lightroom plugin use: shown once, stored as a hash, listed with its
  prefix and last use, revocable from the Security page. The MCP SDK's own
  OAuth machinery is not used — a second kind of credential would be a second
  thing to leak.
- **Scopes.** `read` is search, metadata and previews, and building a
  timeline, which without `export` is kept in FrameFound's own data
  folder on the server. `tag` adds queuing suggestions and recording your
  decisions. `export` (**Allow export**) lets the builders write a new
  timeline file (`.xml`) into a library's output folder, or a folder
  named with `output_path`; it never replaces a file and never touches
  an original, and a token without it writes nothing into a library.
  `scan` adds asking the scanner to read a library or a folder now
  (**Allow starting scans**, off unless ticked); it works only for an
  admin's token, checked on every call, so the token loses it the moment
  its owner stops being an admin. Files are read and catalogued, never
  changed. No scope lets a tool change, move, overwrite or remove a file
  in a library. A token made by a **read-only** account cannot tag,
  export or start a scan even with the scope, because the account could
  not in a browser either; its timelines are not written to a file, and
  the XML comes back in the answer instead. Scopes are set when a token
  is made and cannot be changed.
- **The same gates apply.** The connector sits behind Caddy's `/api/*`
  route, the public-access kill switch, and whatever network you reach the
  web UI on. Turn off public access and the connector is off from the
  internet too, on the next request.
- **Every write is logged** with the token's name: proposals, decisions,
  reviews started, scans asked for (`library.scan_requested`) and every
  timeline file written (`timeline.written`, with its path; `fallback:
  true` for a file kept in the data folder, which includes every file of
  a token without `export`). `return_xml` alone writes no file and so no
  row.

---

## When it does not work

| Symptom | Cause |
|---|---|
| `401` with *A FrameFound panel token is required* | No `Authorization: Bearer ffp_…` header, a revoked or expired token, or a typo. Make a new one; the old one is listed as revoked. |
| `403` *Remote access is turned off* | You reached the server from the internet with public access off. Use Tailscale, or turn public access on (not recommended). |
| `propose_tags` says the token cannot write tags | Create a token with **Allow tagging** ticked, from an account that is not read-only. |
| `view_media`: *No thumbnail has been generated* | The picture has not been through processing yet; the Processing page shows the backlog. |
| `view_media` with `ts_ms`: *No frames have been sampled* | The video's frames have not been extracted yet (same backlog); its poster still works without `ts_ms`. |
| `find_shots`: *No analysed shots match: none of the N video clip(s) in scope has been analysed* | Shot analysis reads proxies; the clips in scope have none yet. Run the backfill above with `--make-proxies` for the course; `processing_status` shows what is still waiting. |
| `find_shots`: *… left 0 of N analysed shot(s) in scope* | The shots are analysed; the filter the sentence names left none. The sentence after it says what the shots do have (their capture range, moves, light). Loosen or drop that filter. |
| A capture date finds the wrong hours, and the answer ends *were read as UTC: … has no time zone set* | The library has no time zone. Set it on the Libraries page (**Time zone and folders**), or give the date with an offset. |
| `scan`: *This token is not allowed to start scans* or *… does not belong to an admin account* | Signed in as an admin, make a new token with **Allow starting scans** ticked and put it in the connector. An existing token does not gain the scope, and a token of an account that is not an admin's cannot start a scan whatever is ticked. |
| A builder answers *Written to … That is FrameFound's data folder on the server, not the library* | The token does not have `export`. Make a new token with **Allow export** ticked, put it in the connector and revoke the old one. |
| A builder answers *Could not write to …* | The share was away or the folder not writable. The timeline is kept on the server under `<data folder>/outputs/<library>/`; the sentence names the cause and a next step that fits it. |
| `processing_status` or `overview` says *… cannot be read right now* | That library's share is not mounted on the server. Nothing new is picked up, from a hot folder or a scan, until it is. |
| A builder answers *… is not inside a library, so nothing was written* | `output_path` has to be a folder, or a name ending `.xml`, inside a library. The answer lists each library's root. |
| A short id is refused as *matches more than one asset* | Two assets share the first eight characters; give more of the id (the verbose answer has it whole). |
| The API log says `mcp.unavailable` | The server was installed without the `mcp` extra: `pip install 'framefound[mcp]'` (the Docker image includes it). |

---

## Reference

| | |
|---|---|
| Tools | `framefound/mcp/server.py`, `video.py`, `shots.py`, `ingest.py` (`scan`), `status.py` (`processing_status`); compact answers `compact.py` |
| Timeline files | `framefound/nle/output.py` (where a file goes, the fallback, never overwriting); tests `test_builder_output.py` |
| Capture dates and empty answers | `framefound/nle/shotlist.py` (`capture_bounds`, `why_empty`); tests `test_find_shots_filters.py` |
| Stage health and damaged files | `framefound/processing/health.py`, `integrity.py`; tests `test_mcp_processing_status.py` |
| Shot analysis | `framefound/media/motion.py`, `sun.py`, `shot_vocabulary.py`; `framefound/processing/shots.py`; `python -m framefound.ops.shots` |
| A local model's score | `framefound/nle/shotlist.py` (`shot_looks`, `window_score`, `score_word`); tests `test_mcp_looks.py` |
| Token gate | `framefound/mcp/auth.py` |
| Mount | `framefound/main.py` (`/api/mcp`, stateless streamable HTTP) |
| Decision | [ADR-0020](adr/0020-mcp-connector.md) |
| Tests | `tests/test_mcp.py` — a real MCP client over the real transport, in process; `test_mcp_video.py`, `test_mcp_shots.py`, `test_motion.py`, `test_shots_ffmpeg.py` |
