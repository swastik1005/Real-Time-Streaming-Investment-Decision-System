"""DocumentDB adapter: montydb on disk, or a real mongod when one is available.

Both are driven through the same pymongo-shaped API, so switching between them
is a config change. montydb is a genuine on-disk document store — it persists,
indexes and queries — not a mock; it is simply a different engine.

Collections mirror the Mongo layout the compose profile uses, so a demo run on
montydb and a production run on mongod hold the same shapes.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from packages.schemas.provenance import utcnow

_LOG = logging.getLogger("store")

# Collection names live in packages/schemas/collections.py so consumers can
# name a collection without importing a storage adapter; re-exported here for
# convenience.
from packages.schemas.collections import (  # noqa: F401
    ALERTS,
    DOCUMENTS,
    FEATURES,
    NEWS,
    REPORTS,
    RESIDUALS,
    SESSIONS,
    UNIVERSES,
)


class LocalDocumentStore:
    """Document store over montydb (default) or a real MongoDB."""

    def __init__(self, root: Path | str, *, engine: str = "montydb") -> None:
        self._engine = engine
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

        from montydb import MontyClient, set_storage

        # `flatfile` needs no compiled extension and no server, which is the
        # whole point of the local profile.
        set_storage(str(self._root), storage="flatfile")
        self._client = MontyClient(str(self._root))
        self._db = self._client["investment"]
        self._ensure_indexes()
        _LOG.info("document store: montydb (flatfile) at %s", self._root)

    @classmethod
    def mongo(cls, uri: str) -> "LocalDocumentStore":
        """Attach to a real mongod. Fails loudly if it is not reachable."""
        obj = cls.__new__(cls)
        obj._engine = "mongodb"
        obj._root = Path(".")
        from pymongo import MongoClient

        obj._client = MongoClient(uri, serverSelectionTimeoutMS=3000)
        # Force a round trip now, so an unreachable server fails at startup
        # rather than on the first write deep inside a demo.
        obj._client.admin.command("ping")
        obj._db = obj._client["investment"]
        obj._ensure_indexes()
        _LOG.info("document store: mongodb at %s", uri)
        return obj

    @property
    def engine(self) -> str:
        return self._engine

    def _ensure_indexes(self) -> None:
        """Time-series lookups are (symbol, ts); everything else is by id.

        montydb supports a subset of index options. Failures are logged rather
        than raised: a missing index makes the demo slower, not wrong, and the
        message says which one so it is not silently forgotten.
        """
        wanted = [
            (FEATURES, [("symbol", 1), ("event_ts", -1)]),
            (RESIDUALS, [("symbol", 1), ("predicted_at", -1)]),
            (ALERTS, [("symbol", 1), ("detected_at", -1)]),
            (NEWS, [("symbol", 1), ("published_at", -1)]),
            (DOCUMENTS, [("symbol", 1)]),
            (UNIVERSES, [("as_of", -1)]),
        ]
        for name, keys in wanted:
            try:
                self._db[name].create_index(keys)
            except Exception as exc:  # noqa: BLE001
                _LOG.warning("could not create index on %s %s: %s", name, keys, exc)

    # ------------------------------------------------------------------ #

    def insert(self, collection: str, doc: dict) -> None:
        self._db[collection].insert_one(dict(doc))

    def insert_many(self, collection: str, docs: Iterable[dict]) -> int:
        batch = [dict(d) for d in docs]
        if not batch:
            return 0
        self._db[collection].insert_many(batch)
        return len(batch)

    def upsert(self, collection: str, key: dict, doc: dict) -> None:
        self._db[collection].update_one(key, {"$set": dict(doc)}, upsert=True)

    def find(
        self,
        collection: str,
        query: dict | None = None,
        *,
        limit: int = 100,
        sort: list[tuple[str, int]] | None = None,
    ) -> list[dict]:
        cursor = self._db[collection].find(query or {})
        if sort:
            cursor = cursor.sort(sort)
        out = []
        for doc in cursor:
            doc.pop("_id", None)  # not JSON-serialisable, never needed downstream
            out.append(doc)
            if len(out) >= limit:
                break
        return out

    def find_one(self, collection: str, query: dict | None = None) -> dict | None:
        doc = self._db[collection].find_one(query or {})
        if doc is not None:
            doc.pop("_id", None)
        return doc

    def count(self, collection: str, query: dict | None = None) -> int:
        return self._db[collection].count_documents(query or {})

    def recent(
        self, collection: str, symbol: str | None = None, *, limit: int = 100,
        ts_field: str = "event_ts",
    ) -> list[dict]:
        query = {"symbol": symbol} if symbol else {}
        return self.find(collection, query, limit=limit, sort=[(ts_field, -1)])

    def prune(self, collection: str, *, older_than: timedelta, ts_field: str) -> int:
        """Drop documents older than a cutoff, keeping a long demo bounded."""
        cutoff = (utcnow() - older_than).isoformat()
        result = self._db[collection].delete_many({ts_field: {"$lt": cutoff}})
        return getattr(result, "deleted_count", 0)

    def read_fresh(
        self,
        collection: str,
        query: dict | None = None,
        *,
        limit: int = 10,
        sort: list[tuple[str, int]] | None = None,
    ) -> list[dict]:
        """Read with a throwaway client so cross-process writes are visible.

        montydb's flatfile engine binds a client to the collection state it saw
        at open time: a long-lived reader does not observe documents written by
        a *different process* afterwards. That is exactly the selector's
        situation -- it runs as its own process and writes the universe, while
        the API has been holding a client open since startup, so /universe
        returned 404 for a document that was plainly on disk.

        Used only for low-frequency reads (the universe, written once per
        selector run). Hot paths keep the shared client. Under real MongoDB
        this is unnecessary but harmless, so the call site does not branch.
        """
        if self._engine != "montydb":
            return self.find(collection, query, limit=limit, sort=sort)

        from montydb import MontyClient, set_storage

        set_storage(str(self._root), storage="flatfile")
        client = MontyClient(str(self._root))
        try:
            cursor = client["investment"][collection].find(query or {})
            if sort:
                cursor = cursor.sort(sort)
            out = []
            for doc in cursor:
                doc.pop("_id", None)
                out.append(doc)
                if len(out) >= limit:
                    break
            return out
        finally:
            client.close()

    def recent_fresh(
        self, collection: str, symbol: str | None = None, *, limit: int = 100,
        ts_field: str = "event_ts",
    ) -> list[dict]:
        """Like :meth:`recent`, but sees writes made by other processes.

        Documents are ingested by a separate CLI, so the API's long-lived
        montydb client would otherwise never observe them.
        """
        query = {"symbol": symbol} if symbol else {}
        return self.read_fresh(collection, query, limit=limit, sort=[(ts_field, -1)])

    def health(self) -> dict[str, Any]:
        return {
            "engine": self._engine,
            "connected": True,
            "collections": {
                name: self.count(name)
                for name in (FEATURES, RESIDUALS, ALERTS, UNIVERSES, REPORTS, DOCUMENTS)
            },
        }

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:  # noqa: BLE001
            pass
