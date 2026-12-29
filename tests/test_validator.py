import datetime as dt
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import numpy as np
import pytest

from src.validator._base import BaseValidator
from src.validator._core import Validator
from src.validator.core_api import MatrixRow, WeightMatrix


UTC = dt.timezone.utc


def make_validator(matrix, cached=None, n=3):
    validator: Any = object.__new__(Validator)
    validator.config = SimpleNamespace(
        EPOCH_LENGTH=1200,
        SPEC_VERSION=20323,
        BITTENSOR=SimpleNamespace(SUBNET_NETUID=61),
    )
    validator.metagraph = SimpleNamespace(
        neurons=[None] * n, n=n, uids=np.arange(n), block=1000
    )
    validator.wallet = Mock()
    validator.uid = 9
    validator.subtensor = Mock()
    validator.subtensor.execute.return_value = SimpleNamespace(
        success=True, message="included"
    )
    validator.core_api_client = Mock()
    validator.core_api_client.get_neuron_id.return_value = "neu-validator"
    if isinstance(matrix, Exception):
        validator.core_api_client.fetch_weight_matrix.side_effect = matrix
    else:
        validator.core_api_client.fetch_weight_matrix.return_value = matrix
    validator.cache = Mock()
    validator.cache.load_weight_matrix.return_value = cached
    return validator


def test_set_weights_submits_normalized_weights_and_posts_commit_results():
    matrix = WeightMatrix(
        refreshed_at=dt.datetime.now(UTC),
        rows=(MatrixRow(1, "cr-1", 0.25), MatrixRow(2, "cr-2", 0.75)),
    )
    validator = make_validator(matrix)

    validator.set_weights()

    intent = validator.subtensor.execute.call_args.args[0]
    assert intent.uids == [1, 2]
    assert intent.weights == pytest.approx([0.25, 0.75])
    assert intent.mechid == 0
    assert intent.version_key == 20323
    validator.cache.save_weight_matrix.assert_called_once()

    posted = validator.core_api_client.post_weight_set.call_args.kwargs
    assert posted["validator_id"] == "neu-validator"
    assert posted["validator_uid"] == 9
    assert posted["weight_set_ref"] == 1000
    assert posted["uids"] == [1, 2]
    assert posted["validated_scores"] == pytest.approx([0.25, 0.75])
    assert [i["commit_result_id"] for i in posted["items"]] == ["cr-1", "cr-2"]


def test_commit_results_split_a_uid_weight_across_its_rows():
    matrix = WeightMatrix(
        refreshed_at=dt.datetime.now(UTC),
        rows=(
            MatrixRow(1, "cr-a", 0.25),
            MatrixRow(1, "cr-b", 0.75),
            MatrixRow(2, "cr-c", 1.0),
        ),
    )
    validator = make_validator(matrix)

    validator.set_weights()

    posted = validator.core_api_client.post_weight_set.call_args.kwargs
    weights = {i["commit_result_id"]: i["weight"] for i in posted["items"]}
    # UID 1 and UID 2 each have total score 1.0, so each gets 0.5 on chain.
    assert weights == pytest.approx({"cr-a": 0.125, "cr-b": 0.375, "cr-c": 0.5})


def test_set_weights_uses_fresh_cache_when_api_fails():
    cached = WeightMatrix(
        refreshed_at=dt.datetime.now(UTC) - dt.timedelta(minutes=10),
        rows=(MatrixRow(1, "cr-1", 1.0),),
    )
    validator = make_validator(RuntimeError("offline"), cached=cached)

    validator.set_weights()

    validator.subtensor.execute.assert_called_once()
    validator.cache.save_weight_matrix.assert_not_called()


def test_set_weights_skips_when_no_positive_weights():
    matrix = WeightMatrix(
        refreshed_at=dt.datetime.now(UTC),
        rows=(MatrixRow(0, "cr-0", 0.0),),
    )
    validator = make_validator(matrix)

    validator.set_weights()

    validator.subtensor.execute.assert_not_called()
    validator.core_api_client.post_weight_set.assert_not_called()


def test_set_weights_ignores_uid_outside_metagraph():
    matrix = WeightMatrix(
        refreshed_at=dt.datetime.now(UTC),
        rows=(MatrixRow(1, "cr-1", 0.5), MatrixRow(99, "cr-99", 1.0)),
    )
    validator = make_validator(matrix)

    weights = validator._build_weight_vector(matrix)

    np.testing.assert_array_equal(weights, np.array([0.0, 0.5, 0.0]))


def test_runtime_runs_one_immediate_cycle_then_stops():
    validator: Any = object.__new__(BaseValidator)
    validator.should_exit = False
    validator.config = SimpleNamespace(EPOCH_LENGTH=1200)
    validator.run_cycle = Mock()
    validator._stop_event = Mock()
    validator._stop_event.wait.return_value = True

    validator.run()

    validator.run_cycle.assert_called_once_with()
    validator._stop_event.wait.assert_called_once_with(60.0)  # One heartbeat.
    assert validator.should_exit is True
