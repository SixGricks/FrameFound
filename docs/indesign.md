# InDesign — could FrameFound connect, and should it?

**Parked by the operator on 2026-12-16 ("Forget InDesign for now").
Nothing below is scheduled. Kept as research for when it is picked up
again.**

Research, not a commitment. Written 2026-12-16 to answer one question from
the operator: *could FrameFound connect with InDesign as well as Premiere
and Lightroom?* Nothing here was run in InDesign; the Adobe facts are from
Adobe's own pages read that day (sources at the end), and the FrameFound
facts are read from the code.

The short version: **yes, and most of the server side already exists.
Start with a handoff that needs no plugin: Claude reads a listing from
FrameFound and the InDesign job runner already on the Mac mini places the
pictures. Build an InDesign panel only if that handoff gets used and
searching from inside InDesign is what is missing. Do not use Adobe's
cloud InDesign APIs or InDesign Server.**

---

## What it would be for

InDesign is where the print pieces are made: auction brochures, mailers,
newspaper ads, the GELCO calendar. Each is a template with picture frames,
and the slow part is not the layout. It is choosing the pictures, finding
the files, and putting the right one in each frame. FrameFound has already
done the first two.

| Job | What FrameFound already has | What is missing |
| --- | --- | --- |
| **Fill a brochure from a listing** | A listing is an ordered set of photographs with captions, room labels and file names, and `/api/v1/panel/listings/{id}` returns each one's path as a given computer sees it (the path profile). Video frames come as full-size grabs. | Something that puts item 1 in the cover frame, item 2 in the next, and so on. |
| **Find one picture while laying out** | Search by words, tags, place, people, date, through the panel API the Premiere and Lightroom clients use. | A way to ask from inside InDesign and place the answer. |
| **Pictures for the calendar** | Showcase picks up to 20 options per place and grades them. | Same as the first row: a placer. |
| **"Has this picture been in print?"** | Cut history answers this for video (`recent_cuts`, `exclude_used`). | Nothing records which photographs a print piece used. An InDesign document lists its links, so this can be read back. |

The first row is the one that saves time every week. The brochure skill
today chooses pictures by having Claude look through a Drive folder. A
FrameFound listing is that choice already made, in order, reviewed by a
person, and named.

The last row is the only one that writes to the catalogue, and no panel
may write today. It is listed as a later, separate decision.

---

## The ways to connect

### 1. Handoff through Claude and the job runner — recommended first

The pieces are already on the Mac mini:

- FrameFound's MCP connector, which Claude uses to find media and get each
  file's path on a named computer (`get_media_files`, `path_profiles`).
- The InDesign job runner: a script in InDesign's Scripts panel watches a
  folder, runs each `.jsx` dropped into it against the open document, and
  writes the result beside it.

So "put the Davis Rd listing's pictures into this brochure" can be done
with no new InDesign code at all: Claude asks FrameFound for the listing,
writes a small job that places each file into its frame, and the runner
runs it. The master document stays the master, and the job edits it in
place, which is the rule the brochure work already follows.

**The one gap on FrameFound's side:** the connector has no listing tools.
Listings are reachable by the panels (REST) but not by Claude (MCP). Two
read-only tools close it: `list_listings`, and `get_listing` with a
`profile`, returning what the panel endpoint returns (position, caption,
copy name, local path, frame grab link).

*Size: small. One pull request, read scope only, no migration.*

**What it does not give:** anything for a person working in InDesign
without Claude. It is a batch fill, not a search box.

### 2. A panel inside InDesign (UXP) — second, and only if wanted

InDesign takes the same kind of plugin as Premiere: UXP, manifest
version 5, panels and commands, with network and file access declared in
the manifest. The host id is `ID` where Premiere's is `premierepro`. UXP
has been in InDesign longer than in Premiere and is on every current
version (InDesign 20.x and 21.x ship UXP 8 and 9).

A FrameFound panel for InDesign would be a third client of the same
contract: a panel token, `/api/v1/panel`, a path profile. It would:

- search the catalogue and show thumbnails;
- place the chosen picture into the selected frame, linked at the
  workstation's path, not embedded;
- fill a document from a listing: frames carrying a script label
  (`ff:1`, `ff:2`, …, or `ff:cover`) take the listing's items in order,
  and the captions go to labelled text frames.

No new server API is needed for any of that. Much of the Premiere panel's
connection, token and search code would carry over; the placing code is
new.

*Size: medium. One pull request for search and place, one for fill from a
listing.*

**The risk is known, not new.** The Premiere panel's network permission
problem (UXP refused a declared `http://` host; `docs/panels.md`) was
never resolved, and the panel still runs on `"domains": "all"` as a
diagnostic. InDesign's UXP reads the same manifest, so the same problem
should be expected. Settle it once, in a hello-world panel in InDesign,
before building anything on it.

### 3. A script instead of a panel (ExtendScript / UXP script)

InDesign still runs `.jsx` scripts, which is what the job runner uses, and
newer `.idjs` UXP scripts. A script can place pictures and has no panel to
maintain. It is the mechanism under option 1. As a thing a person runs by
hand it is worse than a panel (no search box, no thumbnails), so it is not
proposed as a product of its own.

### 4. FrameFound writes the InDesign file itself (IDML)

IDML is InDesign's open file format: a zip of XML. The server could take a
template IDML and swap the picture links, with no InDesign involved.

Not recommended. Fitting, cropping and text reflow are InDesign's work;
a link swapped in XML shows the new picture at the old picture's crop.
It also produces a *new* document, where the brochure work treats the
existing INDD as the master that must be edited in place. It would be
worth a second look only for a piece that is fully templated and never
hand-edited.

### 5. Adobe's cloud InDesign APIs (Firefly Services) and InDesign Server

Adobe offers InDesign as a web service: data merge, renditions, custom
scripts, PDF to InDesign, INDD to IDML.

Not recommended, for three reasons:

- **Enterprise only.** Firefly Services is sold as an add-on to Adobe
  enterprise plans and is not available to individual accounts. No price
  is published.
- **Files go to the cloud.** Inputs are read from cloud storage (S3,
  Dropbox, Azure, Google Cloud, Box, Frame.io). FrameFound's rule is that
  originals stay where they are and nothing leaves the network by default.
- **It solves a problem this install does not have.** These exist for
  running InDesign with nobody at the desk. The Mac mini already has
  InDesign and a runner.

InDesign Server, the self-hosted version, is a separate and expensive
licence for the same job. Same answer.

### 6. An InDesign MCP server

Adobe announced a local MCP for Creative Cloud apps in November 2026; the
coverage reported was Illustrator, Photoshop, After Effects and Premiere,
with InDesign not named. Third-party InDesign MCP servers exist. None is
needed: the job runner is already the bridge between Claude and InDesign
on this machine, and it is one the operator controls. Worth checking again
if Adobe's own MCP adds InDesign, since it could replace the runner.

### Not considered: CEP

CEP is the deprecated panel technology. ADR-0019 decided against it for
Premiere, and the same reasoning holds.

---

## Recommendation

In this order, each one small enough to stop after:

1. **Listings in the MCP connector** (`list_listings`, `get_listing`).
   Read-only. Then fill one real brochure through Claude and the job
   runner, and note what went wrong: wrong orientation for a frame, a
   picture the listing ordered well for a gallery but badly for print,
   paths the Mac could not open.
2. **A convention for frames.** If step 1 is used more than once, name the
   template's frames with script labels so a fill is the same every time
   and does not depend on Claude reading the layout. Documented in
   `docs/panels.md`; no server code.
3. **An InDesign panel**, only if step 1 is in regular use and the thing
   missed is searching from inside InDesign. Begin with a hello-world
   panel that settles the network permission question.
4. **"Used in print"**, last and separately: read a document's links back
   and record which photographs appeared in which piece. It is a write to
   the catalogue from a client, so it needs its own scope and its own
   decision.

Not planned: Adobe's cloud InDesign APIs, InDesign Server, IDML written by
the server, CEP.

This mirrors ADR-0019: the handoff that needs no Adobe SDK ships first,
and the panel is additive. An ADR is not drafted yet because steps 1 and 2
decide nothing that is hard to undo; one is due before step 3 or 4.

## To confirm with the operator

- That filling brochures from a listing is the job wanted, more than
  searching inside InDesign.
- Whether people other than the operator would use it. A panel is for
  them; the handoff serves one person with Claude.
- Whether "has this been in print" matters enough to open a write scope.

## Not checked

- Nothing was run in InDesign. The frame-label fill, linked placing from
  a UXP panel, and the network permission behaviour are all untested.
- The job runner was read about, not read: its description comes from the
  operator's notes for the brochure work, not from its code.
- Adobe's enterprise pricing, and whether the November 2026 local MCP has
  since gained InDesign.

## Sources

- [InDesign UXP manifest](https://developer.adobe.com/indesign/uxp/plugins/concepts/manifest/)
- [UXP changelog and product support matrix](https://blog.developer.adobe.com/en/publish/2026/07/uxp-changelog-and-support-matrix)
- [InDesign APIs (Firefly Services)](https://developer.adobe.com/firefly-services/docs/indesign-apis)
- [InDesign APIs: technical usage notes](https://developer.adobe.com/firefly-services/docs/indesign-apis/getting-started/usage)
- [Adobe community: access to the InDesign API](https://community.adobe.com/questions-404/how-can-i-get-access-to-the-indesign-api-firefly-services-for-a-poc-1642371)
- [TechCrunch, 2026-11-10: Adobe launches a local MCP](https://techcrunch.com/2026/11/10/adobe-adds-more-ai-to-its-products-and-launches-an-mcp/)
