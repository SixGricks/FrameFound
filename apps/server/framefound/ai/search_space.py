"""Which vectors search reads (ADR-0028, the switch).

Search compares a query with frame vectors, and both must come from one
model. Out of the box that is the built-in model and `frames.embedding`.
Once a second index (ai/search_index.py) is complete, the owner can have
search read it instead: the query is then put into words by that index's
model and compared only with that index's vectors. Nothing is mixed.

Only search and "more like this" follow the choice. Tag suggestions, shot
descriptions, rooms, listings and slideshows keep reading the built-in
vectors with the built-in model: their cut-offs were measured on that
model's scores and mean nothing on another's.

The choice is one stored setting (`search_index_id`, "" for the built-in
model), read at every search, so a switch takes effect at the next one in
every process. Whenever the chosen index cannot answer (it was removed, its
model was removed or blocked, it was never finished) search reads the
built-in vectors and says why, rather than finding nothing.

On PostgreSQL an index's vectors are searched through a nearest-neighbour
index of their own, written as an expression (`vector::vector(N)`) over
that index's rows only: the column has no length of its own, because the
length is the model's. The query here is written to match it exactly.
"""

import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any
from typing import cast as typing_cast

import structlog
from sqlalchemy import and_, cast, literal_column, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from framefound.ai import embeddings
from framefound.config import Settings
from framefound.db.models import Frame, FrameVector, LocalModel, SearchIndex
from framefound.local_models.kinds import OnnxSearch, kinds
from framefound.local_models.settings_store import load_config

log = structlog.get_logger()

GONE = "The index search was set to read is not there any more."
NOT_FINISHED = "The index search was set to read is not complete."
MODEL_GONE = "The model of the index search was set to read has been removed."
NO_RUNTIME = "The search model runtime is not installed on this server."


@dataclass(frozen=True)
class Space:
    """One model's vectors: where they are and what makes a query for them."""

    # None: the built-in model and `frames.embedding`.
    index_id: uuid.UUID | None
    name: str
    dimensions: int | None = None
    folder: Path | None = None
    # Why search is reading the built-in vectors although an index was
    # chosen; None when it reads what was chosen.
    problem: str | None = None

    @property
    def built_in(self) -> bool:
        return self.index_id is None


def built_in(problem: str | None = None) -> Space:
    return Space(
        None,
        embeddings.ClipOnnxProvider().model_name,
        embeddings.DIMENSIONS,
        problem=problem,
    )


# Where a model's files are is asked of the disk; a search should not ask
# every time. Kept briefly, so a model removed or blocked stops being read
# within seconds rather than at the next restart.
FOLDER_SECONDS = 20.0
_folders: dict[uuid.UUID, tuple[float, Path | str]] = {}


def forget() -> None:
    """Drop everything remembered here (a switch, a removed index, tests)."""
    _folders.clear()
    with _lock:
        for provider in _providers.values():
            provider.release()
        _providers.clear()
        _text_vectors.clear()


async def _folder(
    db: AsyncSession, model: LocalModel, settings: Settings, known: Any = None
) -> Path | str:
    held = _folders.get(model.id)
    if held is not None and time.monotonic() - held[0] < FOLDER_SECONDS:
        return held[1]
    from framefound.ai import search_benchmark

    kind = (kinds(settings) if known is None else known).get(OnnxSearch.name)
    if kind is None:
        found: Path | str = NO_RUNTIME
    else:
        config = await load_config(db)
        found = await search_benchmark._installed(db, model, config, settings, kind)
    _folders[model.id] = (time.monotonic(), found)
    return found


async def of_index(
    db: AsyncSession, index: SearchIndex, settings: Settings, known: Any = None
) -> Space | str:
    """The space of one index, or why it cannot be read. Whether it is
    complete is not asked here."""
    if not index.dimensions:
        return NOT_FINISHED
    from framefound.ai import search_index

    # Read-only here: a model added again is joined to its index for good
    # by the fill and the page (search_index.model_of); this only looks.
    model = await search_index.model_of(db, index)
    if model is None:
        return MODEL_GONE
    where = await _folder(db, model, settings, known)
    if isinstance(where, str):
        return where
    return Space(index.id, search_index.name_of(index), index.dimensions, where)


def chosen(raw: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(raw) if raw else None
    except ValueError:
        return None


async def current(db: AsyncSession, settings: Settings, known: Any = None) -> Space:
    """What search reads now."""
    raw = (await load_config(db)).search_index_id
    if not raw:
        _keep_only(None)
        return built_in()
    index_id = chosen(raw)
    index = None if index_id is None else await db.get(SearchIndex, index_id)
    if index is None:
        return built_in(GONE)
    if index.complete_at is None:
        return built_in(NOT_FINISHED)
    found = await of_index(db, index, settings, known)
    if isinstance(found, str):
        _keep_only(None)
        return built_in(found)
    _keep_only(found.index_id)
    return found


# --- the query side ------------------------------------------------------------

_lock = Lock()
_providers: dict[uuid.UUID, embeddings.OnnxSearchProvider] = {}
TEXT_VECTORS_KEPT = 256
_text_vectors: OrderedDict[tuple[uuid.UUID, str, str], tuple[float, ...]] = OrderedDict()


# A try holds its index's model for the length of one request.
_trying: set[uuid.UUID] = set()


def _keep_only(index_id: uuid.UUID | None) -> None:
    """Search reads this index now (None: the built-in vectors): let go of
    any other index's model this process still holds. The switch is made in
    one process; the others find out here, at their next search."""
    if not _providers:
        return
    for held in [one for one in _providers if one != index_id and one not in _trying]:
        release(held)


def release(index_id: uuid.UUID) -> None:
    """Let go of one index's model in this process."""
    with _lock:
        provider = _providers.pop(index_id, None)
        if provider is not None:
            provider.release()
        for key in [key for key in _text_vectors if key[0] == index_id]:
            del _text_vectors[key]


def _provider(space: Space, threads: int) -> embeddings.OnnxSearchProvider:
    assert space.index_id is not None and space.folder is not None  # noqa: S101
    held = _providers.get(space.index_id)
    if held is None or held.folder != space.folder:
        if held is not None:
            held.release()
        held = embeddings.OnnxSearchProvider(space.folder, space.name, threads=threads)
        _providers[space.index_id] = held
    return held


def text_vector(space: Space, query: str, threads: int = 3) -> list[float]:
    """The query as this index's model puts it. Blocking; only the half of
    the model that reads words is loaded, and it stays loaded. Raises
    `EmbeddingUnavailable`."""
    assert space.index_id is not None  # noqa: S101
    key = (space.index_id, str(space.folder), " ".join(query.split()))
    with _lock:
        held = _text_vectors.get(key)
        if held is not None:
            _text_vectors.move_to_end(key)
            return list(held)
        vector = _provider(space, threads).embed_text(key[2]).vector
        if space.dimensions and len(vector) != space.dimensions:
            raise embeddings.EmbeddingUnavailable(
                f"{space.name} made a query of {len(vector)} numbers; its index holds "
                f"vectors of {space.dimensions}."
            )
        _text_vectors[key] = tuple(vector)
        while len(_text_vectors) > TEXT_VECTORS_KEPT:
            _text_vectors.popitem(last=False)
        return vector


# --- the stored side -----------------------------------------------------------


def _rows_of(index_id: uuid.UUID) -> ColumnElement[bool]:
    # Written into the statement, not sent as a parameter: the nearest-
    # neighbour index covers one search index's rows, and PostgreSQL only
    # uses it when it can see at planning time that the rows asked for are
    # those. The value is a UUID this server made.
    return FrameVector.search_index_id == literal_column(f"'{uuid.UUID(str(index_id))}'::uuid")


def with_vectors(statement: Any, space: Space, *, postgres: bool) -> Any:
    # A Select, typed loosely as in api/v1/search.py: SQLAlchemy 2.0 and
    # 2.1 spell its generics differently.
    """`statement` (which selects from frames) kept to the frames that have
    a vector in this space."""
    if space.index_id is None:
        return statement.where(Frame.embedding.is_not(None))
    mine = _rows_of(space.index_id) if postgres else FrameVector.search_index_id == space.index_id
    return statement.join(FrameVector, and_(FrameVector.frame_id == Frame.id, mine)).where(
        FrameVector.vector.is_not(None)
    )


def vector_column(space: Space) -> Any:
    """The stored vector, for reading back."""
    return Frame.embedding if space.index_id is None else FrameVector.vector


def distance(space: Space, vector: list[float]) -> ColumnElement[float]:
    """PostgreSQL only: cosine distance from `vector`, written so the
    space's nearest-neighbour index answers it."""
    if space.index_id is None:
        built: ColumnElement[float] = Frame.embedding.cosine_distance(vector)
        return built
    from pgvector.sqlalchemy import Vector

    sized: Any = cast(FrameVector.vector, Vector(space.dimensions))
    return typing_cast("ColumnElement[float]", sized.cosine_distance(vector))


# --- the nearest-neighbour index -----------------------------------------------


def ann_name(index_id: uuid.UUID) -> str:
    return f"ix_frame_vectors_ann_{index_id.hex[:16]}"


async def ann_ready(db: AsyncSession, index_id: uuid.UUID) -> bool:
    """Whether the index's vectors can be searched quickly. Always true
    where there is no such thing (SQLite compares in Python)."""
    if db.get_bind().dialect.name != "postgresql":
        return True
    valid = await db.scalar(
        text(
            "SELECT i.indisvalid FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid "
            "WHERE c.relname = :name"
        ),
        {"name": ann_name(index_id)},
    )
    return bool(valid)


async def build_ann(
    factory: async_sessionmaker[AsyncSession], index_id: uuid.UUID, dimensions: int
) -> bool:
    """Make the nearest-neighbour index for one search index's vectors, if
    it is not there. Built without blocking writes to the table, which is
    why it runs outside a transaction. Returns whether it made one."""
    name = ann_name(index_id)
    async with factory() as db:
        if db.get_bind().dialect.name != "postgresql" or await ann_ready(db, index_id):
            return False
    async with factory() as db:
        connection = await db.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
        # A build that was interrupted leaves an index PostgreSQL will not
        # use and will not rebuild by itself.
        await connection.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
        await connection.execute(
            text(
                f"CREATE INDEX CONCURRENTLY {name} ON frame_vectors "  # noqa: S608
                f"USING hnsw ((vector::vector({int(dimensions)})) vector_cosine_ops) "
                f"WHERE search_index_id = '{uuid.UUID(str(index_id))}'::uuid"
            )
        )
    log.info("search_space.ann_built", index_id=str(index_id), dimensions=dimensions)
    return True
