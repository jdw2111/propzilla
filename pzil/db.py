"""PostgreSQL + PostGIS connection pool with explicit least-privilege role selection."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Iterator, Literal

from pzil.config import Settings

if TYPE_CHECKING:
    import psycopg


class Database:
    """Thin wrapper over psycopg3 ConnectionPool."""

    def __init__(self, dsn: str, min_size: int = 1, max_size: int = 16) -> None:
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        self._dsn = dsn
        self._pool = ConnectionPool(
            conninfo=dsn,
            min_size=min_size,
            max_size=max_size,
            kwargs={"row_factory": dict_row},
            open=True,
        )

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        role: Literal["app", "etl", "admin"] = "app",
        max_size: int = 16,
    ) -> Database:
        if role == "app":
            dsn = settings.app_dsn
        elif role == "etl":
            dsn = settings.etl_dsn
        else:
            dsn = settings.admin_dsn
        return cls(dsn, max_size=max_size)

    def close(self) -> None:
        self._pool.close()

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        with self._pool.connection() as conn:
            yield conn
