"""Re-check the faces already in the catalogue against what has been learned.

    python -m framefound.ops.recheck_faces            # report
    python -m framefound.ops.recheck_faces --apply    # do it

On a Mac install the same tool runs as `framefound ops recheck_faces …`.

The same pass as **Re-check faces** on the People page (ai/face_recheck.py),
for when a terminal is nearer than a browser. Without `--apply` it only
reads and says what a pass would change. With it, faces at or above a named
person's own bar join them as unreviewed guesses, weaker matches become
suggestions, loose faces join the unnamed groups that exist before new ones
are made, and faces under 40 pixels are set aside. Nothing is confirmed and
nothing is deleted.

It runs here, in this process, not on the worker: it does not wait behind
new footage. It refuses while a pass from the page or the night is under
way. The run is recorded like any other, so the People page shows its
report and counts what was accepted and refused of its guesses.
"""

import argparse
import asyncio
import sys
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from framefound.ai import face_recheck
from framefound.config import get_settings
from framefound.db.models import FaceRecheckRun
from framefound.media.maps_store import load_face_config


def describe(report: dict[str, Any], *, applied: bool) -> str:
    would = "" if applied else "would "
    lines = [f"Faces that are nobody yet: {report['considered']}"]
    lines.append(
        f"  {would}join a named person as an unreviewed guess: {report['joins']}"
        if not applied
        else f"  joined a named person as an unreviewed guess: {report['joins']}"
    )
    lines.append(f"  {would}be offered as a suggestion: {report['suggestions']}")
    lines.append(
        f"  {would}join an unnamed group that is already there: "
        f"{report['faces_into_groups']} (into {report['groups_grown']} groups)"
    )
    lines.append(
        f"  {would}go into new unnamed groups: "
        f"{report['faces_into_new_groups']} (in {report['new_groups']} groups)"
    )
    lines.append(f"  under 40 pixels, {would}be set aside: {report['small']}")
    if report["unmeasured"]:
        lines.append(
            f"  not measured (the frame's picture could not be read): {report['unmeasured']}"
        )
    for person in report["people"]:
        lines.append(
            f"    {person['name']}: {person['joins']} to join, {person['suggestions']} suggested"
        )
    if report["people_more"]:
        lines.append(f"    and {report['people_more']} more")
    return "\n".join(lines)


def describe_measures(before: dict[str, Any], after: dict[str, Any] | None) -> str:
    rows = (
        ("Faces with a name", "faces_with_a_name"),
        ("Unnamed groups", "unnamed_groups"),
        ("Loose faces", "loose_faces"),
        ("Suggestions waiting", "suggestions_waiting"),
        ("Small faces set aside", "small_set_aside"),
    )
    lines = []
    for label, key in rows:
        now = f" -> {after[key]}" if after is not None else ""
        lines.append(f"  {label}: {before[key]}{now}")
    return "\n".join(lines)


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m framefound.ops.recheck_faces")
    parser.add_argument("--apply", action="store_true", help="Do it (default: report)")
    args = parser.parse_args(argv)

    settings = get_settings()
    engine = create_async_engine(settings.db_url)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            if not (await load_face_config(db)).active:
                print("Face recognition is off, so there is nothing to re-check.")
                return 1
            now = datetime.now(UTC)
            if await face_recheck.active_run(db, now) is not None:
                print("A re-check is already under way. Try again when it has finished.")
                return 1
            run = FaceRecheckRun(
                trigger="ops", state="queued", apply_requested=args.apply, updated_at=now
            )
            db.add(run)
            await db.commit()
            run_id: uuid.UUID = run.id

        await face_recheck.run(factory, settings.data_dir, run_id=run_id, trigger="ops")

        async with factory() as db:
            done = await db.get(FaceRecheckRun, run_id)
            if done is None or done.report is None or done.before is None:
                print("The re-check did not finish.", file=sys.stderr)
                return 1
            print(describe(done.report, applied=args.apply))
            print()
            print(describe_measures(done.before, done.after))
            if args.apply:
                print("\nDone. The guesses wait in each person's review queue.")
            else:
                # A report from here asks nobody for an answer on the page.
                done.state = "done"
                await db.commit()
                print("\nNothing was changed. To do it, run again with --apply.")
    finally:
        await engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
