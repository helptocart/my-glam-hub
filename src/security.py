"""Centralized security guards for My.Glam.Hub (zero extra dependencies).

Protects against:
1. Secret leaks — masking, error redaction, `.env` permission check, and repo scan.
2. SQL / command / script / CSV-formula injection — strict validation & neutralization.
3. Invalid / dangerous URLs (XSS, `file://`, SSRF to localhost/private IPs).
4. Invalid file uploads — extension allowlist, magic-byte checks, size caps,
   and path traversal blocking.
5. Request flooding — lightweight thread-safe sliding-window rate limiter.
"""

from __future__ import annotations

import ipaddress
import os
import re
import threading
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parent.parent

# --- Secret hygiene patterns (never log raw values!) ---
SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Telegram Bot Token", re.compile(r"\b\d{8,11}:[A-Za-z0-9_-]{30,50}\b")),
    ("GitHub Token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b")),
    ("GitHub Fine-Grained Token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}\b")),
    ("Meta/Facebook Access Token", re.compile(r"\bEAA[A-Za-z0-9]{40,}\b")),
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Private Key Block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]

# --- SQL / script injection patterns ---
SQLI_PATTERN = re.compile(
    r"(?:"
    r";\s*(?:drop|delete|insert|update|alter|truncate|exec|execute|union)\b|"
    r"\bunion\s+(?:all\s+)?select\b|"
    r"\bor\s+['\"]?\d+['\"]?\s*=\s*['\"]?\d+|"
    r"\band\s+['\"]?\d+['\"]?\s*=\s*['\"]?\d+|"
    r"\b(?:sleep|benchmark|waitfor\s+delay)\s*\(|"
    r"/\*.*\*/"
    r")",
    re.IGNORECASE,
)

SCRIPT_PATTERN = re.compile(r"<\s*/?\s*script\b|javascript\s*:|on\w+\s*=", re.IGNORECASE)
SAFE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SAFE_LOOK_PATTERN = re.compile(r"^#?[A-Za-z0-9_-]{1,32}$")

# --- File upload allowlists & magic bytes ---
MAX_IMAGE_BYTES = 10 * 1024 * 1024   # 10 MB
MAX_VIDEO_BYTES = 100 * 1024 * 1024  # 100 MB
MAX_JSON_BODY_BYTES = 1024 * 1024    # 1 MB

ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
ALLOWED_VIDEO_EXTS = {".mp4", ".mov", ".webm"}
ALLOWED_FEED_EXTS = {".csv", ".json"}
DANGEROUS_EXTS = {
    ".exe", ".bat", ".cmd", ".ps1", ".sh", ".php", ".py", ".js",
    ".vbs", ".msi", ".dll", ".jar", ".scr", ".svg", ".html", ".htm",
}

SCAN_SKIP_PARTS = {".git", "__pycache__", ".venv", "venv", "backups", "node_modules"}
SCAN_TEXT_EXTS = {
    ".py", ".json", ".yaml", ".yml", ".md", ".txt", ".csv",
    ".html", ".js", ".bat", ".sh", ".ipynb", ".example",
}

BLOCKED_HOSTNAMES = {"localhost", "0.0.0.0", "metadata.google.internal"}


class SecurityError(ValueError):
    """Raised when an untrusted input, URL, file, or request fails security checks."""


def mask_secret(value: str, visible: int = 4) -> str:
    """Return a redacted representation of a secret without exposing its value."""
    s = (value or "").strip()
    if not s:
        return "(not set)"
    if len(s) <= visible * 2:
        return "*" * len(s)
    return f"{s[:visible]}...{s[-visible:]}"


def redact_secrets_in_text(text: str) -> str:
    """Replace any known secret pattern inside logs or error strings."""
    out = str(text or "")
    for label, pattern in SECRET_PATTERNS:
        out = pattern.sub(f"[REDACTED:{label}]", out)
    # Also redact query parameters like access_token=... or token=...
    out = re.sub(
        r"(?i)((?:access_token|token|secret|api_key|password)=)[^&\s\"']+",
        r"\1[REDACTED]",
        out,
    )
    return out


def scan_repo_for_secrets(root: Path = BASE_DIR) -> dict:
    """Scan repository files & `.env` permissions for accidental secret exposure."""
    findings: list[dict] = []
    root_path = Path(root)

    env_file = root_path / ".env"
    env_status = {"exists": env_file.is_file(), "permissions_safe": True, "gitignored": False}
    gitignore = root_path / ".gitignore"
    if gitignore.is_file():
        lines = {ln.strip() for ln in gitignore.read_text(encoding="utf-8", errors="ignore").splitlines()}
        env_status["gitignored"] = ".env" in lines

    if env_file.is_file() and os.name == "posix":
        mode = env_file.stat().st_mode & 0o777
        if mode & 0o077:
            env_status["permissions_safe"] = False
            findings.append(
                {
                    "severity": "WARNING",
                    "file": ".env",
                    "issue": f"Overly open permissions ({oct(mode)}). Recommended: chmod 600 .env",
                }
            )

    if not env_status["gitignored"]:
        findings.append(
            {
                "severity": "HIGH",
                "file": ".gitignore",
                "issue": ".env is not listed in .gitignore — risk of committing secrets!",
            }
        )

    for path in sorted(root_path.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root_path)
        if any(part in SCAN_SKIP_PARTS for part in rel.parts):
            continue
        if path.name == ".env":
            continue  # Never scan/expose user's private .env contents
        if path.suffix.lower() not in SCAN_TEXT_EXTS:
            continue
        if path.stat().st_size > 2 * 1024 * 1024:
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(content):
                findings.append(
                    {
                        "severity": "HIGH",
                        "file": str(rel),
                        "issue": f"Possible hardcoded {label} detected.",
                    }
                )

    return {
        "ok": len([f for f in findings if f["severity"] == "HIGH"]) == 0,
        "env_status": env_status,
        "finding_count": len(findings),
        "findings": findings,
    }


def validate_safe_text(value: str, field_name: str, max_len: int = 300, allow_empty: bool = True) -> str:
    """Reject SQL injection patterns, script tags, null bytes, and oversized strings."""
    text = str(value if value is not None else "")
    if "\x00" in text:
        raise SecurityError(f"Invalid null byte in {field_name}.")
    text = text.strip()
    if not text:
        if allow_empty:
            return ""
        raise SecurityError(f"{field_name} is required.")
    if len(text) > max_len:
        raise SecurityError(f"{field_name} is too long (max {max_len} characters).")
    if SQLI_PATTERN.search(text):
        raise SecurityError(f"Blocked suspicious SQL-like input in {field_name}.")
    if SCRIPT_PATTERN.search(text):
        raise SecurityError(f"Blocked unsafe script markup in {field_name}.")
    return text


def validate_identifier(value: str, field_name: str, allow_hash: bool = False) -> str:
    """Enforce strict allowlist for IDs like Video_ID, Model_ID, and Look_Code."""
    text = str(value or "").strip()
    pattern = SAFE_LOOK_PATTERN if allow_hash else SAFE_ID_PATTERN
    if not pattern.match(text):
        raise SecurityError(
            f"Invalid {field_name}: '{text[:32]}'. Use only letters, numbers, '-' or '_'."
        )
    return text


def neutralize_formula(value):
    """Prevent CSV / Excel formula injection (DDE / =cmd|...)."""
    if not isinstance(value, str):
        return value
    stripped = value.lstrip(" ")
    if stripped and stripped[0] in ("=", "+", "-", "@", "\t", "\r"):
        # Allow negative plain numbers like -12.5 safely
        if stripped[0] == "-" and re.match(r"^-\d+(?:\.\d+)?$", stripped):
            return value
        return "'" + value
    return value


def _is_private_or_local_ip(hostname: str) -> bool:
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_http_url(url: str, field_name: str = "URL", block_private: bool = True) -> str:
    """Allow only clean http/https URLs and block SSRF targets (localhost/private IPs)."""
    raw = str(url or "").strip()
    if not raw:
        raise SecurityError(f"{field_name} is required.")
    if len(raw) > 2048:
        raise SecurityError(f"{field_name} is too long (max 2048 characters).")
    if "\x00" in raw or "\n" in raw or "\r" in raw:
        raise SecurityError(f"Invalid control character in {field_name}.")

    parsed = urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https"):
        raise SecurityError(f"{field_name} must start with http:// or https://.")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise SecurityError(f"{field_name} is missing a valid domain.")
    if block_private and (
        host in BLOCKED_HOSTNAMES
        or host.endswith(".local")
        or host.endswith(".internal")
        or _is_private_or_local_ip(host)
    ):
        raise SecurityError(f"{field_name} points to a blocked local/private address.")
    return raw


def safe_resolve_child(base_dir: Path, filename: str) -> Path:
    """Prevent path traversal (`../`) when accessing files inside `base_dir`."""
    if not filename or "\x00" in filename:
        raise SecurityError("Invalid filename.")
    if "/" in filename or "\\" in filename or ".." in filename:
        raise SecurityError("Path traversal blocked.")
    base_resolved = Path(base_dir).resolve()
    target = (base_resolved / Path(filename).name).resolve()
    if target.parent != base_resolved:
        raise SecurityError("Access outside allowed directory is blocked.")
    return target


def _matches_magic_bytes(head: bytes, ext: str) -> bool:
    if ext in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == ".webp":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if ext in (".mp4", ".mov"):
        return len(head) >= 12 and head[4:8] == b"ftyp"
    if ext == ".webm":
        return head.startswith(b"\x1a\x45\xdf\xa3")
    return True


def validate_file_upload(
    filename: str,
    data: Optional[bytes] = None,
    *,
    kind: str = "image",
) -> str:
    """Strictly validate uploaded/ingested files (extension, size, magic bytes)."""
    safe_name = Path(str(filename or "")).name
    if not safe_name or safe_name.startswith(".") or "\x00" in safe_name:
        raise SecurityError("Invalid filename.")
    if "/" in str(filename) or "\\" in str(filename) or ".." in str(filename):
        raise SecurityError("Path traversal in filename is not allowed.")

    lower_name = safe_name.lower()
    parts = lower_name.split(".")
    if len(parts) < 2:
        raise SecurityError("File must have a valid extension.")
    ext = "." + parts[-1]

    # Block double extensions like photo.php.jpg or evil.exe.png
    for mid in parts[1:-1]:
        if f".{mid}" in DANGEROUS_EXTS:
            raise SecurityError(f"Blocked suspicious double extension in '{safe_name}'.")

    if ext in DANGEROUS_EXTS:
        raise SecurityError(f"File type '{ext}' is blocked for security reasons.")

    if kind == "image":
        allowed, max_bytes = ALLOWED_IMAGE_EXTS, MAX_IMAGE_BYTES
    elif kind == "video":
        allowed, max_bytes = ALLOWED_VIDEO_EXTS, MAX_VIDEO_BYTES
    elif kind == "feed":
        allowed, max_bytes = ALLOWED_FEED_EXTS, 5 * 1024 * 1024
    else:
        raise SecurityError(f"Unsupported upload category: {kind}")

    if ext not in allowed:
        raise SecurityError(
            f"Unsupported {kind} file type '{ext}'. Allowed: {', '.join(sorted(allowed))}."
        )

    if data is not None:
        if len(data) == 0:
            raise SecurityError("Uploaded file is empty.")
        if len(data) > max_bytes:
            raise SecurityError(
                f"File too large ({len(data)} bytes). Max allowed for {kind} is {max_bytes} bytes."
            )
        if kind in ("image", "video") and not _matches_magic_bytes(data[:16], ext):
            raise SecurityError(
                f"File content does not match declared {ext} format (possible disguised file)."
            )

    return safe_name


class SlidingWindowRateLimiter:
    """Thread-safe per-key HTTP rate limiter."""

    def __init__(self, max_requests: int = 60, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now_ts: Optional[float] = None) -> tuple[bool, int]:
        ts = now_ts if now_ts is not None else time.time()
        cutoff = ts - self.window_seconds
        with self._lock:
            bucket = [t for t in self._hits.get(key, []) if t >= cutoff]
            if len(bucket) >= self.max_requests:
                self._hits[key] = bucket
                return False, 0
            bucket.append(ts)
            self._hits[key] = bucket
            return True, self.max_requests - len(bucket)
