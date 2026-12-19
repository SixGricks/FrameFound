"use client";

// The review of one tag's suggestions, on a screen of its own.
//
// It used to open as a grid under the tag table (app/tags/page.tsx): Review
// on a row scrolled the page down past the Claude card, the local-model card
// and every tag, and the next tag meant scrolling back up. The review now
// has an address (`/tags/review?tag=<slug>`), so it can be linked to, kept
// in a tab and reloaded; with no tag named it opens the first tag that has
// something waiting. Its heading holds the tag, how many wait, and Next tag
// and Previous tag; an emptied queue moves on to the next tag with something
// waiting, and says when there are none.
//
// One way to answer. A tile used to carry its own Yes and No beside the
// selection's Y and N, and which pictures a key press answered depended on
// what was ticked. Now the picture looks, the tick selects, and the bar
// answers. Y and N always mean the picture in front of the reader: the one
// open in the viewer, or the one with focus on the grid. Shift+Y and Shift+N
// answer the selection.
//
// "Review one by one" opens the viewer on the first suggestion, and a queue
// emptied from inside the viewer carries on in the viewer on the next tag:
// a clip can rarely be judged from a thumbnail.
//
// Every answer can be undone for as long as the screen is open: the sets of
// answers given here are listed with Undo, which puts those pictures back
// to be reviewed. Answered, beside Waiting, lists everything ever answered
// for the tag, so a wrong No from another day can be found and changed.
//
// Every answer re-learns the tag, and the re-learn can bring more
// suggestions. The queue reads itself again when that finishes and says how
// many arrived, rather than waiting for a reload.

import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";

import Shell from "@/components/Shell";
import {
  SuggestedBy,
  SuggestionPicture,
  suggestionDetail,
} from "@/components/TagSuggestion";
import TagAnswered from "@/components/TagAnswered";
import TagViewer from "@/components/TagViewer";
import { api, type PendingSuggestion, type TagSummary } from "@/lib/api";
import { setChatContext } from "@/lib/chatContext";
import { usePageTitle } from "@/lib/hooks";
import { typingInto } from "@/lib/keys";
import { momentSeconds } from "@/lib/looks";
import {
  answeredLine,
  arrivals,
  arrivedLine,
  firstWaiting,
  movedOn,
  neighbour,
  restLine,
  reviewHref,
  stepTitle,
  type Answered,
  undoneLine,
  waitingLine,
  whyLines,
} from "@/lib/tagReview";

// How long the screen waits for the re-learn an answer started, and how
// often it looks. The learner writes its "learned" time and its new
// suggestions together, so the queue read once that time moves is whole.
const RELEARN_WAIT_MS = 90_000;
const RELEARN_LOOK_MS = 4_000;

function TagReview() {
  const router = useRouter();
  const params = useSearchParams();
  const slug = params.get("tag");
  // "?show=answered" opens on the Answered list: the way in for a tag with
  // nothing waiting, from its row on the Tags page. It holds for the tag the
  // address named; moving to another tag opens that tag's queue.
  const showFirst = useRef(params.get("show") === "answered" ? slug : null);

  const [tags, setTags] = useState<TagSummary[] | null>(null);
  const [tagsProblem, setTagsProblem] = useState<string | null>(null);
  const [pending, setPending] = useState<PendingSuggestion[] | null>(null);
  const [queueProblem, setQueueProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // The ticked asset ids, and the last one ticked (where a shift-click's
  // range starts). Ids, not indexes: answered tiles leave the grid.
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [anchor, setAnchor] = useState<string | null>(null);
  const [answer, setAnswer] = useState<string | null>(null);
  const [answerFailed, setAnswerFailed] = useState(false);
  // The suggestion open in the viewer, by asset id.
  const [viewing, setViewing] = useState<string | null>(null);
  // A tag whose re-learn an answer here started, and its "learned" time then.
  const [watching, setWatching] = useState<{
    id: string;
    before: string | null;
    until: number;
  } | null>(null);

  // The sets of answers given since this screen was opened, newest first,
  // across every tag it has walked: each can be undone.
  const [log, setLog] = useState<Answered[]>([]);
  const logKey = useRef(0);
  // Waiting (the queue) or Answered (what was said before).
  const [tab, setTab] = useState<"waiting" | "answered">("waiting");

  const title = useRef<HTMLHeadingElement>(null);
  // Which reading of a queue a response belongs to: a slow one for one tag
  // must not land on the next tag opened.
  const reading = useRef(0);
  // Carried from one tag to the next when the screen moves on by itself:
  // what the last answers did, and whether the viewer was open.
  const carried = useRef<{ slug: string; notice: string; viewer: boolean } | null>(null);

  const open = slug && tags ? (tags.find((tag) => tag.slug === slug) ?? null) : null;
  const openId = open?.id ?? null;
  usePageTitle(open ? `Is this ${open.name}?` : "Review tags");

  const loadTags = useCallback(async (): Promise<TagSummary[]> => {
    try {
      const rows = await api.tags();
      setTags(rows);
      setTagsProblem(null);
      return rows;
    } catch (err) {
      setTagsProblem(err instanceof Error ? err.message : "The server did not answer.");
      return [];
    }
  }, []);

  useEffect(() => {
    loadTags();
  }, [loadTags]);

  // No tag named: the first with something waiting.
  useEffect(() => {
    if (slug || !tags) return;
    const first = firstWaiting(tags);
    if (first) router.replace(reviewHref(first.slug), { scroll: false });
  }, [slug, tags, router]);

  // Another tag is another queue: read it, and start with nothing ticked.
  useEffect(() => {
    const ticket = ++reading.current;
    const from = carried.current?.slug === slug ? carried.current : null;
    carried.current = null;
    setPending(null);
    setQueueProblem(null);
    setChosen(new Set());
    setAnchor(null);
    setAnswer(from?.notice ?? null);
    setAnswerFailed(false);
    setViewing(null);
    setWatching(null);
    setTab(openId && showFirst.current === slug ? "answered" : "waiting");
    if (!openId) return;
    api
      .pendingForTag(openId)
      .then((rows) => {
        if (ticket !== reading.current) return;
        setPending(rows);
        if (from?.viewer && rows[0]) setViewing(rows[0].asset_id);
        // The keyboard carries on from the queue, not from wherever focus
        // was on the screen before.
        else title.current?.focus({ preventScroll: true });
      })
      .catch((err) => {
        if (ticket !== reading.current) return;
        setQueueProblem(err instanceof Error ? err.message : "The server did not answer.");
      });
    // `slug` is read for what was carried; the queue itself follows the tag.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openId]);

  /** Open another tag's review in place of this one. */
  const goTo = useCallback(
    (tag: TagSummary, notice = "", viewer = false) => {
      carried.current = notice || viewer ? { slug: tag.slug, notice, viewer } : null;
      showFirst.current = null;
      router.replace(reviewHref(tag.slug), { scroll: false });
    },
    [router],
  );

  const nextTag = open && tags ? neighbour(tags, open.id, 1) : null;
  const previousTag = open && tags ? neighbour(tags, open.id, -1) : null;

  /**
   * Record the answers and take those tiles out of the queue. `thenView` is
   * the suggestion the viewer moves to if the one it shows was answered.
   */
  const decide = useCallback(
    async (accept: string[], reject: string[], thenView: string | null = null) => {
      if (!open || busy || (!accept.length && !reject.length)) return;
      const ticket = reading.current;
      const inViewer = viewing !== null;
      setBusy(true);
      setAnswer(null);
      setAnswerFailed(false);
      try {
        const result = await api.decideTags(open.id, { accept, reject });
        const fresh = await loadTags();
        // Another tag was opened while this was saving: the answers are
        // recorded, but this grid is not theirs.
        if (ticket !== reading.current) return;
        const done = new Set([...accept, ...reject]);
        // Undo is offered only when every answer asked for was this
        // screen's to give. Where some were answered elsewhere meanwhile the
        // server does not say which, and undoing the whole set would put
        // another reviewer's answers back in the queue too.
        if ((result.accepted || result.rejected) && !result.skipped) {
          logKey.current += 1;
          const entry: Answered = {
            key: logKey.current,
            tagId: open.id,
            tagName: open.name,
            accept,
            reject,
            undone: false,
          };
          setLog((entries) => [entry, ...entries]);
        }
        const parts = [];
        if (result.accepted) parts.push(`${result.accepted} confirmed`);
        if (result.rejected) parts.push(`${result.rejected} rejected`);
        if (result.skipped) {
          parts.push(
            `${result.skipped} already answered elsewhere (so no Undo for this set; Answered changes one)`,
          );
        }
        const said = `${parts.join(", ") || "Nothing changed"}. ${open.name} is re-learning.`;
        const left = (pending ?? []).filter((row) => !done.has(row.asset_id)).length;
        const onward = left ? null : neighbour(fresh, open.id, 1);
        if (onward) {
          goTo(onward, `${said} ${movedOn(open.name, onward)}`, inViewer);
          return;
        }
        setPending((rows) => (rows ?? []).filter((row) => !done.has(row.asset_id)));
        // Only the answered tiles leave the selection.
        setChosen((current) => new Set([...current].filter((id) => !done.has(id))));
        setAnchor((current) => (current && done.has(current) ? null : current));
        setViewing((current) => (current && done.has(current) ? thenView : current));
        setAnswer(said);
        if (result.accepted || result.rejected) {
          const now = fresh.find((tag) => tag.id === open.id);
          setWatching({
            id: open.id,
            before: now?.learned_at ?? open.learned_at,
            until: Date.now() + RELEARN_WAIT_MS,
          });
        }
      } catch (err) {
        // Shown after "Not saved:", here and in the viewer.
        setAnswer(err instanceof Error ? err.message : "the answers could not be sent");
        setAnswerFailed(true);
      } finally {
        setBusy(false);
      }
    },
    [open, busy, viewing, pending, loadTags, goTo],
  );

  // The re-learn an answer started: when the tag's "learned" time moves,
  // read the queue again and say how many arrived. Nothing is said, and
  // nothing moves, when it brought none.
  useEffect(() => {
    if (!watching) return;
    let live = true;
    const timer = setInterval(async () => {
      if (document.hidden) return;
      if (Date.now() > watching.until) {
        setWatching(null);
        return;
      }
      let rows: TagSummary[];
      try {
        rows = await api.tags();
      } catch {
        return;
      }
      if (!live) return;
      const now = rows.find((tag) => tag.id === watching.id);
      if (now && now.learned_at === watching.before) return;
      setTags(rows);
      setWatching(null);
      if (!now) return;
      // `setWatching(null)` above ends this effect, and `live` with it, while
      // the queue is still being read. Only another tag being opened makes
      // the answer stale, and the ticket says that; guarding on `live` here
      // threw every refreshed queue away.
      const ticket = reading.current;
      try {
        const again = await api.pendingForTag(watching.id);
        if (ticket !== reading.current) return;
        const came = arrivals(
          shownIds.current,
          again.map((row) => row.asset_id),
        );
        setPending(again);
        const line = arrivedLine(came);
        if (line) {
          setAnswerFailed(false);
          setAnswer(line);
        }
      } catch {
        // The queue on screen is still right as far as it goes.
      }
    }, RELEARN_LOOK_MS);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [watching]);

  /** Read the open tag's queue again, in place. */
  const rereadQueue = useCallback(async (tagId: string) => {
    const ticket = reading.current;
    try {
      const again = await api.pendingForTag(tagId);
      if (ticket === reading.current) setPending(again);
    } catch {
      // The queue on screen is still right as far as it goes.
    }
  }, []);

  /** Put one set of answers back to be reviewed. */
  async function undo(entry: Answered) {
    if (busy) return;
    const ids = [...entry.accept, ...entry.reject];
    setBusy(true);
    setAnswerFailed(false);
    try {
      const result = await api.changeTagAnswers(entry.tagId, ids, "waiting");
      setLog((entries) =>
        entries.map((each) => (each.key === entry.key ? { ...each, undone: true } : each)),
      );
      setAnswer(undoneLine(entry.tagName, result.changed, ids.length));
      await loadTags();
      if (entry.tagId === openId) await rereadQueue(entry.tagId);
    } catch (err) {
      setAnswer(err instanceof Error ? err.message : "the undo could not be sent");
      setAnswerFailed(true);
    } finally {
      setBusy(false);
    }
  }

  /** Tick one tile, or a range from the last one ticked when shift is held. */
  function choose(index: number, shift: boolean) {
    const list = pending ?? [];
    const target = list[index];
    if (!target) return;
    const anchored = anchor ? list.findIndex((row) => row.asset_id === anchor) : -1;
    const from = shift && anchored >= 0 ? anchored : index;
    setChosen((current) => {
      const next = new Set(current);
      const [lo, hi] = from <= index ? [from, index] : [index, from];
      const adding = !next.has(target.asset_id);
      for (const row of list.slice(lo, hi + 1)) {
        if (adding) next.add(row.asset_id);
        else next.delete(row.asset_id);
      }
      return next;
    });
    setAnchor(target.asset_id);
  }

  /** Everything from the strongest suggestion down to and including `index`. */
  function chooseDownTo(index: number) {
    setChosen(new Set((pending ?? []).slice(0, index + 1).map((row) => row.asset_id)));
    setAnchor((pending ?? [])[index]?.asset_id ?? null);
  }

  // What is on screen now, for the reading after a re-learn to compare with.
  const shownIds = useRef<string[]>([]);
  shownIds.current = (pending ?? []).map((row) => row.asset_id);

  const selectedIds = (pending ?? [])
    .filter((row) => chosen.has(row.asset_id))
    .map((row) => row.asset_id);
  const otherIds = (pending ?? [])
    .filter((row) => !chosen.has(row.asset_id))
    .map((row) => row.asset_id);

  const viewAt = viewing && pending ? pending.findIndex((row) => row.asset_id === viewing) : -1;
  const viewed = viewAt >= 0 ? pending?.[viewAt] : undefined;
  const looking = viewed !== undefined;

  /** Answer the suggestion in the viewer, and show the next one. */
  function answerViewed(accept: boolean) {
    if (!viewed || busy) return;
    // Picked before the save: once this row leaves the queue every index
    // after it shifts. The next one down; at the end, the one above.
    const next = pending?.[viewAt + 1] ?? pending?.[viewAt - 1];
    decide(accept ? [viewed.asset_id] : [], accept ? [] : [viewed.asset_id], next?.asset_id ?? null);
  }

  /** Answer the tile that has focus on the grid, and move focus to the next. */
  const answerFocused = useCallback(
    (accept: boolean): boolean => {
      const active = document.activeElement;
      const tile = active instanceof Element ? active.closest<HTMLElement>("[data-tile]") : null;
      const id = tile?.dataset.tile;
      if (!id || !pending) return false;
      const at = pending.findIndex((row) => row.asset_id === id);
      if (at < 0) return false;
      const next = pending[at + 1] ?? pending[at - 1];
      decide(accept ? [id] : [], accept ? [] : [id]).then(() => {
        // The answered tile has gone, and focus with it: on to its
        // neighbour, so Y, Y, N walks down the grid.
        const target = next
          ? document.querySelector<HTMLElement>(`[data-look="${next.asset_id}"]`)
          : null;
        (target ?? title.current)?.focus({ preventScroll: !target });
      });
      return true;
    },
    [pending, decide],
  );

  // For the chat panel: the queue that is open and what is ticked in it.
  const queueTag = open?.name ?? "";
  const waiting = pending?.length ?? null;
  const ticked = selectedIds.join(" ");
  useEffect(() => {
    if (!queueTag) return;
    return setChatContext({
      title:
        waiting === null
          ? `Tags — reviewing “${queueTag}”`
          : `Tags — reviewing “${queueTag}”, ${waiting} suggestion${waiting === 1 ? "" : "s"} waiting`,
      tag: queueTag,
      selection: ticked ? ticked.split(" ") : [],
    });
  }, [queueTag, waiting, ticked]);

  // The keys of the grid. The viewer has its own (Y, N, Space, the arrows).
  useEffect(() => {
    if (!openId) return;
    function onKey(event: KeyboardEvent) {
      if (looking || tab !== "waiting") return;
      if (typingInto(event.target)) return;
      // A held key repeats: a held Y would answer picture after picture.
      if (event.metaKey || event.ctrlKey || event.altKey || event.repeat) return;
      const el = event.target instanceof Element ? event.target : null;
      // A key the page's menu used, or one pressed in the top bar or the
      // chat panel, is not meant for the grid.
      if (event.defaultPrevented || el?.closest('.topbar, [role="menu"], [data-chat-panel]'))
        return;
      const key = event.key.toLowerCase();
      if (key === "escape") {
        setChosen(new Set());
        setAnchor(null);
      } else if (key === "y" || key === "n") {
        if (busy) return;
        if (event.shiftKey) {
          if (!selectedIds.length) return;
          event.preventDefault();
          decide(key === "y" ? selectedIds : [], key === "y" ? [] : selectedIds);
        } else if (answerFocused(key === "y")) {
          event.preventDefault();
        }
      } else if (key === "]" && nextTag) {
        event.preventDefault();
        goTo(nextTag);
      } else if (key === "[" && previousTag) {
        event.preventDefault();
        goTo(previousTag);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // `ticked` stands for `selectedIds`, which is a new array each render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openId, looking, tab, busy, ticked, decide, answerFocused, nextTag, previousTag, goTo]);

  /** Where focus goes when the viewer closes: the tile last on screen. */
  function focusAfterViewing(): HTMLElement | null {
    const tile = viewed
      ? document.querySelector<HTMLElement>(`[data-look="${viewed.asset_id}"]`)
      : null;
    return tile ?? title.current;
  }

  const back = (
    <Link className="navlink" href="/tags">
      ← All tags
    </Link>
  );

  if (tagsProblem && !tags) {
    return (
      <>
        {back}
        <div className="card" role="alert" style={{ borderColor: "var(--ember)", marginTop: 14 }}>
          Could not read the tags: {tagsProblem}
        </div>
      </>
    );
  }
  if (!tags) return <div className="empty">Loading…</div>;
  if (!open) {
    const first = firstWaiting(tags);
    return (
      <>
        {back}
        <div className="empty" style={{ marginTop: 14 }}>
          {slug
            ? "There is no tag with that address. It may have been renamed or removed."
            : first
              ? "Loading…"
              : "Nothing is waiting for review."}
          {slug && first && (
            <div style={{ marginTop: 12 }}>
              <Link className="btn btn-primary" href={reviewHref(first.slug)}>
                Review {first.name} ({first.pending_count})
              </Link>
            </div>
          )}
        </div>
      </>
    );
  }

  return (
    <>
      {back}
      <div className="sectionhead tagreview-head" style={{ marginTop: 14 }}>
        <h1 ref={title} tabIndex={-1} style={{ margin: 0 }}>
          Is this {open.name}?
        </h1>
        <span className="faint">
          <strong>{waitingLine(pending ? pending.length : null, open.pending_count)}</strong>
          {pending ? " · " : ""}
          {/* The way to see what has been tagged, in a new tab, so the queue
              and the selection stay as they are. */}
          {open.asset_count > 0 ? (
            <Link
              className="linkish"
              href={`/browse?tag=${encodeURIComponent(open.slug)}`}
              target="_blank"
              rel="noreferrer"
              title={`Browse everything tagged ${open.name}, in a new tab`}
            >
              {open.asset_count} confirmed example{open.asset_count === 1 ? "" : "s"}
            </Link>
          ) : (
            "no confirmed examples"
          )}{" "}
          so far
        </span>
        <span className="tagreview-step">
          <button
            className="btn"
            disabled={!previousTag || busy}
            title={stepTitle(previousTag, -1)}
            onClick={() => previousTag && goTo(previousTag)}
          >
            ← Previous tag
          </button>
          <button
            className="btn"
            disabled={!nextTag || busy}
            title={stepTitle(nextTag, 1)}
            onClick={() => nextTag && goTo(nextTag)}
          >
            Next tag →
          </button>
        </span>
      </div>

      {/* The match bar and its reason, which used to take a column of the
          Tags table. Closed until asked for: most of the time the pictures
          are the point. */}
      <details className="tagreview-why">
        <summary>Why these suggestions?</summary>
        {whyLines(open).map((line) => (
          <p key={line}>{line}</p>
        ))}
      </details>

      {answer && (
        <div
          className="card"
          role={answerFailed ? "alert" : "status"}
          style={{ marginBottom: 14, borderColor: answerFailed ? "var(--ember)" : undefined }}
        >
          {answerFailed ? `Not saved: ${answer}` : answer}
        </div>
      )}

      {log.some((entry) => !entry.undone) && (
        <div className="card answered-log" aria-label="Answered on this screen">
          {log
            .filter((entry) => !entry.undone)
            .slice(0, 5)
            .map((entry) => (
              <div className="answered-log-row" key={entry.key}>
                <span>{answeredLine(entry)}</span>
                <button
                  type="button"
                  className="btn"
                  style={{ padding: "3px 10px" }}
                  disabled={busy}
                  onClick={() => undo(entry)}
                  title="Put these back to be reviewed"
                >
                  Undo
                </button>
              </div>
            ))}
        </div>
      )}

      <div className="toolbar" role="group" aria-label="What to show">
        <button
          type="button"
          className="btn"
          aria-pressed={tab === "waiting"}
          onClick={() => setTab("waiting")}
        >
          Waiting{pending ? ` (${pending.length})` : ""}
        </button>
        <button
          type="button"
          className="btn"
          aria-pressed={tab === "answered"}
          onClick={() => {
            // The list has notices of its own; the queue's would sit above them.
            setAnswer(null);
            setTab("answered");
          }}
          title="Everything answered for this tag, to find and change a wrong answer"
        >
          Answered
        </button>
      </div>

      {tab === "answered" ? (
        <TagAnswered
          tag={open}
          onChanged={() => {
            loadTags();
            rereadQueue(open.id);
          }}
        />
      ) : queueProblem ? (
        <div className="card" role="alert" style={{ borderColor: "var(--ember)" }}>
          Could not open the queue: {queueProblem}
        </div>
      ) : !pending ? (
        <div className="empty">Loading…</div>
      ) : !pending.length ? (
        <div className="empty">
          Nothing left to review for {open.name}. {restLine(tags, open.id)}
          <div style={{ marginTop: 12, display: "flex", gap: 8, justifyContent: "center" }}>
            {nextTag && (
              <button className="btn btn-primary" disabled={busy} onClick={() => goTo(nextTag)}>
                Review {nextTag.name} ({nextTag.pending_count})
              </button>
            )}
            <Link className="btn" href="/tags">
              Back to all tags
            </Link>
          </div>
        </div>
      ) : (
        <>
          <div className="toolbar">
            <button
              className="btn btn-primary"
              disabled={busy}
              onClick={() => pending[0] && setViewing(pending[0].asset_id)}
              title="Open the first suggestion large, and answer each with Y or N"
            >
              Review one by one
            </button>
            <button
              className="btn"
              disabled={busy}
              onClick={() => chooseDownTo(pending.length - 1)}
            >
              Select all {pending.length}
            </button>
            <span className="faint" style={{ fontSize: "0.8rem" }}>
              strongest first · click a picture to look · tick to select
              <span className="pointer-hint">, shift-click for a range</span> · Y / N answers the
              picture in front of you, Shift+Y / Shift+N the selection
            </span>
          </div>
          <div className="grid">
            {pending.map((row, index) => (
              <div
                className="tile tagpick"
                key={row.asset_id}
                data-tile={row.asset_id}
                data-selected={chosen.has(row.asset_id)}
              >
                {/* Picture and tick are siblings: a checkbox inside the
                    picture's button is invalid, and its clicks would open
                    the viewer. */}
                <div className="tagpick-stage">
                  <button
                    type="button"
                    className="tile-frame tagpick-frame"
                    data-look={row.asset_id}
                    aria-haspopup="dialog"
                    aria-label={`Look at ${row.filename}`}
                    onClick={(event) =>
                      event.shiftKey ? choose(index, true) : setViewing(row.asset_id)
                    }
                    title={`${row.filename} — click to look, shift-click to select a range; Y or N answers it while it has focus`}
                  >
                    <SuggestionPicture row={row} />
                    {row.media_type !== "image" && (
                      <span className="tagpick-play" aria-hidden="true" />
                    )}
                    {row.confidence != null && (
                      <span className="tile-badge">{(row.confidence * 100).toFixed(0)}%</span>
                    )}
                  </button>
                  <label className="tagpick-check" title="Select">
                    <input
                      type="checkbox"
                      checked={chosen.has(row.asset_id)}
                      aria-label={`Select ${row.filename}`}
                      // A checkbox's change rides on its click, so the shift
                      // key is there to be read: shift-tick is a range.
                      onChange={(event) =>
                        choose(index, (event.nativeEvent as { shiftKey?: boolean }).shiftKey === true)
                      }
                    />
                  </label>
                  <button
                    type="button"
                    className="tagpick-downto"
                    onClick={() => chooseDownTo(index)}
                    title="Select this one and every stronger suggestion above it"
                  >
                    ↑ down to here
                  </button>
                </div>
                <div className="tile-meta">
                  <div className="tile-name">
                    {/* A new tab: followed in this one, the link took the
                        selection with it. */}
                    <Link
                      href={`/assets/${row.asset_id}`}
                      target="_blank"
                      rel="noreferrer"
                      prefetch={false}
                      title="Open the full page in a new tab"
                    >
                      {row.filename}
                    </Link>
                  </div>
                  <div className="faint" style={{ fontSize: "0.74rem" }}>
                    <SuggestedBy row={row} />
                  </div>
                </div>
              </div>
            ))}
          </div>

          {selectedIds.length > 0 && (
            // Pinned to the foot of the screen while anything is chosen:
            // never under the sticky header, and in a thumb's reach.
            <div className="tagreview-bar toolbar" role="region" aria-label="Answer the selection">
              <strong>{selectedIds.length} selected</strong>
              <button
                className="btn btn-primary"
                disabled={busy}
                onClick={() => decide(selectedIds, [])}
                title="Shift+Y"
              >
                Yes, {selectedIds.length === 1 ? "it is" : "these are"} {open.name}
              </button>
              <button
                className="btn"
                disabled={busy}
                onClick={() => decide([], selectedIds)}
                title="Shift+N"
              >
                No
              </button>
              {otherIds.length > 0 && (
                <button
                  className="btn"
                  disabled={busy}
                  onClick={() => decide(selectedIds, otherIds)}
                  title="Answer the whole queue at once: the selected tiles are it, every other tile shown is not"
                >
                  Yes to these, no to the other {otherIds.length}
                </button>
              )}
              <button
                className="btn"
                onClick={() => {
                  setChosen(new Set());
                  setAnchor(null);
                }}
                title="Esc"
              >
                Clear
              </button>
            </div>
          )}

          {viewed && (
            // Mounted once, beside the grid: never inside a tile, whose
            // `overflow: hidden` and hover transform would clip it.
            <TagViewer
              assetId={viewed.asset_id}
              mediaType={viewed.media_type}
              filename={viewed.filename}
              // A local model was shown one shot: the clip starts there.
              startAt={momentSeconds(viewed)}
              heading={`Is this ${open.name}?`}
              detail={suggestionDetail(viewed)}
              position={`${viewAt + 1} of ${pending.length}`}
              status={answerFailed ? null : answer}
              problem={answerFailed && answer ? `Not saved: ${answer}` : null}
              busy={busy}
              onClose={() => setViewing(null)}
              onPrev={
                viewAt > 0 ? () => setViewing(pending[viewAt - 1]?.asset_id ?? null) : undefined
              }
              onNext={
                viewAt < pending.length - 1
                  ? () => setViewing(pending[viewAt + 1]?.asset_id ?? null)
                  : undefined
              }
              onYes={() => answerViewed(true)}
              onNo={() => answerViewed(false)}
              yesLabel={`Yes, it is ${open.name}`}
              onSelect={() => choose(viewAt, false)}
              selected={chosen.has(viewed.asset_id)}
              returnFocus={focusAfterViewing}
            />
          )}
        </>
      )}
    </>
  );
}

export default function Page() {
  return (
    <Shell>
      <Suspense fallback={<div className="empty">Loading…</div>}>
        <TagReview />
      </Suspense>
    </Shell>
  );
}
