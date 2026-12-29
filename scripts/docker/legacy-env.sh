#!/usr/bin/env bash
## Compatibility with containers created before the Core API validator (<= 2.3.34).
##
## WUD updates only the image: it recreates the container with its OLD environment, which holds the
## operator's old `.env` values and the old image's `ENV` values. This file maps them to the current
## names. It is sourced by `docker-entrypoint.sh`, and the validator inherits the result.
##
## New variables that old containers do not have (`RT_CORE_API_URL`, `RT_VALIDATOR_LOG_SHIPPING_ENABLED`,
## ...) are not set here: their defaults in `src/validator/config` apply.
##
## To remove: delete this file, `tests/test_legacy_env.py` the `source` line in
## `docker-entrypoint.sh` and the mount in `templates/compose/compose.override.dev.yml`.


## Renamed: _rename_env OLD_NAME NEW_NAME (the new name wins when both are set)
_rename_env()
{
	local _old="${1}" _new="${2}"
	if [ -n "${!_old:-}" ] && [ -z "${!_new:-}" ]; then
		export "${_new}=${!_old}"
		echo "[WARN]: '${_old}' is deprecated, please rename it to '${_new}' in your '.env' file!" >&2
	fi
	unset "${_old}"
}

_rename_env RT_BTCLI_WALLET_DIR RT_BT_WALLETS_DIR


## Removed: no longer used, weights always come from the Core API.
if [ "${RT_VALIDATOR_USE_CENTRALIZED_SCORING:-true}" != "true" ]; then
	echo "[WARN]: 'RT_VALIDATOR_USE_CENTRALIZED_SCORING' is no longer supported, ignoring it!" >&2
fi
## `RT_VALIDATOR_WALLET_DIR` was an unused default of the old image, NOT the operator's wallet directory.
unset RT_VALIDATOR_USE_CENTRALIZED_SCORING RT_VALIDATOR_USE_CENTRALIZED RT_VALIDATOR_WALLET_DIR
