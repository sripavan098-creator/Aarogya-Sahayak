"""SMS transport adapters for the offline outbox.

The queue is deliberately transport-agnostic. On a laptop or in CI, use the
dry-run transport. On Android, either let WorkManager read the file-drop JSON
files or send directly with Termux. A failed transport raises, so
``sms_queue.drain`` keeps the row pending and increments its attempt count.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
from uuid import uuid4


@dataclass(frozen=True)
class DeliveryResult:
    ok: bool
    detail: str = ""


class SmsTransport(Protocol):
    name: str

    def send(self, payload: str, phone: str | None) -> DeliveryResult:
        ...


class DryRunTransport:
    """Record messages without sending them. Used by the demo and tests."""

    name = "dry-run"

    def __init__(self) -> None:
        self.sent: list[tuple[str | None, str]] = []

    def send(self, payload: str, phone: str | None) -> DeliveryResult:
        self.sent.append((phone, payload))
        return DeliveryResult(True, "simulated")


class FileDropTransport:
    """Write one JSON file per message for an Android WorkManager worker."""

    name = "file-drop"

    def __init__(self, directory: str | Path = ".sms_outbox") -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def send(self, payload: str, phone: str | None) -> DeliveryResult:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        path = self.directory / f"{stamp}-{uuid4().hex[:8]}.json"
        path.write_text(
            json.dumps(
                {
                    "phone": phone,
                    "payload": payload,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return DeliveryResult(True, str(path))


class TermuxSmsTransport:
    """Send through Termux's ``termux-sms-send`` command."""

    name = "termux"

    def __init__(self, binary: str = "termux-sms-send", timeout: int = 30) -> None:
        self.binary = binary
        self.timeout = timeout

    def _available(self) -> bool:
        return bool(shutil.which(self.binary) or Path(self.binary).exists())

    def send(self, payload: str, phone: str | None) -> DeliveryResult:
        if not phone:
            return DeliveryResult(False, "missing phone number")
        if not self._available():
            return DeliveryResult(False, f"{self.binary} is not installed")
        try:
            result = subprocess.run(
                [self.binary, "-n", phone, payload],
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return DeliveryResult(False, str(exc))
        detail = (result.stderr or result.stdout or "").strip()[:200]
        return DeliveryResult(result.returncode == 0, detail)


def transport_from_name(name: str, outbox_dir: str | Path = ".sms_outbox") -> SmsTransport:
    if name == "dry-run":
        return DryRunTransport()
    if name == "file":
        return FileDropTransport(outbox_dir)
    if name == "termux":
        return TermuxSmsTransport()
    raise ValueError(f"unknown SMS transport: {name!r}")
