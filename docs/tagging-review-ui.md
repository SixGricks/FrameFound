# Tagging and tag review: what is clumsy, and a cleaner design

**Status, 2026-12-18:** this is the plan as written on 2026-12-16. Since
then Next tag (#84), piece 1 (#86), piece 2 (#87) and piece 5 (#88) have
been built, and pieces 4 (#85) and 3 (#89) are open pull requests.
"What is clumsy today" below describes the screens before that work;
[tagging.md](tagging.md) describes them as they are.

Asked for by the operator on
2026-12-16: "The tagging and reviewing tags process is clumsy. I want the
UI on that cleaned up in a future PR." The roadmap entry of the same date
points here.

**Basis.** Read from the code on 2026-12-16 (`app/tags/page.tsx`,
`components/TagEditor.tsx`, `components/TagViewer.tsx`,
`api/v1/tags.py`). Not watched in use and not measured on the mini, so the
list below is what the code makes awkward, in the order it is likely to be
felt. The operator's own list of what grates should reorder it.

How tagging works today is in [tagging.md](tagging.md). None of the
learning changes under this plan; it is about the screens.

---

## What is clumsy today

### Reviewing suggestions

1. **The queue opens underneath the tag table.** Review on a row scrolls
   the page down past the Claude card, the local-model card and every tag
   to a grid at the bottom. The next tag means scrolling back up, finding
   its row and pressing Review again. An emptied queue says "Nothing left
   to review for this tag" and offers nothing else.
2. **Review is one tag at a time, and only that.** The question is always
   "is this Power Broom?". Claude and the local model work the other way
   round: they look at one picture and propose several tags, many of them
   new words with one or two suggestions each. Each of those is its own
   row, its own Review press and its own scroll. There is no "everything
   waiting", no "this shoot" and no "this picture, its five suggestions"
   short of opening the asset page.
3. **Three ways to answer, and the keys change meaning.** A tile has its
   own Yes and No; a selection is answered from the bar at the foot of the
   screen; the viewer answers the picture on screen. **Y** means "yes to
   the selection" on the grid and "yes to this one" in the viewer.
4. **Six controls on every tile.** Picture (click looks, shift-click
   selects a range), tick, "↑ down to here", file name link, Yes, No. The
   toolbar needs a sentence of instructions to explain them.
5. **A single Yes is slow.** Each tile answer is its own request, locks
   every button until the tag table has been read again, and queues a
   re-learn that scores the whole library. Bulk answers were fixed on
   2026-11-05; tile by tile was not.
6. **No undo, and a wrong No cannot be found again.** "Yes to these, no to
   the other N" answers up to 200 pictures in one click with no way back.
   A rejection is never offered again and no screen lists them, so the
   only repair is to find the picture and tag it by hand.
7. **The queue does not refill by itself.** Answers start a re-learn that
   tops the queue back up to 60 a minute or two later, but the open queue
   is not read again. It says "Nothing left" while more arrive.
8. **Sources are mixed.** The learner's matches, Claude's and the local
   model's sit in one queue with a small caption each. The local-model
   card says how many of its suggestions wait and links to Browse and AI
   models, not to the suggestions.

### The tag table

9. **Alphabetical only.** No sort by "most waiting", no search, no way to
   hide tags with nothing to do. With models adding new words the table
   grows without the operator typing anything.
10. **Machine detail in every row.** "Match bar 0.479" and its sentence
    are useful when a suggestion looks odd and noise the rest of the time.
11. **A tag cannot be renamed, merged or deleted.** There is no endpoint
    for any of the three. A misspelling, or "horse barn" beside "Horse
    Barn stalls", stays for good.

### Putting tags on

12. **One picture, one tag at a time.** The only place to add a tag is the
    Tags card on an asset's own page. Browse and Search have no selection,
    so tagging a shoot of 40 photographs is 40 page loads. The viewer, the
    one place footage is actually looked at, cannot tag.
13. **Removing is a silent, lasting No.** The × stores a rejection ("it
    will not be suggested here again") with no confirmation and no undo
    beyond typing the tag back in.

---

## Proposed design

Five pieces, each one pull request. Sizes are guesses until the first one
is built.

**Priority, from the operator (2026-12-16):** "Tagging and not having Next
is the worst issue." So the build order is:

- **First, Next on its own.** A small pull request ahead of the rest of
  piece 1: **Next tag** and **Previous tag** on the review as it is today,
  and an emptied queue that moves on to the next tag with something
  waiting. Web only; the tag list the page already holds is enough.
- **Then piece 4** (tag many at once), reading "tagging" as putting tags
  on. To be corrected if the operator meant the review alone.
- **Then** the rest of piece 1, and pieces 2, 3 and 5.

**1. Review gets its own screen.** *Medium. Web only.*

- Review opens a screen of its own (`/tags/review?tag=…`), not a grid
  under the table. Its header holds the tag, how many wait, and **Next
  tag** / **Previous tag**; an emptied queue moves on to the next tag that
  has something waiting, and says when there are none.
- One way to answer. Tiles lose their own Yes and No: the picture looks,
  the tick selects, and the bar answers. **Y** and **N** always mean "the
  picture in front of me": the one open in the viewer, or the one with
  focus on the grid; **Shift+Y / Shift+N** answer the selection. "Down to
  here" stays, as a control that appears on the tile under the pointer.
- The viewer becomes the default for clips ("Review one by one"), since a
  clip can rarely be judged from a thumbnail.
- The queue reads itself again when the re-learn it started finishes, and
  says "12 more arrived".
- The Tags page keeps the table and gains one button above it: **Review
  everything waiting (N)**.

**2. Undo, and a list of what was answered.** *Small to medium. One new
endpoint.*

- Every answer, bulk included, shows **Undo** beside its result for as
  long as the screen is open. Undo puts those suggestions back as waiting.
- An **Answered** tab on a tag: its confirmed and its rejected pictures,
  newest first, each with "change my answer". This is where a wrong No is
  found.
- The same Undo on the asset page's ×.

**3. Review by picture and by shoot.** *Medium. One new endpoint for the
grouped queue.*

- A second way through the same queue: one picture at a time with every
  tag suggested for it as chips, accept or refuse each, **A** accepts all.
  This is the natural shape for Claude's and the local model's proposals.
- Filters on any review: source (match, Claude, local model), library and
  folder, so "what did the model say about Tuesday's shoot" is one view.
- The local-model and Claude cards link straight to their own suggestions.

**4. Tag many at once.** *Medium. One new endpoint.*

- A selection on Browse and Search (tick, shift-click, select all shown),
  with **Tag…** and **Remove tag…** on the selection. One request, one
  re-learn, by the rule bulk review already follows.
- **T** in the viewer opens the tag box for the picture on screen, with
  the same autocomplete as the asset page.

**5. Tag housekeeping.** *Small to medium. Three endpoints, no migration
expected.*

- **Rename**, **Merge into…** and **Delete** in a row menu on the Tags
  page. Merge moves examples and rejections to the kept tag and re-learns
  it once; delete asks first and says how many pictures lose the tag.
- The table sorts by any column, opens on "most waiting first", has a
  search box and a "only tags with something to review" switch.
- Match bar and its sentence move behind a "Why these suggestions?"
  disclosure on the review screen.

**Unchanged:** a suggestion still becomes an example only when the
operator says yes; rejections are still kept; the 60 and 200 limits, the
learner, Claude's budget and the MCP tools (`decide_tags`,
`review_queue`) stay as they are, and gain undo if piece 2 adds it to the
shared code path.

---

## To confirm with the operator

- ~~Which of the thirteen points above are the ones actually felt.~~
  Answered 2026-12-16: all of them. All five pieces stay in the plan, in
  the order above.
- Whether review is mostly done at the desk or on a phone. Pieces 1 and 3
  lean on the keyboard; a phone needs swipe or large buttons instead.
- Whether "tagging" in the priority above means putting tags on (piece
  4, as read here) or the review as a whole.
