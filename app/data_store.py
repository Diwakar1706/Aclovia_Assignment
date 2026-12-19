"""Read-only loading and access to the supplied JSON dataset."""

import json
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any


DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DATA_FILES = (
    "students", "parents", "coaches", "roadmaps", "sessions",
    "progress_logs", "faqs", "meta", "sample_calls",
)


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


class DataStore:
    """Loads every original dataset file and exposes immutable records."""

    def __init__(self, data_dir: Path = DATA_DIR) -> None:
        loaded: dict[str, Any] = {}
        try:
            for name in DATA_FILES:
                path = data_dir / f"{name}.json"
                with path.open(encoding="utf-8") as source:
                    loaded[name] = json.load(source)
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Could not load dataset file: {path}") from exc

        for name in DATA_FILES:
            if name == "meta":
                if not isinstance(loaded[name], dict):
                    raise RuntimeError("meta.json must contain a JSON object")
            elif not isinstance(loaded[name], list):
                raise RuntimeError(f"{name}.json must contain a JSON array")

        now_value = loaded["meta"].get("now")
        try:
            now = datetime.fromisoformat(now_value)
            if now.tzinfo is None or now.utcoffset() is None:
                raise ValueError("timestamp must include a timezone")
        except (TypeError, ValueError) as exc:
            raise RuntimeError("meta.json 'now' must be a timezone-aware ISO timestamp") from exc

        self._records = _freeze(loaded)
        self._now = now

    @property
    def records(self) -> MappingProxyType:
        return self._records

    @property
    def now(self) -> datetime:
        return self._now

    def records_for(self, name: str) -> tuple[MappingProxyType, ...]:
        """Return immutable records from one array dataset."""
        value = self.records[name]
        if not isinstance(value, tuple):
            raise ValueError(f"{name} is not a record array")
        return value
