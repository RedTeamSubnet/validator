"""In-memory stand-in for the only HTTP service the validator talks to.

Requests are intercepted below ``requests``, so the real client (URLs, headers,
redirects, error handling) runs in the tests. No network access is needed.

    FakeCoreApi     rest-core-api: signs wallets in, stores what the validator sends
    FakeHttp        replaces ``HTTPAdapter.send`` and records unknown URLs
"""

from __future__ import annotations

import io
import json
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Annotated, Any, cast
from urllib.parse import parse_qs, urlsplit

import requests
from bittensor.sp_core import Keypair
from pydantic import (
    AwareDatetime,
    BaseModel,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

_Id = Annotated[
    str, StringConstraints(min_length=8, max_length=64, pattern=r"^[a-zA-Z0-9_\-]+$")
]
_Uid = Annotated[int, Field(ge=0, lt=256)]
_Share = Annotated[float, Field(ge=0.0, le=1.0)]


# --- Request rules of rest-core-api (validator_weight_set and integration schemas) ---


class WeightSetItem(BaseModel):
    commit_result_id: _Id
    uid: _Uid
    validated_score: _Share
    weight: _Share


class WeightSet(BaseModel):
    validator_id: _Id
    weight_set_ref: int = Field(ge=0)
    uids: list[int] = Field(min_length=1, max_length=256)
    validated_scores: list[_Share]
    weights: list[_Share]
    items: list[WeightSetItem]
    meta: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _check_alignment(self) -> WeightSet:
        if not len(self.uids) == len(self.validated_scores) == len(self.weights):
            raise ValueError("uids, validated_scores and weights differ in length")
        if len(set(self.uids)) != len(self.uids):
            raise ValueError("uids must be unique")
        if not {item.uid for item in self.items} <= set(self.uids):
            raise ValueError("item uid is not in uids")
        return self


class LogSource(BaseModel):
    name: str | None = Field(default=None, max_length=256)
    id: int | None = None


class LogError(BaseModel):
    type: str = Field(max_length=256)
    value: str = Field(max_length=32_768)
    traceback: str = Field(max_length=65_536)


class LogEntry(BaseModel):
    timestamp: AwareDatetime
    level: str = Field(min_length=1, max_length=32)
    level_no: int = Field(ge=0, le=1000)
    message: str = Field(max_length=32_768)
    name: str | None = Field(default=None, max_length=256)
    file: str | None = Field(default=None, max_length=256)
    line: int | None = Field(default=None, ge=0)
    process: LogSource | None = None
    thread_name: LogSource | None = None
    error: LogError | None = None
    seq: int = Field(ge=0)


class LogBatch(BaseModel):
    validator_version: str = Field(min_length=1, max_length=64)
    boot_id: str = Field(min_length=1, max_length=64)
    logs: list[LogEntry] = Field(min_length=1, max_length=500)


# --- Services ---


@dataclass(frozen=True)
class Call:
    """One HTTP request made by the code under test."""

    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    json: Any
    timeout: Any


Reply = tuple[int, Any]


def error_body(message: str) -> dict[str, Any]:
    return {"message": message, "data": None, "links": {}, "meta": {}, "error": message}


class FakeClock:
    """Replaces the ``time`` module in one module under test."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def monotonic(self) -> float:
        return self.now


class FakeCoreApi:
    """Small in-memory rest-core-api with its authentication and request rules."""

    TOKEN_SECONDS = 900
    # Declared as "/" under a router prefix: FastAPI redirects the bare path.
    REDIRECTED = ("/neurons", "/validator-weight-sets")

    def __init__(self, base_url: str, clock: FakeClock) -> None:
        self.base_url = base_url
        self.clock = clock
        self.calls: list[Call] = []
        self.neurons: list[dict[str, Any]] = []
        self.matrix: dict[str, Any] = {"refreshed_at": None, "entries": []}
        self.weight_sets: list[dict[str, Any]] = []
        self.log_batches: list[dict[str, Any]] = []
        self.sign_ins = 0
        self._nonces: dict[str, str] = {}
        self._tokens: dict[str, float] = {}
        self._overrides: dict[str, list[Reply | Exception]] = defaultdict(list)

    def add_neuron(self, neuron_id: str, uid: int, hotkey_address: str) -> None:
        self.neurons.append(
            {"id": neuron_id, "uid": uid, "hotkey_address": hotkey_address}
        )

    def set_matrix(self, *rows: tuple[int, str, float], refreshed_at: str | None):
        """Publish a matrix, grouped into one entry per UID like the real service."""
        entries: dict[int, dict[str, Any]] = {}
        for uid, commit_result_id, score in rows:
            entry = entries.setdefault(
                uid, {"uid": uid, "score": 0.0, "commit_results": []}
            )
            entry["score"] += score
            entry["commit_results"].append(
                {"commit_result_id": commit_result_id, "score": score}
            )
        self.matrix = {"refreshed_at": refreshed_at, "entries": list(entries.values())}

    def reply_next(self, path: str, *replies: Reply | Exception) -> None:
        """Answer the next requests to ``path`` with these, then behave normally."""
        self._overrides[path] += replies

    def calls_to(self, path: str) -> list[Call]:
        return [call for call in self.calls if call.path == path]

    def logged_messages(self) -> list[str]:
        return [
            entry["message"] for batch in self.log_batches for entry in batch["logs"]
        ]

    def handle(self, call: Call) -> Reply:
        self.calls.append(call)
        if self._overrides[call.path]:
            reply = self._overrides[call.path].pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        if call.path in self.REDIRECTED:
            return 307, None

        match call.method, call.path:
            case "POST", "/auth/wallet/challenge":
                return self._challenge(call.json["ss58_address"])
            case "POST", "/auth/wallet/verify":
                return self._verify(**call.json)
        if not self._is_authenticated(call):
            return 401, error_body("Invalid access token!")

        match call.method, call.path:
            case "GET", "/integration/validator/weight-matrix":
                return 200, self.matrix
            case "GET", "/neurons/":
                address = call.query["hotkey_address"][0]
                found = [n for n in self.neurons if n["hotkey_address"] == address]
                return 200, {"message": "Neurons.", "data": found}
            case "POST", "/validator-weight-sets/":
                return self._store(call, WeightSet, self.weight_sets)
            case "POST", "/integration/validator/logs":
                return self._store(call, LogBatch, self.log_batches)
        return 404, error_body("Not Found")

    def _challenge(self, address: str) -> Reply:
        if not any(n["hotkey_address"] == address for n in self.neurons):
            return 401, error_body("Invalid hotkey address!")
        nonce = f"nonce{len(self._nonces):059d}"
        self._nonces[nonce] = address
        return 200, {"id": "wac-1", "nonce": nonce, "hotkey_address": address}

    def _verify(self, nonce: str, signature: str, ss58_address: str) -> Reply:
        # A nonce works once, and only for the hotkey that asked for it.
        known = self._nonces.get(nonce) == ss58_address
        self._nonces[nonce] = "used"
        if not known or not Keypair(ss58_address=ss58_address).verify(
            nonce.encode(), bytes.fromhex(signature)
        ):
            return 401, error_body("Invalid wallet challenge!")
        self.sign_ins += 1
        token = f"wallet-token-{self.sign_ins}"
        self._tokens[token] = self.clock.now + self.TOKEN_SECONDS
        return 200, {
            "token_type": "bearer",  # nosec B105
            "access_token": token,
            "expires_in": self.TOKEN_SECONDS,
            "scopes": ["neurons:read", "integration-validator:read"],
        }

    def _is_authenticated(self, call: Call) -> bool:
        scheme, _, token = call.headers.get("Authorization", "").partition(" ")
        return scheme == "Bearer" and self._tokens.get(token, 0) > self.clock.now

    @staticmethod
    def _store(
        call: Call, schema: type[BaseModel], rows: list[dict[str, Any]]
    ) -> Reply:
        try:
            schema.model_validate(call.json)
        except ValidationError as err:
            return 422, error_body(f"Validation error! {err}")
        rows.append(call.json)
        return 201, {"message": "Created.", "data": {"id": "row-1", **call.json}}


class FakeHttp:
    """Replacement for ``HTTPAdapter.send`` that knows only the fake Core API."""

    def __init__(self, core_api: FakeCoreApi) -> None:
        self.core_api = core_api
        self.unexpected: list[str] = []

    def send(
        self, request: requests.PreparedRequest, timeout: Any = None, **_kwargs: Any
    ) -> requests.Response:
        request_url = request.url or ""
        base_url = self.core_api.base_url
        if not request_url.startswith(f"{base_url}/"):
            # The validator catches most exceptions, so the fixture reports these later.
            self.unexpected.append(f"{request.method} {request_url}")
            raise requests.ConnectionError(f"No fake service for {request_url}")

        url = urlsplit(request_url.removeprefix(base_url))
        status, body = self.core_api.handle(
            Call(
                method=request.method or "",
                path=url.path,
                query=parse_qs(url.query),
                headers={key: str(value) for key, value in request.headers.items()},
                json=json.loads(cast(bytes, request.body)) if request.body else None,
                timeout=timeout,
            )
        )
        response = requests.Response()
        response.status_code = status
        response.url = request_url
        response.request = request
        response.encoding = "utf-8"
        if status == 307:
            query = f"?{url.query}" if url.query else ""
            response.headers["Location"] = f"{base_url}{url.path}/{query}"
        text = body if isinstance(body, str) else json.dumps(body)
        response.raw = io.BytesIO(text.encode())
        return response


def iter_records(records: list[Any], level: str) -> Iterator[str]:
    """Messages logged at exactly this level."""
    return (r["message"] for r in records if r["level"].name == level)
