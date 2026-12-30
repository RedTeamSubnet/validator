import logging
import threading
import time
from typing import cast
from unittest.mock import Mock

import pytest
import requests

from src.validator import logger as logger_module
from src.validator.core_api import CoreApiClient
from src.validator.logger import logger, setup_logging, start_sending, stop_sending


@pytest.fixture(autouse=True)
def fresh_logging(monkeypatch):
    monkeypatch.setattr(logger_module, "_SEND_INTERVAL", 0.01)
    monkeypatch.setattr(logger_module, "_RETRY_INTERVAL", 0.01)
    logger_module._queue.clear()
    root = logging.getLogger()
    root_state = root.handlers[:], root.level
    child_states = [
        (item, item.handlers[:], item.propagate)
        for item in logging.root.manager.loggerDict.values()
        if isinstance(item, logging.Logger)
    ]
    yield
    stop_sending(1)
    logger.remove()
    logging.captureWarnings(False)
    root.handlers, root.level = root_state
    for item, handlers, propagate in child_states:
        item.handlers, item.propagate = handlers, propagate


class FakeClient:
    def __init__(self, *errors):
        self.errors = list(errors)
        self.sent = []

    def post_logs(self, _version, _boot_id, logs):
        # Like requests/urllib3, which log from the sender thread.
        logging.getLogger("urllib3").warning("sender noise")
        if self.errors:
            raise self.errors.pop(0)
        self.sent += [entry["message"] for entry in logs]


def http_error(status):
    return requests.HTTPError(str(status), response=Mock(status_code=status))


def wait_for(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "condition not met in time"
        time.sleep(0.01)


def test_collects_logs_of_every_library_with_details(capfd):
    setup_logging("WARNING")
    logger.info("[HEARTBEAT]")
    logging.getLogger("bittensor.chain").error("chain {down}")
    try:
        raise ValueError("boom")
    except ValueError:
        logger.exception("crashed")

    beat, chain, crash = logger_module._queue
    assert beat["message"] == "[HEARTBEAT]"  # Sent even if the console hides it.
    assert chain["message"] == "chain {down}" and chain["level"] == "ERROR"
    assert chain["file"] == "test_logging.py" and chain["line"] > 0
    assert crash["error"]["type"] == "ValueError"
    assert "test_logging.py" in crash["error"]["traceback"]
    assert crash["seq"] == beat["seq"] + 2

    stdout, stderr = capfd.readouterr()
    assert "HEARTBEAT" not in stdout and "chain {down}" in stderr


def test_sends_in_order_and_retries_without_loss():
    setup_logging("INFO")
    logger.info("before start")
    client = FakeClient(requests.ConnectionError("down"), http_error(500))
    start_sending(cast(CoreApiClient, client))
    wait_for(lambda: client.sent)
    logger.info("Validator stopped")
    stop_sending()

    # Nothing lost or repeated, and the sender's own logs are not sent.
    assert client.sent == ["before start", "Validator stopped"]


def test_invalid_batch_is_dropped_so_later_logs_get_through():
    setup_logging("INFO")
    logger.info("poison")
    client = FakeClient(http_error(422))
    start_sending(cast(CoreApiClient, client))
    wait_for(lambda: not client.errors)
    logger.info("healthy")
    wait_for(lambda: client.sent)

    assert client.sent == ["healthy"]


def test_hanging_core_api_does_not_slow_down_logging():
    setup_logging("INFO")
    release = threading.Event()
    client = Mock()
    client.post_logs.side_effect = lambda *_: release.wait()
    logger.info("first")
    start_sending(client)
    wait_for(lambda: client.post_logs.called)

    durations = []
    for index in range(6_000):
        started = time.perf_counter()
        logger.info(f"log {index}")
        durations.append(time.perf_counter() - started)
    assert sorted(durations)[3_000] < 0.001
    assert len(logger_module._queue) == 5_000  # Bounded; the oldest are dropped.
    assert logger_module._queue[-1]["message"] == "log 5999"

    started = time.perf_counter()
    stop_sending(0.2)
    assert time.perf_counter() - started < 1
    release.set()
