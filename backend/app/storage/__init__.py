"""Storage lifecycle factory selecting PostgreSQL when DATABASE_URL is set, otherwise SQLite."""
from __future__ import annotations

import threading
from typing import Optional, Union

from ..config import settings
from .postgres import PostgresCaseStore
from .sqlite import SqliteCaseStore

CaseStore = Union[SqliteCaseStore, PostgresCaseStore]

_store_lock = threading.Lock()
_case_store: Optional[CaseStore] = None


def init_storage(
    db_path: Optional[str] = None,
    database_url: Optional[str] = None,
    force_reinit: bool = False,
) -> CaseStore:
    """Explicitly construct and initialize the configured storage backend."""
    global _case_store
    with _store_lock:
        if _case_store is not None and not force_reinit:
            return _case_store
        if _case_store is not None and force_reinit:
            try:
                _case_store.close()
            finally:
                _case_store = None

        dsn = (database_url if database_url is not None else (settings.DATABASE_URL or "")).strip()
        if dsn:
            store: CaseStore = PostgresCaseStore(dsn)
        else:
            store = SqliteCaseStore(db_path=db_path)

        store.initialize()
        _case_store = store
        return store


def get_case_store() -> CaseStore:
    """Return the active initialized storage backend, raising if uninitialized."""
    with _store_lock:
        store = _case_store
    if store is None:
        raise RuntimeError(
            "Storage backend has not been initialized. Call init_storage() during application startup or test setup."
        )
    return store


def set_case_store(store: Optional[CaseStore]) -> Optional[CaseStore]:
    """Swap or clear the active storage backend reference (primarily for isolated test fixtures)."""
    global _case_store
    with _store_lock:
        previous = _case_store
        _case_store = store
        return previous


def close_storage() -> None:
    """Close and clear the active storage backend cleanly."""
    global _case_store
    with _store_lock:
        if _case_store is not None:
            try:
                _case_store.close()
            finally:
                _case_store = None


__all__ = [
    "SqliteCaseStore",
    "PostgresCaseStore",
    "CaseStore",
    "init_storage",
    "get_case_store",
    "set_case_store",
    "close_storage",
]
