import logging
import os
import socket

import pytest
from bittensor.sp_core import Keypair
from requests.adapters import HTTPAdapter

# Before the validator package is imported: it loads the developer's `.env` on import.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

from src.validator import core_api as core_api_module  # noqa: E402
from src.validator import logger as logger_module  # noqa: E402
from src.validator.core_api import CoreApiClient  # noqa: E402

from .fakes import FakeClock, FakeCoreApi, FakeHttp  # noqa: E402

CORE_URL = "https://core.example/api/v1"

logger = logging.getLogger(__name__)


@pytest.fixture(scope="session", autouse=True)
def setup_and_teardown():
    # Equivalent of setUp
    logger.info("Setting up...")

    yield  # This is where the testing happens!

    # Equivalent of tearDown
    logger.info("Tearing down!")


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch, tmp_path):
    """Hide the developer's settings, and keep relative paths out of the repo."""
    for key in list(os.environ):
        if key.startswith("RT_") or key in {"ENV", "DEBUG"}:
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)


@pytest.fixture(autouse=True)
def network_guard(monkeypatch):
    """Block every real connection and fail the test that tried to open one.

    The validator catches most exceptions, so raising alone would go unnoticed:
    attempts are also recorded and checked when the test ends.
    """
    attempts: list[str] = []

    def block(name, real):
        def blocked(*args, **kwargs):
            if isinstance(args[0], socket.socket) and args[0].family == getattr(
                socket, "AF_UNIX", None
            ):
                return real(*args, **kwargs)  # Local pipes, e.g. of asyncio.
            attempts.append(f"{name}{args[-2:]}")
            raise OSError(f"Network access is blocked in tests: {name}{args[-2:]}")

        return blocked

    for name in ("connect", "connect_ex", "sendto"):
        real = getattr(socket.socket, name)
        monkeypatch.setattr(socket.socket, name, block(name, real))
    monkeypatch.setattr(socket, "getaddrinfo", block("getaddrinfo", None))

    yield attempts

    assert not attempts, f"Test tried to use the network: {attempts}"


@pytest.fixture
def clock(monkeypatch):
    """Controls when the client considers its token expired."""
    fake_clock = FakeClock()
    monkeypatch.setattr(core_api_module, "time", fake_clock)
    return fake_clock


@pytest.fixture
def hotkey():
    """A real key pair (public development key), so signatures are really checked."""
    return Keypair.create_from_uri("//Alice")


@pytest.fixture
def core(monkeypatch, clock, hotkey):
    """Route all HTTP traffic to a fake Core API that knows this validator."""
    fake_core = FakeCoreApi(CORE_URL, clock)
    fake_core.add_neuron("neu-validator", uid=2, hotkey_address=hotkey.ss58_address)
    http = FakeHttp(fake_core)
    monkeypatch.setattr(
        HTTPAdapter,
        "send",
        lambda _adapter, request, **kwargs: http.send(request, **kwargs),
    )
    yield fake_core
    assert not http.unexpected, f"Requests to unknown services: {http.unexpected}"


@pytest.fixture
def client(core, hotkey):
    return CoreApiClient(CORE_URL, hotkey, timeout=7)


@pytest.fixture
def records():
    """Everything logged through the validator's logger, as loguru records."""
    found = []
    sink = logger_module.logger.add(lambda m: found.append(m.record), level="DEBUG")
    yield found
    logger_module.logger.remove(sink)


@pytest.fixture
def fresh_logging(monkeypatch):
    """Fast log shipping, an empty queue, and the logging setup undone afterwards."""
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
    logger_module.stop_sending(1)
    logger_module.logger.remove()
    logging.captureWarnings(False)
    root.handlers, root.level = root_state
    for item, handlers, propagate in child_states:
        item.handlers, item.propagate = handlers, propagate
