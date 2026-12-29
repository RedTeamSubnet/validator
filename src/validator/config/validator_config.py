import os
import sys

if sys.version_info >= (3, 11):
    from typing import Self
else:
    from typing_extensions import Self

from pydantic import Field, model_validator, field_validator
from pydantic_settings import SettingsConfigDict

from .base_config import BaseConfig
from ..constants import ENV_PREFIX, ENV_PREFIX_VALIDATOR


class ValidatorMainConfig(BaseConfig):
    WALLETS_DIR: str = Field(
        default="~/.bittensor/wallets", description="Directory where wallets are stored"
    )
    WALLET_NAME: str = Field(
        default="validator", description="Name of the wallet to use for validation"
    )
    HOTKEY_NAME: str = Field(
        default="default", description="Name of the hotkey to use for validation"
    )
    DATA_DIR: str = Field(
        default="/var/lib/agent-validator",
        min_length=1,
        description="Path to store validator data.",
    )
    CACHE_DIR: str = Field(
        default="{data_dir}/cache", min_length=3, description="Cache directory path."
    )

    LOG_SHIPPING_ENABLED: bool = Field(
        default=True, description="Send logs to the Core API."
    )

    @field_validator("WALLETS_DIR")
    @classmethod
    def _check_wallets_dir(cls, val: str) -> str:

        # compose.yml sets the BTCLI name; the BT name wins when both are set.
        for _env_name in (
            f"{ENV_PREFIX}BT_WALLETS_DIR",
            f"{ENV_PREFIX}BTCLI_WALLET_DIR",
        ):
            _wallets_dir = os.getenv(_env_name)
            if _wallets_dir:
                val = _wallets_dir
                break

        if "~" in val:
            val = os.path.expanduser(val)

        return val

    @model_validator(mode="after")
    def _check_all(self) -> Self:

        if not os.path.isdir(self.DATA_DIR):
            os.makedirs(self.DATA_DIR, exist_ok=True)

        if "{data_dir}" in self.CACHE_DIR:
            self.CACHE_DIR = self.CACHE_DIR.format(data_dir=self.DATA_DIR)

        if not os.path.isdir(self.CACHE_DIR):
            os.makedirs(self.CACHE_DIR, exist_ok=True)

        if not os.access(self.CACHE_DIR, os.W_OK):
            raise ValueError(f"Cache directory not writable: {self.CACHE_DIR}")

        return self

    model_config = SettingsConfigDict(env_prefix=ENV_PREFIX_VALIDATOR)


__all__ = [
    "ValidatorMainConfig",
]
