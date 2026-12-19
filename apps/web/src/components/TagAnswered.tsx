"use client";

// What has been answered for a tag: its confirmed and its refused pictures,
// each with a way to change the answer. This is where a wrong No is found;
// before it, a refusal could only be reversed by finding the asset's own
// page and typing the tag back in.

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";

import LookFrame from "@/components/LookFrame";
import MediaPreview from "@/components/MediaPreview";
import { api, type AnsweredRow, type TagSummary } from "@/lib/api";
import { ANSWERED_PAGE, changedLine } from "@/lib/tagReview";

type Filter = "all" | "yes" | "no";

export default function TagAnswered({
  tag,
  onChanged,
}: {
  tag: TagSummary;
  /** An answer changed: the page's counts and queue are out of date. */
  onChanged: () => void;
}) {
  const [rows, setRows] = useState<AnsweredRow[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>("all");
  const [busy, setBusy] = useState<string | null>(null);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const [viewing, setViewing] = useState<string | null>(null);
  const asked = useRef(0);
  // Rows taken off this list since it was read, so a page of older answers
  // that was asked for before they left cannot bring them back.
  const gone = useRef<Set<string>>(new Set());
  // Whether there may be older answers than are shown.
  const [older, setOlder] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);

  const load = useCallback(async () => {
    const ticket = ++asked.current;
    try {
      const found = await api.answeredForTag(tag.id, filter === "all" ? undefined : filter);
      if (ticket !== asked.current) return;
      gone.current = new Set();
      setRows(found);
      setOlder(found.length >= ANSWERED_PAGE);
      setProblem(null);
    } catch (err) {
      if (ticket !== asked.current) return;
      setProblem(err instanceof Error ? err.message : "The server did not answer.");
    }
  }, [tag.id, filter]);

  useEffect(() => {
    setRows(null);
    load();
  }, [load]);

  // The list comes a page at a time, latest first. Without this a tag with
  // more answers than one page kept its older ones out of reach.
  async function showOlder() {
    if (!rows || loadingOlder) return;
    const ticket = asked.current;
    setLoadingOlder(true);
    try {
      const found = await api.answeredForTag(
        tag.id,
        filter === "all" ? undefined : filter,
        rows.length,
      );
      if (ticket !== asked.current) return;
      // Added to the list as it is now, not as it was when the page was
      // asked for: an answer changed meanwhile keeps its change.
      setRows((now) => {
        const have = new Set((now ?? []).map((row) => row.asset_id));
        return [
          ...(now ?? []),
          ...found.filter((row) => !have.has(row.asset_id) && !gone.current.has(row.asset_id)),
        ];
      });
      setOlder(found.length >= ANSWERED_PAGE);
    } catch (err) {
      if (ticket !== asked.current) return;
      setNote({
        ok: false,
        text: `Could not read older answers: ${err instanceof Error ? err.message : "the server did not answer"}`,
      });
    } finally {
      setLoadingOlder(false);
    }
  }

  async function change(row: AnsweredRow, to: "waiting" | "yes" | "no") {
    setBusy(row.asset_id);
    setNote(null);
    try {
      const result = await api.changeTagAnswers(tag.id, [row.asset_id], to);
      setNote({
        ok: true,
        text: result.changed
          ? changedLine(row.filename, to, tag.name)
          : `${row.filename} had already been changed elsewhere, so it has left this list.`,
      });
      // Changed in place, not read again: reading again would go back to
      // the first page and lose the older answers that were being looked at.
      // Nothing changed means it was no longer answered (sent back to
      // waiting elsewhere): the row does not belong here, whatever was asked.
      const stays = result.changed > 0 && to !== "waiting" && filter === "all";
      if (!stays) gone.current.add(row.asset_id);
      setRows((now) =>
        (now ?? []).flatMap((each) =>
          each.asset_id !== row.asset_id ? [each] : stays ? [{ ...each, answer: to }] : [],
        ),
      );
      onChanged();
    } catch (err) {
      setNote({
        ok: false,
        text: `Not saved: ${err instanceof Error ? err.message : "the server did not answer"}`,
      });
    } finally {
      setBusy(null);
    }
  }

  const viewAt = viewing && rows ? rows.findIndex((row) => row.asset_id === viewing) : -1;
  const viewed = viewAt >= 0 ? rows?.[viewAt] : undefined;

  return (
    <>
      <div className="toolbar">
        {(["all", "yes", "no"] as const).map((kind) => (
          <button
            key={kind}
            type="button"
            className="btn"
            aria-pressed={filter === kind}
            onClick={() => setFilter(kind)}
          >
            {kind === "all" ? "Yes and No" : kind === "yes" ? "Yes only" : "No only"}
          </button>
        ))}
        <span className="faint" style={{ fontSize: "0.8rem" }}>
          latest first · click a picture to look · change an answer and {tag.name} re-learns
        </span>
      </div>
      {note && (
        <div
          className="card"
          role={note.ok ? "status" : "alert"}
          style={{ marginBottom: 14, borderColor: note.ok ? undefined : "var(--ember)" }}
        >
          {note.text}
        </div>
      )}
      {problem ? (
        <div className="card" role="alert" style={{ borderColor: "var(--ember)" }}>
          Could not read what was answered: {problem}
        </div>
      ) : !rows ? (
        <div className="empty">Loading…</div>
      ) : !rows.length ? (
        <div className="empty">
          {filter === "no"
            ? `Nothing has been refused for ${tag.name}.`
            : filter === "yes"
              ? `Nothing is tagged ${tag.name} yet.`
              : `Nothing has been answered for ${tag.name} yet.`}
        </div>
      ) : (
        <div className="grid">
          {rows.map((row) => (
            <div className="tile browse-tile" key={row.asset_id} data-answer={row.answer}>
              <div className="tile-stage">
                <LookFrame
                  assetId={row.asset_id}
                  mediaType={row.media_type}
                  filename={row.filename}
                  onLook={() => setViewing(row.asset_id)}
                >
                  <span className="tile-badge" data-answer={row.answer}>
                    {row.answer === "yes" ? "Yes" : "No"}
                  </span>
                </LookFrame>
              </div>
              <div className="tile-meta">
                <div className="tile-name">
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
                  {row.answer === "yes"
                    ? row.suggested
                      ? "a suggestion you confirmed"
                      : "tagged by hand"
                    : "refused, so not suggested again"}
                </div>
                <div className="toolbar" style={{ margin: "8px 0 0", gap: 6 }}>
                  <button
                    type="button"
                    className="btn"
                    style={{ padding: "4px 10px" }}
                    disabled={busy !== null}
                    onClick={() => change(row, row.answer === "yes" ? "no" : "yes")}
                  >
                    {row.answer === "yes" ? "Change to No" : "Change to Yes"}
                  </button>
                  <button
                    type="button"
                    className="btn"
                    style={{ padding: "4px 10px" }}
                    disabled={busy !== null}
                    onClick={() => change(row, "waiting")}
                    title="Put it back among the suggestions waiting to be reviewed"
                  >
                    Ask again
                  </button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
      {rows && rows.length > 0 && older && !problem && (
        <div style={{ marginTop: 14, textAlign: "center" }}>
          <button type="button" className="btn" disabled={loadingOlder} onClick={showOlder}>
            {loadingOlder ? "Reading…" : "Show older answers"}
          </button>
        </div>
      )}
      {viewed && rows && (
        <MediaPreview
          assetId={viewed.asset_id}
          mediaType={viewed.media_type}
          filename={viewed.filename}
          heading={`${viewed.answer === "yes" ? "Yes" : "No"}: ${tag.name}`}
          position={`${viewAt + 1} of ${rows.length}`}
          busy={busy !== null}
          onClose={() => setViewing(null)}
          onPrev={viewAt > 0 ? () => setViewing(rows[viewAt - 1]?.asset_id ?? null) : undefined}
          onNext={
            viewAt < rows.length - 1
              ? () => setViewing(rows[viewAt + 1]?.asset_id ?? null)
              : undefined
          }
        >
          <button
            type="button"
            className="btn"
            disabled={busy !== null}
            onClick={() => change(viewed, viewed.answer === "yes" ? "no" : "yes")}
          >
            {viewed.answer === "yes" ? "Change to No" : "Change to Yes"}
          </button>
        </MediaPreview>
      )}
    </>
  );
}
