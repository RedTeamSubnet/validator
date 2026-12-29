"""beans-logging with its own defaults, plus a copy of every log for the Core API."""

from __future__ import annotations

import itertools
import json
import logging
import threading
import uuid
from collections import deque
from typing import TYPE_CHECKING, Any

from beans_logging import LoggerLoader, logger

from .__version__ import __version__

if TYPE_CHECKING:
    from .core_api import CoreApiClient

_THREAD_NAME = "log-sender"
_BATCH_SIZE = 50
_SEND_INTERVAL = 10.0
_RETRY_INTERVAL = 60.0

_queue: deque[dict[str, Any]] = deque(maxlen=5_000)  # Full: drops the oldest.
_seq = itertools.count()
_boot_id = uuid.uuid4().hex
_stop = threading.Event()
_thread: threading.Thread | None = None


def setup_logging(level: str) -> None:
    """Catch all logs (ours, bittensor's, any library's); print and collect them."""

    LoggerLoader(
        config={
            "level": {"base": level},
            "handlers": {
                # INFO at least, so that heartbeats always reach the Core API.
                "core_api_handler": {
                    "sink": _collect,
                    "level": "INFO",
                    "custom_serialize": True,
                }
            },
        }
    ).load()
    logging.captureWarnings(True)


def _collect(message: Any) -> None:
    """Queue one log. Runs in the thread that logs, so no network here."""

    record = message.record
    # Sending must not create more logs to send.
    if record["thread"].name == _THREAD_NAME:
        return

    entry = json.loads(message)
    entry["message"] = entry["message"][:10_000]
    if entry["error"]:
        entry["error"]["value"] = entry["error"]["value"][:10_000]
        entry["error"]["traceback"] = entry["error"]["traceback"][-10_000:]
    entry["timestamp"] = record["time"].isoformat()  # Adds milliseconds.
    entry["seq"] = next(_seq)  # A gap on the other side means lost logs.
    _queue.append(entry)


def start_sending(client: CoreApiClient) -> None:
    """Send collected logs in the background, including those logged before this."""

    global _thread
    _stop.clear()
    _thread = threading.Thread(
        target=_send_loop, args=(client,), name=_THREAD_NAME, daemon=True
    )
    _thread.start()


def stop_sending(timeout: float = 5.0) -> None:
    """Send what is left, waiting at most ``timeout`` seconds."""

    _stop.set()
    if _thread is not None:
        _thread.join(timeout)


def _send_loop(client: CoreApiClient) -> None:
    batch: list[dict[str, Any]] = []
    interval = _SEND_INTERVAL
    stopping = False
    while not stopping:
        stopping = _stop.wait(interval)
        interval = _SEND_INTERVAL
        try:
            while batch or _queue:
                while _queue and len(batch) < _BATCH_SIZE:
                    batch.append(_queue.popleft())
                client.post_logs(__version__, _boot_id, batch)
                batch = []
        except Exception as err:
            interval = _RETRY_INTERVAL
            logger.warning(f"[LOGS] Cannot send logs to the Core API: {err}")
            # Retrying a batch that the Core API finds invalid would never work.
            response = getattr(err, "response", None)
            if response is not None and response.status_code in (413, 422):
                batch = []


__all__ = ["logger", "setup_logging", "start_sending", "stop_sending"]
