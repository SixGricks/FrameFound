// "Re-check faces" on the People page, in words. The report is the server's
// count of what a pass would change; nothing here decides anything.

import type { FaceMeasures, FaceRecheck, FaceRecheckReport, FaceRecheckRun } from "./api";

function many(count: number, one: string, more: string): string {
  return count === 1 ? `1 ${one}` : `${count.toLocaleString("en-US")} ${more}`;
}

export function facesText(count: number): string {
  return many(count, "face", "faces");
}

/** Is a pass waiting its turn or under way? */
export function recheckActive(run: FaceRecheckRun | null | undefined): boolean {
  return !!run && (run.state === "queued" || run.state === "reporting" || run.state === "applying");
}

/** Does a report wait for the operator's answer? */
export function recheckWaitsForAnswer(run: FaceRecheckRun | null | undefined): boolean {
  return !!run && run.state === "reported" && !!run.report;
}

/** Would the pass in this report change anything at all? */
export function reportChangesAnything(report: FaceRecheckReport): boolean {
  return (
    report.joins +
      report.suggestions +
      report.faces_into_groups +
      report.faces_into_new_groups +
      (report.let_go ?? 0) +
      (report.stranded ?? 0) +
      (report.takes_confirmed_doubles ? (report.confirmed_doubles ?? 0) : 0) +
      (report.sets_small_aside ? report.small : 0) >
    0
  );
}

/** One line for each thing a pass would do ("would") or did ("did"). */
export function reportLines(report: FaceRecheckReport, tense: "would" | "did"): string[] {
  const would = tense === "would";
  const lines: string[] = [];
  // What is taken back comes first: it is done first, and the lines after
  // it say where those faces went.
  const doubles = report.doubles ?? 0;
  if (doubles > 0) {
    lines.push(
      `${facesText(doubles)} ${would ? "would be" : "were"} taken back from a person or group that already has a face in the same picture. One person is in a picture once.`,
    );
  }
  const confirmedDoubles = report.confirmed_doubles ?? 0;
  if (confirmedDoubles > 0) {
    lines.push(
      report.takes_confirmed_doubles
        ? `${facesText(confirmedDoubles)} confirmed for somebody who is already in the same picture ${
            would ? "would go" : "went"
          } back to that person as ${
            confirmedDoubles === 1 ? "a suggestion" : "suggestions"
          }. Say yes there if it is them too, in a mirror for instance.`
        : `${facesText(confirmedDoubles)} confirmed for somebody who is already in the same picture ${
            would ? "would be" : "were"
          } left. Press Re-check faces to have them asked about again.`,
    );
  }
  const groupsSplit = report.groups_split ?? 0;
  if (groupsSplit > 0) {
    lines.push(
      `${many(groupsSplit, "unnamed group", "unnamed groups")} held more than one person: ${facesText(
        report.split_off ?? 0,
      )} ${would ? "would be" : "were"} taken out and grouped by who they are.`,
    );
  }
  const notBorn = report.not_born ?? 0;
  if (notBorn > 0) {
    lines.push(
      `${facesText(notBorn)} ${would ? "would be" : "were"} taken back from people who were not born yet, or were a very different age, when the picture was taken.`,
    );
  }
  const unlike = report.unlike ?? 0;
  if (unlike > 0) {
    lines.push(
      `${many(unlike, "unreviewed guess", "unreviewed guesses")} that no longer ${
        unlike === 1 ? "looks" : "look"
      } like the person ${would ? "would be" : "were"} taken back.`,
    );
  }
  const stranded = report.stranded ?? 0;
  if (stranded > 0) {
    lines.push(
      `${facesText(stranded)} you refused for an unnamed group ${
        would ? "would be" : "were"
      } let out of it, to be grouped as whoever they are.`,
    );
  }
  if (report.joins > 0) {
    lines.push(
      `${facesText(report.joins)} ${would ? "would join" : "joined"} a named person as ${
        report.joins === 1 ? "an unreviewed guess" : "unreviewed guesses"
      }, to confirm or refuse on that person's page.`,
    );
  }
  if (report.suggestions > 0) {
    lines.push(
      `${facesText(report.suggestions)} ${would ? "would be" : "were"} offered as ${
        report.suggestions === 1 ? "a suggestion" : "suggestions"
      }. A suggestion does not move the face.`,
    );
  }
  if (report.faces_into_groups > 0) {
    lines.push(
      `${facesText(report.faces_into_groups)} ${would ? "would join" : "joined"} ${many(
        report.groups_grown,
        "unnamed group that is already there",
        "unnamed groups that are already there",
      )}.`,
    );
  }
  if (report.new_groups > 0) {
    lines.push(
      `${many(report.new_groups, "new unnamed group", "new unnamed groups")} ${
        would ? "would be made" : report.new_groups === 1 ? "was made" : "were made"
      } from ${facesText(report.faces_into_new_groups)}.`,
    );
  }
  if (report.small > 0) {
    lines.push(
      report.sets_small_aside
        ? `${facesText(report.small)} under 40 pixels ${
            would ? "would be" : "were"
          } set aside: kept, but in no group and never matched.`
        : `${facesText(report.small)} under 40 pixels ${
            would ? "would be" : "were"
          } left out of matching. Press Re-check faces to set them aside.`,
    );
  }
  return lines;
}

/** "Stef Grick: 12 to join, 3 suggested", for each person in the report. */
export function peopleLines(report: FaceRecheckReport): string[] {
  const lines = report.people.map((person) => {
    const parts: string[] = [];
    if (person.joins > 0) parts.push(`${person.joins.toLocaleString("en-US")} to join`);
    if (person.suggestions > 0) {
      parts.push(`${person.suggestions.toLocaleString("en-US")} suggested`);
    }
    return `${person.name}: ${parts.join(", ")}`;
  });
  if (report.people_more > 0) {
    lines.push(`and ${many(report.people_more, "more person", "more people")}`);
  }
  return lines;
}

export function shareText(share: number): string {
  return `${Math.round(share * 100)}%`;
}

export interface MeasureRow {
  label: string;
  now: string;
  /** What it was before the last pass that changed anything; "" when unknown. */
  before: string;
}

/** The figures a pass is judged by, with what they were before it. */
export function measureRows(now: FaceMeasures, before: FaceMeasures | null): MeasureRow[] {
  const n = (value: number) => value.toLocaleString("en-US");
  const was = (pick: (m: FaceMeasures) => string) => (before ? pick(before) : "");
  return [
    {
      label: "Faces with a name",
      now: `${shareText(now.named_share)} (${n(now.faces_with_a_name)} of ${n(now.faces)})`,
      before: was((m) => shareText(m.named_share)),
    },
    { label: "Unnamed groups", now: n(now.unnamed_groups), before: was((m) => n(m.unnamed_groups)) },
    { label: "Loose faces", now: n(now.loose_faces), before: was((m) => n(m.loose_faces)) },
    {
      label: "Suggestions waiting",
      now: n(now.suggestions_waiting),
      before: was((m) => n(m.suggestions_waiting)),
    },
    {
      label: "Groups that may be one person",
      now: n(now.merge_suggestions ?? 0),
      before: was((m) => (m.merge_suggestions === undefined ? "" : n(m.merge_suggestions))),
    },
    {
      label: "Small faces set aside",
      now: n(now.small_set_aside),
      before: was((m) => n(m.small_set_aside)),
    },
  ];
}

/** What the operator made of the last pass's guesses: how we know whether it is learning. */
export function lastPassText(last: FaceRecheck["last_pass"]): string {
  if (!last || last.made === 0) return "";
  const answered = last.accepted + last.refused;
  if (answered === 0) {
    return `The last pass made ${many(last.made, "guess", "guesses")}. None has been answered yet.`;
  }
  return `Of the last pass's ${many(last.made, "guess", "guesses")}, you accepted ${last.accepted.toLocaleString(
    "en-US",
  )} and refused ${last.refused.toLocaleString("en-US")}; ${last.waiting.toLocaleString(
    "en-US",
  )} still wait.`;
}

/**
 * The same figure for the newest pass made the other way, so "more than one
 * look per person" can be judged: it stays on only if this share improves.
 */
export function otherPassText(
  last: FaceRecheck["last_pass"],
  other: FaceRecheck["last_pass_other"],
): string {
  if (!last || !other || other.made === 0) return "";
  const share = (pass: NonNullable<FaceRecheck["last_pass"]>) => {
    const answered = pass.accepted + pass.refused;
    return answered === 0 ? null : Math.round((pass.accepted / answered) * 100);
  };
  const way = (pass: NonNullable<FaceRecheck["last_pass"]>) =>
    pass.looks ? "by each person's looks" : "by one reference per person";
  const [mine, theirs] = [share(last), share(other)];
  if (mine === null || theirs === null) {
    return `To compare: the last pass was made ${way(last)}, and an earlier one ${way(other)}. Answer some of each pass's guesses to see which is right more often.`;
  }
  return `Made ${way(last)}, ${mine}% of the answered guesses were right. The last pass made ${way(other)}: ${theirs}%.`;
}

/** What turning looks on would use, said under the checkbox. */
export function looksText(peopleWithLooks: number): string {
  if (peopleWithLooks === 0) {
    return "nobody has more than one look learned yet, so this changes nothing so far";
  }
  return peopleWithLooks === 1
    ? "1 person has more than one look learned"
    : `${peopleWithLooks.toLocaleString("en-US")} people have more than one look learned`;
}

/** What a pass under way is doing. */
export function progressText(run: FaceRecheckRun): string {
  if (run.state === "queued") return "Waiting for the worker to pick it up.";
  const doing = run.phase || (run.state === "applying" ? "Saving" : "Reading faces");
  if (run.total > 0) {
    return `${doing}: ${run.done.toLocaleString("en-US")} of ${run.total.toLocaleString("en-US")}.`;
  }
  return `${doing}.`;
}

/** What started a pass, in the page's words. */
export function triggerText(trigger: string): string {
  if (trigger === "review") return "after your last review session";
  if (trigger === "overnight") return "overnight";
  if (trigger === "ops") return "from the command line";
  return "from this page";
}
