"use client";

// Tags: what the system has learned, and the queue of things it wants checked.
//
// Reviewing suggestions in bulk is much faster than opening assets one at a
// time, and every answer — yes or no — feeds straight back into the match. The
// threshold and its reason are shown because an operator who sees a strange
// suggestion deserves to know why it cleared the bar.
//
// Suggestions now come from three places — the CLIP learner, the Claude
// reviewer on the server, and Claude through the MCP connector — and each tile
// says which, because a second opinion is weighed differently from a match.
//
// The review itself has a screen of its own (app/tags/review): Review on a
// row, and "Review everything waiting" above the table, lead there. It used
// to open as a grid under this table, several screens down, and the next tag
// meant scrolling back up to find its row.
//
// The table is also where tags are kept in order: any column sorts it, a box
// finds a tag by name, and More on a row renames a tag, folds it into another
// or deletes it. The match bar and its reason used to take a column here;
// they sit on the review screen now, under "Why these suggestions?", which is
// where the question comes up.

import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";

import Shell from "@/components/Shell";
import {
  api,
  type ClaudeReviewStatus,
  type LookStatus,
  type TagSummary,
} from "@/lib/api";
import { relativeTime, shortDate } from "@/lib/format";
import { picturesHref } from "@/lib/pictureReview";
import { reviewAllLabel, reviewHref } from "@/lib/tagReview";
import {
  OPENING_SORT,
  ariaSort,
  deleteQuestion,
  filterTags,
  mergeQuestion,
  mergeTargets,
  mergedLine,
  nextSort,
  shownLine,
  sortTags,
  type Sort,
  type SortKey,
} from "@/lib/tagTable";
import {
  LOCAL_SUGGESTIONS_FROM,
  localWaitingText,
} from "@/lib/looks";
import { usePageTitle } from "@/lib/hooks";
import { count as countOf } from "@/lib/storage";

function money(value: number): string {
  return `$${value.toFixed(2)}`;
}


export default function TagsPage() {
  usePageTitle("Tags");
  const [tags, setTags] = useState<TagSummary[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [review, setReview] = useState<ClaudeReviewStatus | null>(null);
  // Whether a model on this Mac can suggest tags, and how many of its
  // suggestions wait. Null until the server says (and on a server from
  // before local models): the local card is then not drawn at all.
  const [local, setLocal] = useState<LookStatus | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // What a row's button last did (Re-learn),
  // shown in that row: the table can be several screens long, and a banner
  // above it would be out of sight. Re-learn used to fire its request and
  // show nothing — a press looked dead, and a failure was an unhandled
  // rejection nobody saw.
  const [rowNote, setRowNote] = useState<{ tagId: string; ok: boolean; text: string } | null>(
    null,
  );
  const [relearning, setRelearning] = useState<string | null>(null);
  // A tag whose re-learn was just asked for, and the "Learned" time it had.
  const [watching, setWatching] = useState<{
    id: string;
    before: string | null;
    until: number;
  } | null>(null);
  const localAsked = useRef(0);
  // The table's order, its search box and its switch.
  const [sort, setSort] = useState<Sort>(OPENING_SORT);
  const [query, setQuery] = useState("");
  const [onlyWaiting, setOnlyWaiting] = useState(false);
  // The row whose More is open, and which of its three jobs is being done.
  const [more, setMore] = useState<{
    tagId: string;
    doing: "rename" | "merge" | "delete" | null;
  } | null>(null);
  const [newName, setNewName] = useState("");
  const [mergeInto, setMergeInto] = useState("");
  const [working, setWorking] = useState(false);
  const [moreError, setMoreError] = useState<string | null>(null);
  // What a delete did: its row is gone, so it is said above the table.
  const [tableNote, setTableNote] = useState<string | null>(null);

  const shown = useMemo(
    () => (tags ? sortTags(filterTags(tags, query, onlyWaiting), sort) : []),
    [tags, query, onlyWaiting, sort],
  );

  const load = useCallback(async () => {
    // Not waited for: every answer waits on this load before its tiles leave
    // the grid, and a count on a card is not worth a moment of that. A read
    // that fails leaves the card as it was, and only the newest one draws.
    const mine = ++localAsked.current;
    api
      .lookStatus()
      .then((next) => {
        if (mine === localAsked.current) setLocal(next);
      })
      .catch(() => undefined);
    // Handed back as well as kept: the caller that has just emptied a queue
    // needs the fresh counts to know which tag to move on to.
    let rows: TagSummary[] = [];
    try {
      rows = await api.tags();
    } catch {
      rows = [];
    }
    setTags(rows);
    try {
      setReview(await api.claudeReviewStatus());
    } catch {
      setReview(null);
    }
    return rows;
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  // A run in progress: refresh its numbers until it finishes.
  useEffect(() => {
    if (review?.last.state !== "running") return;
    const timer = setInterval(() => {
      api.claudeReviewStatus().then(setReview).catch(() => undefined);
    }, 5000);
    return () => clearInterval(timer);
  }, [review?.last.state]);

  // After Re-learn, re-read the table until the tag's "Learned" time moves,
  // so the result arrives by itself rather than after a reload. The learner
  // commits that time and its new suggestions together, so the count read
  // with it is the finished one. It gives up after a minute and a half and
  // says so: the learner may be busy, and the server accepts the request
  // even when its queue is down.
  useEffect(() => {
    if (!watching) return;
    let live = true;
    const timer = setInterval(async () => {
      if (document.hidden) return;
      let rows: TagSummary[];
      try {
        rows = await api.tags();
      } catch {
        return;
      }
      if (!live) return;
      setTags(rows);
      const now = rows.find((t) => t.id === watching.id);
      if (!now) {
        setWatching(null);
      } else if (now.learned_at !== watching.before) {
        setWatching(null);
        setRowNote({
          tagId: now.id,
          ok: true,
          text: `Re-learned. ${
            now.pending_count
              ? `${now.pending_count} waiting for review.`
              : "Nothing new to review."
          }`,
        });
      } else if (Date.now() > watching.until) {
        setWatching(null);
        setRowNote({
          tagId: now.id,
          ok: true,
          text: "Not finished yet. It carries on by itself; the result shows here the next time this page is opened.",
        });
      }
    }, 4000);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [watching]);

  async function relearn(tag: TagSummary) {
    setRelearning(tag.id);
    setRowNote(null);
    try {
      await api.relearnTag(tag.id);
      setRowNote({
        tagId: tag.id,
        ok: true,
        text: "Re-learning. It takes a minute or two; this row updates when it is done.",
      });
      setWatching({ id: tag.id, before: tag.learned_at, until: Date.now() + 90_000 });
    } catch (err) {
      setRowNote({
        tagId: tag.id,
        ok: false,
        text: `Could not start re-learning${err instanceof Error ? `: ${err.message}` : ""}`,
      });
    } finally {
      setRelearning(null);
    }
  }

  function openMore(tag: TagSummary) {
    setMoreError(null);
    setMore((now) => (now?.tagId === tag.id ? null : { tagId: tag.id, doing: null }));
  }

  function choose(tag: TagSummary, doing: "rename" | "merge" | "delete") {
    setMoreError(null);
    setNewName(tag.name);
    setMergeInto("");
    setMore({ tagId: tag.id, doing });
  }

  // One of More's three jobs. A refusal stays in the open row, beside what
  // was typed; a success closes it and says what happened.
  async function act(job: () => Promise<void>) {
    setWorking(true);
    setMoreError(null);
    setTableNote(null);
    try {
      await job();
      setMore(null);
      await load();
    } catch (err) {
      setMoreError(err instanceof Error ? err.message : "That did not work.");
    } finally {
      setWorking(false);
    }
  }

  function rename(tag: TagSummary) {
    const name = newName.trim();
    if (!name || name === tag.name) {
      setMore(null);
      return;
    }
    act(async () => {
      const now = await api.renameTag(tag.id, name);
      setRowNote({ tagId: tag.id, ok: true, text: `Renamed from ${tag.name} to ${now.name}.` });
    });
  }

  function merge(tag: TagSummary) {
    if (!mergeInto) return;
    act(async () => {
      const result = await api.mergeTag(tag.id, mergeInto);
      setRowNote({ tagId: result.into, ok: true, text: mergedLine(tag.name, result) });
    });
  }

  function remove(tag: TagSummary) {
    act(async () => {
      await api.deleteTag(tag.id);
      setTableNote(`Deleted ${tag.name}.`);
    });
  }

  function header(key: SortKey, label: string) {
    const state = ariaSort(sort, key);
    return (
      <th scope="col" aria-sort={state}>
        <button
          type="button"
          className="sortbtn"
          onClick={() => setSort((now) => nextSort(now, key))}
          title={`Sort by ${label.toLowerCase()}`}
        >
          {label}
          <span aria-hidden="true" className="sortbtn-mark">
            {state === "ascending" ? "▲" : state === "descending" ? "▼" : ""}
          </span>
        </button>
      </th>
    );
  }

  async function startReview() {
    setBusy(true);
    setNotice(null);
    try {
      const result = await api.startClaudeReview({});
      setNotice(result.message);
      await load();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Could not start the review");
    } finally {
      setBusy(false);
    }
  }

  const running = review?.last.state === "running";
  const toReview = review ? Math.min(review.untagged, review.batch) : 0;

  return (
    <Shell>
      <div className="sectionhead" style={{ marginTop: 0 }}>
        <h2>Tags</h2>
        {tags && (
          <span className="faint mono">
            {countOf(tags.length, "tag")} ·{" "}
            {tags.reduce((n, t) => n + t.pending_count, 0)} waiting for review
          </span>
        )}
        {/* One press into the review, which then walks every tag that has
            something waiting. */}
        {tags && tags.some((t) => t.pending_count > 0) && (
          <span style={{ marginLeft: "auto", display: "inline-flex", gap: 8, flexWrap: "wrap" }}>
            {/* The same queue the other way round: one picture, every tag
                suggested for it. */}
            <Link className="btn" href={picturesHref()}>
              Review by picture
            </Link>
            <Link className="btn btn-primary" href={reviewHref()}>
              {reviewAllLabel(tags)}
            </Link>
          </span>
        )}
      </div>

      {review && (
        <div className="card">
          <div style={{ display: "flex", gap: 14, alignItems: "center", flexWrap: "wrap" }}>
            <div style={{ flex: 1, minWidth: 260 }}>
              <strong>A second opinion from Claude</strong>
              <p className="faint" style={{ margin: "4px 0 0", fontSize: "0.86rem" }}>
                {review.configured ? (
                  <>
                    {review.untagged} picture{review.untagged === 1 ? "" : "s"} nobody has
                    tagged · {money(review.spent_this_month_usd)} of {money(review.budget_usd)}{" "}
                    used this month · {review.model}
                    {review.auto ? " · runs nightly" : ""}
                  </>
                ) : (
                  <>
                    Add an Anthropic key under Security and Claude can look at untagged
                    pictures and propose tags, under a monthly budget you set.
                  </>
                )}
              </p>
              {review.last.state !== "idle" && (
                <p className="faint mono" style={{ margin: "6px 0 0", fontSize: "0.78rem" }}>
                  last run {running ? "running" : review.last.state}
                  {review.last.finished_at && !running
                    ? ` ${relativeTime(review.last.finished_at)}`
                    : ""}
                  : {review.last.reviewed} reviewed, {review.last.suggested} suggestions
                  {review.last.new_tags ? ` (${review.last.new_tags} new tags)` : ""},{" "}
                  {money(review.last.spent_usd)}
                  {review.last.message ? ` — ${review.last.message}` : ""}
                </p>
              )}
              {notice && (
                <p className="faint" style={{ margin: "6px 0 0", fontSize: "0.82rem" }}>
                  {notice}
                </p>
              )}
            </div>
            {review.pending_from_claude > 0 && (
              <Link className="btn" href={picturesHref({ origin: "claude" })}>
                Review Claude&apos;s suggestions ({review.pending_from_claude})
              </Link>
            )}
            {review.configured && (
              <button
                className="btn btn-primary"
                disabled={busy || running || toReview === 0 || review.remaining_usd <= 0}
                onClick={startReview}
                title={
                  review.remaining_usd <= 0
                    ? "This month's budget is used up — raise it under Security"
                    : undefined
                }
              >
                {running ? "Reviewing…" : `Review ${toReview} with Claude`}
              </button>
            )}
          </div>
        </div>
      )}

      {/* Shown where a model on this Mac can suggest tags, or where some of
          its suggestions still wait (a catalogue brought over from the Mac).
          Anywhere else there is nothing to say and the page is as it was. */}
      {local && (local.available || local.pending_suggestions > 0) && (
        <div className="card" style={{ marginTop: review ? 12 : undefined, marginBottom: 14 }}>
          <div style={{ display: "flex", gap: 14, alignItems: "center", flexWrap: "wrap" }}>
            <div style={{ flex: 1, minWidth: 260 }}>
              <strong>Suggestions from the local model</strong>
              <p className="faint" style={{ margin: "4px 0 0", fontSize: "0.86rem" }}>
                {localWaitingText(local.pending_suggestions)} {LOCAL_SUGGESTIONS_FROM}
                {local.mode === "demo" && " In this demonstration they are made up."}
              </p>
            </div>
            {/* Straight to what it said, which the card used not to offer. */}
            {local.pending_suggestions > 0 && (
              <Link className="btn btn-primary" href={picturesHref({ origin: "local" })}>
                Review its suggestions
              </Link>
            )}
            <Link className="btn" href="/browse?view=folders">
              Browse › Folders
            </Link>
            <Link className="btn" href="/models">
              AI models
            </Link>
          </div>
        </div>
      )}

      {!tags ? (
        <div className="empty">Loading…</div>
      ) : !tags.length ? (
        <div className="empty">
          No tags yet. Open a video, add a tag like <strong>Power Broom</strong>,
          and FrameFound will start looking for it in everything else.
        </div>
      ) : (
        <>
          <div className="tagtable-tools">
            <input
              className="input"
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Find a tag"
              aria-label="Find a tag by name"
            />
            <label className="tagtable-switch">
              <input
                type="checkbox"
                checked={onlyWaiting}
                onChange={(e) => setOnlyWaiting(e.target.checked)}
              />
              Only tags with something to review
            </label>
            <span className="faint" role="status" style={{ fontSize: "0.82rem" }}>
              {tableNote ? `${tableNote} ` : ""}
              {shownLine(shown.length, tags.length)}
            </span>
          </div>
          <div className="tablewrap card" style={{ padding: 0 }}>
            <table className="table">
              <thead>
                <tr>
                  {header("name", "Tag")}
                  {header("tagged", "Tagged")}
                  {header("waiting", "To review")}
                  {header("learned", "Learned")}
                  <th scope="col">
                    <span className="tagtable-hidden">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {shown.map((tag) => {
                  const open = more?.tagId === tag.id ? more : null;
                  const target = tags.find((t) => t.id === mergeInto);
                  return (
                    <Fragment key={tag.id}>
                      <tr>
                        <td>
                          <Link
                            className="linkish"
                            href={`/browse?tag=${encodeURIComponent(tag.slug)}`}
                            title={`Browse everything tagged ${tag.name}`}
                          >
                            <strong>{tag.name}</strong>
                          </Link>
                        </td>
                        <td className="mono">
                          {tag.asset_count > 0 ? (
                            <Link
                              className="linkish"
                              href={`/browse?tag=${encodeURIComponent(tag.slug)}`}
                              aria-label={`${tag.asset_count} tagged ${tag.name}, browse them`}
                            >
                              {tag.asset_count}
                            </Link>
                          ) : (
                            0
                          )}
                        </td>
                        <td>
                          {tag.pending_count > 0 ? (
                            <span className="pill" data-tone="warn">
                              {tag.pending_count}
                            </span>
                          ) : (
                            <span className="faint">—</span>
                          )}
                        </td>
                        <td className="faint">
                          {tag.learned_at ? shortDate(tag.learned_at) : "not yet"}
                        </td>
                        <td>
                          <div style={{ whiteSpace: "nowrap" }}>
                            {tag.pending_count > 0 && (
                              <Link
                                className="btn"
                                style={{ padding: "4px 10px" }}
                                href={reviewHref(tag.slug)}
                              >
                                Review
                              </Link>
                            )}{" "}
                            <button
                              className="btn"
                              style={{ padding: "4px 10px" }}
                              disabled={relearning === tag.id || watching?.id === tag.id}
                              onClick={() => relearn(tag)}
                              title="Re-run learning, useful after new media is indexed"
                            >
                              {relearning === tag.id || watching?.id === tag.id
                                ? "Re-learning…"
                                : "Re-learn"}
                            </button>{" "}
                            <button
                              className="btn"
                              style={{ padding: "4px 10px" }}
                              aria-expanded={!!open}
                              aria-label={`More for ${tag.name}: rename, merge or delete`}
                              onClick={() => openMore(tag)}
                            >
                              More
                            </button>
                          </div>
                          {rowNote?.tagId === tag.id && (
                            <div
                              role={rowNote.ok ? "status" : "alert"}
                              className={rowNote.ok ? "faint" : undefined}
                              style={{
                                marginTop: 6,
                                maxWidth: 260,
                                fontSize: "0.76rem",
                                color: rowNote.ok ? undefined : "var(--ember)",
                              }}
                            >
                              {rowNote.text}
                            </div>
                          )}
                        </td>
                      </tr>
                      {open && (
                        <tr className="tagtable-more">
                          <td colSpan={5}>
                            <div
                              className="tagtable-more-row"
                              role="group"
                              aria-label={`Change ${tag.name}`}
                            >
                              <button
                                className="btn"
                                aria-pressed={open.doing === "rename"}
                                onClick={() => choose(tag, "rename")}
                              >
                                Rename
                              </button>
                              <button
                                className="btn"
                                aria-pressed={open.doing === "merge"}
                                disabled={tags.length < 2}
                                onClick={() => choose(tag, "merge")}
                              >
                                Merge into…
                              </button>
                              <button
                                className="btn"
                                aria-pressed={open.doing === "delete"}
                                onClick={() => choose(tag, "delete")}
                              >
                                Delete…
                              </button>
                              <button className="btn tagtable-close" onClick={() => setMore(null)}>
                                Close
                              </button>
                            </div>
                            {open.doing === "rename" && (
                              <form
                                className="tagtable-more-row"
                                onSubmit={(e) => {
                                  e.preventDefault();
                                  rename(tag);
                                }}
                              >
                                <input
                                  className="input"
                                  autoFocus
                                  value={newName}
                                  maxLength={120}
                                  onChange={(e) => setNewName(e.target.value)}
                                  aria-label={`New name for ${tag.name}`}
                                />
                                <button
                                  className="btn btn-primary"
                                  type="submit"
                                  disabled={working || !newName.trim()}
                                >
                                  {working ? "Renaming…" : "Rename"}
                                </button>
                              </form>
                            )}
                            {open.doing === "merge" && (
                              <form
                                className="tagtable-more-row"
                                onSubmit={(e) => {
                                  e.preventDefault();
                                  merge(tag);
                                }}
                              >
                                <select
                                  className="select"
                                  autoFocus
                                  value={mergeInto}
                                  onChange={(e) => setMergeInto(e.target.value)}
                                  aria-label={`Merge ${tag.name} into`}
                                >
                                  <option value="">Choose the tag to keep</option>
                                  {mergeTargets(tags, tag).map((t) => (
                                    <option key={t.id} value={t.id}>
                                      {t.name} ({t.asset_count})
                                    </option>
                                  ))}
                                </select>
                                <button
                                  className="btn btn-primary"
                                  type="submit"
                                  disabled={working || !target}
                                >
                                  {working
                                    ? "Merging…"
                                    : target
                                      ? `Merge into ${target.name}`
                                      : "Merge"}
                                </button>
                                {target && (
                                  <span className="faint tagtable-more-says">
                                    {mergeQuestion(tag, target)}
                                  </span>
                                )}
                              </form>
                            )}
                            {open.doing === "delete" && (
                              <div className="tagtable-more-row">
                                <span className="tagtable-more-says">{deleteQuestion(tag)}</span>
                                <button
                                  className="btn tagtable-delete"
                                  disabled={working}
                                  onClick={() => remove(tag)}
                                >
                                  {working ? "Deleting…" : `Delete ${tag.name}`}
                                </button>
                                <button
                                  className="btn"
                                  autoFocus
                                  disabled={working}
                                  onClick={() => setMore(null)}
                                >
                                  Keep it
                                </button>
                              </div>
                            )}
                            {moreError && (
                              <div
                                role="alert"
                                style={{ marginTop: 8, fontSize: "0.84rem", color: "var(--ember)" }}
                              >
                                {moreError}
                              </div>
                            )}
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      )}

    </Shell>
  );
}
