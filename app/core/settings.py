"""Preferences shared by all vaults in this installation."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

MAX_REFRESH_MINUTES = 120
INTERVAL_ERROR = f"Enter a whole number from 0 to {MAX_REFRESH_MINUTES}."


@dataclass(frozen=True)
class AppSettings:
    refresh_interval_minutes: int = 5

    def __post_init__(self) -> None:
        minutes = self.refresh_interval_minutes
        # JSON booleans are also instances of int in Python.
        if type(minutes) is not int or not 0 <= minutes <= MAX_REFRESH_MINUTES:
            raise ValueError(INTERVAL_ERROR)


class SettingsStore:
    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / "settings.json"

    def load(self) -> AppSettings:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return AppSettings(refresh_interval_minutes=data["refresh_interval_minutes"])
        except (OSError, ValueError, KeyError, TypeError):
            return AppSettings()

    def save(self, settings: AppSettings) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        try:
            with tmp.open("w", encoding="utf-8", newline="\n") as handle:
                json.dump(asdict(settings), handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
        finally:
            tmp.unlink(missing_ok=True)
