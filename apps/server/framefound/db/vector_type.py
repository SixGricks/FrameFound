"""Portable embedding column.

Production runs PostgreSQL with pgvector, where the column is a real
`vector(N)` supporting indexed nearest-neighbour search. The unit suite runs
on SQLite, which has no such type — there the values round-trip as JSON so
model code, fixtures, and migrations stay identical across both.
"""

from typing import Any, cast

from sqlalchemy import JSON, Dialect, Float
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.types import TypeDecorator, TypeEngine

EMBEDDING_DIMENSIONS = 512  # CLIP ViT-B/32


class Embedding(TypeDecorator[list[float]]):
    # none_as_null matters: without it SQLAlchemy stores Python None as the
    # JSON value `null`, which is NOT SQL NULL — so "not embedded yet" frames
    # would satisfy `embedding IS NOT NULL` and poison similarity queries.
    impl = JSON(none_as_null=True)
    cache_ok = True

    def __init__(self, dimensions: int | None = EMBEDDING_DIMENSIONS) -> None:
        # None: a column that holds vectors of any length (pgvector allows a
        # `vector` with no size). The second search index uses it: its
        # length is its model's, not known when the table is made.
        super().__init__()
        self.dimensions = dimensions

    class comparator_factory(TypeDecorator.Comparator[list[float]]):  # noqa: N801
        """Re-expose pgvector's distance operators.

        A TypeDecorator does not inherit the wrapped type's custom comparator,
        so `column.cosine_distance(...)` would raise AttributeError even
        though the underlying column really is a pgvector `vector`. Declaring
        the operator here keeps query code identical to plain pgvector usage.
        """

        def cosine_distance(self, other: list[float]) -> ColumnElement[float]:
            return cast("ColumnElement[float]", self.op("<=>", return_type=Float)(other))

        def l2_distance(self, other: list[float]) -> ColumnElement[float]:
            return cast("ColumnElement[float]", self.op("<->", return_type=Float)(other))

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        if dialect.name == "postgresql":
            from pgvector.sqlalchemy import Vector

            return dialect.type_descriptor(Vector(self.dimensions))
        return dialect.type_descriptor(JSON(none_as_null=True))

    def process_bind_param(self, value: list[float] | None, dialect: Dialect) -> Any:
        if value is None:
            return None
        return list(value)

    def process_result_value(self, value: Any, dialect: Dialect) -> list[float] | None:
        if value is None:
            return None
        # pgvector hands back a float32 ndarray. `list()` of one is 512 numpy
        # scalar objects; `.tolist()` is 512 plain floats, several times
        # faster and a third of the memory — Showcase reads twenty thousand
        # of these per search.
        tolist = getattr(value, "tolist", None)
        return tolist() if callable(tolist) else list(value)
