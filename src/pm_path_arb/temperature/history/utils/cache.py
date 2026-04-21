from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


class FileCache:
    def __init__(self, root_dir: str | Path) -> None:
        self._root_dir = Path(root_dir)
        self._root_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, namespace: str, cache_key: str, extension: str) -> Path:
        digest = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()
        target = self._root_dir / namespace
        target.mkdir(parents=True, exist_ok=True)
        return target / f"{digest}.{extension}"

    def load_text(self, namespace: str, cache_key: str) -> str | None:
        path = self._path(namespace, cache_key, "txt")
        if not path.exists():
            return None
        return path.read_text(encoding="utf-8")

    def store_text(self, namespace: str, cache_key: str, payload: str) -> None:
        self._path(namespace, cache_key, "txt").write_text(payload, encoding="utf-8")

    def load_json(self, namespace: str, cache_key: str) -> Any | None:
        path = self._path(namespace, cache_key, "json")
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def store_json(self, namespace: str, cache_key: str, payload: Any) -> None:
        self._path(namespace, cache_key, "json").write_text(
            json.dumps(payload, ensure_ascii=True, sort_keys=True),
            encoding="utf-8",
        )
