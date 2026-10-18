# AI Research Assistant — Project & Deployment Memory

Authoritative context for working on this repository and the live stack.
Read this first before making changes (AGENTS.md defers to it).

## What this is
Fully Dockerized local web research assistant: FastAPI backend
(backend/server.py) drives headless Hermes Agent runs (`hermes chat -q`) that
do web research via the DonSeTch MCP server (search/fetch/crawl) and write
dated HTML reports to research/reports/report-YYYY-MM-DD-<slug>.html; a
static nginx frontend (port 8080) proxies /api/* to the backend (port 8000);
research/index.html is regenerated after each run; reports older than
retention_days (30, backend/config/paths.json) are deleted. Deterministic
retention is enforced by the backend itself (filename-date based), not just
by the Hermes prompt.

## Repo conventions
- All code generated/maintained with DeepSeek-Harness (dsh) + code-review-graph
  (CRG). SPEC.md is the source of truth for structure/behavior.
- dsh invocation (from your local dsh checkout): DSH_PERMISSION_MODE=danger-full-access
  OPENROUTER_API_KEY="<your-openrouter-key>" pnpm dsh --profile headless
  --patch openrouter.patch.yml "<task>". Flash for codegen, Pro for reasoning.
- CRG: graph.db under .code-review-graph/; build/update via
  build_or_update_graph_tool with repo_root=<repo> (full_rebuild after big changes).
  Repo registered in ~/.code-review-graph/registry.json.

## Deployment (live stack)
- Up: docker compose --env-file .env -f docker/docker-compose.yml up -d --build
- .env at repo root (gitignored) holds DEEPSEEK_API_KEY (primary; the
  pre-seeded Hermes config uses the NATIVE deepseek provider — OpenRouter
  passes DeepSeek DSML tool-call tags through as plain text that Hermes
  cannot execute, so provider=openrouter yields tool_turns=0 and empty
  reports; provider=deepseek converts DSML server-side).
- Backend image (docker/Dockerfile.backend) is Debian trixie (glibc 2.41):
  donsetch's ONNX Runtime needs glibc>=2.38, so NO LD_PRELOAD shim inside the
  container. Runtime stage also installs xz-utils (Hermes installer extracts
  Node 26 .tar.xz) and libatomic1 (Node 26 binary links libatomic.so.1).
- donsetch is built from the rpmalouin fork at a PINNED commit
  (`ARG DONSETCH_COMMIT`, currently `1d3eedb6` = v4.10.1, synced 2026-10-18).
  Since 4.x `build.rs` drops `libonnxruntime.so` beside the binary
  (`target/release/`) instead of `vendor/onnx/`, and the staging step copies
  whichever exists — bumping the pin without that check yields a runtime image
  with no ONNX and rerank/ocr fail to load. Verified in-image: `donsetch
  --version` 4.10.1 with `pdfium static, chromium/7809`, and a live search
  returns reranked results with no shim.
- Pre-seeded /root/.hermes/config.yaml in the image: model {default:
  deepseek-v4-flash, provider: deepseek}, mcp_servers.donsetch (stdio,
  /usr/local/bin/donsetch mcp --supervised), tools.tool_search.enabled: off
  (MCP tools are deferrable by default; deferral made headless runs answer
  with text and zero tool calls). DONGHOST_NO_SANDBOX=1 (Chromium sandbox
  cannot init in containers).
- entrypoint.sh fills ~/.hermes/.env by KEY PRESENCE (grep '^VAR=.'), not
  file existence — Hermes' install.sh ships a 24KB commented template .env,
  so a file-existence guard never writes the key.
- research/ is a host bind mount using an absolute host path via
  ${RESEARCH_VOLUME:-/appdata/A--docker_stacks/AI-Research-Assistant/research},
  because dockhand resolves relative paths in its own namespace
  (/app/data/stacks/...) which the host daemon auto-creates as an EMPTY dir
  (lost-reports bug, seen live). RESEARCH_ROOT still points the config paths at
  the mount. Reports persist on host; gitignored.
- compose resolves relative paths against docker/ (compose file dir), hence
  context: ..; .env lookup also follows docker/, hence
  --env-file .env from the repo root; the backend loads the repo-root .env
  explicitly via env_file: ../.env (needed for dockhand, which only
  auto-detects .env in the compose dir).

## Gotchas
- A research run costs ~90-150s and real DeepSeek API tokens.
- First donsetch search in a fresh container downloads the ONNX rerank model.
- hermes chat -q exits 0 even when it produced no report (e.g. missing key) —
  the backend surfaces 'report file was not created' on those runs.
- Repeated same-day same-query runs get -2/-3 suffixes, never overwrite.
- opbrain-ui/systemd and other host services must not be pkilled by dsh test
  runs (systemd auto-restarts, but avoid).
