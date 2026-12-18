"use client";

// One tag put on, or taken off, everything ticked on a page.
//
// Tagging was one asset at a time, on its own page: forty pictures of the
// same barn were forty page loads, and each queued a pass over the library
// to look for more. This is the bar that appears once something is ticked on
// Browse or Search: Tag… and Remove tag…, one request and one pass, by the
// rule bulk review on the Tags page already follows.
//
// The name box is the asset page's (Autocomplete): it offers the tags that
// exist and never applies one unasked, so "Power Broom" is found before
// "power-broom" is made beside it. Remove only takes a tag that exists.
//
// The selection stays after a tag is added, so a second tag can follow on
// the same pictures; Clear (or Esc, on the page) lets it go.

import { useEffect, useRef, useState, type ReactNode } from "react";

import Autocomplete, { type Suggestion } from "@/components/Autocomplete";
import { api, type BulkTagResult } from "@/lib/api";
import { countLine, outcomeLine, tooMany } from "@/lib/bulkTag";

type Mode = "add" | "remove";

export default function BulkTagBar({
  ids,
  onClear,
  onDone,
  children,
}: {
  /** The ticked assets, in the page's order. */
  ids: string[];
  onClear: () => void;
  /** After a request that changed something: the page may want to read
   *  its list again. */
  onDone?: (result: BulkTagResult, removed: boolean) => void;
  /** Further controls for the bar, before Clear. */
  children?: ReactNode;
}) {
  const [mode, setMode] = useState<Mode | null>(null);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);

  const form = useRef<HTMLFormElement>(null);
  const failures = useRef(0);
  const [failed, setFailed] = useState(0);

  const over = tooMany(ids.length);

  // The name box is disabled while saving, which drops focus to the page.
  // After a failure the box is still there to be corrected: focus goes back
  // into it, so the next Esc shuts the box and not the selection behind it.
  useEffect(() => {
    if (failed) form.current?.querySelector("input")?.focus();
  }, [failed]);

  function start(next: Mode) {
    setMode(next);
    setDraft("");
    setNote(null);
  }

  async function send(name: string) {
    const removing = mode === "remove";
    if (!name.trim() || busy || over) return;
    setBusy(true);
    setNote(null);
    try {
      const result = await api.tagMany(ids, name.trim(), removing);
      setNote({ ok: true, text: outcomeLine(result, removing) });
      setMode(null);
      setDraft("");
      if (result.changed) onDone?.(result, removing);
    } catch (err) {
      setNote({
        ok: false,
        text: `Not saved: ${err instanceof Error ? err.message : "the server did not answer"}`,
      });
      failures.current += 1;
      setFailed(failures.current);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="tagreview-bar bulktag-bar" role="region" aria-label="Tag the selection">
      <div className="toolbar" style={{ margin: 0 }}>
        <strong>{countLine(ids.length)}</strong>
        {mode === null ? (
          <>
            <button
              type="button"
              className="btn btn-primary"
              disabled={busy || over !== null}
              onClick={() => start("add")}
            >
              Tag…
            </button>
            <button
              type="button"
              className="btn"
              disabled={busy || over !== null}
              onClick={() => start("remove")}
            >
              Remove tag…
            </button>
            {children}
            <button type="button" className="btn" onClick={onClear} title="Esc">
              Clear
            </button>
          </>
        ) : (
          <form
            className="bulktag-form"
            ref={form}
            onSubmit={(event) => {
              event.preventDefault();
              send(draft);
            }}
            onKeyDown={(event) => {
              // Esc leaves the name box, not the selection behind it.
              if (event.key === "Escape") {
                event.stopPropagation();
                setMode(null);
              }
            }}
          >
            <div className="bulktag-name">
              <Autocomplete
                value={draft}
                onChange={setDraft}
                ariaLabel={mode === "add" ? "Tag to add" : "Tag to take off"}
                placeholder={
                  mode === "add" ? "Tag these as — e.g. Power Broom" : "Take which tag off these?"
                }
                disabled={busy}
                autoFocus
                fetcher={async (q) =>
                  (await api.suggestTags(q)).map(
                    (t): Suggestion => ({
                      id: t.id,
                      label: t.name,
                      hint: t.asset_count ? `${t.asset_count} tagged` : undefined,
                      exact: t.exact,
                    }),
                  )
                }
                // By the existing tag's own name, so the evidence lands on
                // one tag and not on two spellings of it.
                onPick={(picked) => send(picked.label)}
              />
            </div>
            <button className="btn btn-primary" disabled={busy || !draft.trim()}>
              {busy
                ? "Saving…"
                : mode === "add"
                  ? `Add to ${ids.length}`
                  : `Take off ${ids.length}`}
            </button>
            <button type="button" className="btn" disabled={busy} onClick={() => setMode(null)}>
              Cancel
            </button>
          </form>
        )}
      </div>
      {(over || note) && (
        <div
          className="bulktag-note"
          role={over || !note?.ok ? "alert" : "status"}
          style={{ color: over || !note?.ok ? "var(--ember)" : undefined }}
        >
          {over ?? note?.text}
        </div>
      )}
    </div>
  );
}
