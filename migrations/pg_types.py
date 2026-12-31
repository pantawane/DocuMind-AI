"""Frozen migration types. Preserve these definitions for historical revisions."""

from sqlalchemy.types import UserDefinedType


class Vector(UserDefinedType):
    """DDL and reflection only. Never depend on the application's ORM type."""

    cache_ok = True

    def __init__(self, dim: int | None = None):
        self.dim = dim

    def get_col_spec(self, **kw) -> str:
        return "extensions.vector" if self.dim is None else f"extensions.vector({self.dim:d})"
