import pytest

from validator.config.bittensor_config import BittensorConfig
from validator.config.main_config import MainConfig
from validator.config.validator_config import ValidatorMainConfig

_ENV_KEYS = [
    "RT_CORE_API_URL",
    "RT_EPOCH_LENGTH",
    "RT_QUERY_TIMEOUT",
    "RT_BT_SUBNET_NETUID",
    "RT_BT_SUBTENSOR_NETWORK",
    "RT_BT_LOGGING_LEVEL",
    "RT_VALIDATOR_DATA_DIR",
    "RT_VALIDATOR_CACHE_DIR",
    "RT_BT_WALLETS_DIR",
    "RT_BTCLI_WALLET_DIR",
]


@pytest.fixture
def clean_env(monkeypatch, tmp_path):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    # Avoid picking up a developer's local .env from the repo root.
    monkeypatch.chdir(tmp_path)
    return monkeypatch


def test_main_config_defaults_match_stack_env_example(clean_env):
    config = MainConfig()

    assert str(config.CORE_API_URL).rstrip("/") == "https://api.theredteam.io"
    assert config.EPOCH_LENGTH == 1200
    assert config.QUERY_TIMEOUT == 60
    assert config.BITTENSOR.SUBNET_NETUID == 61
    assert config.BITTENSOR.SUBTENSOR_NETWORK == (
        "wss://entrypoint-finney.opentensor.ai:443"
    )
    assert config.BITTENSOR.LOGGING_LEVEL == "INFO"
    assert config.SPEC_VERSION == 4124


def test_main_config_reads_stack_env_var_names(clean_env):
    clean_env.setenv("RT_CORE_API_URL", "https://core.example.com")
    clean_env.setenv("RT_EPOCH_LENGTH", "600")
    clean_env.setenv("RT_QUERY_TIMEOUT", "45")
    clean_env.setenv("RT_BT_SUBNET_NETUID", "12")
    clean_env.setenv("RT_BT_SUBTENSOR_NETWORK", "wss://test.example:443")
    clean_env.setenv("RT_BT_LOGGING_LEVEL", "debug")

    config = MainConfig()

    assert str(config.CORE_API_URL).rstrip("/") == "https://core.example.com"
    assert config.EPOCH_LENGTH == 600
    assert config.QUERY_TIMEOUT == 45
    assert config.BITTENSOR.SUBNET_NETUID == 12
    assert config.BITTENSOR.SUBTENSOR_NETWORK == "wss://test.example:443"
    assert config.BITTENSOR.LOGGING_LEVEL == "DEBUG"


def test_bittensor_config_rejects_invalid_log_level(clean_env):
    clean_env.setenv("RT_BT_LOGGING_LEVEL", "LOUD")

    with pytest.raises(ValueError):
        BittensorConfig()


def test_validator_config_uses_validator_prefix(clean_env, tmp_path):
    data_dir = tmp_path / "data"
    clean_env.setenv("RT_VALIDATOR_DATA_DIR", str(data_dir))

    config = ValidatorMainConfig()

    assert config.DATA_DIR == str(data_dir)
    assert config.CACHE_DIR == f"{data_dir}/cache"
    assert config.WALLET_NAME == "validator"
    assert config.HOTKEY_NAME == "default"


def test_wallets_dir_accepts_compose_env_name(clean_env, tmp_path):
    clean_env.setenv("RT_VALIDATOR_DATA_DIR", str(tmp_path))
    clean_env.setenv("RT_BTCLI_WALLET_DIR", "/wallets/btcli")
    assert ValidatorMainConfig().WALLETS_DIR == "/wallets/btcli"

    clean_env.setenv("RT_BT_WALLETS_DIR", "/wallets/bt")
    assert ValidatorMainConfig().WALLETS_DIR == "/wallets/bt"
