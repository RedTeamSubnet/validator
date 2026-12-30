"""Remove together with `scripts/docker/legacy-env.sh`."""

import subprocess  # nosec B404 - runs only the repo's own script
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).parents[1] / "scripts" / "docker" / "legacy-env.sh"


def _run(env: dict[str, str]) -> dict[str, str]:
    """Source the script like the entrypoint does; return the exported variables."""
    result = subprocess.run(  # nosec B603 - fixed command, no untrusted input
        ["/bin/bash", "-c", f"set -euo pipefail; source '{_SCRIPT}'; env"],
        env={"PATH": "/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        check=True,
    )
    lines = (line.partition("=") for line in result.stdout.splitlines())
    return {name: value for name, _, value in lines if name.startswith("RT_")}


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, {}),
        ({"RT_BTCLI_WALLET_DIR": "/my wallets"}, {"RT_BT_WALLETS_DIR": "/my wallets"}),
        ({"RT_BT_WALLETS_DIR": "/new"}, {"RT_BT_WALLETS_DIR": "/new"}),
        (
            {"RT_BTCLI_WALLET_DIR": "/old", "RT_BT_WALLETS_DIR": "/new"},
            {"RT_BT_WALLETS_DIR": "/new"},
        ),
        (
            {
                "RT_BTCLI_WALLET_DIR": "/old",
                "RT_VALIDATOR_WALLET_NAME": "validator",
                # Set by the old image.
                "RT_VALIDATOR_WALLET_DIR": "/var/lib/sidecar-btcli/wallets",
                "RT_VALIDATOR_USE_CENTRALIZED": "true",
                "RT_VALIDATOR_USE_CENTRALIZED_SCORING": "false",
            },
            {"RT_BT_WALLETS_DIR": "/old", "RT_VALIDATOR_WALLET_NAME": "validator"},
        ),
    ],
)
def test_old_env_is_mapped_to_current_names(env, expected):
    assert _run(env) == expected
