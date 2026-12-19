"use client";

// The sort plan: where each file waiting in a library's hot folders
// belongs, from where files like it already are.
//
// A report. Nothing is moved from here: FrameFound does not change
// originals. Somebody moves the files on the share, and the catalogue
// follows them.

import { useState } from "react";

import { api, sortPlanCsvUrl, type Library, type SortPlan } from "@/lib/api";
import { saveProblem } from "@/lib/librarySettings";
import { groupTitle, groups, marks, namesText, sortSummary, unplaced } from "@/lib/sortPlan";

export default function LibrarySortPlan({ library }: { library: Library }) {
  const [plan, setPlan] = useState<SortPlan | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");

  async function load(again = false) {
    if (busy || (plan && !again)) return;
    setBusy(true);
    setProblem("");
    try {
      setPlan(await api.sortPlan(library.id));
    } catch (err) {
      setProblem(saveProblem(err, "The plan could not be worked out."));
    } finally {
      setBusy(false);
    }
  }

  const none = plan ? unplaced(plan) : [];

  return (
    <details className="libsettings" onToggle={(event) => event.currentTarget.open && load()}>
      <summary className="faint">{sortSummary(plan)}</summary>

      <p className="faint" style={{ margin: "8px 0", fontSize: "0.86rem" }}>
        Where each waiting file belongs, going by where files shot at the same course or
        place already are, or failing that by the same camera on the same day. Nothing is
        moved from here. Move the files on the share and the catalogue follows them.
      </p>

      {plan && plan.waiting > 0 && (
        <>
          <ul style={{ listStyle: "none", padding: 0, margin: "0 0 8px" }}>
            {groups(plan).map((group) => (
              <li key={group.to_folder} style={{ padding: "4px 0" }}>
                <div>
                  <strong>{groupTitle(group)}</strong>
                  {marks(group) && <span className="faint"> ({marks(group)})</span>}
                </div>
                <div className="faint mono" style={{ fontSize: "0.82rem" }}>
                  {namesText(group.moves)}
                </div>
                <div className="faint" style={{ fontSize: "0.86rem" }}>
                  {group.why}
                </div>
              </li>
            ))}
          </ul>
          {none.length > 0 && (
            <p className="faint" style={{ margin: "0 0 8px", fontSize: "0.86rem" }}>
              No suggestion for {none.length === 1 ? "1 file" : `${none.length} files`}:{" "}
              <span className="mono">{namesText(none, 6)}</span>. {none[0]?.why}
            </p>
          )}
        </>
      )}

      <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
        <button type="button" className="btn" disabled={busy} onClick={() => load(true)}>
          Work it out again
        </button>
        {plan && plan.waiting > 0 && (
          <a href={sortPlanCsvUrl(library.id)} download>
            Download as a sheet
          </a>
        )}
      </div>
      {problem && (
        <p role="alert" style={{ margin: "8px 0 0", color: "var(--ember)" }}>
          {problem}
        </p>
      )}
    </details>
  );
}
