"""The whole validator: real config, cache, client and loop.

Only the edges are replaced: the Core API at the HTTP layer, and the bittensor
wallet and chain connection.
"""

import datetime as dt
import runpy
import signal
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, create_autospec

import bittensor as bt
import pytest
import requests

from src.validator import _base, _core
from src.validator import __main__ as main_module
from src.validator import logger as logger_module
from src.validator._core import Validator
from src.validator.cache import ValidatorCache
from src.validator.core_api import MatrixRow, WeightMatrix

from .conftest import CORE_URL
from .fakes import error_body, iter_records

MATRIX_PATH = "/integration/validator/weight-matrix"
NOW = "2026-10-05T22:45:11+00:00"
CACHED = WeightMatrix(
    refreshed_at=dt.datetime(2026, 10, 4, tzinfo=dt.timezone.utc),
    rows=(MatrixRow(0, "cr-cached", 1.0),),
)


def make_metagraph(*hotkeys: str, block: int = 1000) -> bt.Metagraph:
    """A real Metagraph with only the fields the validator reads."""
    metagraph: Any = object.__new__(bt.Metagraph)
    metagraph.neurons = [SimpleNamespace(hotkey=hotkey) for hotkey in hotkeys]
    metagraph.block = block
    return metagraph


@pytest.fixture
def chain(monkeypatch, hotkey):
    """The bittensor wallet and chain. UID 2 is this validator."""
    subtensor = Mock()
    subtensor.subnets.metagraph.return_value = make_metagraph(
        "5Miner0", "5Miner1", hotkey.ss58_address
    )
    subtensor.execute.return_value = bt.ExtrinsicResult(success=True)
    fake = SimpleNamespace(
        # Autospec: constructor arguments must match the installed bittensor.
        Wallet=create_autospec(bt.Wallet, return_value=SimpleNamespace(hotkey=hotkey)),
        Subtensor=create_autospec(bt.Subtensor, return_value=subtensor),
        subtensor=subtensor,
    )
    monkeypatch.setattr(_base, "bt", fake)
    return fake


@pytest.fixture
def settings(monkeypatch, tmp_path, core):
    monkeypatch.setenv("RT_CORE_API_URL", CORE_URL)
    monkeypatch.setenv("RT_VALIDATOR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("RT_VALIDATOR_LOG_SHIPPING_ENABLED", "false")
    core.set_matrix(
        (0, "cr-000000", 0.25), (1, "cr-000001", 0.75), refreshed_at="2026-10-05T22:45Z"
    )
    return monkeypatch


@pytest.fixture
def validator(settings, chain, monkeypatch, records):
    monkeypatch.setattr(_base, "setup_logging", Mock())
    validator = Validator()
    # Waits between retries take no time. The loop fixture replaces this again.
    validator._stop_event = Mock()
    validator._stop_event.wait.return_value = False
    return validator


def retry_waits(validator) -> list[float]:
    return [call.args[0] for call in validator._stop_event.wait.call_args_list]


def submitted(chain) -> list[tuple[list[int], list[float]]]:
    intents = [call.args[0] for call in chain.subtensor.execute.call_args_list]
    return [(intent.uids, intent.weights) for intent in intents]


# --- Startup ---


def test_startup_uses_the_configured_wallet_network_and_subnet(settings, chain):
    settings.setattr(_base, "setup_logging", setup_logging := Mock())
    settings.setattr(_base, "start_sending", start_sending := Mock())
    settings.setenv("RT_BT_WALLETS_DIR", "/wallets")
    settings.setenv("RT_VALIDATOR_WALLET_NAME", "cold")
    settings.setenv("RT_VALIDATOR_HOTKEY_NAME", "hot")
    settings.setenv("RT_BT_SUBTENSOR_NETWORK", "wss://chain.example:443")
    settings.setenv("RT_BT_SUBNET_NETUID", "12")
    settings.setenv("RT_BT_LOGGING_LEVEL", "warning")

    validator = Validator()

    chain.Wallet.assert_called_once_with(name="cold", hotkey="hot", path="/wallets")
    chain.Subtensor.assert_called_once_with(network="wss://chain.example:443")
    chain.subtensor.subnets.metagraph.assert_called_once_with(netuid=12)
    setup_logging.assert_called_once_with("WARNING")
    start_sending.assert_not_called()  # Disabled in the settings fixture.
    assert validator.uid == 2


@pytest.mark.parametrize("problem", ["no-subnet", "not-registered"])
def test_startup_fails_when_the_validator_cannot_work(settings, chain, problem):
    settings.setattr(_base, "setup_logging", Mock())
    chain.subtensor.subnets.metagraph.return_value = (
        None if problem == "no-subnet" else make_metagraph("5Miner0")
    )
    message = {
        "no-subnet": "Subnet 61 does not exist",
        "not-registered": "is not registered on subnet 61",
    }[problem]

    with pytest.raises(RuntimeError, match=message):
        Validator()


# --- One cycle ---


def test_cycle_publishes_the_core_api_matrix_on_chain_and_back(
    validator, core, chain, hotkey, tmp_path
):
    # Since the start, the validator got another UID and the chain moved on.
    chain.subtensor.subnets.metagraph.return_value = make_metagraph(
        "5Miner0", "5Miner1", "5New", hotkey.ss58_address, block=1234
    )

    validator.run_cycle()

    (call,) = chain.subtensor.execute.call_args_list
    intent, wallet = call.args
    assert isinstance(intent, bt.SetWeights)
    assert (intent.netuid, intent.mechid, intent.version_key) == (61, 0, 4124)
    assert (intent.uids, intent.weights) == ([0, 1], pytest.approx([0.25, 0.75]))
    assert wallet is validator.wallet

    assert core.weight_sets == [
        {
            "validator_id": "neu-validator",
            "weight_set_ref": 1234,
            "uids": [0, 1],
            "validated_scores": [0.25, 0.75],
            "weights": [0.25, 0.75],
            "items": [
                {
                    "commit_result_id": "cr-000000",
                    "uid": 0,
                    "validated_score": 0.25,
                    "weight": 0.25,
                },
                {
                    "commit_result_id": "cr-000001",
                    "uid": 1,
                    "validated_score": 0.75,
                    "weight": 0.75,
                },
            ],
            "meta": {"validator_uid": 3},
        }
    ]
    assert {call.timeout for call in core.calls} == {60}  # RT_QUERY_TIMEOUT
    saved = ValidatorCache(str(tmp_path / "data" / "cache")).load_weight_matrix()
    assert saved is not None and saved.entries == {0: 0.25, 1: 0.75}


def test_scores_above_one_are_scaled_together(validator, core, chain):
    core.set_matrix(
        (0, "cr-00000a", 1.5),
        (0, "cr-00000b", 0.5),
        (1, "cr-00000c", 1.0),
        refreshed_at=NOW,
    )

    validator.run_cycle()

    assert submitted(chain) == [([0, 1], pytest.approx([2 / 3, 1 / 3]))]
    (posted,) = core.weight_sets  # Accepted: the API refuses anything above 1.
    assert posted["validated_scores"] == pytest.approx([1.0, 0.5])
    items = {item["commit_result_id"]: item for item in posted["items"]}
    assert [items[key]["validated_score"] for key in sorted(items)] == pytest.approx(
        [0.75, 0.25, 0.5]
    )
    assert [items[key]["weight"] for key in sorted(items)] == pytest.approx(
        [0.5, 1 / 6, 1 / 3]
    )


def test_only_uids_that_got_weight_are_reported(validator, core, chain, records):
    core.set_matrix(
        (0, "cr-zero00", 0.0),
        (1, "cr-good00", 0.5),
        (99, "cr-gone99", 3.0),
        (7, "cr-gone07", 1.0),
        refreshed_at=NOW,
    )

    validator.run_cycle()

    assert submitted(chain) == [([1], [1.0])]
    (posted,) = core.weight_sets
    assert posted["uids"] == [1]
    assert posted["validated_scores"] == [0.5]  # Not scaled by the UID that is gone.
    assert [item["commit_result_id"] for item in posted["items"]] == ["cr-good00"]
    (warning,) = iter_records(records, "WARNING")
    assert warning.endswith("outside current metagraph: 7,99")


@pytest.mark.parametrize(
    ("path", "reply", "attempts"),
    [
        *((MATRIX_PATH, (s, error_body("no")), 4) for s in (401, 403, 429, 500, 503)),
        *((MATRIX_PATH, (s, error_body("no")), 1) for s in (404, 422)),
        (MATRIX_PATH, requests.ConnectionError("refused"), 4),
        (MATRIX_PATH, requests.ReadTimeout("timed out"), 4),
        (MATRIX_PATH, (200, "<html>gateway</html>"), 4),
        # A Core API that never finished a refresh.
        (MATRIX_PATH, (200, {"refreshed_at": None, "entries": []}), 1),
        ("/auth/wallet/challenge", (401, error_body("Invalid hotkey address!")), 4),
    ],
    ids=str,
)
def test_cached_matrix_is_used_while_the_core_api_fails(
    validator, core, chain, records, path, reply, attempts
):
    validator.cache.save_weight_matrix(CACHED)
    core.reply_next(path, *[reply] * attempts)

    validator.run_cycle()

    assert submitted(chain) == [([0], [1.0])]
    assert validator.cache.load_weight_matrix() == CACHED
    assert "[WEIGHTS] Failed to fetch Core API matrix" in iter_records(records, "ERROR")
    assert retry_waits(validator) == [10, 30, 60][: attempts - 1]

    validator.run_cycle()  # The Core API is back.
    assert submitted(chain)[1] == ([0, 1], pytest.approx([0.25, 0.75]))


def test_rejected_token_is_replaced_within_the_same_cycle(validator, core, chain):
    core.reply_next(MATRIX_PATH, (401, error_body("Expired")))

    validator.run_cycle()

    assert retry_waits(validator) == [10]
    assert core.sign_ins == 2
    assert submitted(chain) == [([0, 1], pytest.approx([0.25, 0.75]))]
    assert len(core.weight_sets) == 1


def test_stop_ends_the_retries(validator, core):
    validator._stop_event.wait.return_value = True
    core.reply_next(MATRIX_PATH, (500, error_body("down")))

    validator.run_cycle()

    assert len(core.calls_to(MATRIX_PATH)) == 1


def test_no_weights_are_set_without_any_matrix(validator, core, chain, records):
    core.reply_next(MATRIX_PATH, *[(500, error_body("down"))] * 4)

    validator.run_cycle()

    chain.subtensor.execute.assert_not_called()
    assert core.weight_sets == []
    assert "[WEIGHTS] No API or cached matrix; skipping" in iter_records(
        records, "ERROR"
    )


def test_unwritable_cache_does_not_prevent_setting_weights(validator, chain):
    validator.cache.save_weight_matrix = Mock(
        side_effect=OSError("No space left on device")
    )

    validator.run_cycle()

    assert len(submitted(chain)) == 1


def test_weights_refused_by_the_chain_are_not_reported_as_set(
    validator, core, chain, records
):
    chain.subtensor.execute.return_value = bt.ExtrinsicResult(
        success=False, message="Setting weights too fast"
    )

    validator.run_cycle()

    assert core.weight_sets == []
    assert "[WEIGHTS] Failed to set weights: Setting weights too fast" in iter_records(
        records, "ERROR"
    )


@pytest.mark.parametrize(
    ("path", "reply", "attempts"),
    [
        ("/neurons/", (403, error_body("Not enough scope permissions!")), 4),
        ("/validator-weight-sets/", (409, error_body("already exists")), 1),
        ("/validator-weight-sets/", (422, error_body("Validation error!")), 1),
        ("/validator-weight-sets/", (500, error_body("failed")), 4),
        ("/validator-weight-sets/", requests.ReadTimeout("timed out"), 4),
    ],
    ids=str,
)
def test_failed_report_does_not_fail_the_cycle(
    validator, core, chain, records, path, reply, attempts
):
    core.reply_next(path, *[reply] * attempts)

    validator.run_cycle()

    assert len(submitted(chain)) == 1
    assert core.weight_sets == []
    assert "[WEIGHTS] Failed to post weight set to Core API" in iter_records(
        records, "ERROR"
    )
    assert len(core.calls_to(path)) == attempts


@pytest.mark.parametrize(
    "failure",
    [(500, error_body("failed")), (401, error_body("Expired"))],
    ids=str,
)
def test_failed_report_is_sent_again(validator, core, chain, failure):
    core.reply_next("/validator-weight-sets/", *[failure] * 3)

    validator.run_cycle()

    assert retry_waits(validator) == [10, 30, 60]
    assert len(core.weight_sets) == 1
    assert len(submitted(chain)) == 1  # Only the report is repeated.


def test_report_stored_despite_a_lost_reply_is_not_an_error(validator, core, records):
    core.reply_next(
        "/validator-weight-sets/",
        requests.ReadTimeout("reply lost"),
        (409, error_body("already exists")),
    )

    validator.run_cycle()

    assert "[WEIGHTS] Core API already has this weight set" in iter_records(
        records, "WARNING"
    )
    assert not [m for m in iter_records(records, "ERROR") if "Failed to post" in m]


def test_report_is_skipped_for_a_validator_the_core_api_does_not_know(
    validator, core, chain, records
):
    core.reply_next("/neurons/", (200, {"message": "Not found", "data": []}))

    validator.run_cycle()

    assert len(submitted(chain)) == 1
    assert core.calls_to("/validator-weight-sets") == []
    (warning,) = iter_records(records, "WARNING")
    assert "Neuron not found for hotkey" in warning


# --- Loop ---


class FakeTime:
    """Time that passes only while the loop waits."""

    def __init__(self, stop_after: float = float("inf")) -> None:
        self.now = 0.0
        self.stop_after = stop_after
        self.waits: list[float] = []
        self.stopped = False

    def monotonic(self) -> float:
        return self.now

    def wait(self, seconds: float) -> bool:
        if self.stopped:
            return True
        self.waits.append(seconds)
        self.now += seconds
        return self.now >= self.stop_after

    def set(self) -> None:
        self.stopped = True

    def is_set(self) -> bool:
        return self.stopped


@pytest.fixture
def loop(validator, monkeypatch):
    """Run the validator's loop without real waiting."""

    def _run(stop_after: float = float("inf")) -> FakeTime:
        fake_time = FakeTime(stop_after)
        monkeypatch.setattr(_base, "time", fake_time)
        validator._stop_event = fake_time
        validator.run()
        return fake_time

    return _run


def test_loop_beats_every_minute_and_cycles_every_epoch(validator, loop, records):
    validator.config.EPOCH_LENGTH = 150
    cycles = []
    validator.run_cycle = lambda: cycles.append(_base.time.monotonic())

    fake_time = loop(stop_after=400)

    assert cycles == [0, 150, 300]
    assert fake_time.waits == [60, 60, 30, 60, 60, 30, 60, 60]
    beats = [m for m in iter_records(records, "INFO") if "HEARTBEAT" in m]
    assert beats[:3] == [
        "[HEARTBEAT] Next cycle in 150s",
        "[HEARTBEAT] Next cycle in 90s",
        "[HEARTBEAT] Next cycle in 30s",
    ]


def test_loop_survives_a_failed_cycle(validator, chain, core, loop, records):
    ready = chain.subtensor.subnets.metagraph.return_value
    chain.subtensor.subnets.metagraph.side_effect = [ConnectionError("chain"), ready]

    loop(stop_after=1201)

    assert "Validator cycle failed" in iter_records(records, "ERROR")
    assert len(core.weight_sets) == 1  # Set by the second cycle.


def test_loop_survives_losing_the_chain_while_setting_weights(validator, chain, loop):
    chain.subtensor.execute.side_effect = [
        ConnectionError("chain"),
        bt.ExtrinsicResult(success=True),
    ]

    loop(stop_after=1201)

    assert len(submitted(chain)) == 2


def test_stop_during_a_cycle_ends_the_loop_without_waiting(validator, loop):
    validator.run_cycle = Mock(side_effect=validator.stop)

    assert loop().waits == []
    validator.run_cycle.assert_called_once_with()


def test_keyboard_interrupt_ends_the_loop_normally(validator, loop, records):
    validator.run_cycle = Mock(side_effect=KeyboardInterrupt)

    loop()

    assert validator.should_exit is True
    assert list(iter_records(records, "INFO"))[-2:] == [
        "Keyboard interrupt detected",
        "Validator stopped",
    ]


# --- Process ---


@pytest.fixture
def process(settings, chain, fresh_logging):
    """``main()`` with log shipping on. Restores the signal handler it installs."""
    settings.setenv("RT_VALIDATOR_LOG_SHIPPING_ENABLED", "true")
    # Without main()'s own handler, SIGTERM must fail the test, not kill pytest.
    previous = signal.signal(signal.SIGTERM, signal.default_int_handler)
    yield chain
    signal.signal(signal.SIGTERM, previous)


def test_startup_crash_is_reported_to_the_core_api(process, core):
    process.Subtensor.side_effect = ConnectionError("chain unreachable")

    with pytest.raises(SystemExit) as caught:
        main_module.main()

    assert caught.value.code == 1
    crash = core.log_batches[-1]["logs"][-1]
    assert crash["message"] == "Validator crashed"
    assert crash["error"]["type"] == "ConnectionError"
    assert crash["error"]["value"] == "chain unreachable"


def test_docker_stop_exits_normally_and_sends_the_last_logs(process, core):
    process.subtensor.execute.side_effect = lambda *_: signal.raise_signal(
        signal.SIGTERM
    )

    with pytest.raises(SystemExit) as caught:
        main_module.main()

    assert caught.value.code == 0
    assert core.logged_messages()[-1] == "Validator stopped"


def test_module_is_the_container_entry_point(process, monkeypatch):
    """The Docker entrypoint runs ``python -m validator``."""
    app = Mock()
    monkeypatch.setattr(_core, "Validator", app)
    monkeypatch.setattr(logger_module, "stop_sending", stop_sending := Mock())

    monkeypatch.delitem(sys.modules, "src.validator.__main__")
    runpy.run_module("src.validator", run_name="__main__")

    app.return_value.run.assert_called_once_with()
    stop_sending.assert_called_once_with()
