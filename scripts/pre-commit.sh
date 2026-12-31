#!/usr/bin/env bash
set -euo pipefail


## --- Base --- ##
_SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]:-"$0"}")" >/dev/null 2>&1 && pwd -P)"
_PROJECT_DIR="$(cd "${_SCRIPT_DIR}/.." >/dev/null 2>&1 && pwd)"
cd "${_PROJECT_DIR}" || exit 2


if ! command -v pre-commit >/dev/null 2>&1; then
	echo "[ERROR]: Not found 'pre-commit' command, please install it first!" >&2
	exit 1
fi

if [ ! -f .pre-commit-config.yaml ]; then
	echo "[ERROR]: '.pre-commit-config.yaml' file not found!" >&2
	exit 1
fi
## --- Base --- ##


## --- Variables --- ##
# Flags:
_IS_INSTALL=false
## --- Variables --- ##


## --- Menu arguments --- ##
_usage_help() {
	cat <<EOF
USAGE: ${0} [options]

OPTIONS:
    -i, --install    Install the git hook, so every commit runs pre-commit. Default: false
    -h, --help       Show this help message.

EXAMPLES:
    ${0}
    ${0} --install
EOF
}

while [ $# -gt 0 ]; do
	case "${1}" in
		-i | --install)
			_IS_INSTALL=true
			shift;;
		-h | --help)
			_usage_help
			exit 0;;
		*)
			echo "[ERROR]: Failed to parse argument -> ${1}!" >&2
			_usage_help
			exit 1;;
	esac
done
## --- Menu arguments --- ##


## --- Main --- ##
main()
{
	if [ "${_IS_INSTALL}" == true ]; then
		echo "[INFO]: Installing pre-commit git hook..."
		pre-commit install || exit 2
		echo "[OK]: Done."
		return
	fi

	echo "[INFO]: Running pre-commit hooks..."
	pre-commit run -a --color=always || exit 2
	echo "[OK]: Done."
}

main
## --- Main --- ##
