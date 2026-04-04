from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


class _LoggerPrefixFilter(logging.Filter):
    def __init__(self, *prefixes: str) -> None:
        super().__init__()
        self._prefixes = tuple(prefix for prefix in prefixes if prefix)

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._prefixes:
            return True
        logger_name = record.name or ""
        return any(
            logger_name == prefix or logger_name.startswith(f"{prefix}.")
            for prefix in self._prefixes
        )


def configure_logging(
    *,
    level: str = "INFO",
    stdout: bool = True,
    log_file: str | None = None,
    error_log_file: str | None = None,
    max_bytes: int = 10_485_760,
    backup_count: int = 10,
) -> logging.Logger:
    root = logging.getLogger()
    configured_level = getattr(logging, level.upper(), logging.INFO)
    file_formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s pid=%(process)d %(message)s"
    )
    stream_formatter = logging.Formatter("%(message)s")

    _reset_handlers(root)
    root.setLevel(configured_level)

    if stdout:
        stream_handler = logging.StreamHandler()
        stream_handler.setLevel(configured_level)
        stream_handler.setFormatter(stream_formatter)
        stream_handler.addFilter(_LoggerPrefixFilter("pm_path_arb"))
        root.addHandler(stream_handler)

    if log_file:
        file_handler = _rotating_handler(
            path=Path(log_file),
            level=configured_level,
            formatter=file_formatter,
            max_bytes=max_bytes,
            backup_count=backup_count,
        )
        root.addHandler(file_handler)

    if error_log_file:
        error_handler = _rotating_handler(
            path=Path(error_log_file),
            level=logging.ERROR,
            formatter=file_formatter,
            max_bytes=max_bytes,
            backup_count=backup_count,
        )
        root.addHandler(error_handler)

    _configure_third_party_logging()

    logger = logging.getLogger("pm_path_arb")
    logger.setLevel(configured_level)
    logger.propagate = True
    return logger


def _rotating_handler(
    *,
    path: Path,
    level: int,
    formatter: logging.Formatter,
    max_bytes: int,
    backup_count: int,
) -> RotatingFileHandler:
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        path,
        maxBytes=max(max_bytes, 1),
        backupCount=max(backup_count, 0),
        encoding="utf-8",
    )
    handler.setLevel(level)
    handler.setFormatter(formatter)
    return handler


def _reset_handlers(logger: logging.Logger) -> None:
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass


def _configure_third_party_logging() -> None:
    for logger_name in (
        "httpx",
        "httpcore",
        "urllib3",
    ):
        logging.getLogger(logger_name).setLevel(logging.WARNING)
