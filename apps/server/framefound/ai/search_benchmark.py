"""Compare search models on this catalogue.

Visual search rests on one model that puts pictures and words in the same
space. Which model does that best on barns, auction lots and drone footage
is not something its published scores say, so it is measured here, on the
owner's own pictures and the owner's own words (ADR-0028):

- **The pictures** are a fixed sample of the catalogue, up to a thousand
  files, one frame each: every file that carries an approved tag first, the
  rest filled in a fixed order.
- **The questions** are the approved tags (the tag's name is the search;
  the files that carry it are the right answers) and, apart, the Looker's
  captions (the caption is the search; its own file is the right answer).
- **The score** is how many of the right answers come back in the first
  ten and the first twenty. Tags that began as a suggestion are counted
  apart from tags somebody typed, because a suggestion from the present
  model is a question the present model already answered.
- **The cost** is the time to prepare a thousand pictures, the memory held
  and the size the whole catalogue's index would be.

Nothing is written to the catalogue: no vector is stored and search goes on
using the model it used. Filling a second index and switching to it is a
later step.
"""

import asyncio
import concurrent.futures
import contextlib
import statistics
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.ai import embeddings
from framefound.ai.speech_sample import _peak_rss_gb
from framefound.config import Settings
from framefound.db.models import Asset, AssetTag, Frame, LocalModel, Tag
from framefound.local_models import availability, library, registry, runtimes, schedule
from framefound.local_models.kinds import OnnxSearch, RuntimeKind, kinds
from framefound.local_models.settings_store import LocalModelsConfig, load_config

# How many pictures are compared on, and how many questions are asked.
SAMPLE = 1000
MAX_TAG_QUERIES = 60
MAX_CAPTION_QUERIES = 40
# A tag on fewer files than this in the sample says too little to count.
MIN_TAGGED = 3
DEPTHS = (10, 20)
# Sources of a tag link that somebody decided is right.
APPROVED = ("manual", "confirmed")

KIND = "search_compare"
SUBJECT = "search"
NO_PICTURES = (
    "There are no pictures to compare on yet: no file in the catalogue has a frame "
    "prepared for search."
)
NO_QUESTIONS = (
    "There is nothing to ask yet. The comparison searches for your approved tags and the "
    f"Looker's captions: approve a tag on at least {MIN_TAGGED} files, or let the Looker "
    "caption some, then compare."
)
NOT_A_SEARCH_MODEL = "That model is not a search model."
MODEL_GONE = "That model is no longer installed."


class CompareFailed(RuntimeError):
    """The comparison could not be made; the message is for the page."""


@dataclass(frozen=True)
class Picture:
    asset_id: uuid.UUID
    filename: str
    path: Path


@dataclass(frozen=True)
class Question:
    text: str
    kind: str  # "tag" | "caption"
    # A tag every file of which somebody typed; never true of a caption.
    typed: bool
    right: frozenset[uuid.UUID]


@dataclass(frozen=True)
class Material:
    pictures: tuple[Picture, ...]
    questions: tuple[Question, ...]
    # Every frame in the catalogue that has a vector now: what an index holds.
    indexed_frames: int


@dataclass(frozen=True)
class Entrant:
    name: str
    # None: the model search uses now, fetched by name as it always was.
    model_id: uuid.UUID | None = None
    folder: Path | None = None
    memory_gb: float | None = None
    left_out: str | None = None

    def provider(self, settings: Settings) -> Any:
        if self.folder is None:
            return embeddings.ClipOnnxProvider(threads=settings.whisper_threads)
        return embeddings.OnnxSearchProvider(
            self.folder, self.name, threads=settings.whisper_threads
        )


def _middle(frames: Sequence[tuple[int, str]]) -> str:
    """Of a file's frames in time order, the one in the middle."""
    return frames[len(frames) // 2][1]


async def material(db: AsyncSession, settings: Settings) -> Material:
    """The pictures and the questions, the same on every run until the
    catalogue changes."""
    links = (
        await db.execute(
            select(AssetTag.asset_id, Tag.name, AssetTag.source, AssetTag.origin)
            .join(Tag, Tag.id == AssetTag.tag_id)
            .where(AssetTag.source.in_(APPROVED))
            .order_by(Tag.name, AssetTag.asset_id)
        )
    ).all()
    has_frame = select(Frame.asset_id).distinct()
    tagged = list(dict.fromkeys(asset_id for asset_id, _name, _source, _origin in links))
    chosen: list[uuid.UUID] = []
    if tagged:
        with_frame = set(
            (
                await db.scalars(
                    select(Asset.id).where(Asset.id.in_(tagged), Asset.id.in_(has_frame))
                )
            ).all()
        )
        chosen = sorted((one for one in tagged if one in with_frame), key=str)[:SAMPLE]
    if len(chosen) < SAMPLE:
        rest = (
            await db.scalars(
                select(Asset.id)
                .where(Asset.id.in_(has_frame), Asset.id.not_in(chosen))
                .order_by(Asset.id)
                .limit(SAMPLE - len(chosen))
            )
        ).all()
        chosen.extend(rest)
    if not chosen:
        raise CompareFailed(NO_PICTURES)

    rows = (
        await db.execute(
            select(Frame.asset_id, Frame.ts_ms, Frame.relative_path)
            .where(Frame.asset_id.in_(chosen))
            .order_by(Frame.asset_id, Frame.ts_ms)
        )
    ).all()
    by_asset: dict[uuid.UUID, list[tuple[int, str]]] = {}
    for asset_id, ts_ms, relative in rows:
        by_asset.setdefault(asset_id, []).append((ts_ms, relative))
    described = {
        asset_id: (filename, caption)
        for asset_id, filename, caption in (
            await db.execute(
                select(Asset.id, Asset.filename, Asset.look_caption).where(Asset.id.in_(chosen))
            )
        ).all()
    }

    def on_disk() -> list[Picture]:
        found = []
        for asset_id in chosen:
            frames = by_asset.get(asset_id)
            if not frames or asset_id not in described:
                continue
            path = settings.data_dir / _middle(frames)
            if path.is_file():
                found.append(Picture(asset_id, described[asset_id][0], path))
        return found

    pictures = await asyncio.to_thread(on_disk)
    if not pictures:
        raise CompareFailed(NO_PICTURES)
    present = {picture.asset_id for picture in pictures}

    by_tag: dict[str, list[tuple[uuid.UUID, bool]]] = {}
    for asset_id, name, source, origin in links:
        if asset_id in present:
            by_tag.setdefault(name, []).append((asset_id, source == "manual" and origin is None))
    tags = [
        Question(
            text=name,
            kind="tag",
            typed=all(typed for _asset, typed in files),
            right=frozenset(asset for asset, _typed in files),
        )
        for name, files in by_tag.items()
        if len(files) >= MIN_TAGGED
    ]
    tags.sort(key=lambda one: (-len(one.right), one.text))
    captions = [
        Question(text=caption.strip(), kind="caption", typed=False, right=frozenset({asset_id}))
        for asset_id in sorted(present, key=str)
        if (caption := described[asset_id][1]) and caption.strip()
    ][:MAX_CAPTION_QUERIES]
    questions = (*tags[:MAX_TAG_QUERIES], *captions)
    if not questions:
        raise CompareFailed(NO_QUESTIONS)
    indexed = await db.scalar(
        select(func.count()).select_from(Frame).where(Frame.embedding.is_not(None))
    )
    return Material(tuple(pictures), questions, int(indexed or 0))


async def _installed(
    db: AsyncSession,
    model: LocalModel,
    config: LocalModelsConfig,
    settings: Settings,
    kind: RuntimeKind,
) -> Path | str:
    """Where an installed search model's files are, or why it cannot run."""
    verdict = registry.judged(model, config.lists())
    if not verdict.allowed:
        return f"It is no longer approved: {verdict.reason}"

    def on_disk() -> Path | str:
        try:
            found = runtimes.current_dir(runtimes.root(settings), kind.name)
        except (runtimes.RuntimeProblem, OSError, ValueError) as err:
            return str(err)
        if found is None:
            return f"{kind.label} is not installed yet. Install it under Software."
        try:
            return library.serving_dir(
                registry.snapshot(model), need_local=False, settings=settings
            )
        except (library.LibraryProblem, ValueError) as err:
            return str(err)

    return await asyncio.to_thread(on_disk)


async def entrants(
    db: AsyncSession,
    settings: Settings,
    *,
    now: datetime,
    known: Mapping[str, RuntimeKind] | None = None,
) -> list[Entrant]:
    """The model search uses now, then every installed search model. One
    that cannot run now is listed with the reason, not dropped."""
    found = [Entrant(embeddings.ClipOnnxProvider().model_name)]
    if availability(settings).mode != "ready":
        return found
    known = kinds(settings) if known is None else known
    kind = known.get(OnnxSearch.name)
    if kind is None:
        return found
    config = await load_config(db)
    models: Sequence[LocalModel] = (
        await db.scalars(
            select(LocalModel)
            .where(LocalModel.runtime == OnnxSearch.name, LocalModel.state == registry.INSTALLED)
            .order_by(LocalModel.repo_id, LocalModel.revision)
        )
    ).all()
    for model in models:
        name = f"{model.repo_id}@{model.revision[:7]}"
        memory = registry.memory_gb(model)
        where = await _installed(db, model, config, settings, kind)
        if isinstance(where, str):
            found.append(Entrant(name, model.id, left_out=where))
            continue
        # It shares the Mac's memory with the Looker and the Editor, so it
        # is held to the budget in force like any other model.
        fits = schedule.decide(memory, now, config.budgets(), paused=config.paused)
        if not fits.run:
            found.append(Entrant(name, model.id, left_out=fits.message))
            continue
        found.append(Entrant(name, model.id, folder=where, memory_gb=memory))
    return found


async def no_longer(db: AsyncSession, entrant: Entrant, *, now: datetime) -> str | None:
    """Why an entrant may not run any more (the window ended, local AI was
    paused), asked before each model is loaded; None while it may."""
    if entrant.model_id is None or entrant.memory_gb is None:
        return None
    config = await load_config(db)
    fits = schedule.decide(entrant.memory_gb, now, config.budgets(), paused=config.paused)
    return None if fits.run else fits.message


def recall(ranked: Sequence[uuid.UUID], right: frozenset[uuid.UUID], depth: int) -> float:
    """Of the right answers that could be in the first `depth`, the share
    that are."""
    possible = min(depth, len(right))
    if possible == 0:
        return 0.0
    return sum(1 for asset_id in ranked[:depth] if asset_id in right) / possible


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def score(
    pictures: Sequence[Picture],
    vectors: Any,
    questions: Sequence[Question],
    asked: Any,
) -> dict[str, Any]:
    """Every question searched against every picture: the share of right
    answers in the first ten and twenty, for typed tags, other tags and
    captions apart."""
    import numpy as np

    order = np.argsort(-(np.asarray(asked) @ np.asarray(vectors).T), axis=1)
    ids = [picture.asset_id for picture in pictures]
    groups: dict[str, dict[int, list[float]]] = {
        name: {depth: [] for depth in DEPTHS} for name in ("typed_tags", "other_tags", "captions")
    }
    for row, question in enumerate(questions):
        ranked = [ids[index] for index in order[row][: max(DEPTHS)]]
        group = (
            "captions"
            if question.kind == "caption"
            else "typed_tags"
            if question.typed
            else "other_tags"
        )
        for depth in DEPTHS:
            groups[group][depth].append(recall(ranked, question.right, depth))
    return {
        name: {
            "questions": len(found[DEPTHS[0]]),
            **{f"in_first_{depth}": _mean(found[depth]) for depth in DEPTHS},
        }
        for name, found in groups.items()
    }


class _Halted(Exception):
    """The comparison was stopped while a model was being measured."""


def _measure(
    entrant: Entrant, found: Material, settings: Settings, tick: Callable[[int | None], None]
) -> dict[str, Any]:
    """One model on every picture and every question. Runs in a thread.
    `tick` is called before each picture (with its place) and each question
    (with None); it raises `_Halted` when the comparison has been stopped."""
    import numpy as np

    provider = entrant.provider(settings)
    before = _peak_rss_gb()
    try:
        # Every model is loaded before the clock for pictures starts, the
        # one search uses now included: loading is not part of its speed.
        began = time.perf_counter()
        if hasattr(provider, "load"):
            provider.load()
        loaded = time.perf_counter() - began if hasattr(provider, "load") else None
        vectors = []
        kept: list[Picture] = []
        began = time.perf_counter()
        for index, picture in enumerate(found.pictures):
            tick(index)
            try:
                vectors.append(provider.embed_image(picture.path).vector)
                kept.append(picture)
            except embeddings.EmbeddingUnavailable as err:
                if not kept and index >= 2:
                    raise CompareFailed(str(err)) from None
        picture_seconds = time.perf_counter() - began
        if not kept:
            raise CompareFailed("It could not read any of the pictures.")
        asked = []
        each: list[float] = []
        for question in found.questions:
            tick(None)
            began = time.perf_counter()
            asked.append(provider.embed_text(question.text).vector)
            each.append(time.perf_counter() - began)
    except embeddings.EmbeddingUnavailable as err:
        raise CompareFailed(str(err)) from None
    finally:
        if hasattr(provider, "release"):
            provider.release()
    after = _peak_rss_gb()
    size = len(vectors[0])
    if len(asked[0]) != size:
        raise CompareFailed(
            "Its pictures and its words come out as vectors of different lengths, so they "
            "cannot be compared."
        )
    return {
        "name": entrant.name,
        "left_out": None,
        "built_in": entrant.model_id is None,
        "dimensions": size,
        "pictures": len(kept),
        "picture_seconds": picture_seconds,
        "per_thousand_seconds": picture_seconds / len(kept) * 1000,
        "search_seconds": statistics.median(each),
        "load_seconds": loaded,
        # The whole worker's peak, and only when this model raised it: a
        # model smaller than what ran before it leaves no mark.
        "memory_gb": after if after is not None and before is not None and after > before else None,
        "index_bytes": found.indexed_frames * size * 4,
        "found": score(kept, np.asarray(vectors, dtype="float32"), found.questions, asked),
    }


async def run(
    found: Material,
    who: Sequence[Entrant],
    settings: Settings,
    *,
    said: Callable[[int, int, str], Coroutine[Any, Any, None]] | None = None,
    stopped: Callable[[Entrant], Awaitable[str | None]] | None = None,
) -> dict[str, Any]:
    """Every model on the same pictures and questions, one at a time; the
    job's result. A model that fails is recorded as left out with what it
    said, and the others go on."""
    running = [one for one in who if one.left_out is None]
    total = len(running) * len(found.pictures)
    loop = asyncio.get_running_loop()
    rows: list[dict[str, Any]] = []
    done = 0
    for one in who:
        if one.left_out is not None:
            rows.append({"name": one.name, "left_out": one.left_out})
            continue
        why = None if stopped is None else await stopped(one)
        if why is not None:
            rows.append({"name": one.name, "left_out": why})
            done += len(found.pictures)
            continue
        base = done

        # Saying how far it is is also how a cancel is heard: `said` raises
        # then, in the loop. The thread is told through `halt`, and stops
        # before its next picture; what `said` raised is raised here.
        halt = threading.Event()
        raised: list[BaseException] = []

        def heard(
            told: concurrent.futures.Future[None],
            halt: threading.Event = halt,
            raised: list[BaseException] = raised,
        ) -> None:
            if told.cancelled():
                return
            err = told.exception()
            if err is not None:
                raised.append(err)
                halt.set()

        def tick(
            index: int | None,
            base: int = base,
            name: str = one.name,
            halt: threading.Event = halt,
            heard: Callable[[Any], None] = heard,
        ) -> None:
            if halt.is_set():
                raise _Halted
            if said is not None and index is not None and index % 25 == 0:
                asyncio.run_coroutine_threadsafe(
                    said(base + index, total, f"{name}: picture {index + 1}"), loop
                ).add_done_callback(heard)

        work = asyncio.ensure_future(asyncio.to_thread(_measure, one, found, settings, tick))
        try:
            rows.append(await asyncio.shield(work))
        except CompareFailed as err:
            rows.append({"name": one.name, "left_out": str(err)})
        except _Halted:
            raise raised[0] from None
        except asyncio.CancelledError:
            # Stopped from outside: the thread cannot be interrupted, so it
            # is told, and waited for, before the lane is given up.
            halt.set()
            with contextlib.suppress(BaseException):
                await work
            raise
        done += len(found.pictures)
    tags = [one for one in found.questions if one.kind == "tag"]
    return {
        "kind": "search_compare",
        "pictures": len(found.pictures),
        "typed_tags": sum(1 for one in tags if one.typed),
        "other_tags": sum(1 for one in tags if not one.typed),
        "captions": sum(1 for one in found.questions if one.kind == "caption"),
        "indexed_frames": found.indexed_frames,
        "models": rows,
    }


TRY_WORDS = "a photograph taken outdoors"
NO_PICTURE = "There is no picture to try it on yet: no file has a frame prepared for search."


def _try(entrant: Entrant, picture: Path, settings: Settings) -> dict[str, Any]:
    provider = entrant.provider(settings)
    before = _peak_rss_gb()
    try:
        began = time.perf_counter()
        provider.load()
        loaded = time.perf_counter() - began
        began = time.perf_counter()
        seen = provider.embed_image(picture).vector
        said = provider.embed_text(TRY_WORDS).vector
        seconds = time.perf_counter() - began
    except embeddings.EmbeddingUnavailable as err:
        raise CompareFailed(str(err)) from None
    finally:
        provider.release()
    after = _peak_rss_gb()
    if len(seen) != len(said):
        raise CompareFailed(
            "Its pictures and its words come out as vectors of different lengths, so they "
            "cannot be compared."
        )
    return {
        "dimensions": len(seen),
        "seconds": seconds,
        "load_seconds": loaded,
        "memory_gb": after if after is not None and before is not None and after > before else None,
    }


async def try_one(db: AsyncSession, settings: Settings, entrant: Entrant) -> dict[str, Any]:
    """A search model's Test: it prepares the newest picture in the
    catalogue and one sentence, and the time and memory are reported.
    Nothing is saved."""
    if entrant.left_out is not None or entrant.folder is None:
        raise CompareFailed(entrant.left_out or MODEL_GONE)
    rows = (
        await db.execute(
            select(Frame.asset_id, Frame.relative_path, Asset.filename, Asset.media_type)
            .join(Asset, Asset.id == Frame.asset_id)
            .order_by(Frame.created_at.desc(), Frame.id)
            .limit(20)
        )
    ).all()

    def newest() -> tuple[Any, ...] | None:
        return next((row for row in rows if (settings.data_dir / row[1]).is_file()), None)

    row = await asyncio.to_thread(newest)
    if row is None:
        raise CompareFailed(NO_PICTURE)
    asset_id, relative, filename, media_type = row
    measured = await asyncio.to_thread(_try, entrant, settings.data_dir / relative, settings)
    return {
        "kind": "search",
        "sample": {
            "asset_id": str(asset_id),
            "media_type": media_type,
            "filename": filename,
            "label": "The newest picture prepared for search",
        },
        "answer": None,
        "raw": (
            f"It turned the picture and the words \u201c{TRY_WORDS}\u201d into "
            f"{measured['dimensions']} numbers each."
        ),
        "structured_ok": True,
        "seconds": measured["seconds"],
        "load_seconds": measured["load_seconds"],
        "memory_gb": measured["memory_gb"],
        "memory_source": "process" if measured["memory_gb"] is not None else None,
        "attempts": 1,
        "finish_reason": "stop",
    }
