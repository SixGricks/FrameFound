"use client";

// Review by picture: a second way through the same queue as the review of a
// tag (app/tags/review). There the question is "is this Mower?" across many
// pictures. Here it is one picture and every tag suggested for it, which is
// the shape a reviewer's proposals come in: Claude and a local model look at
// a picture and say several things about it at once.
//
// The filters (who suggested it, which library, which folder) are in the
// address, so "what did the model say about Tuesday's shoot" is a link, and
// the cards on the Tags page lead straight to their own suggestions.
//
// Keys: A accepts everything left on the picture, R refuses it, the arrows
// (or [ and ]) step between pictures. Each answer is saved as it is given
// and can be undone on its chip.

import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";

import Shell from "@/components/Shell";
import { ORIGIN_LABEL } from "@/components/TagSuggestion";
import {
  api,
  mediaUrl,
  type Library,
  type PictureQueue,
  type PictureSuggestion,
  type PictureToReview,
} from "@/lib/api";
import { timecode } from "@/lib/format";
import { usePageTitle } from "@/lib/hooks";
import { typingInto } from "@/lib/keys";
import { momentPicture, suggestedBy } from "@/lib/looks";
import {
  emptyLine,
  folderLabel,
  nextOpen,
  openCount,
  originChoices,
  picturesHref,
  positionLine,
  savedLine,
  unanswered,
  type Answer,
} from "@/lib/pictureReview";

// Pictures read at a time. The queue is re-read when these are done.
const PAGE = 100;

/** The picture, as large as the screen has room for. A suggestion about a
 *  moment of a clip shows that moment. Each source that fails gives way to
 *  the next, down to the thumbnail every catalogued file has. */
function BigPicture({ picture }: { picture: PictureToReview }) {
  const sources = useMemo(() => {
    const moment = picture.suggestions.map((s) => momentPicture(s)).find(Boolean);
    const rest = [picture.media_type === "image" ? "preview" : "poster", "thumbnail"];
    return moment ? [moment, ...rest] : rest;
  }, [picture]);
  const [at, setAt] = useState(0);
  useEffect(() => setAt(0), [picture.asset_id]);
  const source = sources[at];
  if (!source) {
    return <div className="placeholder">No preview</div>;
  }
  return (
    // Served by our own session-guarded endpoint, as Thumb's pictures are.
    // eslint-disable-next-line @next/next/no-img-element
    <img
      key={`${picture.asset_id}:${at}`}
      src={mediaUrl(picture.asset_id, source)}
      alt={picture.filename}
      decoding="async"
      onError={() => setAt((now) => now + 1)}
    />
  );
}

function chipDetail(s: PictureSuggestion): string {
  const who = suggestedBy(s, ORIGIN_LABEL).label;
  const when = s.at_ms != null && momentPicture(s) ? ` · at ${timecode(s.at_ms)}` : "";
  const sure = s.confidence != null ? ` · ${(s.confidence * 100).toFixed(0)}%` : "";
  return `${who}${when}${sure}`;
}

function PictureReview() {
  const router = useRouter();
  const params = useSearchParams();
  const origin = params.get("source");
  const library = params.get("library");
  const folder = params.get("folder");
  const filters = useMemo(() => ({ origin, library, folder }), [origin, library, folder]);

  const [queue, setQueue] = useState<PictureQueue | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [libraries, setLibraries] = useState<Library[]>([]);
  const [index, setIndex] = useState(0);
  // What has been answered on this screen, by picture and tag. The pictures
  // stay in the list once answered, so stepping back shows what was said
  // and offers Undo.
  const [answers, setAnswers] = useState<Record<string, Record<string, Answer>>>({});
  // Answers that were not all this screen's own (see `decide`): shown, but
  // without Undo.
  const [settled, setSettled] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const reading = useRef(0);
  const title = useRef<HTMLHeadingElement | null>(null);

  const load = useCallback(async () => {
    const ticket = ++reading.current;
    setProblem(null);
    try {
      const next = await api.picturesToReview({
        origin,
        library_id: library,
        folder,
        limit: PAGE,
      });
      if (ticket !== reading.current) return;
      setQueue(next);
      setAnswers({});
      setSettled(new Set());
      setIndex(0);
    } catch (err) {
      if (ticket !== reading.current) return;
      setProblem(err instanceof Error ? err.message : "Could not read the queue");
    }
  }, [origin, library, folder]);

  useEffect(() => {
    setQueue(null);
    load();
  }, [load]);

  useEffect(() => {
    api
      .libraries()
      .then(setLibraries)
      .catch(() => undefined);
  }, []);

  const pictures = useMemo(() => queue?.pictures ?? [], [queue]);
  const picture = pictures[index] ?? null;
  const mine = picture ? answers[picture.asset_id] : undefined;
  const left = picture ? unanswered(picture.suggestions, mine) : [];
  const stillOpen = openCount(pictures, answers);

  const step = useCallback(
    (by: 1 | -1) => {
      setNote(null);
      setIndex((now) => Math.max(0, Math.min(pictures.length - 1, now + by)));
    },
    [pictures.length],
  );

  // Save answers for the picture on screen. Once nothing is left on it the
  // screen moves to the next picture that has something, if there is one.
  const decide = useCallback(
    async (accept: PictureSuggestion[], reject: PictureSuggestion[]) => {
      if (!picture || busy || (!accept.length && !reject.length)) return;
      setBusy(true);
      setNote(null);
      try {
        const result = await api.decideForPicture(picture.asset_id, {
          accept: accept.map((s) => s.tag_id),
          reject: reject.map((s) => s.tag_id),
        });
        // What this request changed is this screen's to undo. Anything
        // answered elsewhere meanwhile was left alone by the server: show
        // what is stored for it, and offer no Undo there.
        let said: Record<string, Answer> = {
          ...Object.fromEntries(result.accepted_ids.map((id) => [id, "yes" as Answer])),
          ...Object.fromEntries(result.rejected_ids.map((id) => [id, "no" as Answer])),
        };
        if (result.skipped) {
          const others = [...accept, ...reject].map((s) => s.tag_id).filter((id) => !(id in said));
          const stored = await api.assetTags(picture.asset_id).catch(() => null);
          const now = new Map((stored ?? []).map((row) => [row.tag_id, row.source]));
          const theirs = Object.fromEntries(
            others.flatMap((tagId) => {
              const source = now.get(tagId);
              // Not readable, or waiting again: leave the chip open.
              if (!stored || source === "suggested") return [];
              return [[tagId, source === "rejected" || !source ? "no" : "yes"] as const];
            }),
          );
          said = { ...said, ...theirs };
          setSettled(
            (before) => new Set([...before, ...Object.keys(theirs).map((t) => `${picture.asset_id}:${t}`)]),
          );
        }
        const next = {
          ...answers,
          [picture.asset_id]: { ...answers[picture.asset_id], ...said },
        };
        setAnswers(next);
        setNote({ ok: true, text: savedLine(picture.filename, result) });
        if (!unanswered(picture.suggestions, next[picture.asset_id]).length) {
          const onward = nextOpen(pictures, next, index);
          if (onward >= 0) setIndex(onward);
        }
      } catch (err) {
        setNote({
          ok: false,
          text: `Not saved${err instanceof Error ? `: ${err.message}` : ""}`,
        });
      } finally {
        setBusy(false);
      }
    },
    [picture, busy, answers, pictures, index],
  );

  async function undo(s: PictureSuggestion) {
    if (!picture || busy) return;
    setBusy(true);
    setNote(null);
    try {
      await api.changeTagAnswers(s.tag_id, [picture.asset_id], "waiting");
      setAnswers((now) => {
        const rest = { ...now[picture.asset_id] };
        delete rest[s.tag_id];
        return { ...now, [picture.asset_id]: rest };
      });
      setNote({ ok: true, text: `${s.name} is waiting again on ${picture.filename}.` });
    } catch (err) {
      setNote({
        ok: false,
        text: `Could not undo${err instanceof Error ? `: ${err.message}` : ""}`,
      });
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (typingInto(event.target)) return;
      if (event.metaKey || event.ctrlKey || event.altKey || event.repeat) return;
      const el = event.target instanceof Element ? event.target : null;
      if (event.defaultPrevented || el?.closest('.topbar, [role="menu"], [data-chat-panel]'))
        return;
      const key = event.key.toLowerCase();
      if (key === "a") decide(left, []);
      else if (key === "r") decide([], left);
      else if (key === "arrowright" || key === "]") step(1);
      else if (key === "arrowleft" || key === "[") step(-1);
      else return;
      event.preventDefault();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // `left` is a new array each render; the things it is made from are listed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [decide, step, picture, mine]);

  function filter(change: Partial<typeof filters>) {
    router.replace(picturesHref({ ...filters, ...change }));
  }

  const sources = originChoices(queue?.origins ?? {}, ORIGIN_LABEL, origin);
  const folders = queue
    ? folder && !queue.folders.includes(folder)
      ? [folder, ...queue.folders]
      : queue.folders
    : [];
  const filtered = !!(origin || library || folder);

  const toolbar = (
    <div className="pictures-filters" role="group" aria-label="Which suggestions">
      <label>
        <span>Suggested by</span>
        <select
          className="select"
          value={origin ?? ""}
          onChange={(e) => filter({ origin: e.target.value || null })}
        >
          <option value="">Anyone</option>
          {sources.map((choice) => (
            <option key={choice.value} value={choice.value}>
              {choice.label}
            </option>
          ))}
        </select>
      </label>
      {(libraries.length > 1 || library) && (
        <label>
          <span>Library</span>
          <select
            className="select"
            value={library ?? ""}
            onChange={(e) => filter({ library: e.target.value || null, folder: null })}
          >
            <option value="">Every library</option>
            {libraries.map((lib) => (
              <option key={lib.id} value={lib.id}>
                {lib.name}
              </option>
            ))}
          </select>
        </label>
      )}
      {folders.length > 0 && (
        <label>
          <span>Folder</span>
          <select
            className="select"
            value={folder ?? ""}
            onChange={(e) => filter({ folder: e.target.value || null })}
          >
            <option value="">Every folder</option>
            {folders.map((name) => (
              <option key={name} value={name} title={name}>
                {folderLabel(name)}
              </option>
            ))}
          </select>
        </label>
      )}
      {filtered && (
        <Link className="btn" href={picturesHref()} replace>
          Clear filters
        </Link>
      )}
    </div>
  );

  const head = (
    <>
      <Link className="navlink" href="/tags">
        ← All tags
      </Link>
      <div className="sectionhead tagreview-head" style={{ marginTop: 14 }}>
        <h1 ref={title} tabIndex={-1} style={{ margin: 0 }}>
          Review by picture
        </h1>
        {queue && pictures.length > 0 && (
          <span className="faint" role="status">
            <strong>{positionLine(index, pictures.length, queue.total, queue.more)}</strong>
          </span>
        )}
        <span className="tagreview-step">
          <button
            className="btn"
            disabled={index <= 0 || busy}
            onClick={() => step(-1)}
            title="The picture before (←)"
          >
            ← Previous
          </button>
          <button
            className="btn"
            disabled={index >= pictures.length - 1 || busy}
            onClick={() => step(1)}
            title="The picture after, leaving this one as it is (→)"
          >
            Next →
          </button>
        </span>
      </div>
      {toolbar}
    </>
  );

  if (problem) {
    return (
      <>
        {head}
        <div className="card" role="alert" style={{ borderColor: "var(--ember)" }}>
          Could not read the queue: {problem}{" "}
          <button className="btn" onClick={load}>
            Try again
          </button>
        </div>
      </>
    );
  }
  if (!queue) {
    return (
      <>
        {head}
        <div className="empty">Loading…</div>
      </>
    );
  }
  if (!picture) {
    return (
      <>
        {head}
        <div className="empty">
          {emptyLine(filters)}
          <div style={{ marginTop: 12 }}>
            {filtered ? (
              <Link className="btn btn-primary" href={picturesHref()} replace>
                Show everything waiting
              </Link>
            ) : (
              <Link className="btn btn-primary" href="/tags">
                Back to all tags
              </Link>
            )}
          </div>
        </div>
      </>
    );
  }

  const beyond = queue.total - pictures.length;

  return (
    <>
      {head}
      <div className="pictures-review">
        <div className="pictures-frame">
          <BigPicture picture={picture} />
        </div>
        <div className="pictures-side">
          <div>
            <Link
              className="linkish"
              href={`/assets/${picture.asset_id}`}
              target="_blank"
              rel="noreferrer"
              title={`Open ${picture.filename}'s own page, in a new tab`}
            >
              <strong>{picture.filename}</strong>
            </Link>
            {picture.folder && (
              <div className="faint" style={{ fontSize: "0.8rem" }} title={picture.folder}>
                in{" "}
                <button
                  className="linkish pictures-folder"
                  onClick={() => filter({ library: picture.library_id, folder: picture.folder })}
                  title="Only this folder"
                >
                  {folderLabel(picture.folder)}
                </button>
              </div>
            )}
          </div>

          <ul className="pictures-chips" aria-label={`Tags suggested for ${picture.filename}`}>
            {picture.suggestions.map((s) => {
              const answer = mine?.[s.tag_id];
              return (
                <li key={s.tag_id} data-answer={answer}>
                  <div className="pictures-chip-name">
                    <strong>{s.name}</strong>
                    <span className="faint">{chipDetail(s)}</span>
                  </div>
                  {answer ? (
                    <span className="pictures-chip-said">
                      {answer === "yes" ? "Added" : "Refused"}{" "}
                      {!settled.has(`${picture.asset_id}:${s.tag_id}`) && (
                        <button
                          className="btn"
                          disabled={busy}
                          onClick={() => undo(s)}
                          aria-label={`Undo ${s.name}`}
                        >
                          Undo
                        </button>
                      )}
                    </span>
                  ) : (
                    <span className="pictures-chip-said">
                      <button
                        className="btn btn-primary"
                        disabled={busy}
                        onClick={() => decide([s], [])}
                        aria-label={`Yes, ${s.name}`}
                      >
                        Yes
                      </button>
                      <button
                        className="btn"
                        disabled={busy}
                        onClick={() => decide([], [s])}
                        aria-label={`No, not ${s.name}`}
                      >
                        No
                      </button>
                    </span>
                  )}
                </li>
              );
            })}
          </ul>

          {left.length > 0 ? (
            <div className="pictures-all">
              <button
                className="btn btn-primary"
                disabled={busy}
                onClick={() => decide(left, [])}
                title="Accept every tag still waiting on this picture (A)"
              >
                {left.length === 1 ? "Accept it" : `Accept all ${left.length}`}
                <kbd>A</kbd>
              </button>
              <button
                className="btn"
                disabled={busy}
                onClick={() => decide([], left)}
                title="Refuse every tag still waiting on this picture (R)"
              >
                {left.length === 1 ? "Refuse it" : `Refuse all ${left.length}`}
                <kbd>R</kbd>
              </button>
            </div>
          ) : (
            <div className="faint" style={{ fontSize: "0.86rem" }}>
              {stillOpen > 0 ? (
                "Everything on this picture is answered."
              ) : (
                <>
                  Every picture here is answered.{" "}
                  {beyond > 0 ? (
                    <button className="btn btn-primary" onClick={load}>
                      Show the next pictures
                    </button>
                  ) : (
                    <Link className="btn btn-primary" href="/tags">
                      Back to all tags
                    </Link>
                  )}
                </>
              )}
            </div>
          )}

          {note && (
            <div
              role={note.ok ? "status" : "alert"}
              className={note.ok ? "faint" : undefined}
              style={{ fontSize: "0.84rem", color: note.ok ? undefined : "var(--ember)" }}
            >
              {note.text}
            </div>
          )}
        </div>
      </div>
    </>
  );
}

export default function PictureReviewPage() {
  usePageTitle("Review by picture");
  return (
    <Shell>
      <Suspense fallback={<div className="empty">Loading…</div>}>
        <PictureReview />
      </Suspense>
    </Shell>
  );
}
