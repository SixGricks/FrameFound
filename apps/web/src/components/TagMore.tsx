"use client";

// More on a row of the Tags table: rename a tag, fold it into another, or
// delete it. It keeps what is typed to itself, so a keystroke in the name
// box redraws this panel and not a table of several hundred rows.

import { useMemo, useState } from "react";

import type { TagSummary } from "@/lib/api";
import { deleteQuestion, mergeQuestion, mergeTargets } from "@/lib/tagTable";

export default function TagMore({
  tag,
  tags,
  working,
  error,
  onRename,
  onMerge,
  onDelete,
  onClose,
}: {
  tag: TagSummary;
  tags: TagSummary[];
  /** A request is out: the buttons wait for it. */
  working: boolean;
  /** Why the last request was refused, said beside what was typed. */
  error: string | null;
  onRename: (name: string) => void;
  onMerge: (intoId: string) => void;
  onDelete: () => void;
  onClose: () => void;
}) {
  const [doing, setDoing] = useState<"rename" | "merge" | "delete" | null>(null);
  const [name, setName] = useState(tag.name);
  const [into, setInto] = useState("");
  const targets = useMemo(() => mergeTargets(tags, tag), [tags, tag]);
  const target = targets.find((t) => t.id === into);

  return (
    <tr className="tagtable-more">
      <td colSpan={5}>
        {/* Held to the visible width: on a phone the table scrolls sideways
            and this must not scroll away with it. */}
        <div className="tagtable-more-body">
          <div className="tagtable-more-row" role="group" aria-label={`Change ${tag.name}`}>
            <button
              className="btn"
              aria-pressed={doing === "rename"}
              onClick={() => setDoing("rename")}
            >
              Rename
            </button>
            <button
              className="btn"
              aria-pressed={doing === "merge"}
              disabled={!targets.length}
              onClick={() => setDoing("merge")}
            >
              Merge into…
            </button>
            <button
              className="btn"
              aria-pressed={doing === "delete"}
              onClick={() => setDoing("delete")}
            >
              Delete…
            </button>
            <button className="btn tagtable-close" onClick={onClose}>
              Close
            </button>
          </div>
          {doing === "rename" && (
            <form
              className="tagtable-more-row"
              onSubmit={(e) => {
                e.preventDefault();
                onRename(name);
              }}
            >
              <input
                className="input"
                autoFocus
                value={name}
                maxLength={120}
                onChange={(e) => setName(e.target.value)}
                aria-label={`New name for ${tag.name}`}
              />
              <button className="btn btn-primary" type="submit" disabled={working || !name.trim()}>
                {working ? "Renaming…" : "Rename"}
              </button>
            </form>
          )}
          {doing === "merge" && (
            <form
              className="tagtable-more-row"
              onSubmit={(e) => {
                e.preventDefault();
                if (target) onMerge(target.id);
              }}
            >
              <select
                className="select"
                autoFocus
                value={into}
                onChange={(e) => setInto(e.target.value)}
                aria-label={`Merge ${tag.name} into`}
              >
                <option value="">Choose the tag to keep</option>
                {targets.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name} ({t.asset_count.toLocaleString("en-US")})
                  </option>
                ))}
              </select>
              <button className="btn btn-primary" type="submit" disabled={working || !target}>
                {working ? "Merging…" : target ? `Merge into ${target.name}` : "Merge"}
              </button>
              {target && (
                <span className="faint tagtable-more-says">{mergeQuestion(tag, target)}</span>
              )}
            </form>
          )}
          {doing === "delete" && (
            <div className="tagtable-more-row">
              <span className="tagtable-more-says">{deleteQuestion(tag)}</span>
              <button className="btn tagtable-delete" disabled={working} onClick={onDelete}>
                {working ? "Deleting…" : `Delete ${tag.name}`}
              </button>
              <button className="btn" autoFocus disabled={working} onClick={onClose}>
                Keep it
              </button>
            </div>
          )}
          {error && (
            <div role="alert" style={{ marginTop: 8, fontSize: "0.84rem", color: "var(--ember)" }}>
              {error}
            </div>
          )}
        </div>
      </td>
    </tr>
  );
}
