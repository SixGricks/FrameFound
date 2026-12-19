"use client";

// People: face clusters, naming, and review.
//
// In this order: the people who have names, then the unnamed groups from the
// largest down, then "Possibly the same person". The pairs used to come
// first, and a re-check that found fifty of them put fifty cards between the
// operator and anyone they had named (2026-12-18).
//
// Nothing here asserts an identity the operator has not agreed to. An unnamed
// cluster says "Unnamed person" rather than guessing, and a suggestion on a
// named person is labelled as unreviewed until it is confirmed. That is the
// whole design — a face database that is confidently wrong is worse than one
// that asks.

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";

import FaceCrop from "@/components/FaceCrop";
import FaceRecheckCard from "@/components/FaceRecheckCard";
import MergeSuggestions from "@/components/MergeSuggestions";
import Shell from "@/components/Shell";
import { api, type FaceSettings, type PersonSummary } from "@/lib/api";
import { usePageTitle } from "@/lib/hooks";
import {
  NAMED_LIMIT,
  UNNAMED_PAGE,
  addPage,
  mayHaveMore,
  unnamedReload,
  unnamedText,
} from "@/lib/peoplePage";
import { count } from "@/lib/storage";

export default function PeoplePage() {
  usePageTitle("People");
  const [named, setNamed] = useState<PersonSummary[] | null>(null);
  const [unnamed, setUnnamed] = useState<PersonSummary[] | null>(null);
  // How many groups the last page of unnamed ones held: a short page is the end.
  const [lastPage, setLastPage] = useState(0);
  const [loadingMore, setLoadingMore] = useState(false);
  // Counts each read of the lists, so the sections below read again too.
  const [version, setVersion] = useState(0);
  const loaded = useRef(0);
  // Goes up each time the lists are read afresh. A "show more" answer that
  // was asked for before that is about the old list and is dropped, or a
  // group just named would come back as an unnamed tile.
  const generation = useRef(0);
  const [settings, setSettings] = useState<FaceSettings | null>(null);
  const [busy, setBusy] = useState(false);
  const [naming, setNaming] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [note, setNote] = useState<string | null>(null);

  const load = useCallback(async () => {
    const want = unnamedReload(loaded.current);
    const [withNames, groups, config] = await Promise.all([
      api.people({ named: true, limit: NAMED_LIMIT }).catch(() => []),
      api.people({ named: false, limit: want }).catch(() => []),
      api.faceSettings().catch(() => null),
    ]);
    generation.current += 1;
    loaded.current = groups.length;
    setNamed(withNames);
    setUnnamed(groups);
    setLastPage(groups.length < want ? 0 : UNNAMED_PAGE);
    setSettings(config);
    setVersion((n) => n + 1);
  }, []);

  async function showMore() {
    if (!unnamed) return;
    setLoadingMore(true);
    const asked = generation.current;
    try {
      const next = await api.people({
        named: false,
        limit: UNNAMED_PAGE,
        offset: unnamed.length,
      });
      if (asked !== generation.current) return;
      const joined = addPage(unnamed, next);
      loaded.current = joined.length;
      setUnnamed(joined);
      setLastPage(next.length);
    } catch (err) {
      setNote(err instanceof Error ? err.message : "Could not read more groups");
      setTimeout(() => setNote(null), 6000);
    } finally {
      setLoadingMore(false);
    }
  }

  useEffect(() => {
    load();
  }, [load]);

  async function saveName(personId: string) {
    if (!draft.trim()) return;
    setBusy(true);
    try {
      await api.namePerson(personId, draft.trim());
      setNaming(null);
      setDraft("");
      await load();
    } catch (err) {
      setNote(err instanceof Error ? err.message : "Could not save that name");
      setTimeout(() => setNote(null), 6000);
    } finally {
      setBusy(false);
    }
  }

  async function toggleEnabled(enabled: boolean) {
    setBusy(true);
    try {
      setSettings(await api.updateFaceSettings({ enabled }));
    } finally {
      setBusy(false);
    }
  }

  const ready = named !== null && unnamed !== null;
  const people = [...(named ?? []), ...(unnamed ?? [])];
  const pending = people.reduce((n, p) => n + p.pending_count, 0);
  const unnamedTotal = settings?.unnamed_clusters ?? unnamed?.length ?? 0;

  return (
    <Shell>
      <div className="sectionhead" style={{ marginTop: 0 }}>
        <h2>People</h2>
        {settings && (
          <span className="faint mono">
            {settings.people_count} {settings.people_count === 1 ? "group" : "groups"} ·{" "}
            {settings.faces_count} {settings.faces_count === 1 ? "face" : "faces"}
            {pending > 0 && ` · ${pending} to review`}
          </span>
        )}
      </div>

      {note && (
        <div className="card" role="alert" style={{ borderColor: "var(--ember)" }}>
          {note}
        </div>
      )}

      {settings && !settings.enabled && (
        <div className="card" style={{ borderColor: "var(--amber-line)" }}>
          <strong>Face recognition is off.</strong>
          <p className="faint" style={{ margin: "6px 0 10px", fontSize: "0.86rem" }}>
            No new faces are being detected. The people you have already named
            are kept — turning this off does not delete them.
          </p>
          <button className="btn btn-primary" disabled={busy} onClick={() => toggleEnabled(true)}>
            Turn it back on
          </button>
        </div>
      )}

      {ready && people.length === 0 && settings?.enabled && (
        <div className="empty">
          No faces grouped yet. Detection runs after frames are sampled and
          embedded, so this fills in as the library processes.
        </div>
      )}

      {named && named.length > 0 && (
        <>
          <div className="sectionhead">
            <h2>Named</h2>
            <span className="faint mono">{count(named.length, "person", "people")}</span>
          </div>
          <div className="grid">
            {named.map((person) => (
              <Link className="tile" key={person.id} href={`/people/${person.id}`}>
                <div className="tile-frame">
                  {person.cover ? (
                    <FaceCrop face={person.cover} size={220} />
                  ) : (
                    <div className="placeholder">
                      <span>no preview</span>
                    </div>
                  )}
                  {person.pending_count > 0 && (
                    <span className="tile-badge">{person.pending_count} to review</span>
                  )}
                </div>
                <div className="tile-meta">
                  <div className="tile-name">{person.name}</div>
                  <div className="tile-sub">
                    <span>{person.confirmed_count} confirmed</span>
                  </div>
                </div>
              </Link>
            ))}
          </div>
        </>
      )}

      {unnamed && unnamed.length > 0 && (
        <>
          <div className="sectionhead">
            <h2>Who is this?</h2>
            <span className="faint mono">{unnamedText(unnamed.length, unnamedTotal)}</span>
          </div>
          <div className="grid">
            {unnamed.map((person) => (
              <div className="tile" key={person.id}>
                {/* The picture goes where Review goes. It was inert here
                    while a named person's whole tile is a link, so the
                    largest thing on the tile did nothing when clicked. The
                    tile itself cannot be the link: it holds the name field
                    and its buttons. */}
                <Link
                  className="tile-frame"
                  href={`/people/${person.id}`}
                  aria-label={`Review this unnamed person, ${person.pending_count} ${
                    person.pending_count === 1 ? "face" : "faces"
                  }`}
                  title="Review these faces"
                >
                  {person.cover ? (
                    <FaceCrop face={person.cover} size={220} />
                  ) : (
                    <div className="placeholder">
                      <span>no preview</span>
                    </div>
                  )}
                  <span className="tile-badge">{count(person.pending_count, "face")}</span>
                </Link>
                <div className="tile-meta">
                  {naming === person.id ? (
                    <div style={{ display: "grid", gap: 6 }}>
                      <input
                        className="input"
                        autoFocus
                        placeholder="Their name"
                        value={draft}
                        onChange={(e) => setDraft(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") saveName(person.id);
                          if (e.key === "Escape") setNaming(null);
                        }}
                      />
                      <div style={{ display: "flex", gap: 6 }}>
                        <button
                          className="btn btn-primary"
                          style={{ padding: "5px 12px" }}
                          disabled={busy || !draft.trim()}
                          onClick={() => saveName(person.id)}
                        >
                          Save
                        </button>
                        <button
                          className="btn"
                          style={{ padding: "5px 12px" }}
                          onClick={() => setNaming(null)}
                        >
                          Cancel
                        </button>
                      </div>
                    </div>
                  ) : (
                    <>
                      <div className="tile-name faint">Unnamed person</div>
                      <div style={{ display: "flex", gap: 6, marginTop: 6 }}>
                        <button
                          className="btn"
                          style={{ padding: "5px 12px" }}
                          onClick={() => {
                            setNaming(person.id);
                            setDraft("");
                          }}
                        >
                          Name them
                        </button>
                        <Link
                          className="btn"
                          style={{ padding: "5px 12px" }}
                          href={`/people/${person.id}`}
                        >
                          Review
                        </Link>
                      </div>
                    </>
                  )}
                </div>
              </div>
            ))}
          </div>
          {mayHaveMore(unnamed.length, settings ? settings.unnamed_clusters : null, lastPage) && (
            <button
              className="btn"
              style={{ marginTop: 12 }}
              disabled={loadingMore}
              onClick={showMore}
            >
              {loadingMore ? "Reading…" : `Show the next ${UNNAMED_PAGE} groups`}
            </button>
          )}
        </>
      )}

      {/* Below everyone: the re-check that finds the pairs, then the pairs. */}
      {settings?.enabled && ready && people.length > 0 && <FaceRecheckCard onChanged={load} />}

      {ready && people.length > 1 && <MergeSuggestions refreshKey={version} onChanged={load} />}

      {settings?.enabled && (
        <>
          <div className="sectionhead">
            <h2>Settings</h2>
          </div>
          <div className="card">
            <p className="faint" style={{ marginTop: 0, fontSize: "0.86rem" }}>
              Faces are grouped and named on this machine only. There is no
              pre-trained identity set and no external lookup — every name here
              was typed by you, and no face crop is stored.
            </p>
            <label className="field" data-layout="row">
              <input
                type="checkbox"
                checked={settings.enabled}
                disabled={busy}
                onChange={(e) => toggleEnabled(e.target.checked)}
              />
              <span>
                Detect and group faces
                <span className="faint">
                  {" "}
                  — turning this off stops detection but keeps the names you
                  have given
                </span>
              </span>
            </label>
          </div>
        </>
      )}
    </Shell>
  );
}
