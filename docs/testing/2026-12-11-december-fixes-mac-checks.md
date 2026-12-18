# December fixes, phase 1: checks to make on the Mac
**Date:** 2026-12-11 (written; revised 2026-12-12 after the fix pass; no step here has been run)  
**Tester:** to be filled in  
**Server:** the Mac mini, after the `framefound update` that brings the December fixes  
**Covers:** CHANGELOG 2026-12-11; [roadmap.md](../roadmap.md); [mac.md](../mac.md#new-footage-and-timelines); [mcp.md](../mcp.md)  

---

The December fixes were written and tested on Linux, on SQLite, with files
made by ffmpeg and a clock the tests move by hand. This is everything that
could not be checked there: it needs the Mac, the GELCO share, the real
cameras' files, PostgreSQL or Premiere. Nothing below has been run. Each
step says what to do, what you should see, and what it means if you do
not. Write the result under each step and in the table at the end.

The order is the order to work in:

| Part | Steps | Changes anything? |
|---|---|---|
| 1. After the update: look | 1 to 9 | No. Reads logs, files and the catalogue |
| 2. Two reports | 10, 11 | No. Both tools report unless given `--apply` |
| 3. Settings and a token | 12, 13 | A library's settings and one new token, made from an admin account. No file, and nothing already catalogued |
| 4. New footage | 14 to 18 | Adds test files to **To Sort**, and so to the catalogue. Step 17 scans the whole library |
| 5. Timelines and Premiere | 19 to 24 | Writes new `.xml` files into `_framefound` on the share (with the token of step 13, which has **Allow export**). Step 23 takes the share away for a minute |
| **6. The live catalogue** | **25 to 28** | **Yes. These wait for the owner's say-so, each one** |
| 7. After the corrections | 29, 30 | No |

[mac.md](../mac.md#updating) has the short list of hand steps for the same
update. It sets the library's time zone before the capture-time report;
here the report comes first and is given the zone with `--zone`, which
stores nothing without `--apply`. Either order works.

Every first run here is also the first run of this code on the mini's
PostgreSQL. A step that fails with a database error in a log or a Terminal
is a finding in its own right: copy the error.

Logs are one JSON object a line, and `event` names what happened:
`framefound logs scanner` follows the scanner's (`~/FrameFound/logs/`
holds one file for each service).

---

## Environment

Fill in before starting.

| Component | Version |
|---|---|
| macOS | |
| FrameFound commit (`git -C ~/FrameFound/src log -1 --oneline`) | |
| PostgreSQL | |
| ffmpeg / ffprobe (`ffprobe -version`) | tests ran on 6.1.1 (Linux) |
| ExifTool (`exiftool -ver`) | tests ran on 12.76 |
| Premiere Pro | |
| Computer the test copies are made from | |
| Claude client (Desktop, Code, Cowork) | |

---

## Part 1 — After the update: look, change nothing

### Step 1 — Update, and what started

**Result: NOT RUN**

**Do.**

```bash
framefound update
```
```bash
framefound doctor
```

**You should see.** The update ends `FrameFound is running:`. `doctor`
has nothing new to complain about. In the web app, Libraries → GELCO has a
new line **Time zone and folders**, and opened, its hot folders box says
**To Sort**.

**If you do not.** No **Time zone and folders** line means migration 0037
did not run or the web app was not rebuilt: look at `framefound logs api`
for the migration's error. The migration only adds columns, so a failure
leaves the catalogue as it was.

---

### Step 2 — The scanner is listing the hot folders

**Result: NOT RUN**

**Do.**

```bash
framefound logs scanner
```

**You should see.** One line from this start with
`"event": "scanner.hot_folders"` and `"every_seconds": 180`. No
`hot.folder_problem` line for GELCO.

**If you do not.** No `scanner.hot_folders` line: the scanner is still the
old code; `framefound restart scanner`. A `hot.folder_problem` line names
the library and folder and gives the `reason` (the folder is not there,
the share is away, the folder cannot be entered or listed, or more than
5,000 files). Such a folder is skipped and the other folders and
libraries are still listed. A library with no **To Sort** logs this once
at `info` level; that is not a fault.

---

### Step 3 — Why 10 December was missed

**Result: NOT RUN**

The code cannot settle this. Two explanations are open: GELCO's watcher
was off, or it was on and macOS did not report a copy made from another
computer.

**Do.** In the web app, Libraries: is there a **watching** pill beside
GELCO? Note its scan schedule and "last scan". With `psql` on the
catalogue the same is:

```sql
select name, watcher_enabled, scan_interval_minutes, hot_folders, last_scan_at from libraries;
```

Then look in the scanner's log around 10 December, if it reaches back
that far, for these events: `watcher.started` (with `root` under
`/Volumes/`), `watcher.start_failed`, `scanner.observer_failed`,
`watcher.watchdog_unavailable`, the Python warning `Failed to import
fsevents. Fall back to kqueue`, `watcher.processed` with a `path`
beginning `To Sort/`, `scan.starting` and `scan.completed` (with its
`deferred` count), and `scan.unmounted`. Write down which computer the
10 December copy was made from.

**You should see.** One of two pictures. No **watching** pill and no
`watcher.started` for GELCO: the watcher was off, and only the six-hourly
scan could have seen the files. Or a pill and a `watcher.started`, and
still no `watcher.processed` for `To Sort/` on the day: macOS did not
report the copy.

**If you do not.** `watcher.start_failed` or `scanner.observer_failed`
means the watcher never got going on the share. `scan.unmounted` on the
day means the share was away. Whatever the answer, hot folders do not
depend on it; write the answer in [roadmap.md](../roadmap.md), which says
it is not settled.

---

### Step 4 — How long To Sort takes to list

**Result: NOT RUN**

**Do.**

```bash
time ls -R "/Volumes/<GELCO mount>/To Sort" | wc -l
```

**You should see.** An answer in seconds, and a count well under 5,000.

**If you do not.** A listing that takes a large part of three minutes
means the hot folders cannot be listed every 180 seconds: raise
`FRAMEFOUND_HOT_FOLDER_SECONDS` (at most 240; a higher value is taken as
240) in `~/FrameFound/framefound.env`, and report the time. More than 5,000 media
files there gets a `hot.folder_problem` line whose reason begins `More
than 5000 files`: the first 5,000 are listed and the rest wait for the
scheduled scan.

---

### Step 5 — What each camera writes

**Result: NOT RUN**

The rule for the Canon rests on two clips from one day. This step reads
five real files and changes nothing.

**Do.**

```bash
exiftool -ver
```

Then on MVI_5218.MP4, one DJI clip, one DJI still, one iPhone clip and
one Sony clip:

```bash
exiftool -G1 -n -api QuickTimeUTC=0 -time:all -Make -Model -DeviceManufacturer -DeviceModelName <file>
```

Keep the five outputs.

**You should see.** For the Canon, a creation time whose digits are the
camera's clock (09:20:15 for MVI_5218), and either no offset anywhere or
an offset of `-05:00`. For the DJI clip, a creation time that is real UTC
(five hours ahead of the Eastern clock time). The make and model lines
are the names a camera rule would use.

**If you do not.**

- The R8 states `-05:00`: good, the file's own offset places it
  (`offset:-05:00`) and MVI_5218 becomes 14:20:15Z.
- The R8 states `+00:00`: its clips will **not** move. The report in
  step 11 then shows `the file says +00:00, America/New_York is -05:00
  then` under the Canon, and the library needs the camera rule
  `{"cameras": {"Canon EOS R8": "wall-clock"}}` before step 27
  ([mac.md](../mac.md#capture-times-and-frame-counts) says where rules
  are set).
- A DJI still five hours from its GPS time needs the rule `"utc"` for
  that camera; step 11's line `GPS time agrees for N of N` shows it.
- An ExifTool other than 12.76 that prints the tags differently: report
  the version and the output.

---

### Step 6 — `processing_status` against the Processing page

**Result: NOT RUN**

**Do.** Ask Claude for `processing_status` three ways: with nothing, with
`library: "GELCO"`, and with `library: "GELCO", folder: "To Sort"`. Open
Manage → Processing beside it.

**You should see.** The same numbers in both: the line `Queues, all
libraries: …` matches the queue tiles, the files in each state match, and
a failing stage or a damaged file named in one is named in the other.
The arrivals are grouped under what they still wait for, one heading for
each state. With GELCO mounted, the library's line names its hot folders;
no line says `cannot be read right now`. Note how long each answer takes.

**If you do not.** Numbers that differ are a bug: note both. A
whole-library call that takes much more than a second on the real
catalogue: report the time (it has not been timed on the real
catalogue). The tool now reads one directory for each library, with a
limit of 2 seconds, so a share that hangs can add up to 2 seconds. A line
`GELCO cannot be read right now: …` or `GELCO could not be checked: its
share did not answer within 2 seconds. …` while the share is mounted and
answering in Finder is a finding: copy it.

---

### Step 7 — The failing-stage alert and the damaged list

**Result: NOT RUN**

**Do.** Look at the top of any page, at Manage → Processing, and ask
Claude for `overview`.

**You should see.** If the transcripts that failed before the PyAV fix of
2026-12-01 were never queued again: an alert **Transcribing speech is
failing** at the top of every page with a **Details →** link to
Processing, a card on Processing naming the stage, the counts, the error
and the fix (the command drawn as a command), and the same sentence in
`overview`. If only one library is failing, the heading names it:
**Transcribing speech is failing in GELCO**. An error with no known fix
says "No fix is recorded for this error." and, for stages other than
thumbnails and proxies, "The Processing page lists the newest failures."
 The "since" time on the card is in the time zone of the
computer the browser is on, so right for New York there; the alert at
the top and `overview` give the same moment in UTC. If transcription has
been healthy since, there is no alert and `processing_status` says
`No stage is failing.` Under **Damaged files**
(columns File, Size, First seen, What is wrong), MVI_5243 appears once it
has been read by the new code (step 15 makes a fresh example), with a
sensible **First seen**.

**If you do not.** An alert for a stage that is working, or none for one
that is plainly failing, is a bug in the rule (five files in a row, or
more than half of at least ten in 24 hours; a retry of a file that had
already failed before the stage last worked does not count towards "in a
row"). A damaged file that was since deleted or moved is not listed, and
that is meant. A **First seen** of "just
now" on an old file means the time came back from PostgreSQL in a form
the page did not expect (on SQLite it came back with no zone): report it.
Clearing a true transcription alert is step 28.

---

### Step 8 — `find_shots`: dates and the empty answer

**Result: NOT RUN**

**Do.** Ask Claude for each of these, with the real folder of the
10 December shoot:

- `find_shots(library="GELCO", folder=<Dec 10 folder>, captured_after="2026-12-10T15:00:00")`
- `find_shots(library="GELCO", folder=<Dec 10 folder>, captured_after="2027-01-01")`
- `find_shots(library="GELCO", folder=<Dec 10 folder>, fields=["id","start_s","end_s","caption","score","subjects"])`
- `find_shots(library="GELCO", folder=<Dec 10 folder>, captured_after="2026-12-10", captured_before="2026-12-10")`
- `find_shots(library="GELCO", folder=<Dec 10 folder>, captured_after="2026-12-10", captured_before="2026-12-11")`

**You should see.** The first ends with a sentence on how the date was
read. Before step 12 it is `Capture dates without an offset were read as
UTC: GELCO has no time zone set. …`; after it, `Capture dates without an
offset were read as America/New_York time.` The second finds nothing and
says why: it names `captured_after`, says it `left 0 of N analysed shots
in scope` (N should be the 121 the folder had), and gives the folder's
real capture range. The third answers in text lines only, with no JSON:
a first line such as `20 of N shots | id | start_s | end_s | caption |
score | subjects`, then one line a shot with the values divided by ` | `,
`-` where a shot has no caption or score, and subjects as names. In the
tests the six fields for 20 shots came to 3,369 bytes. The fourth finds
nothing, because a bare `captured_before` stops at the start of its day,
and says so: `captured_before 2026-12-10 stops at the start of that day,
which is not after captured_after 2026-12-10. For the whole of the 10th
pass captured_after 2026-12-10 and captured_before 2026-12-11.` The fifth
is that call: it finds the day's shots, and its note ends
`captured_before 2026-12-11 stops at the start of that day; pass
2026-12-12 to take in the 11th.`

**If you do not.** The old answer, `shot analysis needs a proxy …`, on a
folder that has analysed shots means the new code is not what is
answering. Until step 27 the capture range of the Canon clips reads five
hours early; that is the fault being fixed, not a new one. A folder's own
zone (a folder rule) is not used for these bounds, only the library's.

---

### Step 9 — The integrity check on files known to be good

**Result: NOT RUN**

A file is called damaged by rules that have only seen files ffmpeg made.
This runs the same check over real files and stores nothing.

**Do.** Save this as `~/integrity_check.py`:

```python
import sys
from pathlib import Path

from framefound.media.detect import media_type_for
from framefound.processing.integrity import NOT_CHECKED, check_media
from framefound.processing.probe import probe_media

for path in sorted(Path(sys.argv[1]).rglob("*")):
    kind = media_type_for(path.name) if path.is_file() else None
    if kind is None:
        continue
    verdict = check_media(path, kind, probe_media(path, kind))
    if verdict is NOT_CHECKED:
        verdict = "could not be looked at"
    print(verdict or "nothing wrong", "|", path)
```

Run it on a folder of clips known to play, then on To Sort:

```bash
cd ~/FrameFound/src/apps/server && ~/FrameFound/venv/bin/python ~/integrity_check.py "/Volumes/<GELCO mount>/To Sort"
```

And once, on any text file renamed to end `.mp4`:

```bash
ffprobe -v error <that file>
```

**You should see.** `nothing wrong` for every file that plays, from every
camera. For the renamed text file, ffprobe's last line ends `Invalid data
found when processing input` (so it did on ffmpeg 6.1.1 on Linux), and
the script says `not a readable MP4 file: no picture or sound could be
found in it`.

**If you do not.** A good file with a verdict is the important finding:
it would be catalogued as damaged and never processed. Send the file's
name, the verdict and `ffprobe -v error` on it. `could not be looked at`
is not a verdict of damage: the share or ffprobe did not answer for that
file at that moment, so run it again. A file whose last box overstates
its length is the likeliest cause of a wrong verdict; one short box after
a whole `moov` and a whole `mdat` is let pass when the probe read the
clip's streams. The "uncompressed sound" size check applies only to
`.aif`, `.aiff` and `.wav` files. An ffprobe that words its
refusal differently means the "not a readable file" rule will not fire
on this Mac: report the line. Blackmagic RAW is not checked at all.

---

## Part 2 — Two reports (nothing is changed)

### Step 10 — Frame counts: the report

**Result: NOT RUN**

**Do.** With the GELCO share mounted:

```bash
framefound ops frame_counts --library GELCO --limit 200
```

Then the whole library, and time it:

```bash
time framefound ops frame_counts --library GELCO
```

**You should see.** `To fill: N`, how many of those `differ from duration
times rate` and by how many frames, and the last line `Dry run: N to
fill. Re-run with --apply to store them.` The run with `--limit 200`
also prints `Last file asked: <file>` and, when more are left, `To carry
on from there, add: --after <file>`; paste that hint onto the same
command to ask about the next 200. DJI_0027 should count 5746
(FrameFound's old figure was 5745), and DJI_0049, DJI_0059 and DJI_0063
one more than before.

**If you do not.** `ffprobe is not installed on this machine …`: install
it. Three kinds of file are listed by name, and the list is worth
sending: files under `Could not be read`; files under `Of those, N will
not be used for cuts, which keep using the duration for these files:`
(with the reason: `variable frame rate`, `more frames than its duration
holds`, `under half the frames its duration holds`, `no frame rate on
record`; phone clips can be among them); and files under `Count not kept:
N (not the length of the file's picture; cuts keep using the duration for
these files)`, each with a sentence such as "it lists 615 frames, and its
picture is 600 frames long". A drone or Canon clip straight from the card
in either of the last two lists is a finding. The time is not known in
advance: the tool reads one file's header at a time, with a 60-second
limit for each.

---

### Step 11 — Capture times: the report

**Result: NOT RUN**

**Do.** With the share mounted (`--zone` may be left out once step 12 is
done):

```bash
framefound ops fix_capture_times --library GELCO --zone America/New_York --all > ~/gelco-capture-times-report.txt
```

Keep the file. (When the times are stored, in steps 26 and 27, the tool
writes its own record of every old and new time as well.) Note how long it took
(one header read for each file whose reading is not kept yet, four at a
time; not timed anywhere yet).

**You should see.** The last line `Dry run: nothing was changed. …`.
Under `Cameras: what each one's files get, and why`: the Canon's video
placed by `zone:America/New_York`; the DJI's video by `utc`. Under
`Capture times that change`: the Canon clips, each by `+5 h`, and no DJI
video. No camera you do not recognise treated as a wall clock when it is
known to write UTC, or the other way about. For DJI stills, `GPS time
agrees for N of N`.

**If you do not.**

- No Canon clip under `Capture times that change`, and `the file says
  +00:00, America/New_York is -05:00 then`: the camera rule from step 5
  is needed first.
- DJI video under `Capture times that change`: stop. The drone was right
  on 10 December; nothing should be applied until this is understood.
- `GPS time agrees` for fewer than all, with `N are +5 h from it`: that
  camera needs the rule `"utc"`.
- An error about ExifTool: it has to be on the PATH of the services, not
  only of the Terminal.

---

## Part 3 — Settings and a token

### Step 12 — Time zone, hot folders and output folder

**Result: NOT RUN**

This changes the library's settings. From the moment the zone is saved,
new files are placed by it; nothing already catalogued changes.

**Do.** Libraries → GELCO → **Time zone and folders**. Set **Time zone**
to `America/New_York`, save, reload the page. Then try `America/New York`
(a space) and save.

**You should see.** The zone still there after the reload; **To Sort** in
the **Hot folders** box; **Output folder** empty (which means
`_framefound`). The misspelt zone is refused with the server's sentence,
`'America/New York' is not a time zone name; use one like
America/New_York`, and the saved zone is unchanged.

**If you do not.** A zone that does not survive the reload is a bug.
Check the page in Safari as well: it has only been seen in Chrome on
Linux, and the list of zone names offered under the box may behave
differently in Safari and Firefox.

---

### Step 13 — A token that may export and start scans

**Result: NOT RUN**

A token's boxes are set when it is made and cannot be changed, so this is
a new token. It has to be made while signed in as an **admin**: a scan is
refused for anyone else's token, whatever is ticked.

**Do.** Signed in as an admin: Security → Panel tokens → **Claude (MCP
connector)**; tick **Allow export** and **Allow starting scans**; create
it. Before putting it in Claude's connector, ask Claude (still on the old
token) to `scan` GELCO's To Sort. Then put the new token in and ask
again, twice. Revoke the old token when this step and step 21 are done.

**You should see.** The new token's row lists `export` and `scan`. The
words beside **Allow starting scans** end "It works only for an admin's
token: the server refuses a scan asked for with anyone else's. Off unless
you tick it." With the old token (made by an admin, box not ticked):
`This token is not allowed to start scans: 'Allow starting scans' is not
ticked on it. Signed in as an admin, make a new token on the Security
page with 'Allow starting scans' ticked and connect with that one. …`,
and nothing queued. With the new one: `Queued a scan of GELCO / To
Sort.`, and the second time `Nothing queued: a scan of GELCO / To Sort is
waiting to start.` (or "is running"). The second line of the first answer
reads `The scanner starts it within a few seconds. A file that has not
changed for a minute is catalogued. One that changed more recently is
looked at again every few seconds and catalogued once it has stopped
changing.` `overview` answers `can_scan: true`. In `framefound logs api`,
a line with `"event": "mcp.scan_queued"` and the token's name under
`"by"`. The audit log gets a row `library.scan_requested`; no page shows
the audit log, so that row is not part of this check.

**If you do not.** A scan queued by the old token is a security bug:
revoke it and report. A token made by an account that is not an admin's
is refused even when the box was ticked (`This token has 'Allow starting
scans' ticked but does not belong to an admin account, and only an admin
may start a scan. …`): the page lets the box be ticked, and the server
says no when the token is used. That is meant. If the old token was made
by an account that is not an admin's, its refusal instead begins `This
token is not allowed to start scans: it needs 'Allow starting scans'
ticked and it has to belong to an admin account.`

Optional, in the chat panel of the web app: signed in as an admin, ask
Claude to scan GELCO's To Sort. A request `Scan GELCO / To Sort now` is
shown with a yes and a no, and the scan is queued after a yes. Signed in
as an account that is not an admin's, the same request is shown, and a
yes is answered with `This account cannot start a scan from this chat,
because only an admin may start one. …`

---

## Part 4 — New footage

These steps add test files to To Sort. Remove them from the share
afterwards by hand; FrameFound deletes nothing.

### Step 14 — A clip copied in from another computer arrives by itself

**Result: NOT RUN**

This is the brief's own test: in `processing_status` within five minutes,
with nobody pressing Scan now.

**Do.** From another computer, copy one real clip into GELCO's To Sort.
Note the time the copy finished. Do not press Scan now. Watch `framefound
logs scanner`, and ask Claude for `processing_status` of GELCO / To Sort.

**You should see.** Within about three and a half minutes (the hot
folders are listed every 180 seconds, and a file is taken once two looks
ten seconds apart agree), a line with
`"event": "hot.offered"`, `"library": "GELCO"`, `"folder": "To Sort"`,
`"files": 1`; then `"event": "watcher.processed"` with `"path": "To
Sort/<name>"` and `"action": "new"`; and the file under `Newest arrivals`
in `processing_status`, inside five minutes of the copy finishing.

**If you do not.** No `hot.offered`: step 2 again. `hot.offered` and then
no `watcher.processed` for minutes: the file keeps changing (still being
copied), or cannot be opened; it is looked at again every few seconds and
taken once it has stopped changing. More than five minutes on a quiet
system is the number to report, with the size of the file and how it was
copied. A `stability.dated_ahead_of_clock` line means the file is dated
ahead of the mini's clock (a camera clock running fast): it is still
catalogued, and the line gives `ahead_seconds`. If `processing_status`
says `GELCO cannot be read right now`, the share is not mounted and
nothing is picked up until it is.

One case to watch for with the tool normally used for cards: a copy that
sets the file's full length first and then stalls for more than ten
seconds can be catalogued part-written, and may show as damaged. When
the copy ends the file's date changes, so the next hot-folder pass reads
it again and the mark is dropped. A file still marked damaged after its
copy finished is the finding.

---

### Step 15 — An empty file is reported, and a good copy clears it

**Result: NOT RUN**

**Do.**

```bash
touch "/Volumes/<GELCO mount>/To Sort/empty-test.mp4"
```

Wait a little over five minutes and one more pass (about nine minutes in
all). Then copy a real clip over that name.

**You should see.** First, a scanner line with `"event":
"scan.zero_length"`; `empty-test.mp4` under **Damaged files** on
Processing with **zero length**; and `Damaged:` in `processing_status`
naming it. No proxy, thumbnail or transcript job is made for it. After
the real clip is copied over it: the file goes to pending, is processed
like any other, and leaves the damaged list.

**If you do not.** An empty file that is never reported is MVI_5243 all
over again: report it. One reported sooner than five minutes after it
was made is the more dangerous fault, because Finder and card-copy tools
can put an empty file down before they fill it. So also copy a large clip
with Finder, and with the tool normally used for cards, and check that
nothing is called damaged while its copy is still running.

---

### Step 16 — A file sorted before it was processed

**Result: NOT RUN**

**Do.** Copy a clip into To Sort (a name with an accent in it, if there is
one to hand). As soon as it shows in `processing_status`, and before its
proxy is made, move it in Finder into the folder it belongs in. Do not
rename it.

**You should see.** Its jobs succeed, the proxy included, with nobody
pressing **Reprocess**: a stage that gave up while the file was not
reachable is queued again when the file is found (a
`relocate.stages_queued_again` line). The asset is never shown as
missing, and its page shows the new path. In the log of the worker that
took the job, a line with `"event": "relocate.rebound"`, the old path
(`was`), the new (`now`), `folders` (how many it listed) and `seconds`.

**If you do not.** A job whose error says the search `stopped after …`
ran out of its budget on the real share: raise
`FRAMEFOUND_RELOCATE_SECONDS` (20) or `FRAMEFOUND_RELOCATE_MAX_DIRS`
(3000) in `~/FrameFound/framefound.env`, and report the `folders` and
`seconds` it reached. An asset left missing with the file plainly there
under the same name: report the two paths. If the share hangs instead of
answering, note how long the worker stood still. Two jobs finding the
same file at the same moment has not been tried on PostgreSQL: two rows
for one file, or a database error in the worker's log, is that.

---

### Step 17 — Hot folders during a long scan

**Result: NOT RUN** (optional)

**Do.** Press **Scan now** on GELCO, which reads the whole library as the
schedule does. While it runs, copy a clip into To Sort.

**You should see.** `hot.offered` and `watcher.processed` for the new
clip while `scan.completed` for the whole library has not yet appeared.
If the scan itself meets a file that changed in the last minute, it does
not leave it for the next scan: the file is watched and catalogued once
it has stopped changing, and afterwards the last-scan line of
`processing_status` ends `, N too fresh and being watched`.

**If you do not.** New footage waiting for the end of a long scan is the
fault hot folders were meant to end: report how long it waited. A scan
shown as failed with `The scan stopped on an error before it finished.
What it had already catalogued is kept. Scan again to carry on. The
error: …` is a finding: copy the error, then press **Scan now** again.
No scan should stay "running" after it has stopped.

---

### Step 18 — A hot folder spelt in another case

**Result: NOT RUN** (optional)

**Do.** In the Hot folders box, replace `To Sort` with `to sort`. Save.
Copy a clip in. Put the box back afterwards.

**You should see.** The clip catalogued under `To Sort/`, as the disk
spells it, not under a second folder.

**If you do not.** The same clip under two spellings, or not found at
all: report it and put the box back.

---

## Part 5 — Timelines and Premiere

### Step 19 — The three import fixtures

**Result: NOT RUN**

On a Mac with Premiere. The fixtures point at stand-in clips in
`/Users/Shared/framefound-import-check/`.

**Do.**

```bash
mkdir -p /Users/Shared/framefound-import-check && cd /Users/Shared/framefound-import-check
```
```bash
ffmpeg -f lavfi -i testsrc2=size=640x360:rate=60000/1001 -f lavfi -i sine=frequency=440:sample_rate=48000 -frames:v 1200 -shortest -pix_fmt yuv420p -ac 2 framefound-check-59.94fps.mp4
```
```bash
ffmpeg -f lavfi -i testsrc2=size=640x360:rate=50 -f lavfi -i sine=frequency=440:sample_rate=48000 -frames:v 1000 -shortest -pix_fmt yuv420p -ac 2 framefound-check-50fps.mp4
```
```bash
ffmpeg -f lavfi -i testsrc2=size=640x360:rate=48000/1001 -f lavfi -i sine=frequency=440:sample_rate=48000 -frames:v 960 -shortest -pix_fmt yuv420p -ac 2 framefound-check-47.952fps.mp4
```

In Premiere, File > Import, each of these from
`~/FrameFound/src/apps/server/tests/fixtures/fcp7/`: `59.94_in_29.97.xml`,
`50_in_25.xml`, `47.952_in_23.976.xml`.

**You should see.** No relink prompt, and for each:

| Fixture | Timeline | One clip, exactly | First frame shows frame number | Marker "5 s in" where the picture shows |
|---|---|---|---|---|
| `59.94_in_29.97.xml` | "Import check 59.94 fps" at 29.97 | 299 frames | 238 | 298 (clip frame 149) |
| `50_in_25.xml` | "Import check 50 fps" at 25 | 250 frames | 200 | 250 (clip frame 125) |
| `47.952_in_23.976.xml` | "Import check 47.952 fps" at 23.976 | 239 frames | 190 | 238 (clip frame 119) |

Each clip on the timeline is about ten seconds, not twenty. The clip in
the bin is 20 seconds long.

**If you do not.** A clip twenty seconds long is the December fault, not
fixed for that rate. A first frame with another number means the in point
is counted at the wrong rate: note the number shown. A relink prompt
means the stand-in clip is not at the path above.

---

### Step 20 — The real case: DJI_0059, 4 to 14 seconds

**Result: NOT RUN**

**Do.** Ask Claude to build selects of DJI_0059 from 4 s to 14 s with no
handles (`moments` with that clip's id, `in_s: 4`, `out_s: 14`, and
`handles_s: 0`), with the profile of the computer Premiere is on, and
the token of step 13 in the connector (with **Allow export**, so the
file is written to the share). Import the file it names. Then once more
with the default handles.

**You should see.** The answer says `Sequence: 299 frames at 29.97 fps`.
In Premiere: a 29.97 timeline, the clip ten seconds long, starting at the
frame four seconds into the source (clip in 119, out 418). With the
default one-second handles: 359 frames, in 89, out 448. No hand rewrite
of the XML.

**If you do not.** Twenty seconds, or a clip that starts eight seconds
in: the December fault. Report the answer's `Sequence:` line and the
clip's in and out as Premiere shows them.

---

### Step 21 — Where the file lands

**Result: NOT RUN**

This writes new files into `_framefound` at the top of GELCO. It needs
the token of step 13, which has **Allow export**: only such a token
writes into a library.

**Do.** First, put the old token back in the connector for two calls (it
has no **Allow export**; step 13 said to revoke it only after this
step): `build_selects` for one clip with `profile` set and no
`output_path`, and once more with `output_path: "Projects/Check"`. Then
put the new token in. `build_selects` for one clip with `profile` set and
no `output_path`. Then again with the same title. Then once with a title
that has an accent, an en dash and a character Windows refuses (`:` or
`?`). Then once with `output_path: "Projects/Day 1?"`, and once with
`output_path: ".hidden"`. Then from the chat panel in the web app.

**You should see.** With the old token, nothing appears on the share. The
first answer reads `Written to …/FrameFound/data/outputs/GELCO/<title>
selects.xml. That is FrameFound's data folder on the server, not the
library, because this token does not have Export. With a token made with
"Allow export" ticked on the Security page, timelines go to the library's
output folder instead. …`, with no import line, and the second is refused
before anything is built: `output_path writes the timeline into a
library, and this token does not have Export. Nothing was built. …`.

With the new token, `/Volumes/GELCO/_framefound/<title> selects.xml`
appears, and the answer's `On <profile>:` path opens that same file from
the editing computer. The second build leaves the first alone and makes
`<title> selects (2).xml`, and says so. The odd title arrives as a
readable name with a dash where the refused character was. The answer is
a few lines, not the XML. `Projects/Day 1?` is made as `Projects/Day 1-`,
and the answer adds `The folder 'Day 1?' is named 'Day 1-': a share
cannot hold it as typed.` `.hidden` is refused: `'.hidden' is a name
FrameFound keeps for its own storage … so nothing was written.` From the
chat panel, the timeline is offered as a download and nothing new appears
on the share or in `data/outputs`. Import one of the written files in
Premiere from the share.

**If you do not.** A file on the share from the old token, or from the
chat panel, is a bug: report it. An answer that begins `Could not write
to` gives the reason in that same sentence, and a next step that fits
it. `FrameFound is not allowed to write there`:
the account FrameFound runs as must be able to make a folder and a file
at the top of each library (GELCO and Intel). A name the share turned
into something unreadable: report the title and the name on disk. If
Claude Desktop shows the answer oddly, or the conversation still carries
the XML, report what the client shows.

---

### Step 22 — Selects: the sentence, and one marker for each moment

**Result: NOT RUN**

**Do.** Rebuild the 10 December selects with the same `at_s` as before
for MVI_4964 and MVI_4958, with `return_xml: true` this once so the
answer carries every marker (`return_xml` alone writes no file: the
answer's `file.path` is null). Read each select's `markers[].said`,
`in_s` and `out_s`. Then build one select from two moments of one clip
about a second and a half apart, without `return_xml`, and import it.
Then ask Claude to `search_media` for a phrase said in one of the clips,
and to build a select from the time on that hit's line as it is. Last,
three calls that should be refused, on MVI_4964: a moment with `in_s: 20`
and no `out_s`; one with `in_s: 20`, `out_s: 22` and `at_s: 50`; one with
an `at_s` past the end of the clip.

**You should see.** For both clips, `said` is the sentence that was being
said at `at_s`, not the one before it, and `in_s`..`out_s` is that
sentence. The merged select has two markers, each on its own frame, on
the clip in the bin and on the clip in the timeline, each with its own
words. The search hit's time is printed to the millisecond with trailing
zeros dropped (`@44.01s`, `@12s`), and the select built from it is the
sentence that says the phrase. The three last calls are refused, each
with its reason and what to give: `… in_s (20) was given without out_s.
…`, `… at_s (50) is outside the range given, 20 to 22s. …`, `… is at or
past the end of the clip, which is …s long. …`; nothing is built.

**If you do not.** The sentence before: the December fault. A sentence
cut in the wrong place on real Whisper output is a finding about how
sentences are told apart (by capital letters and full stops, and by a
share of the characters inside a transcript line): send the transcript
line and the `in_s`/`out_s`. One marker carrying both comments: fault 10,
not fixed. Two markers on the very same frame has not been tried.

---

### Step 23 — The share away

**Result: NOT RUN** (ask the owner first: GELCO is offline while this lasts)

**Do.** Eject GELCO on the mini. Ask Claude for one small `build_selects`.
Mount it again.

**You should see.** The answer `Could not write to
/Volumes/GELCO/_framefound: … The timeline is kept on the FrameFound
server instead, at …/FrameFound/data/outputs/GELCO/…. Next: mount the
share, then build it again; …`. The file is there. Nothing was created at
`/Volumes/GELCO` while the share was away. After mounting, the library
comes back online by itself.

**If you do not.** A folder `/Volumes/GELCO` made on the mini's own disk
is the fault the writer was built to avoid, and it will hide the share's
next mount: remove the empty folder and report it at once.

---

### Step 24 — Other exports of a high-frame-rate clip

**Result: NOT RUN** (optional)

**Do.** From the web app, export a bin holding one 59.94 drone clip and
import it. If the Windows editing computer is to hand, import one written
timeline there through its profile's path.

**You should see.** The clip opens in the Source Monitor at its real
length, with its markers on the right frames.

**If you do not.** Report the length Premiere shows. Not covered at all
yet: rates of 100, 119.88, 120 and 239.76 fps (no fixture), a sequence
asked for by name at 59.94, and bringing a 59.94 cut back in with
`framefound ops shots import-cut`.

---

## Part 6 — The live catalogue: each of these waits for the owner's say-so

**Steps 25 to 28 change the production catalogue.** Do not run one
because the step before it passed. `framefound update` took a backup
before it started; take another first if a day has gone by:

```bash
framefound backup
```

### Step 25 — Frame counts: store them (CHANGES THE CATALOGUE)

**Result: NOT RUN**

**Do.** Only after step 10's report has been read, and the owner has said
yes:

```bash
framefound ops frame_counts --library GELCO --apply
```

**You should see.** `Stored the frame count of N file(s).` A second run
without `--apply` says `To fill: 0`. It fills an empty column and changes
no count already stored. Counts are stored as it goes, 200 files at a
time. Files listed under `Count not kept` or with no count in the
container get none, and are asked again by every run.

**If you do not.** An error part-way, or a run that was stopped: what was
stored stays stored. Run it again and it asks only about what is left.
To do the library in parts, add `--limit N`: the run ends with `Last file
asked: <file>` and `To carry on from there, add: --after <file>`, and the
next run takes that `--after`.

---

### Step 26 — Capture times: a small part first (CHANGES THE CATALOGUE)

**Result: NOT RUN**

**Do.** Only after step 11's report has been read, step 5's question
about the Canon is answered, and the owner has said yes:

```bash
framefound ops fix_capture_times --library GELCO --zone America/New_York --camera Canon --folder "<the Dec 10 folder>" --apply
```

`--folder` takes the folder's path inside the library; capitals do not
matter.

**You should see.** `Stored: N capture time(s) corrected, …`, and on the
next line `The time each of those files had before, and its new one, are
in …/FrameFound/data/capture_times/GELCO-<UTC time>.csv`. Open that file:
it has the columns `path`, `old_utc`, `new_utc` and `rule`, and one row
for each capture time that moved. If the
library had no zone yet, also `GELCO's time zone is now America/New_York:
files that arrive from here on are placed by it.` Then the values in
step 29, for that folder.

**If you do not.** `Not stored: GELCO is set to …`: the library already
has another zone; leave `--zone` out or change the library's setting.
`Not stored: the list of old and new times could not be written under …
Nothing was changed.`: the data directory is missing or cannot be
written to; nothing was stored, so mend that and run it again. `No
catalogued file is in the folder '<folder>' of GELCO. …`: the folder was
misspelt; nothing was changed. Wrong values in step 29: stop here. Every
old time is in the CSV file named after `Stored:` and in
`~/gelco-capture-times-report.txt` from step 11, and the backup is the
way back.

---

### Step 27 — Capture times: the rest (CHANGES THE CATALOGUE)

**Result: NOT RUN**

**Do.** Only when step 26 looked right in step 29, and the owner has said
yes:

```bash
framefound ops fix_capture_times --library GELCO --apply
```

Then once more, without `--apply`.

**You should see.** `Stored: …`, then the line naming a second CSV file
under `data/capture_times` (each run that moves a time writes its own;
none is overwritten), and from the second run `Nothing to change.` (or a
dry run with 0 files and 0 shots to store).

**If you do not.** Files still listed on the second run are files it
could not reach; they are counted under `Left alone` as `could not be
reached`. Mount the share and run it again. Rows counted there as `have
no capture time on record (--reread opens them)` are given a time, where
the file holds one, by running the tool with `--reread` (report first).
**Reprocess** does not do that.

Two things follow, and each is the owner's decision. Positions lent to
files with no GPS were matched by the old times; the tool says how many,
and [location.md](../location.md#after-capture-times-are-corrected) says
how to match them again. And every other library with a camera set to
local time needs its own zone and its own run of steps 11, 26 and 27.

---

### Step 28 — The transcripts that failed in November (A BACKFILL)

**Result: NOT RUN**

Only if step 7 showed **Transcribing speech is failing**, and only when
the owner says backfills may run.

**Do.**

```bash
framefound ops requeue_transcripts --library GELCO
```

Read the report, then the same with `--apply`.

**You should see.** The alert goes once five transcriptions in a row have
succeeded.

**If you do not.** New failures with a different error are a new fault:
the card on Processing shows the error they share.

---

## Part 7 — After the corrections

### Step 29 — The values the brief asked for

**Result: NOT RUN**

**Do.** Open MVI_5218 and MVI_5249, and ask Claude for `find_shots` over
the 10 December folder.

**You should see.**

| | Before | After |
|---|---|---|
| MVI_5218 capture time | 2026-12-10T09:20:15Z | 2026-12-10T14:20:15Z |
| MVI_5218 light | night | low sun |
| MVI_5249 capture time | 16:15Z | 21:15Z |
| MVI_5249 light | mid sun | golden hour or low sun |
| Any 10 December Canon clip shot between 08:00 and 16:30 | some say night | none says night |
| Canon and drone clips of the day | five hours apart | sort together |

And step 8's second call now gives a capture range that matches the day.

**If you do not.** A Canon clip still five hours early was not reached,
or states its own offset (step 5). A light that did not change on a clip
whose time did: run step 27's command with `--relight` (report first).

---

### Step 30 — Frame numbers on older clips

**Result: NOT RUN**

**Do.** After step 25, build a rough cut that runs a Quick 30 piece to
the very end of its clip, and import it.

**You should see.** No cut ends past the end of its file (in the
Christmas Loop some ended one to three frames past it).

**If you do not.** Report the clip, its stored frame count (step 10's
report lists it) and the out point Premiere shows.

---

## Summary

| Step | Description | Changes the live catalogue? | Result |
|---|---|---|---|
| 1 | Update, and what started | migration 0037 adds columns | NOT RUN |
| 2 | Scanner lists the hot folders | no | NOT RUN |
| 3 | Why 10 December was missed | no | NOT RUN |
| 4 | Time to list To Sort | no | NOT RUN |
| 5 | What each camera writes | no | NOT RUN |
| 6 | `processing_status` against Processing | no | NOT RUN |
| 7 | Failing-stage alert, damaged list | no | NOT RUN |
| 8 | `find_shots` dates and empty answer | no | NOT RUN |
| 9 | Integrity check on good files | no | NOT RUN |
| 10 | Frame counts: report | no | NOT RUN |
| 11 | Capture times: report | no | NOT RUN |
| 12 | Time zone, hot folders, output folder | a library's settings | NOT RUN |
| 13 | Token that may export and start scans | a new token, from an admin account | NOT RUN |
| 14 | A clip arrives by itself in five minutes | adds a test file | NOT RUN |
| 15 | Empty file reported, good copy clears it | adds a test file | NOT RUN |
| 16 | File sorted before it was processed | adds a test file | NOT RUN |
| 17 | Hot folders during a long scan | adds a test file | NOT RUN |
| 18 | Hot folder in another case | a setting, put back | NOT RUN |
| 19 | Three import fixtures in Premiere | no | NOT RUN |
| 20 | DJI_0059, 4 to 14 seconds | writes a timeline file | NOT RUN |
| 21 | Where the file lands, with and without Allow export | writes timeline files | NOT RUN |
| 22 | Sentence and markers | writes a timeline file | NOT RUN |
| 23 | The share away | writes a timeline file on the server (takes GELCO offline) | NOT RUN |
| 24 | Other high-frame-rate exports | no | NOT RUN |
| **25** | **`frame_counts --apply`** | **YES — owner's say-so** | NOT RUN |
| **26** | **`fix_capture_times --apply`, one folder** | **YES — owner's say-so** | NOT RUN |
| **27** | **`fix_capture_times --apply`, the rest** | **YES — owner's say-so** | NOT RUN |
| **28** | **`requeue_transcripts --apply`** | **YES (a backfill) — owner's say-so** | NOT RUN |
| 29 | The values the brief asked for | no | NOT RUN |
| 30 | Frame numbers on older clips | writes a timeline file | NOT RUN |

---

## Not checkable by a step

These came up in the work and have no single check; they are things to
watch for while doing the rest.

1. **PostgreSQL.** The test suite runs on SQLite, and migration 0037 is
   tested there only (`tests/test_december_fixes_migration.py`). The new queries (stage health,
   `processing_status`, the date bounds of `find_shots`, both ops tools,
   the moved-file search) have not run on the mini's PostgreSQL. One
   engineer reports the stage-health and `processing_status` tests
   passing once on a throwaway PostgreSQL 16 with no pgvector and tables
   made from the models; that run was not repeated when this page was
   checked.
2. **Timings.** None was measured on the share: the five minutes of
   step 14, the reports of steps 10 and 11, the moved-file search of
   step 16, and `processing_status` on the full catalogue.
3. **Read-only and no-permission mounts.** The tests ran as root, which
   may write anywhere, so the failed writes of step 21 (`Could not write
   to …`) have only been seen with stand-ins. If FrameFound is stopped
   in the middle of a write, an empty `<name>.xml` and a hidden
   `.<name>.<random>.part` file can remain in the output folder; both are
   safe to delete by hand.
4. **The containers.** A timeline there should always go to
   `/data/outputs/<library>/`, because every library is mounted
   read-only. Not run on a container install.
5. **Browsers.** The new pages have been seen in Chrome on Linux only.
6. **The Update button (added 2026-12-12, phase 2).** Manage → System →
   *Update* starts `framefound update` as a program of its own, in its own
   session, so that launchd stopping the API does not stop the update with
   it. That has been tested with stand-ins only; no update has been run
   from the button on a Mac. The first time: press *Check for updates*,
   then *Update*, and watch that the page says "restarting", comes back by
   itself, and ends on "The last update finished: … to …". If the page
   never comes back, `~/FrameFound/logs/update.log` has what the update
   said, and `framefound update` in Terminal finishes the job.
7. **The glossary (added 2026-12-12, phase 2).** No real recording has
   been transcribed with a glossary: the tests use a stand-in for speech
   recognition. On the Mac, after the update: open the GELCO library's
   **Glossary**, press *Add found names*, read the list and *Save*; then
   *Check existing transcripts* and read the report before pressing
   *Change these transcripts*. Then transcribe MVI_5249, MVI_5248 and
   MVI_5219 again (they have no hand corrections, so they are redone) and
   check that they say "George E. Ley Company", "Mallick" and "Corey". If
   a name is still wrong, the way it was written is the heard-as spelling
   to add to that name's line. The hotwords option needs faster-whisper
   1.0.2 or later; the Mac has 1.2.1.
8. **One read of each original (added 2026-12-12, phase 2).** The combined
   ffmpeg command was run against real ffmpeg on Linux with the CPU
   encoder only. Not yet seen: `h264_videotoolbox` with `-q:v 60` on this
   Mac (does it run, how do the proxies look, how big are they), and the
   time saved on the share. On the Mac, after the update: take the
   "before" ingest times first (Manage → System → Ingest times, GELCO,
   2026-12-10); then drop two or three new clips in, one of them with two
   audio streams; when they are done, check that each has a proxy that
   plays with sound, frames and a transcript, that
   `~/FrameFound/data/tmp/speech/` is empty, and that the log has
   `transcript.from_local_audio` for each. Then read Ingest times again
   for those files. If proxies look wrong, set
   `FRAMEFOUND_PROXY_VIDEOTOOLBOX_QUALITY=0` in `framefound.env` and
   restart: that is the encoder used until now.
9. **New footage first (added 2026-12-12, phase 2).** Checked against a
   real Redis on Linux, not on the Mac's queues. To see it: while a long
   job list is waiting (a requeue of old transcripts, say), copy one clip
   into `To Sort`. Its proxy and transcript should be made as soon as the
   jobs already running finish, not after the list. The log has
   `metadata.first_in_line` for it. Manage → System should still show the
   waiting counts for each queue (they are now added up over four lists).
   Jobs that were already waiting when the update is installed are done
   first; that is expected.
10. **Speech to text on the graphics chip (added 2026-12-12, phase 2).**
    Nothing of MLX Whisper has run: it was built on Linux against the
    package's published code, with a stand-in for the program in the
    tests. On the mini, follow "Speech to text on the graphics chip" in
    `docs/mac.md`, then check: (a) MLX Whisper installs and its check
    passes; (b) the model is accepted (safetensors weights, a maker on the
    list); (c) **Try it on a sample** shows words that were said, a time,
    and a memory figure near Activity Monitor's; (d) a new clip's
    transcript has `mlx-whisper/…` as its model and the log has
    `transcript.on_graphics_chip`; (e) with local AI paused, the next
    clip's transcript is made by the processor; (f) Premiere stays
    responsive while a long interview is transcribed by day. If (c) shows
    no memory figure, this version of MLX has renamed the call that
    reports it; say so and it will be fixed.
11. **Redo transcripts (added 2026-12-12, phase 2).** Tested on SQLite
    with the transcription worker stood in for. On the mini: choose one
    small library, press **See what would be redone** and check the count
    looks right; start the run in the evening; the next morning the page
    should say how many were redone, those clips' transcripts should name
    the new model with their version raised, and a clip you corrected by
    hand should be as you left it. The log has `transcript.redo_left` for
    any clip the worker left because another engine had the turn.
12. **Dialogue levels (added 2026-12-13, phase 2).** The meter is tested
    against a tone of known level; the XML has not been opened in
    Premiere. On the mini: ask for selects (or a rough cut) of two
    interview bites from different days and open the XML in Premiere. Each
    bite's clip should show a volume change in Effect Controls → Audio →
    Volume → Level (for example -4.0 dB), the b-roll should show 0 dB, and
    the tool's answer should say "Dialogue levelled to -22 LUFS on …". If
    Premiere shows 0 dB on the bites, or refuses the file, say so: the
    filter's spelling is the thing to fix. Then play the bites against the
    Loudness Radar or the audio meters: they should sit near -22 LUFS.
13. **Cut points (added 2026-12-13, phase 2).** Tested on a tone over
    noise, never on a voice. On the mini: ask Claude for a rough cut of
    three bites from the 10 December interviews with `snap_to_speech`, and
    open it in Premiere. Each bite should start a few frames before the
    first word and end just after the last, with no clipped word and no
    word from the line beside it. Try one bite recorded in wind. If bites
    start late or end early, or run into the next line, say which and by
    roughly how many frames: the pre-roll and post-roll are two numbers.
14. **Shots that show the same picture (added 2026-12-13, phase 2).**
    Tested with a stand-in for the model and drawn pictures. On the mini:
    AI models → Review a folder, on a folder holding one locked-off
    interview and one clip of varied b-roll. The review should finish far
    sooner on the interview than its shot count suggests, and its closing
    sentence should say how many shots "showed the same picture as a shot
    already looked at". Open the interview: its shots should share one
    caption and score, and the b-roll's shots should each have their own.
    If b-roll shots that plainly differ share a caption, or interview
    shots are each asked about, say so. The switch is AI models → What the
    Looker does → Skip shots that show the same picture.

15. **Compare speech to text (added 2026-12-13, phase 2).** Tested with
    stand-ins. On the mini: correct the first ten minutes of MVI_5249,
    MVI_5248 and MVI_5219 (step 17), then AI models → Speech to text →
    Compare on your corrected clips. Copy the table into
    `docs/benchmarks.md`.
16. **The processor's model (added 2026-12-13, phase 2).** Tested with
    stand-ins. On the mini: add `Systran/faster-whisper-large-v3`, choose
    it under Model for the processor, Try it on a sample. If Check says
    "not a CTranslate2 Whisper model", say so: the header check is the
    place to look.
17. **Fixes from the first measurements (added 2026-12-13, phase 2).**
    None of this has run on a Mac. On the mini, after the update:
    - AI models → Sharing this Mac: set 16 GB by day and 24 GB overnight
      (the mini saved 8 and 20 before the defaults changed).
    - Add a model, Check: `mlx-community/whisper-large-v3-turbo` and
      `Systran/faster-whisper-large-v3` should each be allowed, with the
      line "Its page does not say what it was made from; FrameFound knows
      this build by name." If either is still refused, or the MLX one
      downloads and will not load, say which and what the page said.
      `mlx-community/whisper-large-v3-turbo-fp16` should now be refused
      at Check; Remove the copy already downloaded.
    - Start a folder review, then press Download on a model: the download
      should start within a minute, not after the review.
    - Try it on a sample: the sample named should be a clip with speech,
      and the processor's line should give the load apart.
    - Open MVI_5249: Correct, fix "George Lake Company" to "George E. Ley
      Company" against the sound, Done. The line should show "First
      written as". Press Listen again, confirm, and when the new
      transcript arrives read the same line.
    - After the comparison (step 15), Read what each engine wrote: look
      for "George E. Ley Company" (MVI_5249), "Mallick" (MVI_5248) and
      "Corey" (MVI_5219) under each engine.
18. **Search models (added 2026-12-13, phase 2).** No ONNX model was
    loaded where this was built. On the mini: add `onnx-community` as a
    converter, install ONNX Runtime under Software, and add an ONNX build
    of SigLIP 2 base. If Check refuses it, copy what it says (the file
    names it wants are `onnx/vision_model.onnx` and
    `onnx/text_model.onnx`). Press Test on the model: it should say it
    made some hundreds of numbers each from a picture and a sentence. Then
    Search → Compare them, and copy the table into `docs/benchmarks.md`.
    If the new model scores near zero on every column while the model in
    use does not, say so: the padding of its words or the name of its
    output is the place to look.
19. **The Speaker (added 2026-12-13, phase 2).** Kokoro was run where
    this was built, but never through the page and never on a Mac. On the
    mini: add `hexgrad` as a maker and `onnx-community` as a converter (if
    you accept both), press Install beside **Kokoro (ONNX Runtime)** under
    Software, and add `onnx-community/Kokoro-82M-v1.0-ONNX`. If Check
    refuses it, copy what it says: the files it wants are one
    `onnx/model*.onnx` and `voices/*.bin`. Under Speaker choose the model
    and a voice and press **Try it on a sample**: listen, and note the
    time and memory. Then read three sentences into a library and confirm
    that `Narration/<name>.wav` is in its output folder, that Premiere
    imports it, and that Get Info (or `ffprobe`) shows "Synthetic voice"
    in its comment. Read the same name again: there should be a second
    file ending ` (2)`, and the first untouched.
20. **A second search index (added 2026-12-13, phase 2).** Never run on
    PostgreSQL or with a real model. After updating, confirm the update
    finished without an error (it runs migration `0044`). Run
    Search → Compare them first, then **Start a second index** with the
    SigLIP 2 build, choosing Now. Note the estimate it shows. Watch that
    the count rises, that Stop filling stops it within a minute and keeps
    the count, and that Go on filling continues from that count. Edit in
    Premiere while it runs by day and say if anything stutters. When it
    says Complete, note the real time against the estimate. Search results
    should be exactly as before throughout.
21. **Search reading the second index (added 2026-12-13, phase 2).** The
    database side was checked on a PostgreSQL in the build container, not
    on this Mac, and no real model has answered a query. With the index
    from check 20 complete: under **Try it on a sample** type three
    searches you know the answers to (a place, an object, a kind of shot)
    and note for each model the two times, the memory, and whether the
    pictures are right. Press **Use this index for search**; the top line
    should name the new model. Run the same three searches on the Search
    page and from Claude, and open "more like this" on one clip. Note how
    long a search takes. Add one new file and confirm it is found after
    the index has taken it (the card's count rises). Press **Go back to
    the built-in model** and confirm the searches answer as before. Tag
    suggestions should be unchanged throughout.
22. **Names said the way the glossary says (added 2026-12-13, phase 2).**
    No real voice has read a respelling. On the GELCO library's page,
    open **Glossary** and add `| say: Lay` to the Ley line (and one for
    any other name the Speaker gets wrong); save, and confirm the line
    comes back with its `say:` part. On **AI models → Speaker**, choose
    that library and type a sentence with the name in it: the line under
    the box should list "Ley → Lay". Read it aloud and listen. If the
    name is still wrong, try other respellings and note which one works;
    if none does, say so, because that means the list needs phonemes.
    Re-transcribe one interview clip and confirm the transcript still
    spells Ley, not Lay.
23. **A reading under a rough cut (added 2026-12-13, phase 2).** No
    editing program has opened one of these timelines. Read a short
    script aloud into a library (check 22's will do), then ask Claude for
    a rough cut of two or three clips from that library "with the
    narration <its name>", with your Mac's profile. Import the file in
    Premiere: there should be a third audio track holding the WAV from
    the start, online, named "Synthetic voice: …", with a marker on it.
    Play it and confirm the sound is the reading at its normal speed and
    pitch. Do the same import in Resolve if you use it. On the cut's page
    in FrameFound, confirm the "synthetic voice" pill, and download the
    cut again from there to confirm the reading comes with it.
24. **Re-check faces (added 2026-12-18, phase 3).** Tested on made-up face
    vectors and blank frames; never run on the real catalogue. On
    **People**, press **Re-check faces** and read the report before
    pressing **Do it**: note how long the report takes (every face that is
    nobody yet is read into memory), and whether the count of faces under
    40 pixels looks right against a few you know. After **Do it**, open a
    named person and judge the unreviewed guesses: the card's "accepted and
    refused" line is the figure that says whether the bar is right. If the
    guesses are poor, untick "Let a strong match join" and everything waits
    as a suggestion. The automatic passes need the worker and the
    scheduler running; the next morning the card should say "The last
    pass, overnight".
25. **Possibly the same person, and Undo merge (added 2026-12-18, phase
    3).** Tested on made-up face vectors only. After a re-check pass, look
    at **Possibly the same person** on **People**. Judge the first twenty
    pairs: how many really are one person? Many wrong pairs means the two
    bars in `ai/merge_suggestions.py` are too low for this catalogue; an
    empty list beside groups you know are one person means too high. Note
    the count and how long the pass took with the comparison added (every
    group's faces are read into memory). Press **Merge** on a pair you
    are sure of, open the person kept, confirm "Merged into this person"
    is there, press **Undo merge** and confirm the other group is back
    with its faces and that the pair is not offered again after the next
    pass. Press **Not the same** on a pair of siblings and confirm it
    stays away after the next pass.
26. **More than one look per person (added 2026-12-18, phase 3; a trial,
    off).** This is the measurement the plan asks for. First, with the
    box unticked, run **Re-check faces**, answer at least thirty of the
    pass's guesses across your named people, and note the card's line "Of
    the last pass's … you accepted … and refused …". Then tick **Compare
    a face to the nearest of a person's looks**; the line under it should
    say how many people have more than one look (Brian Ley, merged across
    years, is the one to watch). Run **Re-check faces** again and answer
    at least thirty of the new guesses. The card then shows the share
    right for each way. Leave the box ticked only if the share with looks
    is higher; untick it otherwise and say so, and the trial is removed.
27. **A tag list for a library (added 2026-12-18, phase 3).** On
    **Libraries**, open GELCO's **Tags suggested here**, press **Only the
    ones used here**, read the line about suggestions already waiting,
    and save. Copy a new clip into GELCO's hot folder and, once it is
    processed, confirm it is offered only tags from the list. Then tag
    one GELCO picture by hand with a tag you unticked and confirm the tag
    is ticked again in the list. Leave the other libraries alone and
    confirm their suggestions are as before.
28. **Courses on the Places map (added 2026-12-18, phase 3).** On
    **Places**, note how the GELCO courses are grouped now: which run
    together and which are split. Open **Courses**, choose one of them,
    set how far out, name it, and press **See what is inside**; the
    count should be about what was shot there. Save it and confirm the
    tile carries the name and a "course" mark and that its neighbours
    are no longer mixed in. Try a second course that sits next to the
    first. Then **Remove outline** on one and confirm the map is as it
    was. Write down any course a circle fits badly; those are the case
    for drawing outlines by hand.
29. **Who is talking (added 2026-12-18, phase 3).** Open a GELCO
    interview where Brian Ley is named, and press **Who is talking** on
    its transcript. For the first twenty lines with a name on offer,
    play each and write down whether the name is right. Do the same on a
    clip with two people and on one with a voice over course footage;
    those should offer little or nothing. If fewer than about nine in
    ten offers are right, say so: the offers are not worth having
    without a voice model. Then say **Yes, on all of them** on one clip,
    press **Done naming**, and confirm the names read in the transcript.
30. **The sort plan (added 2026-12-18, phase 4).** With a real shoot
    waiting in GELCO's **To Sort**, open **Libraries**, GELCO, **Sort
    plan**. For each folder suggested, say whether that is where you
    would have put those files. Write down every one that is wrong and
    every file with no suggestion that you knew where to put; those are
    what the planner needs next. Then move one group on the share and
    confirm, a few minutes later, that the plan no longer lists them and
    the files show under their new folder.
31. **Finding quotes (added 2026-12-18, phase 4).** In Claude, ask for
    "the lines about how long the company has been here" in GELCO and
    check that `find_quotes` is used and that each line is a whole
    sentence. Build a rough cut from three of the lines with the in and
    out as given, open it in Premiere, and listen to each cut: no
    clipped first word, no start of the next sentence. Then ask for "a
    digest of the 10 December interviews" and say whether the lines
    picked for each clip are ones you would have looked at. After check
    29 has put names on a clip, ask for "what Brian said about crews".
32. **Watching a cut (added 2026-12-18, phase 4).** First run
    `ffmpeg -hide_banner -filters | grep " ass "` in Terminal: a line
    back means captions can be drawn. Open a real cut of about a minute
    on the Cuts page, press Render a preview, and time it. Watch it:
    every piece in order, sound level even, nothing black. Then tick
    Captions and Name lines, render again, and say whether the captions
    are the right size and whether each name appears under the right
    person. Try one cut holding a clip that has no proxy yet and check
    the refusal names the clip.
33. **Recording a finished timeline (added 2026-12-18, phase 4).** In
    Premiere, open a sequence that was finished there and export it
    (File, Export, Final Cut Pro XML). On the Cuts page open "Record a
    finished Premiere timeline", choose GELCO and the file. Check the
    piece count against the sequence and read the clips it would leave
    out: each should be something that really is not in the library
    (music, a graphic). Record it, open it from the list and check a
    few in and out points against Premiere. Choose the same file again:
    it should say it is already in history.
34. **Black (added 2026-12-18, phase 4).** Find a clip that starts with
    the lens cap on or ends in a fade, and one shot at night. Run
    `framefound ops shots backfill --library GELCO --folder "<its
    folder>" --redo --inline`. In Claude, ask for the shots in that
    folder: the black stretch should be missing and the answer should
    say one was left out; the night shot should still be listed. If
    the black stretch is still offered, or the night shot is gone, send
    me the clip names: the thresholds in `media/black.py` need moving.
35. **Revising a cut (added 2026-12-18, phase 4).** In Claude, build a
    short rough cut of five or six pieces, then ask: "drop the third
    shot, end the fourth a second earlier, and open with the last
    one". Check that `revise_cut` is used (not `build_rough_cut` with
    every piece again), that the Cuts page shows version 2 beside
    version 1, and that Compare shows exactly those three changes. Open
    version 2 in Premiere and check the trimmed out point.
36. **Music under a cut (added 2026-12-18).** Put a stereo .wav or .mp3
    in a library folder and let it be scanned. In Claude, build a short
    rough cut "with <the file> under it at -18". Open the timeline in
    Premiere and check: the song is on two tracks below the clips'
    sound, left on one and right on the other; clicking one selects
    both and dragging one moves both; it ends where the picture ends;
    and it sounds stereo, not the same channel twice. If the pair
    imports as two separate clips, or as one channel doubled, tell me
    which: that is the part I could not test without Premiere.
