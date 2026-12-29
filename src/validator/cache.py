"""Atomic local fallback cache for the last valid Core API weight matrix."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from threading import Lock

from .core_api import MatrixRow, WeightMatrix
from .logger import logger


class ValidatorCache:
    VERSION = 4

    def __init__(self, directory: str) -> None:
        self._path = Path(directory).expanduser() / "validator-weight-cache.json"
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()

    def load_weight_matrix(self) -> WeightMatrix | None:
        try:
            payload = json.loads(self._path.read_text())
            if payload.get("version") != self.VERSION:
                logger.warning(
                    f"[CACHE] Ignoring {self._path}: version is "
                    f"{payload.get('version')}, expected {self.VERSION}"
                )
                return None
            matrix_payload = payload["weight_matrix"]
            dt.datetime.fromisoformat(matrix_payload["saved_at"].replace("Z", "+00:00"))
            refreshed_at = dt.datetime.fromisoformat(
                matrix_payload["refreshed_at"].replace("Z", "+00:00")
            )
            if refreshed_at.tzinfo is None:
                raise ValueError("refreshed_at has no timezone")
            matrix = WeightMatrix(
                refreshed_at=refreshed_at.astimezone(dt.timezone.utc),
                rows=tuple(
                    MatrixRow(
                        uid=int(row["uid"]),
                        commit_result_id=str(row["commit_result_id"]),
                        score=float(row["score"]),
                    )
                    for row in matrix_payload["rows"]
                ),
            )
            return matrix
        except FileNotFoundError:
            return None
        except (AttributeError, KeyError, TypeError, ValueError, OSError) as err:
            logger.warning(
                f"[CACHE] Cannot read {self._path}: {type(err).__name__}: {err}"
            )
            return None

    def save_weight_matrix(
        self,
        matrix: WeightMatrix,
        saved_at: dt.datetime | None = None,
    ) -> None:
        saved_at = saved_at or dt.datetime.now(dt.timezone.utc)
        payload = {
            "version": self.VERSION,
            "weight_matrix": {
                "refreshed_at": matrix.refreshed_at.isoformat(),
                "saved_at": saved_at.isoformat(),
                "rows": [
                    {
                        "uid": row.uid,
                        "commit_result_id": row.commit_result_id,
                        "score": row.score,
                    }
                    for row in sorted(
                        matrix.rows, key=lambda r: (r.uid, r.commit_result_id)
                    )
                ],
            },
        }
        temporary = self._path.with_suffix(".tmp")
        with self._lock:
            temporary.write_text(json.dumps(payload, sort_keys=True))
            temporary.replace(self._path)


__all__ = ["ValidatorCache"]
