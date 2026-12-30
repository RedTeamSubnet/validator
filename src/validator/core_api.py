"""Wallet-authenticated Core API client for validator weight matrices."""

from __future__ import annotations

import datetime as dt
import time
from dataclasses import dataclass
from typing import Any

import requests
from bittensor.sp_core import Keypair

from .logger import logger

_MAX_LOGGED_BODY = 2_000


@dataclass(frozen=True)
class MatrixRow:
    """One miner commit result's contribution to a UID's score."""

    uid: int
    commit_result_id: str
    score: float


@dataclass(frozen=True)
class WeightMatrix:
    refreshed_at: dt.datetime
    rows: tuple[MatrixRow, ...]

    @property
    def entries(self) -> dict[int, float]:
        """Total score per UID, summed across its commit results."""
        totals: dict[int, float] = {}
        for row in self.rows:
            totals[row.uid] = totals.get(row.uid, 0.0) + row.score
        return totals

    def age_seconds(self, now: dt.datetime | None = None) -> float:
        now = now or dt.datetime.now(dt.timezone.utc)
        return max((now - self.refreshed_at).total_seconds(), 0.0)


class CoreApiClient:
    """Fetch the Core API's already-aggregated validator weight matrix."""

    def __init__(
        self,
        base_url: str,
        hotkey: Keypair,  # pyright: ignore[reportInvalidTypeForm]  # alias of an untyped native class
        timeout: int = 30,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.hotkey = hotkey
        self.timeout = timeout
        self._token: str | None = None
        self._token_expires_at = 0.0

    def fetch_weight_matrix(self) -> WeightMatrix:
        payload = self._request("GET", "integration/validator/weight-matrix")
        return WeightMatrix(
            refreshed_at=self._parse_datetime(payload["refreshed_at"]),
            rows=tuple(
                MatrixRow(
                    uid=int(entry["uid"]),
                    commit_result_id=str(result["commit_result_id"]),
                    score=float(result["score"]),
                )
                for entry in payload["entries"]
                for result in entry.get("commit_results", [])
            ),
        )

    def get_neuron_id(self, hotkey_address: str) -> str | None:
        """Look up the neuron ID for a given hotkey SS58 address."""
        data = self._request(
            "GET", "neurons", params={"hotkey_address": hotkey_address}
        )
        if isinstance(data, list) and data:
            return data[0]["id"]
        return None

    def post_weight_set(
        self,
        validator_id: str,
        weight_set_ref: int,
        uids: list[int],
        validated_scores: list[float],
        weights: list[float],
        items: list[dict[str, Any]],
        validator_uid: int,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """POST one validator weight set to the Core API.

        ``uids``, ``validated_scores`` and ``weights`` are aligned by index.
        Each item has ``commit_result_id``, ``uid``, ``validated_score`` and ``weight``.
        """
        payload = {
            "validator_id": validator_id,
            "weight_set_ref": int(weight_set_ref),
            "uids": [int(uid) for uid in uids],
            "validated_scores": [float(s) for s in validated_scores],
            "weights": [float(w) for w in weights],
            "items": [
                {
                    "commit_result_id": str(item["commit_result_id"]),
                    "uid": int(item["uid"]),
                    "validated_score": float(item["validated_score"]),
                    "weight": float(item["weight"]),
                }
                for item in items
            ],
            "meta": {"validator_uid": int(validator_uid), **(meta or {})},
        }
        return self._request("POST", "validator-weight-sets", json=payload)

    def post_logs(
        self, validator_version: str, boot_id: str, logs: list[dict[str, Any]]
    ) -> None:
        self._request(
            "POST",
            "integration/validator/logs",
            json={
                "validator_version": validator_version,
                "boot_id": boot_id,
                "logs": logs,
            },
        )

    @staticmethod
    def _parse_datetime(value: str) -> dt.datetime:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(dt.timezone.utc)

    def _request(
        self,
        method: str,
        path: str,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        url = f"{self.base_url}/{path.lstrip('/')}"
        response = requests.request(
            method,
            url,
            headers={"Authorization": f"Bearer {self._access_token()}"},
            json=json,
            params=params,
            timeout=self.timeout,
        )
        logger.log(
            "DEBUG" if response.ok else "ERROR",
            f"[Core API] {method} {url} -> {response.status_code}: "
            f"{response.text[:_MAX_LOGGED_BODY]}",
        )
        if response.status_code in (401, 403):
            self._token = None  # Sign in again on the next request.
        response.raise_for_status()
        payload = response.json()
        return payload.get("data", payload)

    def _access_token(self) -> str:
        """Return the current token, signing in only when it is about to expire."""
        if self._token is not None and time.monotonic() < self._token_expires_at:
            return self._token

        address = self.hotkey.ss58_address
        challenge = requests.post(
            f"{self.base_url}/auth/wallet/challenge",
            json={"ss58_address": address},
            timeout=self.timeout,
        )
        challenge.raise_for_status()
        challenge_payload = challenge.json()
        challenge_data = challenge_payload.get("data", challenge_payload)
        nonce = challenge_data["nonce"]

        verified = requests.post(
            f"{self.base_url}/auth/wallet/verify",
            json={
                "nonce": nonce,
                "signature": self.hotkey.sign(nonce).hex(),
                "ss58_address": address,
            },
            timeout=self.timeout,
        )
        verified.raise_for_status()
        verified_payload = verified.json()
        token_data = verified_payload.get("data", verified_payload)
        self._token_expires_at = time.monotonic() + token_data.get("expires_in", 0) - 60
        token: str = token_data["access_token"]
        self._token = token
        return token


__all__ = ["CoreApiClient", "WeightMatrix"]
