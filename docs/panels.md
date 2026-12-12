# Editing panels — Premiere Pro and Lightroom Classic

Two clients, one contract. Both authenticate with a **panel token** and talk to
`/api/v1/panel`. Neither can write to the catalogue, and neither can touch an
original.

They are separate codebases because the applications share no extension
technology: Premiere is UXP (JavaScript, manifest-declared permissions),
Lightroom Classic is the Lightroom SDK (Lua, loaded from a plugin directory).
There is no version of this where one codebase serves both, and pretending
otherwise would produce something worse than either.

---

## What they do

| | Premiere | Lightroom Classic |
| --- | --- | --- |
| Search the catalogue | yes | yes |
| Import at workstation paths | direct, falling back to FCP7 XML | adds by reference |
| Diagnose a wrong path profile | via the panel's note | dedicated menu item |
| Write to FrameFound | never | never |

The common thread is the **path profile**. The catalogue stores
`/media/gelco/2026/a001.mp4`; a Windows edit bay sees `Z:\2026\a001.mp4`. The
`path_mappings` table has held those per-workstation profiles since Milestone 2
and nothing consumed them until now. Without translation, an import produces a
project full of offline media — which looks like a broken server, a missing
drive, or a corrupt project, and almost never like a path bug.

---

## Panel tokens

Created in **Security → Panel tokens**. One per machine.

- **Shown once.** Only a SHA-256 hash is stored, so a database leak exposes no
  working credential and there is no endpoint that can redisplay it.
- **Read-only by default.** `export` — permission to have the server produce
  a new full-size file: an FCP7 bin for Premiere, or a video frame grab for
  a Lightroom listing — is a separate opt-in (**Allow export**). For the
  Claude (MCP) connector the same scope means writing timeline files into
  a library, see below. Searching, direct import and adding files where
  they are need only `read`. `GET /panel/me` says which
  scopes a token has; both clients show it on their connection test.
- **No token can change, move, overwrite or delete a file in a library.**
  Two scopes let the Claude (MCP) connector act, and the panels never ask
  for either: `tag` — queuing tag *suggestions* and recording your own
  decisions, the one catalogue write — and `scan` (2026-12-11) — asking
  the scanner to read a library, or one folder of it, now; files are read
  and catalogued, never changed. Each is a box on the token form:
  **Allow tagging** comes ticked for a Claude (MCP connector) token and
  can be unticked, and **Allow starting scans** is off for every client
  unless ticked. Neither works for a read-only account's token, and
  `scan` works only for an admin's token: the server refuses a scan asked
  for with anyone else's, on every call. See [mcp.md](mcp.md). That is the
  promise the short scope vocabulary exists to keep readable.
- **The only thing a token can add to a library is a new timeline file,
  and only with `export`.** Since 2026-12-11, `export` lets the
  connector's builders (`build_rough_cut`, `build_selects`) write a new
  timeline file (`.xml`) into a library's output folder, or a folder
  named with `output_path`. It never replaces a file and never touches an
  original ([storage.md](storage.md#timelines-in-a-library)). A token
  without `export` writes nothing into a library: its timeline is kept in
  FrameFound's own data folder on the server. A read-only account's token
  writes no file at all. The panels' own routes write nothing to the
  share.
- **Scopes are set when a token is made** and cannot be changed. To add
  one, make a new token and revoke the old one.
- **Revocable**, listed with its prefix and when it was last used, next to
  browser sessions. A credential that cannot be revoked from the machine it
  grants access to is a leak with a delay on it.
- **Optional expiry.** Off by default, because an edit bay used twice a year
  should not silently stop working.

Why not the session cookie: a cookie in a desktop extension cannot be told
apart from the operator's own browser in an audit, cannot be revoked
independently, and rides along on every request the host application happens to
make.

---

## Installing the Premiere panel

Requires Premiere Pro 25.0 or newer (UXP panels for Premiere arrived late; on
older versions use the FCP7 XML export from the web UI instead).

### On a Mac with FrameFound installed: the `.ccx` (no developer tools)

`framefound install` and every `framefound update` package the panel as a
`.ccx` (the file Creative Cloud installs) when its version has none yet:

```
~/FrameFound/premiere-panel/FrameFound-<version>.ccx
```

1. **Double-click** the `.ccx`. Creative Cloud installs it; no UXP Developer
   Tool, no developer mode.
2. In Premiere: **Window → UXP Plugins → FrameFound** (seen in Premiere 26).
3. Open **Settings** in the panel, enter the server address and the token.

When an update brings a new panel version it says
`Premiere panel <version> is ready: …. Double-click it to update the panel.`
Double-click it the same way; Creative Cloud replaces the installed one.
`framefound panel` makes the `.ccx` afresh at any time (it is the three
files `manifest.json`, `index.html` and `main.js`, plus any icon the
manifest names, at the root of a zip). It is not signed: Creative Cloud
installs it from a double-click, which is how it was first installed on the
mini (2026-11-14).

**Why the manifest's `host` is an object.** Creative Cloud refused the first
`.ccx` with *"Couldn't install plugin… Error code -4"*: it could not read
the manifest, because `"host"` was a list (`[{"app": "premierepro", …}]`),
the form for a plugin with several hosts. With one host written as an
object, `{"app": "premierepro", "minVersion": "25.0.0"}`, the same files
installed and the panel appeared. `framefound panel` refuses to package a
manifest with the list form, so this cannot come back unnoticed. The object
form is also the one Adobe's own single-host samples use and the UXP
Developer Tool reads; a developer load from the repository was not re-run
after the change, so if UDT ever refuses it, say so here.

### Developer loading (UXP Developer Tool), on any machine

1. Install the **UXP Developer Tool** from Adobe's Creative Cloud app.
2. In UDT: **Add Plugin** → select `apps/panel-premiere/manifest.json`.
3. **Load** it. The panel appears under **Window → UXP Plugins → FrameFound**
   (**Window → Extensions** in older Premiere versions).
4. Open **Settings** in the panel, enter the server address and the token.

Do not dev-load the panel in UDT and install the `.ccx` on the same machine:
two registrations of one id is the duplicate suspected below.

The shipped `manifest.json` allows every network host
(`"domains": "all"`) — a diagnostic left in place after the permission
failure investigated below, and fine for a developer-loaded panel on the
operator's own machine. Once the panel connects, narrow it to *your* server,
scheme and port exactly; UXP refuses undeclared hosts, and the failure looks
like a network error rather than a permissions one. After any manifest change,
**Unload and Load** the panel in UDT — Reload does not re-read the manifest:

```json
"domains": ["http://framefound.local:8080"]
```

For a permanent install rather than a developer load, use the `.ccx`
above. On a machine without the FrameFound Mac install, the same zip can be
made by hand from the three files (`cd apps/panel-premiere && zip
FrameFound.ccx manifest.json index.html main.js`).

### The import fallback is not a consolation prize

Premiere's UXP API for project manipulation is narrower than ExtendScript's and
has moved between versions. The panel attempts a direct `importFiles` and, on
any failure, writes an FCP7 XML for the editor to import by hand. That fallback
is the route [ADR-0019](adr/0019-premiere-panel.md) chose to ship first: it
works in every NLE rather than only current Premiere, and it is what makes the
panel useful on a version whose API does not cooperate.

---

## Installing the Lightroom Classic plugin

1. Copy `apps/plugin-lightroom/framefound.lrdevplugin` somewhere permanent.
2. Lightroom → **File → Plug-in Manager → Add**, select that directory.
3. With FrameFound selected in the manager, enter the server address and token,
   then **Test connection**.

Three menu items appear under **File → Plug-in Extras** (in every module) and
under **Library → Plug-in Extras** (in the Library module only — which is why,
with only the Library menu declared, the plugin looked absent from Develop).
Changes to `Info.lua` need Lightroom restarted, not just Reload Plug-in:

- **Import FrameFound listings…** — listings (the GELCO calendar picks, a
  month of property galleries) into Lightroom to edit. Tick as many as you
  like (**Select all** for the lot) and choose this machine's path profile;
  each listing's photographs are added by reference into **Collections ›
  FrameFound › <listing name>** (two listings with one name get their dates
  added), and every collection imported is shown together, so thirty listings
  of eight photos are 240 photos in one grid: Ctrl+A, then Sync Settings in
  Develop. A progress bar can cancel between listings; what is done is kept.
  Last run's ticks come back next time. **Copy them into a folder, named as
  FrameFound names them** (on by default) copies each photograph into
  `Pictures\FrameFound\<listing>\` under the listing's file name and adds
  the copy: a showcase listing names files by place
  (`ledgerock-03-fall-drone.dng`), a property listing in gallery order
  (`01-kitchen-island-…`). Lightroom cannot rename a file and FrameFound
  never renames an original, so a copy is how the names reach Lightroom. A
  copy already there from an earlier run is kept as it is. A listing item
  can also be a **frame of a video** (a showcase with "Include video
  frames"): there is no file to add in place, so the plugin downloads a
  full-size grab from `/panel/grabs/{video}/{ms}`. That is a 16-bit TIFF
  made from the original by ffmpeg, which only reads it, and cached on the
  server. The download is named like the rest
  (`stonewall-01-summer-drone-video.tif`). When the camera wrote a RAW
  beside the JPEG (DJI's DNG, Canon's CR3) the RAW is added instead — it keeps
  the sky highlights a printed page needs; untick the option for the JPEGs.
  Photographs already in the catalogue are reused, so importing again after
  the listing changes brings in only what is new. Needs a path profile for
  every library the listing draws from (GELCO on `Y:\`, Intel on `X:\`, …).
- **Search FrameFound…** — search, then add the results to the Lightroom
  catalogue. Photographs are added *where they are*: Lightroom references them
  in place. Nothing is copied or moved, which is the only behaviour consistent
  with FrameFound never writing to originals.
- **Show FrameFound paths for selected photo** — the diagnostic. Prints what
  Lightroom sees, what FrameFound stores, and every workstation profile side by
  side. This is how somebody notices the Windows profile points at the wrong
  drive letter.

### Two Lightroom SDK constraints worth knowing

`LrHttp` is **synchronous** and must not run on the main task. Every call here
is wrapped in `LrTasks.startAsyncTask`; getting that wrong freezes Lightroom
with no error at all, which is a hard symptom to trace back to its cause.

There is **no JSON parser** in the SDK. The first version pulled fields out
with patterns, which broke on Windows paths: JSON writes `Y:\GELCO` as
`"Y:\\GELCO"`, and a pattern hands back the escaped form. `FrameFoundJson.lua`
is a small, complete decoder (every escape, `\u` and surrogate pairs); `null`
becomes nil, an absent field the callers check.

Lightroom Classic has no equivalent for **Lightroom (cloud)**: its SDK cannot
add photographs by reference, and a cloud import is an upload. For it, export
the listing as a full-size zip and import that.

---

## What is not built

- **Lightroom → FrameFound direction.** Publishing edits back, or writing
  Lightroom keywords into FrameFound tags. Both are writes, and no token scope
  permits a panel to write today — adding one is a deliberate decision, not an
  extension.
- **Signed, packaged distribution** for either. Both install as developer
  plugins, which is appropriate for a self-hosted tool on machines the operator
  controls.

## Verified from the workstation (2026-07-31)

Before the panels were handed over, the whole path was exercised from the
Windows machine rather than from inside the VM — which is where three real
bugs turned up:

- `http://192.168.1.193:8080` reachable, `/panel/profiles` and `/panel/search`
  200 with a bearer token, **401 without one**.
- A Grick Family Storage asset resolved end to end:
  `/media/family/stef's computer files/.../IMG_0334.JPG` →
  `W:\stef's computer files\...\IMG_0334.JPG`, and `Test-Path` on that PC
  returned **True**. That is the whole feature in one line.

The three bugs, all invisible from inside the VM:

1. **`media_type` was filtered after the limit**, so asking for six images
   returned whatever happened to be an image among the six most recent assets
   of any kind — usually none.
2. **A path profile was resolved once per search, not per library.** A
   workstation mounts several shares and `profile_name` is unique per library,
   so every result outside the one library came back with no path — identical
   in appearance to a broken profile.
3. The search note now says how many results fell outside any profile, rather
   than leaving nulls to be discovered at import time.

## First run in the host applications (2026-07-31)

Both were loaded for real. Premiere Pro **26.3.0 (build 93)**, Lightroom
Classic. The panel installs and the plugin installs; both then failed on their
first network call, for unrelated reasons.

### Lightroom: `pcall` around a yielding call — fixed

> FrameFound — Yielding is not allowed within a C or metamethod call

Raised by *every* HTTP call: Test connection, Search, and Show paths. The
tempting diagnosis is a missing `LrTasks.startAsyncTask`, and it is wrong —
all three were already inside one. The cause is the `pcall` *inside* the async
task.

Lightroom runs **Lua 5.1**, which cannot yield across a C-call boundary.
`pcall` is a C function; `LrHttp.get` yields. Wrapping the one in the other
produces that message from a context where the call is otherwise legal. The
SDK ships `LrTasks.pcall` for exactly this, and all five call sites now use it.

The lesson generalises: in Lightroom, any yielding SDK call needs
`LrTasks.pcall`, not `pcall`. The plugin's own docs warned about
`startAsyncTask` and missed the subtler one a layer down.

### Premiere: UXP refused a declared host — unresolved

> Permission denied to the url http://192.168.1.193:8080/api/v1/panel/profiles.
> Manifest entry not found.

The string `http://192.168.1.193:8080` was in
`requiredPermissions.network.domains`, and the copy UXP had loaded was verified
byte-identical to the repository's. So the host was declared and rejected
anyway.

Two candidates remain, and they are indistinguishable from the message:

1. **UXP matches origins without the port**, so a ported entry never matches.
2. **UXP discards plain-HTTP entries at parse time**, requiring TLS — in which
   case no `http://` entry can ever match, whatever its form.

The manifest now declares both ported and port-less forms over both schemes,
which settles the first. If the error survives that, it is the second — and the
test takes two minutes: **change the server field to `https://192.168.1.193`**.
If the message becomes a certificate or TLS complaint, UXP is refusing plain
HTTP and the server needs a certificate this machine trusts (Caddy is already
listening on 443 with a self-signed one, which UXP will also reject). If it
stays a permissions error, the host still is not matching.

The panel now appends that instruction to the error itself rather than leaving
the raw refusal on screen.

**Import (step 6) was never reached**, so the `importFiles` signature — the
thing most likely to have moved between Premiere versions — remains untested.

### Two things worth knowing before a first load

- **"Enable developer mode"** must be ticked, and it needs a Premiere restart.
  On Windows it is under **Premiere Pro → Edit → Preferences → Plugins**; on a
  Mac, under **Premiere Pro → Settings → Plugins** (there is no Edit →
  Preferences there). Without it the UXP Developer Tool reports *"No
  applications are connected to the service"* and Premiere never appears as a
  target. This is not in Adobe's quick-start and cost most of the setup time.
- The UXP Developer Tool is **not** installed with Premiere. It comes from the
  Creative Cloud app, listed under its own name.

Two scripts stage a copy of the panel in the External plugins folder and print
those steps — one per platform:

| Machine | Run | Copies to |
|---|---|---|
| Windows | `powershell -ExecutionPolicy Bypass -File apps\panel-premiere\install-dev.ps1`, or right-click the file → **Run with PowerShell** | `%APPDATA%\Adobe\UXP\Plugins\External\com.sixgricks.framefound` |
| Mac | `bash apps/panel-premiere/install-dev.sh` | `~/Library/Application Support/Adobe/UXP/Plugins/External/com.sixgricks.framefound` |

The `-ExecutionPolicy Bypass` is not decoration: a Windows machine with no
policy set runs as *Restricted*, and a bare `powershell -File` is refused there
with "running scripts is disabled on this system". It applies to that one
process only.

The scripts do not replace UDT — they end by telling you to **Add Plugin** and
**Load** the copy they staged, so the two routes differ only in which
`manifest.json` UDT is pointed at: the repository's (the steps above) or the
staged copy's. Pick one copy and dev-load only that one. If you move to the
repository route, delete the staged folder first, because a copy left in
External is the first half of the duplicate registration suspected below.
For the same reason, if the scripted route still fails with `"domains": "all"`,
delete the staged folder, restart Premiere and load from the repository — that
rules the duplicate in or out.

## The UXP permission error, investigated properly (2026-07-31)

A second run confirmed the failure survives `https://` as well as `http://`,
which rules out UXP refusing plain HTTP. Researching Adobe's actual schema then
overturned most of what had been assumed, including by me.

**What the documentation actually says.** `requiredPermissions` is a root-level
key (correct here), and `domains` is typed **`string[] | "all"`**. The wildcard
is a *bare string* — `"domains": "all"`. The array form `["all"]` is a reported
failure producing this same error. Ports are honoured, origins must be
scheme-qualified, and loopback IPs are attested working; **bare LAN IPs are
undocumented entirely** — Adobe's staff examples are all `127.0.0.1` or
`localhost`, and mostly over WebSocket schemes rather than http.

**Two claims in the earlier write-up were wrong, and one was mine.**

*The "eight entries all failed" framing is unsupported.* Only one URL was ever
requested — `http://192.168.1.193:8080/api/v1/panel/profiles` — against the
*three*-entry manifest (1,000 bytes; the eight-entry version is 1,179 and was
written after the failure). The four `framefound.local` entries could not have
been exercised: that name does not resolve on the workstation. So there is no
eight-way failure to explain, and reasoning that assumed one was reasoning
about a non-event.

*The manifest referenced a file that has never existed.* It declared
`icons/icon-24.png`, and there is no `icons/` directory anywhere in this
repository — not now, not in any commit. `install-dev.ps1` copied icons only
`if (Test-Path)` and skipped in silence, so every deployment carried a dangling
asset reference into UXP. That is a structural defect regardless of whether it
caused this bug, and UXP is documented to surface structural defects as
unrelated-looking permission errors. Removed, and the installer now warns
loudly instead of skipping quietly.

**What the failing request actually tells us.** The origin was declared
character-for-character in the loaded manifest and was still refused. That is
not an entry-matching problem — it means the permission block was not in
effect. Which is exactly why adding more origin variants was never going to
help, and why the eight-entry manifest has been withdrawn.

### The state it is now in, and why

`"domains": "all"` — deliberately, as a **diagnostic rather than a shipping
value**:

- If the panel connects, matching was the problem, and the allowlist can be
  narrowed one entry at a time starting with `http://192.168.1.193:8080`.
- If it still fails with `"all"`, no allowlist can fix it — the permission
  block is not being applied, and the next suspect is the plugin being
  registered twice under one id (a copy in `%APPDATA%\...\Plugins\External`,
  or `~/Library/Application Support/Adobe/UXP/Plugins/External` on a Mac,
  which Premiere loads at startup, *and* a UDT dev-load of the same id in the
  same session).

Narrow it once it works. A broad grant is fine for a dev-loaded panel on the
operator's own machine and is not fine for anything distributed.

**The panel now prints its build number** (`panel build 0.2.0`) under the
status line. UXP can reload a panel's source without re-reading its manifest,
so "I applied the fix" and "the running panel has the fix" are different
claims — this makes the second one checkable at a glance. If the panel shows an
older build, it is stale: **Unload, then Load** in UDT. Reload and Watch are
documented not to pick up manifest changes.

### Lightroom: not a revoked token

The auth failure was reported as a revoked token. The row was live with
`last_used_at` NULL — nothing had ever authenticated with it. The 47-character
value had been read off a screen by eye, and `0`/`O`, `l`/`I`/`1` and `-`/`_`
do not survive that: the prefix and the length both matched while the token did
not. A matching prefix proves nothing. The plugin now reports the head, tail
and length of what it actually sent, and names transcription as the likely
cause; server and token are trimmed before use, since a pasted credential
routinely carries a trailing newline.

## What has not been tested

The token layer, the path translation and the panel API are covered by tests
and verified against the live deployment. Both clients have been loaded in
their host applications (see above). **Lightroom has completed round trips**:
the listing import ran in Lightroom Classic on 2026-09-26 (the `scrolled_view`
fix came out of that run) and the GELCO calendar batches, including 44 video
frame grabs, went through it on 2026-09-28. **Premiere has not**: it never got
past the network permission to reach `importFiles`, so the direct import and
its XML fallback remain untested in the host.

### 2026-10-14 — review

Both clients and the panel API were reviewed against each other (the
contract table, bugs and gaps are in the roadmap entry of that date). What
changed:

- **Server.** Name matches rank before visual hits and offline files are
  left out — with embeddings present, CLIP's nearest frames to the *string*
  `DJI_0323.JPG` came first and the exact match fell past the limit, so
  Lightroom's path diagnostic showed another photograph's paths. A visual
  hit on a video now carries `hit_ms` and every result says how it
  `matched`. `GET /panel/me` reports the token's name, scopes and the server
  version. Two concurrent grabs of one frame no longer race on one partial
  file.
- **Premiere 0.4.0.** Thumbnails are fetched once per result (every click
  re-downloaded all of them); requests time out instead of hanging; a failed
  direct import says why before offering the XML; profiles are listed once
  per workstation and a stale saved profile is dropped; the XML is named
  after the search; the connection line names the token and its scopes, and
  a token without `export` is told it cannot write a bin before it tries.
  The manifest version now matches the build.
- **Lightroom 0.7.0.** Search adds photographs one at a time (one refused
  file aborted the batch), reuses what is already catalogued and puts the
  results in *Collections › FrameFound › Search: <query>*; a failed grab
  reports the server's reason (a token without `export`, usually) instead
  of "Lightroom could not add"; the paths diagnostic takes the entry with
  this very filename; listing captions are written to photographs that have
  none; a search gives the model 60 s to load; Test connection names the
  token, its scopes and the server.
- `copy_panel.py` (a second installer with a hard-coded path) is gone;
  `apps/adobe-panel/README.md` points here.

Still not in the repository: the Lua SDK stub harness the listing import was
exercised against — the files were never committed, so that verification
cannot be reproduced from a checkout. CI checks only that every `.lua` file
compiles under Lua 5.1 by hand (`luac -p`), done on the VM for this change.

**Import FrameFound listings** (2026-09-26) is exercised outside Lightroom:
every plugin file compiles under Lua 5.1, and the menu item runs against stubs
of the SDK (catalogue, dialogs, progress, HTTP) with real response shapes —
RAW twin chosen, JPEG when there is none, a photo already catalogued reused, a
file Lightroom refuses skipped without stopping the rest, a folder name
Windows cannot open named as the cause, a clear warning when the share is not
connected; and for a batch: last run's ticks restored, Select all, one
collection per listing with same-named listings told apart, a photo in two
listings in both, a listing FrameFound cannot read reported, a cancel that
keeps what was done. The SDK calls it relies on beyond the old items —
`findPhotoByPath`, `createCollectionSet`, `createCollection`,
`collection:addPhotos`, `setActiveSources` with several collections,
`LrProgressScope` — have not yet run in Lightroom.

## Selects for Premiere (2026-11-06)

`POST /api/v1/panel/export/selects` (`export` scope) builds the same selects
reel as *Send to Premiere* on the web search page and the MCP tool
`build_selects` (one builder, `api/v1/selects.py`; ADR-0021): a bin of the
source clips with a marker at each chosen moment, and a `<title> selects`
sequence of those moments with handles. The body is `{title, profile,
query?, moments?: [{id, at_s?, in_s?, out_s?, kind?, reason?}], handles_s,
max_moment_s, max_speech_s, still_s, order}`; the reply carries `xml`,
`filename`, the `selects` it made and the files it could not map or found
offline. The panel does not call it yet — its UXP network permission is the
open problem above — but the route is there for when it does.

Since 2026-12-11 the builder takes the sentence being said at `at_s`,
wherever in the sentence that time falls, and each entry of `selects`
carries the `at_s` that was asked for and a `markers` list, one for each
moment in that select: `{at_s, in_s, out_s, marker_s, took, reason,
said}`, where `took` is `sentence`, `shot`, `range` or `photo`. Two moments
of one clip that run into each other make one select with two markers,
each at its own time. The `at_s` in the reply is the time as it was sent,
and `marker_s` is where the marker is: for a search hit that the query
placed on a later sentence of its cue, `at_s` is the cue's start and can
be before `in_s`. Clips shot at 59.94, 50 or 47.952 fps are written at
the rate they are edited at ([mcp.md](mcp.md#timelines-are-written-to-a-file)).
This route still answers with the XML; only the connector's tools write a
file.

A moment that cannot be honoured is refused with **400**, here and on
`POST /api/v1/selects`, with the text the connector gives
([mcp.md](mcp.md#when-a-tool-says-no)). `in_s` and `out_s` go together.
`at_s` must be before the clip's end. With a range, `at_s` must be inside
it (the range's own in and out points are allowed). An `at_s` up to
0.05 s before a sentence's start takes that sentence. With `query` and
`moments` together, the query only places a spoken moment that has no
`reason` of its own and sits at a cue's start; a moment with its own
`reason` is taken at the time given.

Premiere's own proxies (`Proxies/<stem>_Proxy.<ext>`) are paired with their
originals and never returned by the panel's search or export.

Whether Premiere takes an FCP7 bin clip with real `in`/`out` as a subclip is
untested: import `fixtures/premiere/subclip-probe.xml` and see.
