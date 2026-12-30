from unittest.mock import Mock

import pytest
import requests

from src.validator import core_api
from src.validator.core_api import CoreApiClient


@pytest.fixture
def server(monkeypatch):
    """Counts sign-ins and answers uploads with ``status``."""
    state = Mock(sign_ins=0, status=201, now=1000.0)

    def reply(status, payload):
        response = requests.Response()
        response.status_code = status
        response.json = lambda **_kwargs: payload
        return response

    def post(url, **_kwargs):
        if url.endswith("/challenge"):
            return reply(200, {"data": {"nonce": "abc"}})
        state.sign_ins += 1
        token = {"access_token": f"token-{state.sign_ins}", "expires_in": 900}
        return reply(200, {"data": token})

    monkeypatch.setattr(core_api.requests, "post", post)
    monkeypatch.setattr(
        core_api.requests, "request", lambda *_a, **_k: reply(state.status, {})
    )
    monkeypatch.setattr(core_api.time, "monotonic", lambda: state.now)
    return state


@pytest.fixture
def client():
    hotkey = Mock(ss58_address="5Hot")
    hotkey.sign.return_value = b"\x01"
    return CoreApiClient("http://core/api/v1", hotkey)


def test_token_is_reused_until_shortly_before_expiry(server, client):
    for _ in range(5):
        client.post_logs("1.0.0", "boot", [])
    assert server.sign_ins == 1

    server.now += 850
    client.post_logs("1.0.0", "boot", [])
    assert server.sign_ins == 2


@pytest.mark.parametrize("status", [401, 403])
def test_refused_token_is_replaced_on_next_request(server, client, status):
    server.status = status
    with pytest.raises(requests.HTTPError):
        client.post_logs("1.0.0", "boot", [])

    server.status = 201
    client.post_logs("1.0.0", "boot", [])
    assert server.sign_ins == 2
