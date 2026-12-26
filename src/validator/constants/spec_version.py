# Spec version used as `version_key` when setting weights on chain. Kept at the
# value the validator shipped with (redteam_core 4.12.4 -> 1000*4 + 10*12 + 4).
# Changing it changes the on-chain version key, so bump only deliberately.
SPEC_BASE_VERSION = "4.12.4"


def spec_version_from(version: str) -> int:
    major, minor, patch = (int(part) for part in version.split("."))
    return (1000 * major) + (10 * minor) + patch


__all__ = ["SPEC_BASE_VERSION", "spec_version_from"]
