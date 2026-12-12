# ADR-0025: A capture time is placed by the file's own offset, else by what its camera is known to write, else as a wall clock in the library's time zone

- Status: Accepted
- Date: 2026-12-11

## Context

`captured_at` is stored in UTC, and three things are built on it: the order
footage sorts in, the date filters, and the sun's elevation and light class
of every shot (`media/sun.py`, `processing/shots.py`).

Until now a time read from a file was stored as it was written. A time with
no offset was taken as UTC, and so was a time the container says is UTC.
On the shoot of 2026-12-10 that was wrong for one camera and right for
another, in the same folder:

- **Canon EOS R8.** MVI_5218, shot at Coatesville at 9:20 in the morning
  Eastern time, was stored as `2026-12-10T09:20:15Z`: five hours early. The
  sun came out about 31 degrees below the horizon and the shot was labelled
  "night". MVI_5249, shot at Metedeconk at 4:15 in the afternoon, was stored
  as 16:15Z and labelled "mid sun" for an interview lit by a setting sun.
  Every Canon clip of the day had the wrong light, sorted five hours ahead
  of the drone that flew over it, and fell outside date filters. The camera
  writes the digits of its own clock into QuickTime's creation time, a field
  the format defines as UTC.
- **DJI.** The drone clips of the same day were right as stored. The drone
  writes real UTC into the same field.

So the field alone does not say what the digits mean. Three kinds of
evidence are available, and they differ in how far they can be trusted:

1. **An offset the file states** beside its time (`OffsetTimeOriginal`, a
   sub-second composite that carries the offset, Apple's
   `Keys:CreationDate`, Sony's `CreationDateValue`, Canon's maker-note
   `TimeZone`). It is exact when present, and as right as the camera's own
   time-zone setting.
2. **Who made the file.** A maker is consistent: the Canon writes its wall
   clock where the container says UTC, the DJI writes UTC.
3. **Where the footage was shot**, which the file mostly does not say and
   the owner knows: GELCO's cameras are set to Eastern time.

Two smaller facts shaped the detail. The earlier parser cut a time at its
sub-seconds and lost the offset that followed them (`10:30:00.45-04:00`
became 10:30:00 UTC), so a photograph that stated both sub-seconds and an
offset was hours off as well, in any library. And ExifTool, asked for a
flat list, hands back one winner per tag name; the winner between an XMP
`CreateDate` and QuickTime's is not the one a reader would pick, so the
reading needs each tag with its group.

What could be checked here and what could not: the ExifTool behaviour above
was seen with ExifTool 12.76 on files made on the build machine. No Canon,
DJI, Sony or Apple original was available. What those cameras write is
taken from the evidence of 2026-12-10 for Canon video and DJI video, and
from ExifTool's tag tables and Apple's documentation for the rest, and the
report described below exists so that it is checked against the real
catalogue before anything is stored.

## Decision

**The probe reports what the file says; one function decides what moment
that is; the digits and the rule are kept beside the result.**

`processing/probe.py` reports the digits of the file's clock, the offset if
the file states one, the tag it came from, and whether that tag is one the
container defines as UTC. `media/capture_time.py` (`place`) turns that into
a moment, in this order:

1. **The file states its own offset: that offset.** Rule `offset:-05:00`.
   The library's zone is not consulted.
2. **The time is from a field the container defines as UTC, and the camera
   is known to write real UTC there (DJI, Apple), or the file names no
   camera at all: as it stands.** Rule `utc`. A file that names no camera
   was written by software (an export, a screen recording), and software
   writes what the format says.
3. **Otherwise the digits are a wall clock**, read in the zone set for the
   file's folder or the nearest folder above it that has one
   (`folder:<zone>`), else in the library's zone (`zone:<zone>`). This is
   where the Canon lands, by a built-in entry, and where a camera nobody has
   listed lands: a camera with no notion of zones can only write its wall
   clock.
4. **No zone is set anywhere: as UTC, as before.** Rule `no-zone`. The
   digits of a time with no offset are not shifted in a library until its
   owner says where its clocks are set. There is one case where such a file
   still moves, because a different tag is read: see "Which tag is read"
   below.

**Which tag is read.** One reading is chosen per file, in the order given in
`capture_from_tags` (`processing/probe.py`): the moment of exposure, then a
creation time that states its offset, then the container's creation time,
then any other creation time. The container's time comes before an XMP or
EXIF `CreateDate` that has no offset. Before this decision the flat listing
handed back one `CreateDate`, and for a file with both it was the XMP one.
So a file that holds a container time and an offset-less XMP or EXIF
`CreateDate` (an export with an XMP date, typically) is now read from its
container, as UTC, and its stored time changes by the difference between
the two when it is read again, with or without a zone set. The container's
time is the better answer for such a file, the order is kept, and a test
pins it (`test_a_containers_time_is_read_before_a_create_date_with_no_offset`).

Where a clip carries its start twice, as an EXIF time with no offset and as
the container's time, and the two are within 45 minutes of each other, they
are one clock written twice and the EXIF copy is judged as the container's
is (rule 2 or 3 by camera). No zone but UTC itself is within an hour of
UTC, so a wall clock beside real UTC cannot be that close. Without this, an
EXIF name on a drone's UTC would have moved it five hours.

The library carries the settings: `time_zone` (an IANA name such as
`America/New_York`, so daylight saving is the zone's business: four hours
in July, five in December) and `capture_time_rules`:

    {"cameras": {"Canon EOS R8": "wall-clock" | "utc"},
     "folders": {"Trips/Scotland 2027": "Europe/London"}}

A camera rule is the owner's word about that camera and comes before the
built-in table and before the file's own offset: `wall-clock` reads its
digits in the zone whatever the file claims, which is the way out for a
camera whose own time-zone setting was never set; `utc` takes its files as
they stand. A name matches by whole words from the front, the longest
first, so "Canon" covers every Canon and one model can differ. Rules are
checked when they are saved, and a misspelt section, rule or zone is
refused: a rule that silently matches nothing leaves every time where it
was and looks like a rule that worked.

Two hours a year need a decision, and both are the plain reading of the
digits. When the clocks go back an hour happens twice: the first pass
(daylight time) is taken. When they go forward an hour never happens: a
clock showing it had not been put forward yet, so it is read as the
standard time it was still keeping.

Each asset keeps `captured_wall` (the digits) and `captured_rule` (which of
the rules placed it). With those, a zone set or changed later is applied
from the catalogue, without opening a file on the share.

**Existing rows are corrected by an ops tool that reports first.**
`framefound ops fix_capture_times --library <name>` places every file in
the library again and prints, with nothing changed: one line per camera and
kind of file with the rule its files get and why, and how that checks
against anything else the file offers (its own offset against the zone, the
container's time against the offset, the GPS receiver's time); every
capture time that would move and by how many hours; and the shots whose
light class would change. `--apply` stores the times, the readings and the
rules, works out the sun again for the shots of clips that moved (the
picture is not decoded again), and writes one audit row. A second run finds
nothing to do. A library with no zone is given one with `--zone`, which
`--apply` stores on the library so that the next file in is placed the same
way.

Which rule each camera uses is recorded where it can be checked: the
built-in table in `media/capture_time.py` (Canon: wall clock; DJI, Apple:
UTC), each asset's `captured_rule`, and the per-camera lines of the report.
Sony has no entry: its files are expected to be placed by the offset they
state, and the report will show whether they are.

## Alternatives considered

- **Trust the file.** This is what was there. It is right for every file
  that states an offset and for the DJI, and five hours wrong for the Canon,
  with nothing in the file to tell the two apart. It also cannot be made
  right later, because nothing records that the digits were a wall clock.
- **One zone for the whole install.** Simplest to set, and right for GELCO
  today. But the zone belongs to where the cameras were, not to where the
  server is: a second library for footage shot elsewhere, or one trip in
  this one, would be wrong with no way to say so. A zone on the library
  costs one more field, and the folder rule covers the trip.
- **Derive the zone from GPS.** Attractive because nobody has to set
  anything. Rejected as the rule for four reasons. The clips that need it
  are the ones without GPS: the Canon carries none, and a position lent from
  a neighbouring file was matched using the very times in question. It would
  need a map of zone boundaries, a new dependency to keep current. It says
  where the camera was, not what its clock was set to, which differ on any
  trip where nobody touched the clock. And it makes a capture time depend on
  a position that can itself be corrected later. GPS is used where it is
  strong: the receiver's own time is real UTC, and the report sets the
  placed time against it, so a wrong zone or a wrong camera rule shows up as
  a camera whose files are all the same number of hours from their GPS time.
- **Per-camera rules with no built-in table.** Nothing would be assumed,
  and nothing would work until every camera had been listed by hand. The
  two makers there is evidence for are built in; everything else is a rule
  the owner can add, and the report names every camera it had to assume
  about.
- **A fixed offset per library ("-05:00").** It is what the evidence of one
  December day shows, and it would be an hour wrong from March to November.

## Consequences

- Setting GELCO's zone and running the tool moves each Canon clip of
  2026-12-10 forward five hours. With the repo's sun model MVI_5218 goes
  from about 32 degrees below the horizon ("night") to about 17 above ("low
  sun") and MVI_5249 from "mid sun" to "golden hour". The drone clips do not
  move. Tests hold both.
- **A setting somebody has to get right.** A library with the wrong zone
  places every wall clock wrongly, and consistently, so it looks plausible.
  The report's check against GPS time and against the files' own offsets is
  the guard; it only works for cameras that have one or the other.
- **A camera nobody has listed is assumed to write a wall clock** where its
  container says UTC. If it in fact writes UTC, its clips move when they
  should not. The report says "not known to write real UTC" on that
  camera's line; the fix is a `utc` camera rule. The opposite default would
  have left the next wall-clock camera five hours out without a word, which
  is the fault this started from.
- **The offset is only as right as the camera's own setting.** A camera
  left on its factory zone stamps `+00:00` on local digits, and rule 1
  believes it. The report shows the disagreement with the zone and names
  the `wall-clock` rule that overrules it.
- **In a library with no zone, files that state an offset now move** to
  where they say they are. So does a file that holds both a container time
  and an offset-less XMP or EXIF `CreateDate`: it is now read from its
  container (see "Which tag is read"), and the tool's report lists it like
  any other time that moves. Everything else there is untouched.
- **The table of makers is knowledge that can be wrong or go stale.** Only
  Canon video and DJI video rest on evidence from this catalogue. Apple's
  entry is from documentation, and firmware can change what a maker writes.
- **Corrections do not ripple.** The tool recomputes sun and light. It does
  not redo what else was built on the old times: positions lent to files
  without GPS (matched to neighbours shot within two hours), cuts already
  built, and anything a model wrote about a shot with the old light beside
  it. It says so when it stores, and how many lent positions there are.
- **What a row keeps is not everything the file said.** An offset or a
  container's claim of UTC that a `wall-clock` camera rule set aside is not
  on the row; to have it back after the rule is removed the file is read
  again (`--reread`).
- Sub-seconds are still dropped from the stored time, as before, so that
  correcting a zone does not also shift every time by a fraction.
- Where only ffprobe is installed, a clip's camera is not known, so a Canon
  clip there is placed as `utc`, which is the old behaviour. ExifTool is
  what makes the Canon rule reachable.
