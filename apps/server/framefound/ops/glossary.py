"""A library's glossary: add found names to it, and put existing transcripts right.

    python -m framefound.ops.glossary --library GELCO                       # report
    python -m framefound.ops.glossary --library GELCO --seed --apply        # save names, fix
    python -m framefound.ops.glossary --library GELCO --seed --folders-under Courses

On a Mac install the same tool runs as `framefound ops glossary …`. The
library page in the web app does the same from its Glossary section.

Speech recognition spells a name it has never seen the way it sounds. A
library's glossary (media/glossary.py) lists the right spellings and the
wrong ones each has been heard as. New transcripts are made with it; this
tool is for the ones made before a name was added.

Without `--seed` it reports what the glossary as saved would change in the
library's existing transcripts. With `--seed` it first adds names it can
find: the list kept for the library (media/glossary_seed.py), the names on
its lower-third graphics (`Graphics/LT_*.png`), and with `--folders-under`
the folders directly inside that folder (a course or job each). Names
already in the glossary are left as they are.

Nothing changes without `--apply`. With it, the added names are saved and
the mis-hearings are replaced, one file at a time; what the recogniser
wrote is kept beside each changed line. Transcripts imported from a
subtitle file are not touched. One audit row records the totals.
"""

import argparse
import asyncio
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.models import Asset, AuditLog, Library
from framefound.media import glossary, glossary_seed, transcript_fixes


async def suggestions(
    db: AsyncSession, library: Library, folders_under: str | None = None
) -> list[glossary.Entry]:
    """Names found for this library that could go in its glossary."""
    found = list(glossary_seed.kept(library.name))
    graphics = (
        await db.execute(
            select(Asset.relative_path).where(
                Asset.library_id == library.id, Asset.relative_path.ilike("%graphics/LT%.png")
            )
        )
    ).scalars()
    found += [glossary.Entry(name) for name in glossary_seed.lower_third_names(graphics)]
    if folders_under is not None:
        paths = (
            await db.execute(select(Asset.relative_path).where(Asset.library_id == library.id))
        ).scalars()
        found += [glossary.Entry(name) for name in glossary_seed.folder_names(paths, folders_under)]
    return found


def describe(library: Library, added: list[glossary.Entry], report: transcript_fixes.Report) -> str:
    lines = [f"Library: {library.name}"]
    if added:
        lines.append(f"\nNames to add to the glossary ({len(added)}):")
        lines += [f"  {line}" for line in glossary.as_lines(added).splitlines()]
    if not report.segments:
        lines.append("\nNo existing transcript has a spelling the glossary would change.")
        return "\n".join(lines)
    verb = "Changed" if report.applied else "Would change"
    lines.append(f"\n{verb} {report.segments} line(s) in {report.files} file(s):")
    for pair, count in sorted(report.counts.items(), key=lambda item: (-item[1], item[0])):
        lines.append(f"  {count:>5} × {pair}")
    lines.append("\nFor example:")
    for example in report.examples:
        lines.append(f"  - {example.before}")
        lines.append(f"  + {example.after}")
    return "\n".join(lines)


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m framefound.ops.glossary")
    parser.add_argument("--library", required=True, help="The library (by name)")
    parser.add_argument(
        "--seed", action="store_true", help="Add the names found for this library first"
    )
    parser.add_argument(
        "--folders-under",
        metavar="FOLDER",
        help="With --seed: also add the name of each folder directly inside this one "
        "(relative to the library's root; '.' for the root)",
    )
    parser.add_argument("--folder", help="Only transcripts of files under this folder")
    parser.add_argument("--apply", action="store_true", help="Make the changes (default: report)")
    args = parser.parse_args(argv)
    if args.folders_under is not None and not args.seed:
        raise SystemExit("--folders-under adds names, so it needs --seed")

    engine = create_async_engine(get_settings().db_url)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            library = (
                await db.execute(select(Library).where(Library.name == args.library))
            ).scalar_one_or_none()
            if library is None:
                raise SystemExit(f"No library called {args.library!r}")
            added: list[glossary.Entry] = []
            if args.seed:
                under = None if args.folders_under is None else args.folders_under.strip(".")
                found = await suggestions(db, library, under)
                whole, added = glossary_seed.merged(glossary.entries(library.glossary), found)
                try:
                    whole = glossary.checked(whole)
                except glossary.BadGlossary as err:
                    raise SystemExit(f"The names found cannot all be added: {err}") from err
                # The report below is of the glossary as it would be. Without
                # --apply this is never committed.
                library.glossary = [entry.stored() for entry in whole]
                if args.apply and added:
                    await db.commit()
            report = await transcript_fixes.apply_glossary(
                db, library, apply=args.apply, folder=args.folder
            )
            print(describe(library, added, report))
            if not args.apply:
                await db.rollback()
                if added or report.segments:
                    print("\nDry run: nothing changed. Re-run with --apply to make these changes.")
                return 0
            if added or report.segments:
                db.add(
                    AuditLog(
                        event="glossary.applied",
                        detail={
                            "library": library.name,
                            "names_added": len(added),
                            "lines_changed": report.segments,
                            "files_changed": report.files,
                        },
                    )
                )
                await db.commit()
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
