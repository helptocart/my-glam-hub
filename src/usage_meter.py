"""Dependency & Service Usage Meter with Auto-Flag & Circuit-Breaker Stop.

Tracks every external/dependent service against configurable daily & hourly
caps inside `data/usage_meter.json`:
- `OK`       (< 80% of limit)
- `WARNING`  (80%–99% of limit — flagged on Dashboard & logs)
- `STOPPED`  (100% of limit — circuit breaker blocks further calls automatically)

Designed to keep you inside free tiers and protect Instagram/Meta accounts
from accidental overuse or rate-limit bans.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_USAGE_PATH = BASE_DIR / "data" / "usage_meter.json"

DEFAULT_LIMITS: dict[str, dict] = {
    "meta_graph_api": {
        "label": "Meta Graph API Calls",
        "window": "hour",
        "limit": 150,
        "warn_pct": 80,
    },
    "ig_reels_publish": {
        "label": "Instagram Reels Published",
        "window": "day",
        "limit": 10,
        "warn_pct": 80,
    },
    "kaggle_gpu_jobs": {
        "label": "Kaggle Free GPU Renders",
        "window": "day",
        "limit": 10,
        "warn_pct": 80,
    },
    "dm_replies": {
        "label": "Auto Comment-to-DM Replies",
        "window": "hour",
        "limit": 30,
        "warn_pct": 80,
    },
    "dm_replies_daily": {
        "label": "Daily Comment-to-DM Cap",
        "window": "day",
        "limit": 150,
        "warn_pct": 80,
    },
    "link_checks": {
        "label": "Product URL Stock/Price Checks",
        "window": "day",
        "limit": 200,
        "warn_pct": 80,
    },
    "trending_imports": {
        "label": "Trending Feed Imports",
        "window": "day",
        "limit": 20,
        "warn_pct": 80,
    },
    "dashboard_writes": {
        "label": "Dashboard Write Actions",
        "window": "hour",
        "limit": 120,
        "warn_pct": 80,
    },
    "webhook_requests": {
        "label": "Incoming Webhook Hits",
        "window": "hour",
        "limit": 600,
        "warn_pct": 80,
    },
}


class UsageLimitExceeded(RuntimeError):
    """Raised when a service hits 100% of its configured limit (circuit breaker tripped)."""


def _current_bucket(window: str, now: Optional[datetime] = None) -> str:
    ref = now or datetime.now(timezone.utc)
    if window == "hour":
        return ref.strftime("%Y-%m-%dT%H")
    return ref.strftime("%Y-%m-%d")


class UsageMeter:
    """Thread-safe persisted usage meter with warning flags and auto-stop."""

    def __init__(
        self,
        usage_path: Path = DEFAULT_USAGE_PATH,
        limits: Optional[dict[str, dict]] = None,
    ) -> None:
        self.usage_path = Path(usage_path)
        self.limits = {**DEFAULT_LIMITS, **(limits or {})}
        self._lock = threading.Lock()

    def _load(self) -> dict:
        if not self.usage_path.is_file():
            return {"services": {}, "alerts": []}
        try:
            data = json.loads(self.usage_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("services", {})
                data.setdefault("alerts", [])
                return data
        except Exception:
            pass
        return {"services": {}, "alerts": []}

    def _save(self, data: dict) -> None:
        self.usage_path.parent.mkdir(parents=True, exist_ok=True)
        # Keep only the 30 most recent alert entries
        data["alerts"] = list(data.get("alerts", []))[-30:]
        self.usage_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def _status_for(self, count: int, limit: int, warn_pct: float) -> tuple[str, float]:
        pct = round((count / limit) * 100.0, 1) if limit > 0 else 100.0
        if count >= limit:
            return "STOPPED", pct
        if pct >= warn_pct:
            return "WARNING", pct
        return "OK", pct

    def consume(
        self,
        service: str,
        amount: int = 1,
        *,
        now: Optional[datetime] = None,
        enforce: bool = True,
    ) -> dict:
        """Record usage for `service`. Flags WARNING at >=80% and STOPS at 100%."""
        if service not in self.limits:
            raise KeyError(f"Unknown metered service: {service}")
        if amount < 0:
            raise ValueError("Usage amount cannot be negative.")

        cfg = self.limits[service]
        limit = int(cfg["limit"])
        warn_pct = float(cfg.get("warn_pct", 80))
        bucket = _current_bucket(cfg["window"], now=now)
        ref = now or datetime.now(timezone.utc)

        with self._lock:
            data = self._load()
            entry = data["services"].get(service, {})
            manual_stop = bool(entry.get("manual_stop", False))
            if entry.get("bucket") != bucket:
                entry = {"bucket": bucket, "count": 0, "manual_stop": manual_stop}

            if manual_stop and enforce:
                raise UsageLimitExceeded(
                    f"Service '{cfg['label']}' is manually stopped for safety."
                )

            current_count = int(entry.get("count", 0))
            next_count = current_count + amount
            if enforce and next_count > limit:
                entry["count"] = current_count
                data["services"][service] = entry
                data["alerts"].append(
                    {
                        "time": ref.isoformat(timespec="seconds"),
                        "service": service,
                        "status": "STOPPED",
                        "message": f"{cfg['label']} reached limit ({current_count}/{limit} per {cfg['window']}) — auto-stopped!",
                    }
                )
                self._save(data)
                raise UsageLimitExceeded(
                    f"{cfg['label']} limit reached ({current_count}/{limit} per {cfg['window']}). "
                    "Auto-stopped to protect your account and free tier."
                )

            entry["count"] = next_count
            status, pct = self._status_for(next_count, limit, warn_pct)
            if status in ("WARNING", "STOPPED") and (
                current_count == 0 or self._status_for(current_count, limit, warn_pct)[0] != status
            ):
                data["alerts"].append(
                    {
                        "time": ref.isoformat(timespec="seconds"),
                        "service": service,
                        "status": status,
                        "message": f"{cfg['label']} at {next_count}/{limit} ({pct}%) per {cfg['window']}.",
                    }
                )
            data["services"][service] = entry
            self._save(data)

            return {
                "service": service,
                "label": cfg["label"],
                "window": cfg["window"],
                "count": next_count,
                "limit": limit,
                "pct": pct,
                "status": status,
            }

    def set_manual_stop(self, service: str, stopped: bool) -> dict:
        if service not in self.limits:
            raise KeyError(f"Unknown metered service: {service}")
        cfg = self.limits[service]
        bucket = _current_bucket(cfg["window"])
        with self._lock:
            data = self._load()
            entry = data["services"].get(service, {"bucket": bucket, "count": 0})
            if entry.get("bucket") != bucket:
                entry = {"bucket": bucket, "count": 0}
            entry["manual_stop"] = bool(stopped)
            data["services"][service] = entry
            self._save(data)
        return self.get_snapshot()

    def reset(self, service: Optional[str] = None) -> dict:
        with self._lock:
            data = self._load()
            if service:
                if service not in self.limits:
                    raise KeyError(f"Unknown metered service: {service}")
                data["services"].pop(service, None)
            else:
                data["services"] = {}
                data["alerts"] = []
            self._save(data)
        return self.get_snapshot()

    def get_snapshot(self, now: Optional[datetime] = None) -> dict:
        with self._lock:
            data = self._load()
        services_out: list[dict] = []
        any_warning = False
        any_stopped = False
        for key, cfg in self.limits.items():
            bucket = _current_bucket(cfg["window"], now=now)
            entry = data["services"].get(key, {})
            count = int(entry.get("count", 0)) if entry.get("bucket") == bucket else 0
            manual_stop = bool(entry.get("manual_stop", False))
            status, pct = self._status_for(count, int(cfg["limit"]), float(cfg.get("warn_pct", 80)))
            if manual_stop:
                status = "STOPPED"
            if status == "WARNING":
                any_warning = True
            if status == "STOPPED":
                any_stopped = True
            services_out.append(
                {
                    "service": key,
                    "label": cfg["label"],
                    "window": cfg["window"],
                    "count": count,
                    "limit": int(cfg["limit"]),
                    "pct": pct,
                    "status": status,
                    "manual_stop": manual_stop,
                }
            )
        overall = "STOPPED" if any_stopped else ("WARNING" if any_warning else "OK")
        return {
            "overall_status": overall,
            "services": services_out,
            "alerts": list(reversed(data.get("alerts", [])[-10:])),
        }
