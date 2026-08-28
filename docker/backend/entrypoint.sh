#!/usr/bin/env bash
# Container startup: prepare Hermes credentials, then hand over to the CMD.
set -euo pipefail

HERMES_DIR="${HOME}/.hermes"
HERMES_ENV="${HERMES_DIR}/.env"

mkdir -p "${HERMES_DIR}"

# Write the API key for Hermes into ~/.hermes/.env, but only when the key line
# is absent: install.sh ships a commented TEMPLATE .env (file always exists),
# so existence cannot be the test — presence of a non-empty key line
# (^VAR=.) is. Append, never overwrite or clobber the template comments; a
# key mounted in or edited by the operator wins because we only fill lines
# that are missing. The pre-seeded Hermes config uses the deepseek provider
# by default, so DEEPSEEK_API_KEY is preferred; an OpenRouter key alone is
# written as a fallback but leaves hermes with no usable credential for the
# default provider.
if [[ -n "${DEEPSEEK_API_KEY:-}" ]] && ! grep -q '^DEEPSEEK_API_KEY=.' "${HERMES_ENV}" 2>/dev/null; then
    printf 'DEEPSEEK_API_KEY=%s\n' "${DEEPSEEK_API_KEY}" >> "${HERMES_ENV}"
    echo "appended DEEPSEEK_API_KEY to ${HERMES_ENV}"
elif [[ -n "${OPENROUTER_API_KEY:-}" ]] && ! grep -q '^OPENROUTER_API_KEY=.' "${HERMES_ENV}" 2>/dev/null; then
    printf 'OPENROUTER_API_KEY=%s\n' "${OPENROUTER_API_KEY}" >> "${HERMES_ENV}"
    echo "appended OPENROUTER_API_KEY to ${HERMES_ENV}"
else
    echo "WARNING: neither DEEPSEEK_API_KEY nor OPENROUTER_API_KEY is set;" \
         "hermes runs will fail with MISSING_CREDENTIAL" >&2
fi

# HERMES_MODEL optionally overrides the model baked into the pre-seeded
# config.yaml (default: deepseek-v4-flash). Rewrite only the
# nested model.default line that still carries the default so operator edits
# are respected.
if [[ -n "${HERMES_MODEL:-}" ]] && [[ -f "${HERMES_DIR}/config.yaml" ]]; then
    sed -i "s|^  default: deepseek-v4-flash$|  default: ${HERMES_MODEL}|" "${HERMES_DIR}/config.yaml"
fi

# Make RESEARCH_ROOT visible to the server process (the compose file sets it so
# the "research/" config paths resolve into the bind-mounted volume).
if [[ -n "${RESEARCH_ROOT:-}" ]]; then
    export RESEARCH_ROOT
fi

# Run the provided CMD (the uvicorn command from the Dockerfile).
exec "$@"