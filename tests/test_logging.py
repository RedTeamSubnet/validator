import logging
import threading
import time
from typing import cast
from unittest.mock import Mock

import pytest
import requests

from src.validator import __version__
from src.validator import logger as logger_module
from src.validator.core_api import CoreApiClient
from src.validator.logger import logger, setup_logging, start_sending, stop_sending

from .fakes import error_body

pytestmark = pytest.mark.usefixtures("fresh_logging")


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


def test_real_client_ships_logs_the_core_api_accepts(core, client):
    setup_logging("INFO")
    for index in range(120):
        logger.info(f"log {index}")
    try:
        raise ValueError("boom")
    except ValueError:
        logger.exception("crashed")
    logger.exception("no active exception")

    start_sending(client)
    stop_sending()

    # The fake validates each batch like the Core API; refused ones are not stored.
    assert core.logged_messages() == [
        *(f"log {index}" for index in range(120)),
        "crashed",
        "no active exception",
    ]
    assert [len(batch["logs"]) for batch in core.log_batches] == [50, 50, 22]
    assert {batch["boot_id"] for batch in core.log_batches} == {logger_module._boot_id}
    assert {b["validator_version"] for b in core.log_batches} == {__version__}
    seqs = [entry["seq"] for batch in core.log_batches for entry in batch["logs"]]
    assert seqs == list(range(seqs[0], seqs[0] + 122))


def test_expired_token_is_renewed_without_losing_logs(core, client):
    core.reply_next("/integration/validator/logs", (401, error_body("Expired")))
    setup_logging("INFO")
    logger.info("important")

    start_sending(client)
    wait_for(lambda: core.log_batches)
    stop_sending()

    assert core.logged_messages() == ["important"]
    assert core.sign_ins == 2


def test_oversized_batch_is_dropped_so_later_logs_get_through(core, client):
    core.reply_next("/integration/validator/logs", (413, "Too large"))
    setup_logging("INFO")
    logger.info("poison")

    start_sending(client)
    wait_for(lambda: core.calls_to("/integration/validator/logs"))
    logger.info("healthy")
    wait_for(lambda: core.log_batches)

    assert core.logged_messages() == ["healthy"]


def test_huge_logs_are_cut_to_what_the_core_api_accepts(core, client):
    # Two functions, because Python shortens the traceback of a single repeated one.
    def ping(depth):
        pong(depth - 1)

    def pong(depth):
        if depth:
            ping(depth)
        raise ValueError("v" * 40_000)

    setup_logging("INFO")
    try:
        ping(100)
    except ValueError:
        logger.exception("m" * 40_000)

    start_sending(client)
    stop_sending()

    (entry,) = core.log_batches[0]["logs"]
    assert entry["message"] == "m" * 10_000
    assert entry["error"]["value"] == "v" * 10_000
    assert len(entry["error"]["traceback"]) == 10_000
    # The end is kept: it shows where the error was raised.
    assert entry["error"]["traceback"].rstrip().endswith('ValueError("v" * 40_000)')


def test_stop_makes_one_last_attempt_when_the_core_api_is_down(core, client):
    setup_logging("INFO")
    logger.info("last words")
    core.reply_next("/auth/wallet/challenge", *[requests.ConnectionError("down")] * 99)
    logger_module._SEND_INTERVAL = logger_module._RETRY_INTERVAL = 60  # Undone later.

    start_sending(client)
    stop_sending()

    assert logger_module._thread is not None
    assert not logger_module._thread.is_alive()
    assert len(core.calls) == 1
