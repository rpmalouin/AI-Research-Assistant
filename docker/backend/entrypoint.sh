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
# Each key is written independently (not elif): when both are supplied, the
# provider override below decides which one matters, and both must reach
# ~/.hermes/.env or the driver provider would have no credential.
if [[ -n "${DEEPSEEK_API_KEY:-}" ]] && ! grep -q '^DEEPSEEK_API_KEY=.' "${HERMES_ENV}" 2>/dev/null; then
    printf 'DEEPSEEK_API_KEY=%s\n' "${DEEPSEEK_API_KEY}" >> "${HERMES_ENV}"
    echo "appended DEEPSEEK_API_KEY to ${HERMES_ENV}"
fi

if [[ -n "${OPENROUTER_API_KEY:-}" ]] && ! grep -q '^OPENROUTER_API_KEY=.' "${HERMES_ENV}" 2>/dev/null; then
    printf 'OPENROUTER_API_KEY=%s\n' "${OPENROUTER_API_KEY}" >> "${HERMES_ENV}"
    echo "appended OPENROUTER_API_KEY to ${HERMES_ENV}"
fi

if [[ -z "${DEEPSEEK_API_KEY:-}" && -z "${OPENROUTER_API_KEY:-}" ]]; then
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

# HERMES_PROVIDER optionally overrides the provider baked into the pre-seeded
# config.yaml (default: deepseek). Required for an OpenRouter deployment: the
# default provider is the native DeepSeek API, so asking it for an OpenRouter
# model id fails — the model override alone is not enough. Same conservative
# rewrite as above: only the line still carrying the baked default. NOTE the
# app's original finding stands for DeepSeek models on OpenRouter (DSML tool
# tags arrive as text); this override is for non-DeepSeek families, whose
# tool_calls are standard.
if [[ -n "${HERMES_PROVIDER:-}" ]] && [[ -f "${HERMES_DIR}/config.yaml" ]]; then
    sed -i "s|^  provider: deepseek$|  provider: ${HERMES_PROVIDER}|" "${HERMES_DIR}/config.yaml"
fi

# Make RESEARCH_ROOT visible to the server process (the compose file sets it so
# the "research/" config paths resolve into the bind-mounted volume).
if [[ -n "${RESEARCH_ROOT:-}" ]]; then
    export RESEARCH_ROOT
fi

# HERMES_FALLBACKS optionally appends a fallback provider chain, so a rate-limit,
# overload or connection error on the primary model degrades to the next rung
# instead of failing the whole research run. Format, comma-separated:
#   provider:model,provider:model          e.g. openrouter:vendor/model:free
# The model id keeps its own colons (":free"), so the pair splits on the FIRST
# colon only. Appended once; an operator-edited config.yaml is respected.
if [[ -n "${HERMES_FALLBACKS:-}" ]] && [[ -f "${HERMES_DIR}/config.yaml" ]]; then
    if ! grep -q '^fallback_providers:' "${HERMES_DIR}/config.yaml" 2>/dev/null; then
        {
            echo "fallback_providers:"
            IFS=',' read -ra _fb_entries <<< "${HERMES_FALLBACKS}" || true
            for _entry in "${_fb_entries[@]}"; do
                _prov="${_entry%%:*}"
                _model="${_entry#*:}"
                if [[ -z "${_prov}" || -z "${_model}" || "${_prov}" == "${_entry}" ]]; then
                    echo "WARNING: skipping malformed HERMES_FALLBACKS entry '${_entry}'" >&2
                    continue
                fi
                printf '  - provider: %s\n    model: %s\n' "${_prov}" "${_model}"
            done
        } >> "${HERMES_DIR}/config.yaml"
        echo "appended fallback_providers to ${HERMES_DIR}/config.yaml"
    fi
fi

# Run the provided CMD (the uvicorn command from the Dockerfile).
exec "$@"