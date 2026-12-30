"""The safety net itself: no test may reach a real service."""

import socket

import pytest
import requests


@pytest.mark.parametrize(
    "connect",
    [
        lambda: requests.get("https://api.theredteam.io/api/v1/neurons", timeout=1),
        lambda: requests.get("http://127.0.0.1:9/", timeout=1),
        lambda: socket.create_connection(("192.0.2.1", 443), timeout=1),
        lambda: socket.socket().connect(("192.0.2.1", 443)),
        lambda: socket.socket().connect_ex(("192.0.2.1", 443)),
    ],
    ids=["https", "loopback", "create_connection", "connect", "connect_ex"],
)
def test_real_connections_are_blocked_and_reported(network_guard, connect):
    with pytest.raises(OSError, match="Network access is blocked"):
        connect()

    assert network_guard
    network_guard.clear()  # Otherwise the guard fails this test, as it should.
