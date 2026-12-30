"""Single-purpose validator: fetch a global matrix and publish chain weights."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable
from typing import TypeVar

import bittensor as bt
import numpy as np
import requests

from ._base import BaseValidator
from .cache import ValidatorCache
from .core_api import CoreApiClient, WeightMatrix
from .logger import logger

T = TypeVar("T")

# Seconds to wait before each repeated Core API request.
_RETRY_DELAYS = (10.0, 30.0, 60.0)


def _http_status(err: Exception) -> int | None:
    response = getattr(err, "response", None)
    return None if response is None else response.status_code


def _is_retryable(err: requests.RequestException) -> bool:
    """Whether the same request may succeed later. 401/403 cause a new sign-in."""
    status = _http_status(err)
    return status is None or status >= 500 or status in (401, 403, 408, 429)


class Validator(BaseValidator):

    def __init__(self) -> None:
        super().__init__()
        self.cache = ValidatorCache(self.validator_config.CACHE_DIR)
        self.core_api_client = CoreApiClient(
            base_url=str(self.config.CORE_API_URL),
            hotkey=self.wallet.hotkey,
            timeout=int(getattr(self.config, "QUERY_TIMEOUT", 30)),
        )

    def set_weights(self) -> None:
        now = dt.datetime.now(dt.timezone.utc)
        remote = self._fetch_remote_matrix()
        if remote is not None:
            source, matrix = "api", remote
            try:
                self.cache.save_weight_matrix(matrix, now)
            except OSError:
                # The cache is only a fallback: this matrix can still go on chain.
                logger.exception("[CACHE] Failed to save the weight matrix")
        else:
            matrix = self.cache.load_weight_matrix()
            if matrix is None:
                logger.error("[WEIGHTS] No API or cached matrix; skipping")
                return
            source = "cache"
        weights = self._build_weight_vector(matrix)

        logger.info(
            f"[WEIGHTS] Using {source} matrix "
            f"refreshed_at={matrix.refreshed_at.isoformat()} "
            f"entries={len(matrix.entries)} total={float(np.sum(weights)):.6f}"
        )
        # Keep only positive weights and normalize to proportions. The SDK's
        # SetWeights intent conforms them further (clip, u16 quantization).
        positive = np.flatnonzero(weights > 0)
        if positive.size == 0:
            logger.error("[WEIGHTS] No positive weights; skipping")
            return
        processed_uids = positive.astype(np.int64)
        raw_weights = weights[positive].astype(np.float64)
        processed_weights = raw_weights / raw_weights.sum()

        response = self.subtensor.execute(
            bt.SetWeights(
                netuid=self.config.BITTENSOR.SUBNET_NETUID,
                uids=[int(uid) for uid in processed_uids],
                weights=[float(w) for w in processed_weights],
                mechid=0,
                version_key=self.config.SPEC_VERSION,
            ),
            self.wallet,
        )
        if not response.success:
            logger.error(f"[WEIGHTS] Failed to set weights: {response.message}")
            return
        logger.success("[WEIGHTS] Weights included on chain")

        self._post_weight_set(matrix, processed_uids, processed_weights)

    def _fetch_remote_matrix(self) -> WeightMatrix | None:
        try:
            return self._with_retries(
                "Fetching the weight matrix", self.core_api_client.fetch_weight_matrix
            )
        except Exception:
            logger.exception("[WEIGHTS] Failed to fetch Core API matrix")
            return None

    def _with_retries(self, action: str, request: Callable[[], T]) -> T:
        """Run a Core API request, repeating it after temporary failures."""
        for delay in _RETRY_DELAYS:
            try:
                return request()
            except requests.RequestException as err:
                if not _is_retryable(err):
                    raise
                logger.warning(
                    f"[Core API] {action} failed: {err}; retry in {delay:.0f}s"
                )
                if self._stop_event.wait(delay):
                    raise
        return request()

    def _post_weight_set(
        self,
        matrix: WeightMatrix,
        processed_uids: np.ndarray,
        processed_weights: np.ndarray,
    ) -> None:
        """POST the weight set that went on chain as one validator weight set.

        Scores must be 0..1. If the largest UID score is above 1, all scores are
        scaled by the same factor, so their ratios are kept.
        """
        try:
            hotkey_address = self.wallet.hotkey.ss58_address
            validator_id = self._with_retries(
                "Looking up the validator",
                lambda: self.core_api_client.get_neuron_id(hotkey_address),
            )
            if not validator_id:
                logger.warning(
                    f"[WEIGHTS] Neuron not found for hotkey {hotkey_address}; "
                    f"skipping weight set"
                )
                return

            uid_weight = {
                int(uid): float(weight)
                for uid, weight in zip(processed_uids, processed_weights)
            }
            totals = matrix.entries
            largest = max((totals.get(uid, 0.0) for uid in uid_weight), default=0.0)
            scale = 1.0 / largest if largest > 1.0 else 1.0

            uids = sorted(uid_weight)
            validated_scores = [min(1.0, totals.get(uid, 0.0) * scale) for uid in uids]
            weights = [uid_weight[uid] for uid in uids]

            items = []
            for row in matrix.rows:
                total = totals.get(row.uid, 0.0)
                if row.uid not in uid_weight or total <= 0:
                    continue
                items.append(
                    {
                        "commit_result_id": row.commit_result_id,
                        "uid": row.uid,
                        "validated_score": min(1.0, row.score * scale),
                        "weight": uid_weight[row.uid] * row.score / total,
                    }
                )

            attempts = 0

            def post() -> None:
                nonlocal attempts
                attempts += 1
                try:
                    self.core_api_client.post_weight_set(
                        validator_id=validator_id,
                        weight_set_ref=int(self.metagraph.block),
                        uids=uids,
                        validated_scores=validated_scores,
                        weights=weights,
                        items=items,
                        validator_uid=self.uid,
                    )
                except requests.HTTPError as err:
                    # An earlier attempt was stored, but its reply got lost.
                    if attempts == 1 or _http_status(err) != 409:
                        raise
                    logger.warning("[WEIGHTS] Core API already has this weight set")

            self._with_retries("Posting the weight set", post)
            logger.success(
                f"[WEIGHTS] Posted weight set with {len(uids)} UIDs and "
                f"{len(items)} commit result items"
            )
        except Exception:
            logger.exception("[WEIGHTS] Failed to post weight set to Core API")

    def _build_weight_vector(self, matrix: WeightMatrix) -> np.ndarray:
        weights = np.zeros(len(self.metagraph.neurons), dtype=np.float32)
        stale_uids: list[int] = []
        for uid, score in matrix.entries.items():
            if uid >= len(weights):
                stale_uids.append(uid)
                continue
            weights[uid] = score
        if stale_uids:
            logger.warning(
                "[WEIGHTS] Ignoring UIDs outside current metagraph: "
                f"{self._compact_uids(stale_uids)}"
            )
        return weights

    @staticmethod
    def _compact_uids(uids: Iterable[int]) -> str:
        return ",".join(str(uid) for uid in sorted(uids))


__all__ = ["Validator"]
