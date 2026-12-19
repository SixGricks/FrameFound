"use client";

// "Possibly the same person" on the People page.
//
// A re-check pass ends by comparing every group with every other. The pairs
// it thinks may be one person wait here for one of three answers. Nothing
// merges until Merge is pressed, "Not the same" is remembered for the pair,
// and a merge can be undone from the page of the person who was kept.

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import FaceCrop from "@/components/FaceCrop";
import { api, type MergeSide, type MergeSuggestion } from "@/lib/api";
import { evidenceText, mergeWillText, pairText, splitPairs } from "@/lib/mergeSuggestions";
import { pairsShown } from "@/lib/peoplePage";
import { count } from "@/lib/storage";

function SideView({ side }: { side: MergeSide }) {
  return (
    <Link href={`/people/${side.id}`} style={{ display: "grid", gap: 4, justifyItems: "center" }}>
      {side.cover ? (
        <FaceCrop face={side.cover} size={96} />
      ) : (
        <div className="placeholder" style={{ width: 96, height: 96 }}>
          <span>no preview</span>
        </div>
      )}
      <span style={{ fontSize: "0.84rem" }}>{side.named ? side.name : "Unnamed group"}</span>
      <span className="faint mono" style={{ fontSize: "0.78rem" }}>
        {count(side.faces, "face")}
      </span>
    </Link>
  );
}

export default function MergeSuggestions({
  refreshKey,
  onChanged,
}: {
  /** Changes when the lists above were read again, so this reads again too. */
  refreshKey: unknown;
  onChanged: () => void;
}) {
  const [pairs, setPairs] = useState<MergeSuggestion[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [showLater, setShowLater] = useState(false);
  // A few pairs to begin with: this section is the last thing on the page
  // and the least urgent, so it does not open as a wall of fifty cards.
  const [showAll, setShowAll] = useState(false);

  const load = useCallback(async () => {
    try {
      setPairs(await api.mergeSuggestions());
    } catch {
      // The page works without this section.
    }
  }, []);

  useEffect(() => {
    load();
  }, [load, refreshKey]);

  async function answer(pair: MergeSuggestion, what: "merge" | "not-same" | "later") {
    setBusy(pair.id);
    setNote(null);
    try {
      if (what === "merge") {
        await api.mergeSuggested(pair.id);
        onChanged();
      } else if (what === "not-same") {
        await api.notTheSamePerson(pair.id);
      } else {
        await api.mergeLater(pair.id);
      }
      await load();
    } catch (err) {
      setNote(err instanceof Error ? err.message : "That did not work");
      await load();
    } finally {
      setBusy(null);
    }
  }

  if (pairs.length === 0) return null;
  const { fresh, later } = splitPairs(pairs);
  const firstFresh = pairsShown(fresh, showAll);
  const shown = showLater ? [...firstFresh, ...later] : firstFresh;

  return (
    <>
      <div className="sectionhead">
        <h2>Possibly the same person</h2>
        <span className="faint mono">
          {count(fresh.length, "pair")} to look at · nothing merges until you say so
        </span>
      </div>
      {note && (
        <p role="alert" style={{ margin: "0 0 10px", color: "var(--ember)" }}>
          {note}
        </p>
      )}
      <div style={{ display: "grid", gap: 10, marginBottom: 16 }}>
        {shown.map((pair) => (
          <div
            key={pair.id}
            className="card"
            style={{ display: "flex", gap: 16, alignItems: "center", flexWrap: "wrap" }}
          >
            <SideView side={pair.other} />
            <span className="faint" aria-hidden="true">
              into
            </span>
            <SideView side={pair.keep} />
            <div style={{ flex: "1 1 240px", minWidth: 0 }}>
              <strong>{pairText(pair)}</strong>
              <p className="faint" style={{ margin: "4px 0 10px", fontSize: "0.86rem" }}>
                {evidenceText(pair)}
                {pair.later ? " · put off earlier" : ""}
              </p>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <button
                  className="btn btn-primary"
                  disabled={busy !== null}
                  title={mergeWillText(pair)}
                  onClick={() => answer(pair, "merge")}
                >
                  Merge
                </button>
                <button
                  className="btn"
                  disabled={busy !== null}
                  title="Two people. This pair is not offered again."
                  onClick={() => answer(pair, "not-same")}
                >
                  Not the same
                </button>
                {!pair.later && (
                  <button
                    className="btn"
                    disabled={busy !== null}
                    onClick={() => answer(pair, "later")}
                  >
                    Later
                  </button>
                )}
              </div>
            </div>
          </div>
        ))}
        {firstFresh.length < fresh.length && (
          <button className="btn" style={{ justifySelf: "start" }} onClick={() => setShowAll(true)}>
            Show all {count(fresh.length, "pair")}
          </button>
        )}
        {later.length > 0 && (
          <button
            className="btn"
            style={{ justifySelf: "start" }}
            onClick={() => setShowLater((value) => !value)}
          >
            {showLater ? "Hide" : "Show"} {count(later.length, "pair")} put off
          </button>
        )}
      </div>
    </>
  );
}
