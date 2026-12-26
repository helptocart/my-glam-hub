"""Persisted toggle & service state manager for My.Glam.Hub."""

from __future__ import annotations

import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SETTINGS_PATH = BASE_DIR / "config" / "settings.json"


class ServiceManager:
    """Reads and writes AUTO_POST toggle and individual service states."""

    def __init__(self, settings_path: Path = SETTINGS_PATH) -> None:
        self.settings_path = Path(settings_path)

    def load(self) -> dict:
        with open(self.settings_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def save(self, data: dict) -> None:
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

    def set_auto_post(self, enabled: bool) -> dict:
        data = self.load()
        data["auto_post"] = bool(enabled)
        self.save(data)
        return data

    def set_service(self, service_name: str, running: bool) -> dict:
        data = self.load()
        services = data.setdefault("services", {})
        if service_name not in services:
            raise KeyError(f"Unknown service: {service_name}")
        services[service_name] = bool(running)
        self.save(data)
        return data
