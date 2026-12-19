"use client";

// Tags on an asset, and the correction loop.
//
// Two kinds of chip, deliberately distinguishable at a glance:
//   confirmed — the operator said so. Solid, with a remove control.
//   suggested — the system thinks so. Outlined, with accept and reject.
//
// The distinction is the feature. A system that presented its guesses as facts
// would be untrustworthy the first time it was wrong; one that asks gets
// corrected, and every correction makes the next guess better.

import { useCallback, useEffect, useState } from "react";

import Autocomplete, { type Suggestion } from "@/components/Autocomplete";
import { api, type AssetTag } from "@/lib/api";

export default function TagEditor({
  assetId,
  autoFocus = false,
}: {
  assetId: string;
  /** Start in the name box: for an editor a key press has just opened. */
  autoFocus?: boolean;
}) {
  const [tags, setTags] = useState<AssetTag[] | null>(null);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  // The tag last taken off here, so the note beside it can offer Undo: the ×
  // stores a lasting No, and one slip used to mean typing the tag back in.
  const [removed, setRemoved] = useState<{ tagId: string; name: string } | null>(null);

  const load = useCallback(async () => {
    try {
      setTags(await api.assetTags(assetId));
    } catch {
      setTags([]);
    }
  }, [assetId]);

  useEffect(() => {
    load();
  }, [load]);

  async function run(action: () => Promise<AssetTag[] | void>, message?: string) {
    setBusy(true);
    setNote(null);
    setRemoved(null);
    try {
      const result = await action();
      if (Array.isArray(result)) setTags(result);
      else await load();
      if (message) {
        setNote(message);
        setTimeout(() => setNote(null), 3500);
      }
    } catch (err) {
      setNote(err instanceof Error ? err.message : "That did not work");
    } finally {
      setBusy(false);
    }
  }

  const confirmed = tags?.filter((t) => t.source !== "suggested") ?? [];
  const suggested = tags?.filter((t) => t.source === "suggested") ?? [];

  return (
    <div className="card">
      <div
        style={{
          display: "flex",
          alignItems: "baseline",
          gap: 10,
          marginBottom: 10,
          flexWrap: "wrap",
        }}
      >
        <strong>Tags</strong>
        {note && (
          <span className="faint" role="status">
            {note}
          </span>
        )}
        {removed && (
          <button
            type="button"
            className="btn"
            style={{ padding: "2px 10px" }}
            disabled={busy}
            onClick={() => {
              const back = removed;
              run(async () => {
                await api.changeTagAnswers(back.tagId, [assetId], "yes");
              }, `${back.name} is back`);
            }}
          >
            Undo removing {removed.name}
          </button>
        )}
      </div>

      <div style={{ display: "flex", flexWrap: "wrap", gap: 7, marginBottom: 12 }}>
        {confirmed.map((tag) => (
          <span className="pill" data-tone="ok" key={tag.tag_id}>
            {tag.name}
            <button
              className="chipx"
              aria-label={`Remove ${tag.name}`}
              title={`Remove ${tag.name}`}
              disabled={busy}
              onClick={async () => {
                await run(
                  () => api.removeAssetTag(assetId, tag.tag_id),
                  `Removed ${tag.name} — it will not be suggested here again`,
                );
                setRemoved({ tagId: tag.tag_id, name: tag.name });
              }}
            >
              ×
            </button>
          </span>
        ))}
        {!confirmed.length && !suggested.length && tags && (
          <span className="faint" style={{ fontSize: "0.84rem" }}>
            No tags yet. Add one and FrameFound will look for it everywhere else.
          </span>
        )}
      </div>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          const name = draft.trim();
          if (!name) return;
          setDraft("");
          run(
            () => api.addAssetTag(assetId, name),
            `Added ${name} — looking for it in your other media`,
          );
        }}
        style={{ display: "flex", gap: 8, alignItems: "flex-start" }}
      >
        <div style={{ flex: 1 }}>
          <Autocomplete
            value={draft}
            onChange={setDraft}
            ariaLabel="Add a tag"
            placeholder="Add a tag — e.g. Power Broom"
            disabled={busy}
            autoFocus={autoFocus}
            fetcher={async (q) => {
              const found = await api.suggestTags(q);
              // Tags already on this asset are not worth offering.
              const here = new Set((tags ?? []).map((t) => t.tag_id));
              return found
                .filter((t) => !here.has(t.id))
                .map(
                  (t): Suggestion => ({
                    id: t.id,
                    label: t.name,
                    hint: t.asset_count ? `${t.asset_count} tagged` : undefined,
                    exact: t.exact,
                  }),
                );
            }}
            onPick={(picked) => {
              // Add by the existing tag's own name, so the slug matches and
              // the evidence lands on one prototype instead of being split
              // across "Power Broom" and "power-broom".
              setDraft("");
              run(
                () => api.addAssetTag(assetId, picked.label),
                `Added ${picked.label} — using the tag you already have`,
              );
            }}
          />
        </div>
        <button className="btn btn-primary" disabled={busy || !draft.trim()}>
          Add
        </button>
      </form>

      {suggested.length > 0 && (
        <>
          <div
            className="eyebrow"
            style={{ marginTop: 18, marginBottom: 8, display: "block" }}
          >
            Suggested — is this right?
          </div>
          <div style={{ display: "grid", gap: 7 }}>
            {suggested.map((tag) => (
              <div
                key={tag.tag_id}
                style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}
              >
                <span className="pill">{tag.name}</span>
                {tag.confidence != null && (
                  <span className="faint mono" style={{ fontSize: "0.72rem" }}>
                    {(tag.confidence * 100).toFixed(0)}% match
                  </span>
                )}
                <button
                  className="btn"
                  style={{ padding: "3px 11px", marginLeft: "auto" }}
                  disabled={busy}
                  onClick={() =>
                    run(
                      () => api.decideAssetTag(assetId, tag.tag_id, true),
                      `${tag.name} confirmed — that improves future matches`,
                    )
                  }
                >
                  Yes
                </button>
                <button
                  className="btn"
                  style={{ padding: "3px 11px" }}
                  disabled={busy}
                  onClick={() =>
                    run(
                      () => api.decideAssetTag(assetId, tag.tag_id, false),
                      `${tag.name} rejected — the match will be tightened`,
                    )
                  }
                >
                  No
                </button>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
}
