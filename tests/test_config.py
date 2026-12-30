from pathlib import Path

import pytest
from pydantic import ValidationError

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


def test_wallets_dir_uses_bittensor_prefix(clean_env):
    clean_env.setenv("RT_BT_WALLETS_DIR", "/wallets/bt")

    assert MainConfig().BITTENSOR.WALLETS_DIR == "/wallets/bt"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("RT_CORE_API_URL", "not-a-url"),
        ("RT_CORE_API_URL", "ftp://core.example.com"),
        ("RT_EPOCH_LENGTH", "0"),
        ("RT_EPOCH_LENGTH", "often"),
        ("RT_QUERY_TIMEOUT", "0"),
        ("RT_BT_SUBNET_NETUID", "0"),
        ("RT_BT_SUBNET_NETUID", "256"),
        ("RT_BT_WALLETS_DIR", ""),
        ("RT_BT_LOGGING_LEVEL", "LOUD"),
    ],
)
def test_main_config_rejects_unusable_value(clean_env, name, value):
    clean_env.setenv(name, value)

    with pytest.raises(ValidationError) as caught:
        MainConfig()

    assert caught.value.error_count() == 1


def test_dotenv_file_is_read_but_real_environment_wins(clean_env, tmp_path):
    (tmp_path / ".env").write_text(
        "RT_EPOCH_LENGTH=300\nRT_QUERY_TIMEOUT=5\nUNRELATED=1\n"
    )
    clean_env.setenv("RT_QUERY_TIMEOUT", "9")

    config = MainConfig()

    assert (config.EPOCH_LENGTH, config.QUERY_TIMEOUT) == (300, 9)


def test_environment_wins_over_arguments_in_prefixed_configs(clean_env):
    clean_env.setenv("RT_BT_SUBNET_NETUID", "12")

    config = BittensorConfig(SUBNET_NETUID=5, SUBTENSOR_NETWORK="local")

    assert (config.SUBNET_NETUID, config.SUBTENSOR_NETWORK) == (12, "local")


def test_wallets_dir_expands_home(clean_env):
    clean_env.setenv("HOME", "/home/operator")

    assert BittensorConfig().WALLETS_DIR == "/home/operator/.bittensor/wallets"


@pytest.mark.parametrize("template", ["{data_dir}/nested/cache", "elsewhere/cache"])
def test_validator_directories_are_created(clean_env, tmp_path, template):
    data_dir = tmp_path / "data"
    clean_env.setenv("RT_VALIDATOR_DATA_DIR", str(data_dir))
    clean_env.setenv("RT_VALIDATOR_CACHE_DIR", template)

    config = ValidatorMainConfig()

    assert config.CACHE_DIR == template.replace("{data_dir}", str(data_dir))
    assert data_dir.is_dir() and Path(config.CACHE_DIR).is_dir()
    # A restart finds the directories and starts normally.
    assert ValidatorMainConfig().CACHE_DIR == config.CACHE_DIR


def test_cache_directory_must_be_writable(clean_env, tmp_path):
    clean_env.setenv("RT_VALIDATOR_DATA_DIR", str(tmp_path))
    # Not chmod: the tests may run as root, who can write anywhere.
    clean_env.setattr("os.access", lambda _path, _mode: False)

    with pytest.raises(ValidationError, match="Cache directory not writable"):
        ValidatorMainConfig()


@pytest.mark.parametrize(("value", "enabled"), [("true", True), ("false", False)])
def test_log_shipping_can_be_disabled(clean_env, tmp_path, value, enabled):
    clean_env.setenv("RT_VALIDATOR_DATA_DIR", str(tmp_path))
    clean_env.setenv("RT_VALIDATOR_LOG_SHIPPING_ENABLED", value)

    assert ValidatorMainConfig().LOG_SHIPPING_ENABLED is enabled
