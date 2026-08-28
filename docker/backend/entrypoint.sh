#!/usr/bin/env bash
# Container startup: prepare Hermes credentials, then hand over to the CMD.
set -euo pipefail

HERMES_DIR="${HOME}/.hermes"
HERMES_ENV="${HERMES_DIR}/.env"

mkdir -p "${HERMES_DIR}"

# Write the API key for Hermes into ~/.hermes/.env, but NEVER overwrite an
# existing file: a key mounted in or edited by the operator must win over the
# container environment. The pre-seeded Hermes config uses the OpenRouter
# provider by default, so OPENROUTER_API_KEY is preferred; if only a DeepSeek
# key is available it is written instead (flip the provider in config.yaml to
# use it — see the Dockerfile comment).
if [[ ! -f "${HERMES_ENV}" ]]; then
    if [[ -n "${OPENROUTER_API_KEY:-}" ]]; then
        printf 'OPENROUTER_API_KEY=%s\n' "${OPENROUTER_API_KEY}" > "${HERMES_ENV}"
        echo "wrote OPENROUTER_API_KEY to ${HERMES_ENV}"
    elif [[ -n "${DEEPSEEK_API_KEY:-}" ]]; then
        printf 'DEEPSEEK_API_KEY=%s\n' "${DEEPSEEK_API_KEY}" > "${HERMES_ENV}"
        echo "wrote DEEPSEEK_API_KEY to ${HERMES_ENV}"
    else
        echo "WARNING: neither OPENROUTER_API_KEY nor DEEPSEEK_API_KEY is set;" \
             "hermes runs will fail with MISSING_CREDENTIAL" >&2
    fi
fi

# HERMES_MODEL optionally overrides the model baked into the pre-seeded
# config.yaml (default: deepseek/deepseek-v4-flash-0731). Rewrite only the
# nested model.default line that still carries the default so operator edits
# are respected.
if [[ -n "${HERMES_MODEL:-}" ]] && [[ -f "${HERMES_DIR}/config.yaml" ]]; then
    sed -i "s|^  default: deepseek/deepseek-v4-flash-0731$|  default: ${HERMES_MODEL}|" "${HERMES_DIR}/config.yaml"
fi

# Make RESEARCH_ROOT visible to the server process (the compose file sets it so
# the "research/" config paths resolve into the bind-mounted volume).
if [[ -n "${RESEARCH_ROOT:-}" ]]; then
    export RESEARCH_ROOT
fi

# Run the provided CMD (the uvicorn command from the Dockerfile).
exec "$@"