# FrameFound on a Mac

FrameFound installed as a program on one Mac — no Docker, no second machine.
Everything the containers do runs as background services in your login
session, started when you log in and restarted if they stop, and one
command drives it: `framefound`.

Why not Docker on the Mac: containers there run inside a Linux virtual
machine that cannot reach the GPU, the Neural Engine or the hardware video
encoder, which are the reason to run on Apple silicon. Decision record:
[ADR-0022](adr/0022-native-mac-install.md).

> **Status (2026-11-13): it has run on a Mac.** On 2026-11-13 FrameFound was
> installed on one Apple-silicon Mac mini, the catalogue was brought over
> from the old server with `framefound migrate`, and that Mac is now the
> server in daily use. The old server's app is stopped, not removed.
>
> That first install found three bugs, all fixed in this release:
> Homebrew's rsync was never installed (macOS has an rsync of its own, so the
> installer thought it was there); the `framefound` command was put in place
> only at the very end, so an install that stopped early told you to run a
> command that did not exist yet; and PostgreSQL would not start as a
> background service, because macOS starts those with no language setting
> (a locale). The fixes are unit-tested and have **not yet run on that Mac**:
> they arrive with its first `framefound update`, which needs one step by
> hand ([Updating](#updating)).
>
> So, exactly: **run on a Mac** — the install, the migration (three
> libraries on NAS shares), and serving the catalogue since. **Not yet run on
> a Mac** — `framefound update`, the two new `framefound doctor` lines
> (`locale`, `rsync`), and everything under
> [Local AI models](#local-ai-models). Nothing has been reported from that
> Mac, either way, about the other commands on this page (moving the store
> or the proxies, restoring a backup); they are unit-tested.
> `framefound doctor` and the logs in `~/FrameFound/logs` are where a problem
> shows.

## Install

You need [Homebrew](https://brew.sh), and the NAS connected in Finder.

```bash
git clone https://github.com/SixGricks/FrameFound ~/FrameFound/src
```

```bash
bash ~/FrameFound/src/infrastructure/mac/install.sh --store "/Volumes/Photos/Framefound"
```

That is the whole install. It takes a few minutes: Homebrew installs
Postgres (with pgvector), Valkey, Caddy, Node, ffmpeg, exiftool and rsync;
the `framefound` command is put in place; the web app is built; the
services start. It ends by printing the address (`http://localhost:8080`)
and is safe to run again at any time.

Three things about it are worth knowing, each learned from the first real
install:

- **A tool counts as installed only where the background services will
  look for it**: Homebrew's folders (`/opt/homebrew/bin`, `/usr/local/bin`)
  and the system's own. Your Terminal's PATH is not what is asked. A Node
  from nvm or an ffmpeg from conda is found by the Terminal and not by a
  service, so Homebrew's is installed beside it. **rsync is always
  Homebrew's**, even though macOS has one: the system's is an older kind
  that lacks options `framefound migrate` and `framefound proxies move` use,
  so it does not count and Homebrew's is installed next to it.
- **The `framefound` command is there early**: straight after the tools and
  the settings file, before the database, the web build and the services.
  If a later step fails, the command is still there, and `framefound doctor`
  can say why. If the install says the command is somewhere "this Terminal
  does not look", Homebrew is not on that Terminal's PATH yet: type the full
  path it gives (`/opt/homebrew/bin/framefound …`), or open a new Terminal
  window after doing Homebrew's own "Next steps".
- **Every service is started with a UTF-8 locale** (`LC_ALL` and `LANG`,
  both `en_US.UTF-8`, the one the database is created with). macOS starts
  background services with no locale at all, and PostgreSQL will not start
  without one: its log repeats "postmaster became multithreaded during
  startup" while the same command works from a Terminal, which sets a locale
  itself. Nothing needs setting; `framefound doctor` has a `locale` line
  that says what the services are given.

`--store` is the folder for everything bulky — video proxies, slideshow
videos, listing exports, basemaps and the second copy of each backup — here
a `Framefound` folder on the NAS's Photos drive. The drive has to be
connected; FrameFound makes the folder, and a folder inside it for each
kind. (If it is not connected the install still finishes, and ends by saying
the store was not set. If the folder turns out to be on the Mac's own disk
— which is what a share that is not connected can look like — the install
asks before using it; `--yes` answers in advance.) Leave `--store` off to
keep everything on the Mac, and add or change it later
([Bulk storage](#bulk-storage)). Keep the checkout out of Desktop, Documents
and Downloads: macOS keeps background services out of those.

## Bring the old server over

Three things first, on the Mac:

1. **Let the Mac reach the old server without a password**, once:
   `ssh-copy-id framefound@192.168.1.193`.
2. **Connect every library's share in Finder**, and note each one's name
   exactly as Finder shows it.
3. **Do not create an account on the new install.** Leave the first-time
   setup alone: the accounts come over with the catalogue, and the
   migration refuses to start if this install already has one ("This
   install already has a catalogue with users in it"). If you did make one,
   `--replace` overwrites what is here with the old server's.

Then:

```bash
framefound migrate --from framefound@192.168.1.193
```

**Share names are taken exactly as written, capitals and spaces included.**
The old server saw every share under `/media` (`/media/intel`); the Mac
mounts each under `/Volumes` with the name Finder shows. Left to itself the
migration looks for `/media/intel` at `/Volumes/intel`, which is not where
a share Finder shows as `Intel` is: treat the names as case-sensitive. So
give one `--map` for every library whose share is named differently here
than on the old server, a different capital letter included:

```bash
framefound migrate --from framefound@192.168.1.193 \
  --map "/media/intel=/Volumes/Intel" \
  --map "/media/gelco=/Volumes/GELCO" \
  --map "/media/promo=/Volumes/Promo Video"
```

A name with a space in it needs nothing more than the quotes. The path on
the right is what is recorded as the library's folder, as typed.

It shows the plan — each library's old path and where it is on this Mac —
and asks before doing anything. **Read the plan before saying yes**: a
library whose folder was not found is marked `<- absent on this Mac`. Say
no, add or correct its `--map`, and run it again; nothing has been changed.
(A library with no place at all is refused outright, with the `--map` to
add.) Then it:

1. copies the thumbnails, frames, transcripts and proxies **while the old
   server keeps running** — and, when the install has a store, the old
   server's slideshow videos, listing exports and basemaps straight into
   it rather than through the Mac's disk;
2. stops the old server's app, copies the catalogue, and copies whatever
   changed during step 1;
3. rewrites each library's path (`/media/intel` → `/Volumes/Intel`), carries
   the settings that must not change, and starts FrameFound here.

You sign in with the same account. Nothing on the old server is deleted;
`docker compose up -d` there brings it back exactly as it was.

Afterwards:

- `framefound doctor`
- **Add each NAS share to Login Items** (System Settings → General → Login
  Items). Without that, a restart of the Mac leaves the shares unconnected
  and every library reads as offline until each is opened in Finder again.
- **Premiere on this Mac**: double-click
  `~/FrameFound/premiere-panel/FrameFound-<version>.ccx`; the panel is then
  under Window → UXP Plugins ([panels.md](panels.md#installing-the-premiere-panel)).
- **Point the other machines at the Mac**: browsers, the Premiere panel and
  the Lightroom plugin use `http://<the Mac's local hostname>.local:8080`
  (the name is under System Settings → General → Sharing). The tokens still
  work — they came over in the catalogue.
- **Claude on the Mac itself** keeps its connector settings in
  `~/Library/Application Support/Claude/claude_desktop_config.json`. Claude
  writes that file again when it quits, so an edit made while it is open
  can be lost: quit Claude, edit the file, open Claude again. What goes in
  it is in [mcp.md](mcp.md#connecting).
- The catalogue arrives at whatever schema the old server was on and is
  brought up to date on first start, so maintenance steps that were waiting
  on a deploy now run here:
  `framefound ops pair_proxies --apply`, then `framefound ops shots backfill`.
  With no `--library`, the backfill does every library in turn, by name
  (one that fails does not stop the next); `--library NAME` does one.
- When you are sure, on the old server: `cd framefound && docker compose down`.

## Day to day

| | |
|---|---|
| `framefound status` | what is running |
| `framefound doctor` | is everything healthy, one line per thing |
| `framefound open` | the web app |
| `framefound logs worker-media` | follow one service's log |
| `framefound restart` | after editing the settings file |
| `framefound update` | back up, pull the latest release, rebuild, restart ([Updating](#updating)) |
| `framefound storage` | where the bulky files live, and whether that drive is connected |
| `framefound panel` | the Premiere panel as a `.ccx` to double-click, in `~/FrameFound/premiere-panel` ([panels.md](panels.md#installing-the-premiere-panel)) |
| `framefound backup` | a catalogue backup now (one is taken nightly) |
| `framefound restore <archive>` | replace the catalogue with a backup's |
| `framefound ops <tool> …` | the maintenance tools the docs give as `docker compose exec` commands |

Everything is in `~/FrameFound`:

| | |
|---|---|
| `framefound.env` | every setting, with comments |
| `pgdata/` | the catalogue (Postgres) |
| `data/` | thumbnails, frames, transcripts, `backups/` — and the bulky files too, until they have a store |
| `models/` | the vision and transcription models, and the AI models you add (`library/`) — or, once the library is in the store, a copy of each one that has a role (`local-ai/`) |
| `runtimes/` | the software that runs AI models, one folder per version ([Local AI models](#local-ai-models)) |
| `logs/` | one log per service |
| `src/` | the code |

## Updating

From the web app: **Manage → System → FrameFound update**. *Check for
updates* asks the release's server what is new and lists it; *Update* does
what the command below does, after asking once. Both buttons are for
administrators. The update restarts every service, the web app included,
so the page says "FrameFound is restarting" for a few minutes and comes
back by itself; what the update says as it runs is shown on the page and
kept in `~/FrameFound/logs/update.log`. If it does not finish, the end of
that log is on the page with the reason. The button is not offered when a
file edited on this Mac is in the release's way (see below): that still
needs the Terminal. On an install that was not made by `framefound
install` (the containers), the section says how that install is updated
and has no button.

From Terminal:

```bash
framefound update
```

`framefound update` backs up the catalogue, then pulls the latest release
into `~/FrameFound/src`, rebuilds and restarts. The backup comes first
because a release that changes the shape of the catalogue changes it as
FrameFound starts, on your real data, and the nightly backup may be most
of a day old. It is the same backup `framefound backup` takes, kept and
copied off the Mac the same way ([Backups](#backups)), and the update says
where it was written (`Backup written: …/framefound-….tar.gz`).

**If the backup fails**, the update stops before anything is pulled or
changed, and says why. Put that right (most often PostgreSQL is not
running: `framefound doctor` says) and update again. Only if a backup
cannot be taken and the update cannot wait, `framefound update
--skip-backup` updates without one. Only the backup on the Mac counts
here: if the copy off the Mac fails (the NAS is full or drops part way),
the update says so, names the backup it wrote on the Mac, and goes on.

**If a file was edited on this Mac** and the new release changes the same
file, the update stops before anything is changed. It names the file, says
that an update never overwrites an edit, and gives the lines to type: put
the edit to one side (`git -C ~/FrameFound/src stash`), update, then drop
it (`git -C ~/FrameFound/src stash drop`) if the release already does what
the edit did, or make the change again by hand. It never discards an edit
for you. Do not put a set-aside edit back with `git stash pop`: where the
edit and the release changed the same lines, git writes both versions into
the file and FrameFound cannot start from it
(`git -C ~/FrameFound/src checkout HEAD -- <file>` puts the release's file
back; the edit stays in the stash). An edit to a file the release does not
touch is simply kept. A checkout with changes of its own committed on this
Mac, which the release does not have, is told so, with the line that puts
them on top of the release. If git stops for any other reason (no network,
say), the update says FrameFound is running as it was, with git's own
message above. Should that happen just after an edit was put to one side,
the edit is out of the code and the release never arrived: that is the one
time `git -C ~/FrameFound/src stash pop` is right, because nothing came in
for it to collide with. It puts the edit back until the update can be
tried again.

**Once only: an install made before this fix** — the first Mac install,
2026-11-13. That release's `update` cannot explain a refused pull: it ends
on git's own message and `framefound: git failed (exit 1)`, with nothing
changed. The Mac it ran on has the locale fix as an edit by hand to
`apps/server/framefound/native/services.py`, which this release changes
too, so its first update is refused. The release contains that fix, so
nothing of the edit is needed. If `framefound update` was tried before
any of this and failed, nothing was changed: start here all the same. On
that Mac, once, one command at a time, reading what each says before
typing the next.

That first update runs the release already on the Mac, whose `update`
does not back up before it pulls (backing up first arrives with this
release), and this release's catalogue changes run on your real data as
it starts. So step 1 is not optional.

1. Take a backup:

```bash
framefound backup
```

2. Put the edit to one side:

```bash
git -C ~/FrameFound/src stash
```

3. Update:

```bash
framefound update
```

4. **Only if the update succeeded** — it ends with `FrameFound is
   running:` and an address, and no line beginning `framefound:` and
   ending `failed` — throw the edit away. The release has the fix in it
   now.

```bash
git -C ~/FrameFound/src stash drop
```

**If the update failed**, do not type that line, and do not restart
FrameFound or the Mac. Put the edit back instead:

```bash
git -C ~/FrameFound/src stash pop
```

That puts the locale fix back, so PostgreSQL still starts. It matters
because every service reads the file each time it starts: while the edit
is set to one side, a restart, a reboot, or launchd restarting a service
that stopped would start PostgreSQL without the fix, which is the original
fault (it does not come up, and nor does the catalogue). Then try the four
steps again another day, from the backup.

That is for the usual failure, which ends `framefound: git failed (exit
1)`: git could not fetch the release (no network, say), so nothing came
in and the edit has nothing to collide with. **If it got further** (it
ends `framefound: uv failed`, or with a message from the new release's
install), the release is in with its own fix: do not `stash pop`, which
would write the edit and the release into the same lines; run
`framefound update` again, and type step 4 when it succeeds. To tell the
two apart, ask whether the release's fix is in the code:

```bash
git -C ~/FrameFound/src grep -l LC_ALL -- apps/server/framefound/native/services.py
```

It prints nothing when the release never arrived (so `stash pop`), and
the file's name when it did (so update again).

After step 4, `framefound doctor`'s `locale` line reads `en_US.UTF-8 for
every background service`.

From this release on, an install explains itself.

**After the December fixes update** (the release of 2026-12-11:
[roadmap.md](roadmap.md), CHANGELOG). None of it has run on a Mac yet, so
this is also the first test of it; the checks to make as you go, with what
each should show, are in
[testing/2026-12-11-december-fixes-mac-checks.md](testing/2026-12-11-december-fixes-mac-checks.md).
In order, one command at a time:

1. Update. The catalogue gains its new columns (migration 0037) as
   FrameFound starts; no existing row is changed by that.

```bash
framefound update
```

2. See that the scanner is listing the hot folders. Its log should have a
   line from this start with `"event": "scanner.hot_folders"` and
   `"every_seconds": 180`.

```bash
framefound logs scanner
```

3. In the web app, Libraries → each library → **Time zone and folders**:
   set the **time zone** (`America/New_York` for GELCO), and check that
   the hot folders box names where new footage is copied to (**To Sort**
   unless you change it). From here on new files are placed by that zone.
   Files already catalogued are not touched by this.
4. Report only, nothing is changed: how many clips have no frame count
   yet, and what the counts would be. Start small.

```bash
framefound ops frame_counts --library GELCO --limit 200
```

5. Report only, nothing is changed: which capture times would move, by
   camera, and why. Keep the file. (When the times are stored in step 6,
   the tool also writes its own record of every old and new time, a CSV
   under `~/FrameFound/data/capture_times/`.)

```bash
framefound ops fix_capture_times --library GELCO --all > ~/gelco-capture-times-report.txt
```

6. **Only when you have read both reports and decided to go ahead:** the
   two commands again with `--apply`, the first without `--limit 200`, so
   that every clip gets its count, and the second without the `> file`,
   so that the report of step 5 is kept. These are the two steps that
   change the catalogue ([Capture times and frame counts](#capture-times-and-frame-counts)).
7. A new token for Claude, made while signed in as an admin: Security →
   Panel tokens → **Claude (MCP connector)**. Tick **Allow export** so
   that the timelines Claude builds are written into the library's output
   folder on the share; without it they are kept in
   `~/FrameFound/data/outputs/<library>/`. Tick **Allow starting scans**
   if Claude should be able to have a folder scanned now; that works only
   for an admin's token. Put the new token in Claude's connector settings
   in place of the old one and revoke the old one. An existing token does
   not gain either box.
8. If the top of the page says **Transcribing speech is failing**, the
   likely cause is the backlog from before the PyAV fix, still not queued
   again; the card on Processing quotes the error, which for that one
   names `metadata_errors`. It goes away once five transcriptions in a
   row succeed
   ([When something is wrong](#when-something-is-wrong) has the command).

Every other library that has cameras set to local time needs steps 3 to 6
of its own.

## New footage and timelines

> **Status (2026-12-11):** built and tested on Linux with stand-in files.
> None of this section has run on a Mac or against a share.

**New footage is worked on first.** A file in a hot folder, or in any
folder named **Interview**, has its proxy, frames and transcript made
ahead of whatever else is waiting. Jobs already running finish first.

**New footage arrives by itself.** Each library has **hot folders**: the
folders new footage is copied into, **To Sort** unless the library's
settings say otherwise (Libraries → the library → **Time zone and
folders**, one folder a line; an empty box turns it off). The scanner
lists them every three minutes, also while a long scan is running, and a
file that has stopped changing is catalogued (two looks ten seconds apart
must agree). So footage copied in from another computer is in the
catalogue inside five minutes with nobody pressing **Scan now**, as long
as the share is mounted. This does not lean on macOS telling FrameFound
about the change: a network share does not report what another computer
copied onto it. Everywhere else in a library is still read by its
scheduled scan, by **Scan now**, or by Claude's `scan` tool. A file a
scan finds too fresh (changed in the last minute) is not left for the
next scan: it is watched every few seconds and catalogued once it has
stopped changing.

Two limits. A copy that sets the file's full length first and then stalls
for more than ten seconds can be catalogued part-written; when the copy
ends the file's date changes, so the next hot-folder pass or scan reads
it again and any "damaged" mark is dropped. And a file dated ahead of the
Mac's clock (a camera clock running fast) is catalogued like any other,
with a `stability.dated_ahead_of_clock` line in the log; an empty file
dated ahead waits until the clock has passed its date by five minutes.

In the scanner's log (`framefound logs scanner`). Each line of a log is
one JSON object; `event` names what happened and the other fields say what
about:

```
{"library": "GELCO", "folder": "To Sort", "files": 1, "event": "hot.offered", "level": "info", "timestamp": "…"}
```

| `event` | Other fields | Means |
|---|---|---|
| `scanner.hot_folders` | `every_seconds` (180) | at start: how often the hot folders are listed |
| `hot.offered` | `library`, `folder`, `files` | a pass found files it had not seen |
| `watcher.processed` | `path` (`To Sort/<name>`), `action` (`new`; `known` for a file a scan or a job had already catalogued unchanged, which is not processed twice) | one of them is in the catalogue |
| `hot.folder_problem` | `library`, `folder`, `reason` | something is wrong with a hot folder: it is not there, the share is away, it or a folder inside it cannot be entered or listed, or it holds more than 5,000 files (the first 5,000 were listed and the rest wait for the scheduled scan). The folder is skipped and the others are still listed. Said once, and `hot.folder_ok` when it is right again |
| `scan.zero_length` | `path` | an empty file, untouched for five minutes, was catalogued as damaged |
| `stability.dated_ahead_of_clock` | `ahead_seconds`, `size_bytes` | a file dated ahead of the Mac's clock was let through; check the camera's or computer's clock |
| `scan.crashed`, `scan.abandoned` | | a scan stopped on an error and was recorded as failed. What it had catalogued is kept; scan again to carry on. No restart is needed |
| `scan.too_fresh_not_handed_on` | `library`, `files`, `of` | a scan could not hand some of its too-fresh files to the watch queue |
| `watcher.candidate_failed` | `path`, `put_back` | one file in the watch queue failed; the others due in that pass are taken at the next |
| `relocate.stages_queued_again`, `relocate.stage_not_queued` | | a moved file was found, and the stages that had given up on it were queued again (or one was not) |

**A file moved before it was processed is found.** Sorting a file out of
To Sort while its proxy or transcript is still waiting no longer fails the
job: the worker looks through the same library for a file of that name
with the same size and the same first and last megabyte, takes the new
path and goes on (`relocate.rebound` in that worker's log, with how many
folders it listed and how long it took). A renamed file is not found this
way; the next scan finds it, as before. A stage that gave up because the
file was not reachable is queued again when the file is found at its new
path, by a scan, the watch queue or a later job. That includes the proxy
stage, so **Reprocess** is not needed after such a move.

**Settings**, in `~/FrameFound/framefound.env`, then `framefound restart`.
None of them needs setting; these are the defaults.

```
FRAMEFOUND_HOT_FOLDER_SECONDS=180
FRAMEFOUND_RELOCATE_SECONDS=20
FRAMEFOUND_RELOCATE_MAX_DIRS=3000
FRAMEFOUND_RELOCATE_REMEMBER_SECONDS=300
```

- `FRAMEFOUND_HOT_FOLDER_SECONDS`: how often the hot folders are listed.
  Held between 120 and 240 (two to four minutes) whatever is written
  here; 280 or more becomes 240. The top is 240 so that five minutes
  holds: the worst case is about the interval plus three turns of the
  scanner loop, each a 5-second sleep plus its work.
- `FRAMEFOUND_RELOCATE_SECONDS` and `FRAMEFOUND_RELOCATE_MAX_DIRS`: one
  search for a moved file stops after this many seconds or this many
  folders, whichever comes first. If a worker's log shows job errors that
  say a search "stopped after", raise them. 0 in either turns the search
  off, and a file that is not at its path is flagged missing at once.
- `FRAMEFOUND_RELOCATE_REMEMBER_SECONDS`: how long a worker remembers that
  a file could not be found, so the several jobs waiting for it do not
  each search again.

**Timelines are written onto the share**, for a token with **Allow
export**. A rough cut or selects that Claude builds with such a token is
written to the library's **output folder**: `_framefound`
at the top of the library (`/Volumes/GELCO/_framefound/`), or the folder
named under **Time zone and folders** → Output folder (a folder name that
starts with a dot is refused there). Nothing there is
ever overwritten; a name that is taken gets ` (2)`. The account FrameFound
runs as has to be able to make a folder and a file at the top of each
library. If it cannot, or the share is away, the timeline is kept in
`~/FrameFound/data/outputs/<library>/` and the answer says why and what to
do next ([storage.md](storage.md#timelines-in-a-library),
[mcp.md](mcp.md#timelines-are-written-to-a-file)). A token without
**Allow export** writes nothing into a library: its timelines always go
to `~/FrameFound/data/outputs/<library>/`. The chat panel in the web app
writes no file and hands the timeline over as a download. If FrameFound
is stopped in the middle of a write, an empty `<name>.xml` and a hidden
`.<name>.<random>.part` file can remain in the output folder; both are
safe to delete by hand.

**Damaged files and failing stages** show on Manage → Processing: a card
for each stage that is failing, with the error and what to do, and a
**Damaged files** list with what is wrong with each. A failing stage is
also an alert at the top of every page, and it names the part when only
one library or one kind of file is failing ("Transcribing speech is
failing in GELCO", "Making thumbnails is failing for videos"). A damaged
file that has since been deleted or moved is no longer listed; one on a
share that is not mounted still is. **Reprocess** on a damaged file
clears the mark only when the file could be read at that moment and
nothing is wrong with it. If the share or ffprobe fails then, the file
stays damaged: press Reprocess again when the share is back.

## Capture times and frame counts

> **Status (2026-12-11):** built and tested on Linux with stand-in files.
> Neither tool has run on a Mac, against a share, or on a real camera's
> files.

Two tools go back over what is already in the catalogue. Both follow the
same rule: **run without `--apply`, they report and change nothing; with
`--apply` they store.** Read the report first, every time. Neither opens a
file for writing, and neither decodes a clip.

**The library's time zone.** A camera's clock shows local time, and most
files do not say which zone that was. Each library has a time zone
(Libraries → the library → **Time zone and folders**): the zone its
cameras' clocks are set to, as a name such as `America/New_York`. A file
that states its own offset is placed by that; a time the file marks as
UTC is left as it is when the camera is known to write real UTC (a DJI
drone, an iPhone) or the file names no camera; anything else is read as a
wall clock in the library's zone, daylight saving included
([ADR-0025](adr/0025-capture-time-zones.md)). With no zone set, a time
without an offset is still read as UTC. A date within two days of
0001-01-01 or 9999-12-31 is a clock that was never set, and gives no
capture time. Two kinds of exception are kept
in the library's capture-time rules, which the page shows and does not
edit (they are set through `PATCH /api/v1/libraries/{id}`,
`capture_time_rules`): a folder shot in another zone,
`{"folders": {"<folder>": "<zone>"}}`, and a camera whose files should be
read another way,
`{"cameras": {"Canon EOS R8": "wall-clock"}}` or `"utc"`. Folder and
camera names in the rules are compared without regard to case or to how
accents are stored; the same name in two forms is refused as listed
twice.

**`framefound ops fix_capture_times`** places the capture times of files
already catalogued, and works out the sun and the light class again for
the shots of each clip that moves.

```bash
framefound ops fix_capture_times --library GELCO
```

| Option | |
|---|---|
| `--library LIBRARY` | The library, by name. Required |
| `--zone ZONE` | The zone its cameras' clocks are set to, for a library that has none yet; `--apply` stores it on the library |
| `--folder FOLDER` | Only files under this folder of the library: the folder's path inside the library. Capitals do not matter, and a folder that matches nothing is said in the report |
| `--camera CAMERA` | Only cameras whose make and model, as catalogued, contain this |
| `--limit LIMIT` | Stop once this many files need storing |
| `--all` | List every file and shot that changes, not the first few of each camera |
| `--reread` | Open every file again, kept reading or not, including files of rows with no capture time. This is the way to give such a row a time |
| `--relight` | Work out the sun for every clip looked at, moved or not |
| `--apply` | Store it (default: report) |

The report says, camera by camera, what that camera's files get and why,
how that checks against anything else the file offers (its own offset, a
GPS time), and lists the capture times that would change and the shots
whose sun would. It ends `Dry run: nothing was changed. N file(s) and M
shot(s) to store; re-run with --apply to store them.` With `--apply` it
ends `Stored: …`, and a second run prints `Nothing to change.` Files it
cannot reach are counted under `could not be reached` and left alone, so
run it with the share mounted; a file it may not look at (permission
denied, a stalled share) is counted there too. Rows with no capture time
are counted as `have no capture time on record (--reread opens them)`.
**Reprocess** does not give such a row a time: it reads metadata again
only for a file marked damaged. A file that changed on disk is read again
by the scanner. Progress goes to the Terminal each time another 500 files have
been opened; a file whose reading is already kept is not opened and does
not count.

**The record of what was replaced.** Before `--apply` stores anything it
writes every file whose capture time moves to a new CSV file in
`~/FrameFound/data/capture_times/` (`capture_times` under
`FRAMEFOUND_DATA_DIR`), named `<library>-<UTC time>.csv`, with the
columns `path`, `old_utc`, `new_utc` and `rule`. A file is never
overwritten. The line after `Stored:` names it ("The time each of those
files had before, and its new one, are in …"), and so does the audit row
(`record`). No file is written when no time moves. If it cannot be
written, nothing is stored and the tool ends with exit code 1: "Not
stored: the list of old and new times could not be written under … .
Nothing was changed. Check that the data directory is there and can be
written to, then run this again."

If the library already has a zone, leave `--zone` out. A `--zone` that
differs from the library's is refused when storing ("Not stored: …"):
change the zone in the library's settings instead. With no zone at all, a
file that states its own offset can still move, and so can a file that
holds both a container time and an XMP or EXIF CreateDate with no offset:
it is now read from its container
([ADR-0025](adr/0025-capture-time-zones.md)).

The tool also says what it does not redo: positions lent to files with no
GPS were matched by the old times
([location.md](location.md#after-capture-times-are-corrected) says how to
match them again), a cut already built keeps the light its shots had, and
what a local model wrote about a shot was written beside the old light. It
writes one row to the audit log, `capture_times.fixed`.

**`framefound ops frame_counts`** fills in the number of frames each video
really holds, for clips catalogued before FrameFound kept it. New files
get theirs as they are read. Timelines use the count for a clip's length,
so run this before relying on the frame numbers of older clips.

A count is stored only when it agrees with the video stream's own length
(within 1.5 frames), is no more than 2,147,483,647, and the picture
starts within half a second of the file's start. Files trimmed without
re-encoding, fragmented MP4s, files with a damaged table, Matroska and
transport streams get no count, and cuts use their duration. A stored
count is used for cuts unless the clip has a variable or off-nominal
frame rate, the count is more than 1.5 frames above duration times rate
or under half of it, or the clip has no frame rate on record.

```bash
framefound ops frame_counts --library GELCO --limit 200
```

| Option | |
|---|---|
| `--library LIBRARY` | Only this library (by name) |
| `--limit LIMIT` | Ask about at most this many files |
| `--after FILE` | Only files that sort after this one, named as the report prints it (for example `'GELCO/To Sort/DJI_0027.MP4'`) |
| `--apply` | Store the counts (default: report) |

It asks ffprobe for each file's count, one file at a time, reading the
file's header only, and needs the share mounted and ffprobe installed.
Without ffprobe it says so and stops; with the share away it does not
stop, and lists each file it could not open under `Could not be read`.
The report says how many it would fill (`To fill: N`), how many of those
differ from duration times rate, and which files have no count or could
not be read. Two more parts name files whose count will not serve:
`Of those, N will not be used for cuts, which keep using the duration
for these files:` with a count for each reason (`variable frame rate`,
`more frames than its duration holds`, `under half the frames its
duration holds`, `no frame rate on record`), and `Count not kept: N (not
the length of the file's picture; cuts keep using the duration for these
files)` with a sentence for each file, such as "it lists 615 frames, and
its picture is 600 frames long". It ends `Dry run: N to fill. Re-run with
--apply to store them.` A count already stored is never changed.

A run with `--limit` prints `Last file asked: <file>` and, when more are
left, `To carry on from there, add: --after <file>`. Files that get no
count are asked again by every run, which is why `--after` exists: paste
the hint to go on from where the last run stopped.

`--apply` stores as it goes, 200 files a commit, and holds no database
transaction open while files are read. A run that is cut short keeps what
it stored, and the next run asks only about what is left. Audit log:
`frame_counts.filled`, with `count_not_kept` and, for a run cut short,
`interrupted: true`.

**`framefound ops glossary`** adds found names to a library's glossary and
puts the transcripts it already has right. The same is on the web app, on
the library's **Glossary** section (*Add found names*, *Check existing
transcripts*, *Change these transcripts*); the command adds
`--folders-under` and `--folder`.

```bash
framefound ops glossary --library GELCO                    # what the saved glossary would change
framefound ops glossary --library GELCO --seed             # ... with the names found for GELCO added
framefound ops glossary --library GELCO --seed --apply     # save the names and change the transcripts
framefound ops glossary --library GELCO --seed --folders-under Courses
```

Without `--apply` nothing changes: the report lists the names it would
add, then each spelling it would replace with a count, then a few lines
before and after. `--seed` adds the list kept for the library, the names
on its lower-third graphics (`Graphics/LT_*.png`) and, with
`--folders-under`, the name of each folder directly inside that folder
(a leading or trailing date is taken off). Names already in the glossary
are left as they are. `--folder` keeps the transcript changes to files
under one folder. What speech recognition wrote is kept beside every
changed line, and transcripts that came from a subtitle file are not
touched. Audit log: `glossary.applied`.

**`framefound ops ingest_times`** says how long each ingest stage took on
a batch of files: reading details, thumbnails, proxies, frames,
transcription, shot analysis. The same report is on the web app
at **Manage → System → Ingest times** (pick the library, a day or a
folder, and *Show times*); the command adds the catalogued window and a
list of files such as a sort log. It reads the start and finish times every
job has recorded; it opens no file, queues nothing and changes nothing, so
it can be run at any time, and run again after a change to compare.

```bash
framefound ops ingest_times --library GELCO --captured-on 2026-12-10
framefound ops ingest_times --library GELCO --folder 'To Sort' --slowest 3
framefound ops ingest_times --library GELCO \
    --paths-file '/Volumes/GELCO/_sort-logs/_sort_log_2026-12-10.csv'
```

`framefound ops benchmark ingest …` is the same command.

- **Choosing the batch.** `--captured-on` is one day in the library's
  time zone; `--captured-after` and `--captured-before`, or
  `--indexed-after` and `--indexed-before` (when the file was catalogued),
  take a date or a time. `--folder` is a folder inside the library.
  `--paths-file` is a list of files, one a line, or a sort log, whose `to`
  column is read; files it names that are not in the catalogue under that
  path are counted and the first few named.
- **What is printed.** Videos, stills and sound files apart. For each
  stage: how many files, the median, the p95, the slowest and the total.
  For proxies, transcription and shot analysis on video, "x real time" is
  the footage handled for each second of work (2.0x is twice as fast as
  the footage plays). `--slowest N` names the N slowest files of each
  stage. `--json` prints the same figures as JSON.
- **Which run counts.** A file's newest successful run of a stage. Failed
  and skipped attempts are counted beside it and not timed; jobs still
  running are left out and said.
- **What it cannot say.** A stage's time is the worker's time on the
  file, not the wait in the queue: that shows in "Catalogued to last stage
  done". Time spent reading the share and memory use are not recorded
  anywhere, so they are not here.

## Bulk storage

The Mac's own disk is small and shared with Adobe, so the large, rarely
read files go to the store: video proxies, slideshow videos, listing
exports, basemaps, and a second copy of each backup, each in a folder of
its own inside it. What every page reads — thumbnails, frames, transcripts
— and the catalogue itself stay on the Mac, where they are fast.

`framefound storage` shows where each kind is, how much there is, and
whether its drive is connected. The **Storage** page in the web app shows
the same, and is where things are changed without a terminal:

- **No store yet?** Set the bulk folder on the Storage page, or run
  `framefound install --store "/Volumes/Photos/Framefound"` (the whole
  install again, so a few minutes). Nothing is moved: a kind with no files
  yet starts in the store, and one that has files stays on the Mac until
  you move it.
- **Move one kind** — on the page, or
  `framefound storage move renders "/Volumes/Photos/Framefound/renders"`.
  It copies (never deletes), checks the copy and switches over, with
  nothing restarted. The page shows how far it has got and can be closed
  meanwhile. The old copies stay until you choose Remove old copies there.
  One move runs at a time, from the page or the terminal, and a move is
  refused up front if the files will not fit — moving something back onto
  the Mac's own disk included.
- **One kind somewhere else** works the same way: proxies on an external
  SSD for faster scrubbing while the rest stays on the NAS, say.
- **Change the store itself** the same two ways. Editing
  `FRAMEFOUND_BULK_DIR` in `framefound.env` does not: the folder is
  recorded in the data folder when it is set, and that record is what is
  followed.

The store is a share that can be away. While it is, only what lives there
stops, and says so — a slideshow's video "is not connected" rather than
gone — and everything else carries on. What was asked for meanwhile is
asked for again when the share is back; nothing restarts by itself:

- a slideshow or an export started while it was away stopped with that
  reason: press Render or Export again;
- clips that arrived meanwhile have no proxy: `framefound proxies rebuild`
  makes them;
- a basemap that finished downloading meanwhile is kept on the Mac: choose
  Download again and it is put in place, not downloaded twice.

FrameFound puts a small marker file in each of its folders and writes only
where it finds one, so a share that is not connected can never be mistaken
for an empty folder and filled on the Mac's own disk. The marker also keeps
the scanner out: the store can sit on the same drive as your photographs
and is never catalogued. The details are in
[storage.md](storage.md#bulk-storage-a-folder-per-kind).

## Proxies

Proxies are most of the bulk by size. They live in the store's `proxies`
folder unless you say otherwise:

```bash
framefound proxies move "/Volumes/Fast SSD/FrameFound Proxies"
```

copies the proxies (never deletes), checks the copy, switches FrameFound
over and restarts the workers; the command prints how to remove the old
copies. `framefound proxies` shows where they are now. It is the older of
two ways to do the same thing — the Storage page and `framefound storage
move proxies <folder>` restart nothing — and whichever was used last is the
one that stands. `install.sh --store … --proxies …` sets both at once.

An install made with `--proxies "/Volumes/Photos/Framefound/proxies"`
before there was a store needs no move: set the bulk folder to
`/Volumes/Photos/Framefound` and the proxies are already in their place.

If a proxy drive is lost rather than moved: `framefound proxies move <new
folder> --empty`, then `framefound proxies rebuild`. The rebuild queues
every proxy that should exist and does not: the ones on record whose file
is gone, and the videos that never got one because the store was away when
their turn came.

## Backups

A catalogue backup is taken nightly into `~/FrameFound/data/backups` (the
newest 14 are kept). That is the same disk as the catalogue, so each one is
also copied off the Mac: into the store's `backups` folder, with nothing to
set. Without a store — or to keep the copies somewhere else — name a folder
in `framefound.env`:

```
FRAMEFOUND_BACKUP_COPY_DIR=/Volumes/Intel/FrameFound Backups
```

`framefound doctor` warns until one or the other is in place, and when the
folder is not connected (that night's copy is skipped and said so; the
backup on the Mac is still taken). Each archive includes the settings file,
and with it the key that unlocks stored secrets — treat the folder
accordingly. Originals are never in a backup; derived files are rebuildable.

Each archive also holds the record of where the bulky files live. On a new
Mac, `framefound restore <archive>` puts that record back with the
catalogue, so the proxies and slideshows on the NAS are found again rather
than looked for on the new Mac's disk; `framefound storage` shows the
result. An install that already has a record keeps its own.

## Mac settings

- **Never sleep.** System Settings → Energy: *Prevent automatic sleeping*
  and *Start up automatically after a power failure*. `framefound doctor`
  checks the first.
- **Stay logged in.** The services run in your login session, because that
  is where the NAS is mounted. After a restart they start when you log in
  (turn on automatic login if the Mac should come back unattended; FileVault
  has to be off for that).
- **Reconnect the NAS at login.** Add every share that holds a library, or
  the store, to System Settings → General → Login Items. Without that the
  libraries read as offline after a restart until each share is opened in
  Finder again.
- **Firewall.** If macOS asks whether `caddy` may accept incoming
  connections, allow it: that is other machines reaching the web app.
- **Remote access.** Install the Tailscale app; FrameFound is then at
  `http://<the Mac's tailnet name>:8080` from your other devices.

## Sharing the Mac with Adobe

The heavy workers run at a lower priority than everything else, with
low-priority disk access, so Premiere and Photoshop win any contention. If
editing still stutters during a big backfill, lower these in
`framefound.env` and `framefound restart`:

```
FRAMEFOUND_MEDIA_WORKERS=1
FRAMEFOUND_VISION_WORKERS=1
```

Two accelerations:

- **Hardware encoding for proxies (on since 2026-12-12).** Proxies are made
  on the media engine (`h264_videotoolbox`) at constant quality 60. The
  number has not been judged on real footage: after the update, play a few
  new proxies (an interview, a drone pass over trees) and compare their
  size with older ones. To change it, set
  `FRAMEFOUND_PROXY_VIDEOTOOLBOX_QUALITY` in `framefound.env` (1-100,
  higher looks better and is bigger; `0` goes back to the CPU encoder) and
  restart. Proxies already made are not remade.
  A file the media engine refuses is made on the CPU (libx264) instead.
  `framefound doctor` says which encoder is in use.
- **One read of each original.** The same ffmpeg run that makes a new
  video's proxy writes its speech track to
  `data/tmp/speech/<id>.wav` (about 2 MB a minute); transcription reads
  that file and removes it, and frames are taken from the proxy. A track
  nobody came for is removed after a week.
- **CoreML for the vision models.** Run `framefound doctor --parity`; if it
  passes, set `FRAMEFOUND_ONNX_PROVIDER=coreml` and restart. The check is
  there because every vector already in the catalogue came from a CPU, and
  search compares new ones against them.

## Local AI models

AI models that run on this Mac itself, at no cost per use and with nothing
leaving the building. The plan and its reasons are in
[local-models.md](local-models.md); this is how to use it.

> **Status (2026-11-13):** the manager, Compare and the second program that
> runs models (llama.cpp, for GGUF builds) are built and tested, but have not
> yet run on a Mac or downloaded a real model. Compare only measures:
> nothing a model answers in a comparison reaches the catalogue. A model can
> also suggest a colour look for a clip (**Suggest a look** in the **Look**
> card on a clip's page), which is used only if you choose it, and
> straightening, captions and file names for a listing's photographs (**Ask
> the local model** on the listing's page), which are applied only to the
> photographs you tick
> ([ai-editing-models.md](ai-editing-models.md#auto-edits-modes)). Both are
> built and tested and, like the rest, not yet run on a Mac. So is a rough
> cut drafted by the model that holds the Editor role (**Cuts** in the top
> menu, then **Draft a cut**; or **Draft a cut…** on clips ticked in
> Search, and **Draft a cut from this folder** on a clip's page or a folder
> in Browse;
> [local-models.md](local-models.md#rough-cuts-from-the-local-editor)).
> Tagging and scoring by the Looker is built and tested too, and like the
> rest has not yet run on a Mac: a review of a folder when an administrator
> asks for one (**Review with AI**, on a folder in Browse's **Folders** view
> or on a library on the Libraries page) and looking at new footage in a
> library whose box is ticked there. What it said about an item is in the
> card **What the local model saw** on the item's page, what it said about
> each shot is listed under **Shots** on a clip's page, and its score shows
> in Browse, Search and a listing's suggested removals
> ([local-models.md](local-models.md#reviewing-a-folder-on-request)).
>
> **Nothing on this page's local AI has run with a real model**, on a Mac or
> anywhere: every answer in the tests is a stand-in's.

**Everything is done on the AI models page** (Manage › AI models). No
terminal, no settings file and no release is needed to add a model, give it
a job, update the software that runs it or take it away. The page reads, top
to bottom:

| Section | What it is for |
|---|---|
| **Getting started** | Shown until the first model answers a Test: the four steps below, each ticked off as it is done |
| **Right now** | What the models are doing: the model in memory (and **Unload now**), the work waiting and running, and **Pause**, which unloads the model and lets none run until **Resume** |
| **Who does what** | The two jobs and which model has each: the **Looker** (looks at pictures) and the **Editor** (works from text). Giving a job to a model copies it onto this Mac first; the model that had the job keeps it until the copy is done |
| **Models** | Every model added: who made it, its licence, its size, the memory it needs and whether it fits by day or only overnight. **Test** asks it one question — about the newest photograph in the catalogue, for a model that reads pictures — and shows the answer, how long it took and the memory it used. **Remove** frees its space |
| **Compare on your footage** | **Compare models** opens Compare: installed models asked the same question about the same fixed sample of your footage, their answers side by side, and how far each agrees with the tags you decided and the shots your finished cuts used — as counts, never a score. You record which model should look, or that none is good enough yet. How to read it: [local-models.md](local-models.md#comparing-models) |
| **Add a model** | Paste a model's name from Hugging Face and press **Check**. Before anything downloads it says who published it and who made the model it was built from, whether that is allowed, the licence, the size, whether it fits the memory budgets and what will run it. **Download** shows a bar you can leave and come back to; **Cancel** and **Resume** keep what has arrived |
| **Software that runs models** | One row per program: MLX-VLM, which runs MLX models, and llama.cpp, which runs GGUF builds and is needed only for a model that has no MLX build. Each shows the version in use, the newest one, **Install**, **Update**, **Roll back** to the version before and **Install a particular version**. An update is installed beside the old one and checked before it is switched to, so a failed one changes nothing |
| **Sharing this Mac** | How much memory a model may use by day (16 GB) and overnight (24 GB, 21:30–05:30; an install that saved these before December 2026 keeps what it saved), and how long an idle model stays loaded (5 minutes). A model too big for the daytime budget waits for 21:30, and its Test says so before you press it |
| **Approved publishers** | The three lists that decide which models may be added: **makers** (who trained a model: `google`, `allenai`, `nvidia`, `apple` to start with), **converters** (who packaged it for the Mac: `mlx-community`) and **blocked**, which wins over both. Also the Hugging Face token, for a model whose maker asks you to accept their terms first; it is stored sealed and never shown again |

**The first time,** on the page:

1. **Software that runs models › Install MLX-VLM.** It needs the internet
   and takes a few minutes.
2. **Add a model:** `mlx-community/gemma-4-e4b-it-4bit` (Gemma 4 E4B, about
   5 GB, which fits by day). **Check**, then **Download**.
3. **Who does what:** give it the **Looker** job.
4. **Test** it.

The Editor's first model is `mlx-community/gemma-4-12B-it-OptiQ-4bit`. It
needs about 10 GB, which fits the 16 GB daytime budget. On an install
still set to 8 GB by day it runs only overnight.

**Where things are kept.** The model library — every model added — is in
the store, `models/library/` (on the NAS), and appears on the Storage page as
*Model library*, where it can be moved like any other kind. A model that has
a job is also copied into `~/FrameFound/models/local-ai/`, so it loads
quickly and keeps working when the NAS is away; taking the job away frees
that copy. Without a store, the library is `~/FrameFound/models/library/`
and nothing is copied. Downloads arrive in `~/FrameFound/data/tmp/` first
and are checked against what Hugging Face says each file should be before
they are put in the library. The software that runs models is in
`~/FrameFound/runtimes/`, one folder per program and inside it one per
version (`runtimes/mlx-vlm/0.7.12/`, `runtimes/llama-cpp/0.9.0/`), so
updating it can never break FrameFound itself.

**The second program, llama.cpp.** Most community conversions of a model
come as GGUF builds, which MLX-VLM cannot run; llama.cpp can. Nothing asks
for it until a GGUF model is added, and its row says "Nothing you have added
needs it" until then. **Install** fetches the program FrameFound needs from
llama.cpp's own releases on GitHub — the archive built for Apple-silicon
Macs, checked against the checksum GitHub lists for it (an archive without
one is refused) — into `runtimes/llama-cpp/<version>/`; Homebrew plays no
part, so `brew upgrade` can never change it. llama.cpp brings out a
numbered version every few weeks (0.9.0) and a daily build most days
(b12318): the page offers the numbered ones as updates and shows which
daily build each was cut from ("0.9.0 (build b12110)"); **Install a
particular version** also takes a daily build by its number, for a model
that needs something newer, and while a daily build is in use no update is
offered. GitHub is asked only when **Check now** or **Install** is pressed;
it limits how often a machine may ask, and the page says so when it has.

Checking a GGUF repository lists every **build** it holds (Q4_K_M, Q8_0, …),
smallest first, each with its size, the memory it needs and whether it fits
by day, overnight or not at all; one is suggested, and choosing another
checks it again with that build's figures. Only the chosen build's model
file, its part that reads pictures (if it has one) and its licence text are
downloaded. Two builds of one model are two models, each with its own row.
A GGUF publisher is never approved by default: add one under **Approved
publishers** (as a converter) only once you know who they are. A model on
llama.cpp that has not been through **Compare** is asked about once when it
is given a job; one click gives it the job anyway, and its row says "not
compared yet" until a comparison finishes.

**What is allowed onto the Mac.** Only the files a model is made of
(weights and their settings), each checked as it arrives; never program
code from a model's page, and a model that needs some is refused. A model
whose publisher is blocked, or that was built from a blocked publisher's
model, is refused however it is packaged.

**Two more services** run alongside the rest:

| Service | What it does |
|---|---|
| `model-server` | Loads one model when there is a question for it and unloads it after the idle minutes. The program that runs the model is its child, on this Mac only (port 54806); the server itself answers only this Mac (port 54805) |
| `worker-local-ai` | The work: downloads, copies onto this Mac, installs of the software, and everything a model is asked — Tests, comparisons, folder reviews, looks for clips and listings, rough-cut drafts. One job at a time, and the lowest priority of anything FrameFound runs, so Adobe always comes first |

**After `framefound update`** an existing install has: three new lines in
`framefound.env` (`FRAMEFOUND_RUNTIMES_DIR`, the line that turns the page on,
and the two ports), each with a comment saying what it is; the `runtimes/`
folder; and the two services, started. Nothing else changes, and the page
then begins at step 1.

**`framefound doctor`** gives local AI a few lines of its own, all warnings
at most (nothing else waits for a model): the runtimes folder and this
Mac's memory; `uv`, which installs the software; the version of MLX-VLM in
use and the one kept to go back to; llama.cpp's, once it is installed or a
model needs it (with the daily build it comes from); whether the model server answers; what
holds the model's port, if anything does; whether each job's model is on
this Mac; a pause somebody forgot; and whether a memory budget leaves under
4 GB for everything else. If it says the version in use is recorded but its
program is missing (its folder was emptied by hand), **Software that runs
models › Install a particular version** with that same version number
installs it afresh; nothing else needs doing.

**When it is first run on the mini,** two things are worth looking at once
by hand. After the first Test, compare the memory it reports with Activity
Monitor's figure for the `python` process (done 2026-11-14: Test said
9.2 GB for Gemma 4 12B and 5.7 GB for E4B, Activity Monitor 9.08 and
5.58 GB, so the figure is right and a little high). And while a model is loaded,
`lsof -nP -iTCP:54806 -sTCP:LISTEN` should show `127.0.0.1`, never `*` (it
did on the mini, 2026-11-14): the
model must not be reachable from the network.

### Speech to text on the graphics chip

Transcripts are made on the processor unless a speech model is chosen
here. To move them to the graphics chip, on **Manage → AI models**:

1. **Approved publishers:** add `openai` to the makers. Whisper is
   OpenAI's (MIT); `mlx-community` is already a converter.
2. **Software that runs models:** install **MLX Whisper**. It is a large
   download, because it brings PyTorch with it.
3. **Add a model:** `mlx-community/whisper-large-v3-turbo`. Its page does
   not say what it was made from; FrameFound knows it by name as a build
   of `openai/whisper-large-v3-turbo`. A build the page refuses for having
   no `weights.safetensors` (the `-fp16` one, for example) is packaged for
   another program and cannot be loaded.
4. **Speech to text:** choose the model, leave "Run speech to text on" at
   Automatic, and Save. The line under it says which engine the next file
   gets and why.
5. **Try it on a sample.** It listens to the first minute of the newest
   clip somebody speaks in (a transcript of eight lines or more; failing
   that, the newest clip with sound) and reports the time, the speed
   against the clip's length, and the memory. For the processor the
   model's load is timed apart. To hear a particular clip, paste the
   address of its page into "Clip to try it on" first. Compare the memory with Activity Monitor once.

**Automatic** uses the graphics chip when local AI is not paused and the
speech model, together with whatever the model server has loaded, fits the
memory budget in force. **Graphics chip** only asks that the speech model
itself fits. In every other case, and whenever the graphics chip fails on
a file, the processor makes the transcript as before. A change applies
from the next file; nothing is restarted. Transcripts already made are not
redone.

Worth knowing: the model is loaded afresh for each file and let go after
it, so memory is held only while a file is listened to. MLX Whisper has no
voice detector; on a clip that is mostly music, read the transcript once
before trusting it. The glossary's names are given to it only for the
first thirty seconds of a file, though the glossary's fixes are applied to
the whole transcript afterwards. The processor's own model is chosen
in the same section, under **Model for the processor**. "Built in" is the
size `FRAMEFOUND_WHISPER_MODEL` names in `framefound.env`. To give the
processor another: allow its converter under Approved publishers (for
`Systran/faster-whisper-large-v3`, add `Systran` as a converter), add the
model under Add a model, press Install beside faster-whisper under
Software (it downloads nothing: faster-whisper is part of FrameFound), then
choose the model and Save. The processor's model is not held to the memory
budgets, so pick one the Mac has room for beside Premiere: "Try it on a
sample" reports what the worker held.

**Redoing old transcripts.** Under the same section, "Redo transcripts
with this model" makes transcripts again that an older model wrote. Press
**See what would be redone** first: it counts the clips and the hours of
sound, says how long it should take (after one Try it on a sample), and
changes nothing. **Redo them overnight** starts the run, which works only
inside the overnight window, a few clips at a time, and carries on the
next night. Transcripts corrected by hand are left unless the box is
ticked; **Cancel the run** stops it and keeps what was already redone.
For one clip, **Listen again** above the transcript on the clip's page.

**Correcting a transcript.** On a clip's page, **Correct** above the
transcript turns each line into a box. Press a line's time to hear it,
type what was said, and move on: the line is saved when you leave it, and
what the engine wrote stays beside it. A corrected transcript is not
replaced at the next transcription unless you say so, and when it is, the
corrected words are kept as that clip's reference for the comparison.
<<<<<<< HEAD
=======

**Search models.** Searching by what a picture shows rests on one model,
today a CLIP model from 2021. To measure a newer one on your own
pictures, on **Manage → AI models**:

1. **Approved publishers:** add the converter that packaged the ONNX build
   (for example `onnx-community`). `google`, SigLIP's maker, is already a
   maker.
2. **Software that runs models:** press Install beside **ONNX Runtime**.
   It downloads nothing: ONNX Runtime is part of FrameFound.
3. **Add a model:** an ONNX build of a model that matches pictures with
   words, for example a SigLIP 2 base build. Check says whether it has the
   two files FrameFound reads (`onnx/vision_model.onnx` and
   `onnx/text_model.onnx`).
4. **Models › Test** prepares your newest picture and one sentence and
   reports the time and memory.
5. **Search › Compare them.** It takes a few minutes for each model and
   changes nothing. [benchmarks.md](benchmarks.md#search-models-on-your-catalogue)
   says how to read the table.

6. **Search › A second search index.** When the comparison favours the
   new model, press **Start a second index**, tonight or now. The new
   model prepares every frame search covers, in the background; the page
   shows the estimate it gave and how far it is. It can be stopped and
   gone on with, and new files are added as they arrive.

7. **Try it on a sample.** Type a search of your own under the index. The
   built-in model and the new index each answer it, with the time, the
   memory and the pictures found. Nothing is changed by trying.
8. **Use this index for search.** Offered once the index says Complete.
   Search and "more like this" then read the new model's vectors. The
   line at the top of the card says which model search is reading.
   **Go back to the built-in model** switches back at once.

Filling an index does not change search; only step 8 does. Tag
suggestions, shot descriptions and rooms keep the built-in model either
way. If the index or its model is removed while search is reading it,
search reads the built-in vectors again and the card says why in red.

**The Speaker (text to speech).** A script goes in and a sound file in a
generated voice comes out, made on this Mac. On **Manage → AI models**:

1. **Approved publishers:** add the maker `hexgrad` (Kokoro's author, one
   person) and the converter `onnx-community`, if you accept both.
2. **Software that runs models:** press Install beside **Kokoro (ONNX
   Runtime)**. It installs into its own environment, as MLX-VLM does.
3. **Add a model:** `onnx-community/Kokoro-82M-v1.0-ONNX`. Check says
   whether it has the files FrameFound reads (one `onnx/model*.onnx` and
   the voices in `voices/`).
4. **Speaker:** choose the model, a voice and a speed, and press **Try it
   on a sample** to hear it and see the time and memory it took.
5. Type or paste a script, name the file, choose the library and press
   **Read it aloud**. The file is `Narration/<name>.wav` in that library's
   output folder (`_framefound` at the top of the library unless you
   changed it). Nothing is replaced: the same name again gives
   `<name> (2).wav`.
6. A name the voice gets wrong: on the library's page, open **Glossary**
   and end that name's line with `| say:` and how it sounds, for example
   `Ley = Lee | say: Lay`. The Speaker reads the respelling wherever the
   name is in a script for that library, and the line under the script
   box lists what will be said differently. Transcripts are not changed
   by it.

Every file made this way says "Synthetic voice" in its own metadata and
in FrameFound, and that cannot be turned off. When a published video uses
one, set YouTube's altered or synthetic content disclosure yourself:
FrameFound does not publish and does not set it for you.

To lay a reading under a rough cut, ask Claude to build the cut with it,
by the name it has under **Read so far** ("build the rough cut with the
narration Brookside intro"). It comes in on a third audio track from the
start, named "Synthetic voice: …" with a marker saying so. It is not
fitted to the picture; slide and trim it in Premiere. The cut's page in
FrameFound shows a "synthetic voice" pill. You can still import the WAV
by hand instead.
>>>>>>> origin/claude/phase2-say-as-1797178313

## Known limits

- **Run on one Mac so far, and only in part** (the status note at the top
  says which parts). Updating and local AI models have not run on a Mac,
  and neither has anything under
  [New footage and timelines](#new-footage-and-timelines) or
  [Capture times and frame counts](#capture-times-and-frame-counts).
- **Blackmagic RAW.** The BRAW decoder is a Linux build
  (`infrastructure/braw`). BRAW clips already catalogued keep their posters;
  new ones get none here until the decoder is built for macOS.
- **Signing in to Tailscale is done in the Tailscale app.** The Security
  page's Tailscale card reads the app on a Mac: it says whether this Mac is
  on your tailnet, under what name, and the addresses to open from your
  other devices. The app cannot hand the page a sign-in link, so the card's
  sign-in button only passes on one the app already holds; sign in from the
  app's menu bar icon (Log in) instead. When the app is signed in but
  turned off, turn it on from the same icon (Connect); the card's "Turn
  Tailscale on" says so rather than switching it. (A Homebrew `tailscaled` is read
  through its socket instead, and its sign-in link comes from the page as
  on Linux.) The app's binary is the app and its command line both, and
  picks by looking for a terminal; the API is a background service with
  none, so it is asked with `TAILSCALE_BE_CLI=1`. Without that the card
  said "not answering" while the app was connected (2026-11-14). When the
  card says "not answering", `~/FrameFound/logs/api.log` has a
  `tailscale.app_failed` line with the exit code, what the app printed, or
  the timeout.
- **The Storage page's network-drive mounting** talks to Linux-only pieces
  and is unavailable. Use Finder. (Where the bulky files live, and moving
  them, is the part of the Storage page that does work here.)
- **HTTP on the local network and tailnet only.** The containers' public
  HTTPS and Cloudflare Tunnel modes are not set up by this install.
- **Libraries live under `/Volumes`** — network shares and external drives.
- **Workers on a second machine** are possible but not packaged:
  [remote-workers.md](remote-workers.md).

## When something is wrong

```bash
framefound doctor
```

Each line names one thing and what to do about it. A service that will not
stay up shows its log path; `framefound logs <service>` follows it.

Free space on a NAS share is read the way `df` reads it. Until
2026-11-14 the Storage page and `doctor` read it with `statvfs`, whose
block counts on macOS are 32-bit: a 20 TiB share with 10 TiB free read as
3,915 GB with 2,035 GB free.

Two of its lines came out of the first real install:

- **`locale`**, after the lines for the services: the language setting
  every background service is started with. `ok` reads `en_US.UTF-8 for
  every background service`. It **fails** when the services would be started
  with none — the state in which PostgreSQL will not start and
  `~/FrameFound/logs/postgres.log` repeats "postmaster became multithreaded
  during startup" — and `framefound update` brings the release that sets
  one. It is a warning when this Mac does not have the locale it is given.
  It reads what the services are given, never your Terminal's own setting,
  which is why the Terminal working proves nothing here.
- **`rsync`**, after the lines for ffmpeg and the other tools: which rsync
  `framefound proxies move` and `framefound migrate` would run. `ok` shows
  Homebrew's by its path. A warning says the one found "is the one that
  came with macOS, not Homebrew's", or that none is installed: run
  `brew install rsync` (or `framefound install`, which now does). Nothing
  else uses rsync, so it is never more than a warning.

If a library reads as offline after the Mac restarted, its share is not
connected: open it in Finder, and add it to Login Items
([Mac settings](#mac-settings)) so it reconnects by itself.

If a library shows as unreachable although Finder can open it, macOS is
withholding network volumes from background services: System Settings →
Privacy & Security → Full Disk Access, add
`~/FrameFound/venv/bin/python` (press ⌘⇧G in the file picker to type the
path), then `framefound restart`. The same goes for the store: if the
Storage page says a kind is not connected while `framefound storage`, run
from Terminal, says it is, the services are the ones being kept out.

If every Transcribe job in Manage → Processing fails with "open() got an
unexpected keyword argument 'metadata_errors'", the venv has PyAV 19, which
faster-whisper cannot use yet. `framefound update` brings the release that
holds PyAV below 19 and restarts the workers. The scanner stops retrying a
file after three failed turns, so queue the backlog again by hand: report
first, then add `--apply` (folders matching `--first` go to the front):

```bash
framefound ops requeue_transcripts --library GELCO --first '/Volumes/GELCO/*/2026/Interview/'
```

If the top of every page says a stage **is failing** (for example
*Transcribing speech is failing*, or *… is failing in GELCO* when only
one library is affected), open Manage → Processing: the card
there has the error and what to do. It goes away by itself once five files
in a row get through that stage, unless the new files after them are
mostly failing; it does not go away while every file still fails.

If a file is listed under **Damaged files** on Manage → Processing, it
arrived empty or cut short, and nothing was made from it. Copy it again
from the card over the same name: the scanner sees the change and it is
processed like any new file.

If files copied into **To Sort** do not appear within five minutes, look
at `framefound logs scanner` for `hot.offered` lines. A
`hot.folder_problem` line says why a hot folder could not be listed; no
`scanner.hot_folders` line at the last start means the scanner is not on
this release. Nothing is picked up while the share is not mounted:
`processing_status` and `overview` then say "<library> cannot be read
right now".

If a scan is shown as **failed** with "The scan stopped on an error
before it finished", what it had already catalogued is kept: press
**Scan now** again to carry on. No restart is needed.

If Claude says a timeline **could not be written** to the share, the
sentence names the reason, where the file was kept instead
(`~/FrameFound/data/outputs/<library>/`) and the next step for that
reason: mount the share, free some space, or let the account FrameFound
runs as write at the top of that library. Then build it again. If Claude
says the file is in **FrameFound's data folder … because this token does
not have Export**, make a new token with **Allow export** ticked.

## Removing it

```bash
framefound uninstall
```

removes the background services and nothing else. Delete `~/FrameFound` to
remove the catalogue, settings and derived files too. Homebrew's packages
are left for you (`brew uninstall …`).
