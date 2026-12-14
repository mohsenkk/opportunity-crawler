"""Terminal logging for crawler stages without changing library log levels."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from uuid import UUID

from dotenv import dotenv_values


_run_id: ContextVar[str] = ContextVar("crawler_run_id", default="-")


class _RunFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        record.run_id = _run_id.get()
        return super().format(record)


def configure_logging(root: Path) -> None:
    values = dotenv_values(root / ".env", encoding="utf-8-sig", interpolate=False)
    level = (values.get("LOG_LEVEL") or "INFO").strip().upper()
    if level not in {"INFO", "DEBUG"}:
        raise ValueError("LOG_LEVEL in .env must be INFO or DEBUG")
    logger = logging.getLogger("crawler")
    logger.setLevel(level)
    logger.propagate = False
    handler = next((item for item in logger.handlers if item.name == "crawler-console"), None)
    if handler is None:
        handler = logging.StreamHandler()
        handler.name = "crawler-console"
        handler.setFormatter(_RunFormatter(
            "%(asctime)s %(levelname)-5s [run=%(run_id)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        ))
        logger.addHandler(handler)
    handler.setLevel(level)
    logger.info("Terminal logging configured level=%s", level)


@contextmanager
def run_log_context(run_id: UUID) -> Iterator[None]:
    token = _run_id.set(str(run_id))
    try:
        yield
    finally:
        _run_id.reset(token)
