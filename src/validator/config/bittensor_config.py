import os
import sys

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import SettingsConfigDict

from .base_config import BaseConfig
from ..constants import ENV_PREFIX, ENV_PREFIX_BT, VALID_LOG_LEVELS

if sys.version_info >= (3, 11):
    from typing import Self
else:
    from typing_extensions import Self


class BittensorConfig(BaseConfig):
    SUBTENSOR_NETWORK: str = Field(
        default="wss://entrypoint-finney.opentensor.ai:443",
        description="Bittensor network to connect to",
    )
    LOGGING_LEVEL: str = Field(
        default="INFO", description="Logging level (DEBUG/INFO/WARNING/ERROR/CRITICAL)"
    )
    SUBNET_NETUID: int = Field(default=61, description="Subnet NetUID", gt=0, lt=256)
    WALLETS_DIR: str = Field(
        default="~/.bittensor/wallets",
        min_length=2,
        description="Directory where wallets are stored",
        # The second name is deprecated: auto-updated containers keep their old env.
        validation_alias=AliasChoices(
            f"{ENV_PREFIX_BT}WALLETS_DIR", f"{ENV_PREFIX}BTCLI_WALLET_DIR"
        ),
    )

    @model_validator(mode="after")
    def _validate_all(self) -> Self:
        self.WALLETS_DIR = os.path.expanduser(self.WALLETS_DIR)

        level = self.LOGGING_LEVEL.upper()
        if level not in VALID_LOG_LEVELS:
            raise ValueError(
                f"Log level must be one of {sorted(VALID_LOG_LEVELS)}, "
                f"got '{self.LOGGING_LEVEL}'"
            )
        self.LOGGING_LEVEL = level
        return self

    model_config = SettingsConfigDict(env_prefix=ENV_PREFIX_BT)


__all__ = ["BittensorConfig"]
