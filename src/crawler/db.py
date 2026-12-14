import hashlib
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Iterator, TypeVar

from pydantic import BaseModel

from crawler.files import atomic_write

T = TypeVar("T", bound=BaseModel)


def digest(value: str | bytes) -> str:
    payload = value.encode("utf-8") if isinstance(value, str) else value
    return hashlib.sha256(payload).hexdigest()


class State:
    def __init__(self, path: Path, raw_dir: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.raw_dir = raw_dir
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS sightings (
                    source TEXT NOT NULL, record_id TEXT NOT NULL, url TEXT NOT NULL,
                    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
                    PRIMARY KEY (source, record_id)
                );
                CREATE TABLE IF NOT EXISTS pages (
                    source TEXT NOT NULL, record_id TEXT NOT NULL, url TEXT NOT NULL,
                    path TEXT NOT NULL, content_type TEXT NOT NULL, fetched_at TEXT NOT NULL,
                    effective_url TEXT,
                    PRIMARY KEY (source, record_id)
                );
                CREATE TABLE IF NOT EXISTS llm_cache (
                    cache_key TEXT PRIMARY KEY, payload TEXT NOT NULL
                );
            """)
            conn.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in conn.execute("PRAGMA table_info(pages)")}
            if "effective_url" not in columns:
                conn.execute("ALTER TABLE pages ADD COLUMN effective_url TEXT")

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=15)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def seen(self, source: str, record_id: str, url: str, now: datetime) -> tuple[datetime, datetime]:
        value = now.isoformat()
        with self.connection() as conn:
            first, last = conn.execute("""
                INSERT INTO sightings VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source, record_id) DO UPDATE SET
                    first_seen = min(first_seen, excluded.first_seen),
                    last_seen = max(last_seen, excluded.last_seen),
                    url = CASE WHEN excluded.last_seen >= last_seen THEN excluded.url ELSE url END
                RETURNING first_seen, last_seen
            """, (source, record_id, url, value, value)).fetchone()
        return datetime.fromisoformat(first), datetime.fromisoformat(last)

    def store_page(
        self, source: str, record_id: str, url: str, content: bytes, content_type: str,
        *, effective_url: str | None = None,
    ) -> None:
        suffix = ".json" if "json" in content_type else ".html"
        token = "".join(c if c.isascii() and (c.isalnum() or c in "_-") else "_" for c in record_id)
        filename = f"{token[:75]}-{digest(record_id)[:10]}-{digest(content)[:16]}{suffix}"
        relative = Path(source) / filename
        path = self.raw_dir / relative
        if not path.is_file():
            atomic_write(path, content)
        with self.connection() as conn:
            conn.execute("""
                INSERT INTO pages (source, record_id, url, path, content_type, fetched_at, effective_url)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source, record_id) DO UPDATE SET url=excluded.url, path=excluded.path,
                    content_type=excluded.content_type, fetched_at=excluded.fetched_at, effective_url=excluded.effective_url
            """, (source, record_id, url, relative.as_posix(), content_type, datetime.now(UTC).isoformat(), effective_url))

    def cached_page(self, source: str, record_id: str, url: str, ttl_hours: float) -> tuple[bytes, str, str] | None:
        if ttl_hours <= 0:
            return None
        with self.connection() as conn:
            row = conn.execute("SELECT path, content_type, fetched_at, effective_url FROM pages"
                               " WHERE source=? AND record_id=? AND url=?",
                               (source, record_id, url)).fetchone()
        if row is None or datetime.now(UTC) - datetime.fromisoformat(row[2]) > timedelta(hours=ttl_hours):
            return None
        try:
            return (self.raw_dir / row[0]).read_bytes(), row[1], row[3] or url
        except FileNotFoundError:
            return None

    def get_llm(self, key: str, model: type[T]) -> T | None:
        with self.connection() as conn:
            row = conn.execute("SELECT payload FROM llm_cache WHERE cache_key=?", (key,)).fetchone()
        return model.model_validate_json(row[0]) if row else None

    def put_llm(self, key: str, model: BaseModel) -> None:
        with self.connection() as conn:
            conn.execute("INSERT OR REPLACE INTO llm_cache VALUES (?, ?)", (key, model.model_dump_json()))
