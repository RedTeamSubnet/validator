from pydantic import AnyHttpUrl, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from .bittensor_config import BittensorConfig
from ..constants import ENV_PREFIX, SPEC_BASE_VERSION, spec_version_from


class MainConfig(BaseSettings):
    EPOCH_LENGTH: int = Field(
        default=1200, description="Length of an epoch in seconds", ge=1
    )
    QUERY_TIMEOUT: int = Field(
        default=60, description="Timeout for queries in seconds", ge=1
    )
    CORE_API_URL: AnyHttpUrl = Field(
        default=AnyHttpUrl("https://api.theredteam.io"),
        description="Core API base URL, including /api/v1 if needed",
    )
    BITTENSOR: BittensorConfig = Field(
        default_factory=BittensorConfig,
        description="Bittensor network configuration",
    )

    @property
    def SPEC_VERSION(self) -> int:
        return spec_version_from(SPEC_BASE_VERSION)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix=ENV_PREFIX,
        env_nested_delimiter="__",
        extra="ignore",
    )


__all__ = ["MainConfig"]
