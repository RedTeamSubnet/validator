import datetime as dt
from typing import Any
from unittest.mock import Mock

import numpy as np
import pytest
import requests

from src.validator.core_api import CoreApiClient, MatrixRow, WeightMatrix

from .fakes import error_body, iter_records

NOW = "2026-10-05T22:45:11+00:00"


@pytest.fixture(autouse=True)
def published_matrix(core):
    core.set_matrix((1, "cr-000001", 1.0), refreshed_at=NOW)


def log_entry(**fields: Any) -> dict[str, Any]:
    entry = {"timestamp": NOW, "level": "INFO", "level_no": 20, "message": "hi"}
    return {**entry, "seq": 0, **fields}


def test_fetch_weight_matrix_parses_endpoint_contract():
    client = CoreApiClient("https://core.example/api/v1", Mock())
    client._request = request = Mock(
        return_value={
            "refreshed_at": "2026-10-05T22:45:11.003Z",
            "entries": [
                {
                    "uid": 0,
                    "score": 0,
                    "commit_results": [{"commit_result_id": "cr-0", "score": 0}],
                },
                {
                    "uid": 7,
                    "score": 0.75,
                    "commit_results": [{"commit_result_id": "cr-7", "score": 0.75}],
                },
            ],
        }
    )

    matrix = client.fetch_weight_matrix()

    assert matrix.refreshed_at == dt.datetime(
        2026, 10, 5, 22, 45, 11, 3000, tzinfo=dt.timezone.utc
    )
    assert matrix.entries == {0: 0.0, 7: 0.75}
    assert [row.commit_result_id for row in matrix.rows] == ["cr-0", "cr-7"]
    request.assert_called_once_with("GET", "integration/validator/weight-matrix")


MATRIX_PATH = "/integration/validator/weight-matrix"
CHALLENGE_PATH = "/auth/wallet/challenge"
VERIFY_PATH = "/auth/wallet/verify"


def test_first_request_signs_in_with_the_wallet(core, client, hotkey):
    client.fetch_weight_matrix()

    challenge, verify, fetch = core.calls
    address = hotkey.ss58_address
    assert (challenge.method, challenge.path) == ("POST", CHALLENGE_PATH)
    assert challenge.json == {"ss58_address": address}
    # The fake checks the signature with the real key, like the Core API does.
    assert (verify.method, verify.path) == ("POST", VERIFY_PATH)
    assert verify.json.keys() == {"nonce", "signature", "ss58_address"}
    assert "Authorization" not in challenge.headers | verify.headers
    assert (fetch.method, fetch.path) == ("GET", MATRIX_PATH)
    assert fetch.headers["Authorization"] == "Bearer wallet-token-1"
    assert fetch.json is None and fetch.query == {}
    assert {call.timeout for call in core.calls} == {7}


def test_fetch_weight_matrix_over_http(core, client):
    core.set_matrix(
        (1, "cr-a", 0.25),
        (1, "cr-b", 0.5),
        (4, "cr-c", 1.5),
        refreshed_at="2026-10-06T03:45:11+05:00",
    )

    matrix = client.fetch_weight_matrix()

    assert matrix.refreshed_at.isoformat() == "2026-10-05T22:45:11+00:00"
    assert matrix.rows == (
        MatrixRow(1, "cr-a", 0.25),
        MatrixRow(1, "cr-b", 0.5),
        MatrixRow(4, "cr-c", 1.5),
    )
    assert matrix.entries == {1: 0.75, 4: 1.5}


def test_base_url_may_end_with_a_slash(core, hotkey):
    client = CoreApiClient(f"{core.base_url}/", hotkey)

    client.post_logs("1.0.0", "boot", [log_entry()])

    assert core.calls[-1].path == "/integration/validator/logs"


def test_get_neuron_id_filters_by_hotkey(core, client, hotkey):
    core.neurons.insert(0, {"id": "neu-other", "uid": 1, "hotkey_address": "5Other"})

    assert client.get_neuron_id(hotkey.ss58_address) == "neu-validator"
    assert core.calls[-1].method == "GET"
    assert core.calls[-1].query == {"hotkey_address": [hotkey.ss58_address]}
    assert client.get_neuron_id("5Unknown") is None


def test_post_weight_set_sends_plain_json_and_survives_the_redirect(core, client):
    created = client.post_weight_set(
        validator_id="neu-validator",
        weight_set_ref=np.int64(1000),
        uids=list(np.array([1, 4])),
        validated_scores=list(np.array([0.5, 1.0], dtype=np.float32)),
        weights=list(np.array([0.25, 0.75])),
        items=[
            {
                "commit_result_id": "cr-000001",
                "uid": np.int64(4),
                "validated_score": np.float32(1.0),
                "weight": np.float64(0.75),
                "ignored": "not part of the contract",
            }
        ],
        validator_uid=2,
        meta={"source": "api"},
    )

    expected = {
        "validator_id": "neu-validator",
        "weight_set_ref": 1000,
        "uids": [1, 4],
        "validated_scores": [0.5, 1.0],
        "weights": [0.25, 0.75],
        "items": [
            {
                "commit_result_id": "cr-000001",
                "uid": 4,
                "validated_score": 1.0,
                "weight": 0.75,
            }
        ],
        "meta": {"validator_uid": 2, "source": "api"},
    }
    assert core.weight_sets == [expected]
    assert created == {"id": "row-1", **expected}  # Unwrapped from "data".
    # FastAPI answers 307 without the trailing slash; method, body and token are kept.
    first, second = core.calls[-2:]
    assert (first.path, second.path) == (
        "/validator-weight-sets",
        "/validator-weight-sets/",
    )
    assert (second.method, second.json) == ("POST", expected)
    assert second.headers["Authorization"] == first.headers["Authorization"]


def test_post_logs_sends_the_batch(core, client):
    client.post_logs("2.4.0", "boot-1", [log_entry(seq=3)])

    assert core.calls[-1].method == "POST"
    assert core.log_batches == [
        {
            "validator_version": "2.4.0",
            "boot_id": "boot-1",
            "logs": [log_entry(seq=3)],
        }
    ]


@pytest.mark.parametrize("status", [401, 403, 404, 409, 422, 500, 503])
def test_http_error_is_raised_and_its_body_logged(core, client, records, status):
    body = "reason " + "x" * 5_000
    core.reply_next(MATRIX_PATH, (status, body))

    with pytest.raises(requests.HTTPError, match=f"^{status} "):
        client.fetch_weight_matrix()

    (message,) = iter_records(records, "ERROR")
    assert message == (
        f"[Core API] GET {core.base_url}{MATRIX_PATH} -> {status}: {body[:2_000]}"
    )


@pytest.mark.parametrize("status", [404, 422, 500, 503])
def test_token_survives_errors_that_are_not_about_it(core, client, status):
    core.reply_next(MATRIX_PATH, (status, error_body("failed")))
    with pytest.raises(requests.HTTPError):
        client.fetch_weight_matrix()

    client.fetch_weight_matrix()

    assert core.sign_ins == 1


@pytest.mark.parametrize(
    "error",
    [
        requests.ConnectionError("connection refused"),
        requests.ConnectTimeout("connect timed out"),
        requests.ReadTimeout("read timed out"),
    ],
    ids=lambda error: type(error).__name__,
)
@pytest.mark.parametrize("path", [CHALLENGE_PATH, VERIFY_PATH, MATRIX_PATH])
def test_connection_failure_is_raised_and_next_request_recovers(
    core, client, path, error
):
    core.reply_next(path, error)

    with pytest.raises(type(error)):
        client.fetch_weight_matrix()

    assert core.calls[-1].path == path  # Nothing is sent after the failure.
    client.fetch_weight_matrix()
    assert core.sign_ins == 1


@pytest.mark.parametrize("path", [CHALLENGE_PATH, VERIFY_PATH])
@pytest.mark.parametrize("status", [401, 422, 500])
def test_failed_sign_in_sends_no_request_and_is_retried(core, client, path, status):
    core.reply_next(path, (status, error_body("refused")))

    with pytest.raises(requests.HTTPError, match=f"^{status} "):
        client.fetch_weight_matrix()

    assert core.calls_to(MATRIX_PATH) == []
    client.fetch_weight_matrix()
    assert core.calls_to(MATRIX_PATH)[0].headers["Authorization"] == (
        "Bearer wallet-token-1"
    )


def test_unregistered_hotkey_cannot_sign_in(core, client):
    core.neurons.clear()

    with pytest.raises(requests.HTTPError, match="^401 "):
        client.fetch_weight_matrix()


def test_token_expired_on_the_server_is_replaced(core, client, clock):
    client.fetch_weight_matrix()
    core._tokens.clear()  # E.g. the Core API rotated its signing key.

    with pytest.raises(requests.HTTPError):
        client.fetch_weight_matrix()
    client.fetch_weight_matrix()

    assert core.sign_ins == 2


@pytest.mark.parametrize("expires_in", [{}, {"expires_in": 60}])
def test_token_without_usable_lifetime_is_not_reused(core, client, expires_in):
    token = {"access_token": "short", **expires_in}  # nosec B105
    core.reply_next(VERIFY_PATH, (200, token), (200, token))
    core.reply_next(MATRIX_PATH, *[(200, core.matrix | {"refreshed_at": NOW})] * 2)

    client.fetch_weight_matrix()
    client.fetch_weight_matrix()

    assert len(core.calls_to(VERIFY_PATH)) == 2


@pytest.mark.parametrize(
    ("path", "body", "error"),
    [
        (CHALLENGE_PATH, {}, KeyError),
        (CHALLENGE_PATH, "<html>gateway</html>", ValueError),
        (VERIFY_PATH, {"expires_in": 900}, KeyError),
        (MATRIX_PATH, "<html>gateway</html>", ValueError),
        (MATRIX_PATH, "", ValueError),
        (MATRIX_PATH, {"entries": []}, KeyError),
        (MATRIX_PATH, {"refreshed_at": "2026-10-05T22:45:11Z"}, KeyError),
        (MATRIX_PATH, {"refreshed_at": "yesterday", "entries": []}, ValueError),
        (
            MATRIX_PATH,
            {
                "refreshed_at": "2026-10-05T22:45:11Z",
                "entries": [
                    {"uid": 1, "commit_results": [{"commit_result_id": "cr-1"}]}
                ],
            },
            KeyError,
        ),
    ],
)
def test_malformed_response_is_an_error_not_an_empty_matrix(
    core, client, path, body, error
):
    core.reply_next(path, (200, body))

    with pytest.raises(error):
        client.fetch_weight_matrix()

    client.fetch_weight_matrix()  # No broken token or state is kept.


def test_credentials_are_never_logged(core, client, records):
    client.fetch_weight_matrix()
    core.reply_next(MATRIX_PATH, (401, error_body("Invalid access token!")))
    with pytest.raises(requests.HTTPError):
        client.fetch_weight_matrix()

    logged = "\n".join(record["message"] for record in records)
    assert MATRIX_PATH in logged
    verify = core.calls_to(VERIFY_PATH)[0].json
    for secret in ("wallet-token-1", verify["nonce"], verify["signature"]):
        assert secret not in logged


@pytest.mark.parametrize(("offset", "age"), [(90, 90.0), (-30, 0.0)])
def test_matrix_age_is_never_negative(offset, age):
    now = dt.datetime(2026, 10, 5, tzinfo=dt.timezone.utc)
    matrix = WeightMatrix(refreshed_at=now - dt.timedelta(seconds=offset), rows=())

    assert matrix.age_seconds(now) == age
