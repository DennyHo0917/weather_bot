from __future__ import annotations

import json
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

ModelT = TypeVar("ModelT", bound=BaseModel)


class JsonlModelStore:
    def __init__(self, path: str | Path, model_type: type[ModelT]) -> None:
        self._path = Path(path)
        self._model_type = model_type

    @property
    def path(self) -> Path:
        return self._path

    def append(self, item: ModelT) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(item.model_dump_json())
            handle.write("\n")

    def load_all(self) -> list[ModelT]:
        if not self._path.exists():
            return []

        items: list[ModelT] = []
        with self._path.open("r", encoding="utf-8") as handle:
            for line in handle:
                payload = line.strip()
                if not payload:
                    continue
                items.append(self._model_type.model_validate(json.loads(payload)))
        return items
