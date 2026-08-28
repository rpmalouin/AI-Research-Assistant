# AI-Research-Assistant — Build Specification

Implement this specification COMPLETELY. All files must be written under the
repo root `/appdata/A--docker_stacks/AI-Research-Assistant`. Do NOT create or
modify any file outside that root. Do NOT touch the dsh checkout you are
running from.

This is a fully Dockerized local web research assistant: a user submits a
search query through a web UI, the backend invokes Hermes Agent (which does
web research via the DonSeTch MCP server), a dated HTML research report is
generated into `research/reports/`, the static `research/index.html` listing
is regenerated, and reports older than a retention window are deleted.

## Mandatory repo structure (create exactly this)

```
AI-Research-Assistant/
  README.md                     # see README section below
  AGENTS.md                     # see AGENTS section below
  .gitignore                    # see GITIGNORE section below

  docker/
    Dockerfile.backend
    Dockerfile.frontend
    docker-compose.yml
    nginx.conf                  # nginx config for the frontend container
    backend/
      entrypoint.sh             # container startup: prep hermes, start API

  backend/
    server.py                   # FastAPI app (see API section)
    hermes_prompts.md           # prompts used to drive Hermes (see section)
    config/
      paths.json                # report dir, retention policy, ports, etc.

  frontend/
    index.html                  # search box + report list UI
    report-template.html        # HTML template Hermes fills for each report
    assets/
      style.css
      app.js                    # calls backend /run-research etc.

  research/
    reports/.gitkeep            # keep the dir in git; generated reports are
                                # gitignored (see GITIGNORE)
    index.html                  # (generated at runtime — do NOT commit content)
```

## Backend (`backend/server.py`)

Language: Python 3.12, framework FastAPI + uvicorn. Single file, well
commented, no external deps beyond `fastapi`, `uvicorn`, stdlib.

Reads config from `backend/config/paths.json` (see CONFIG section). All
path values in paths.json are relative to the repo root; resolve them against
the backend's working directory (`/app` inside the container). Honor the
`RESEARCH_ROOT` env var if set (overrides the base directory for all paths).

### Endpoints

1. `POST /run-research`
   - Request body JSON: `{"query": "<user search terms>"}`
   - Validate: query is a non-empty string (400 otherwise).
   - Behavior:
     a. Compute a slug from the query (lowercase, alphanumerics + hyphens,
        strip non-alnum, max ~48 chars) and today's date string
        `YYYY-MM-DD` (UTC).
     b. Build the target report path
        `research/reports/report-YYYY-MM-DD-<slug>.html`. If it already
        exists, append `-2`, `-3`, ... so runs never overwrite.
     c. Read the research prompt from `backend/hermes_prompts.md`, substitute
        the `{{query}}` placeholder with the user's query, and invoke Hermes
        headless via subprocess:
        `hermes chat -q "<prompt>"` (the prompt instructs Hermes to use the
        DonSeTch MCP tools for web research, write the report file at the
        exact target path, regenerate research/index.html, and delete reports
        older than the retention window).
        Pass through the container environment (API keys must reach Hermes).
        Timeout generously (default 600s, configurable via `hermes_timeout`
        in paths.json). Capture stdout+stderr; on non-zero exit, respond
        500 with `{status: "error", message: <stderr tail>}`.
     d. After Hermes finishes (success or failure), run the retention
        cleanup itself as a deterministic fallback (see RETENTION), so the
        API contract holds even if Hermes skipped it.
     e. If the report file still does not exist after the run, respond 500
        with a useful error.
     f. Respond 200 JSON:
        `{"status": "ok", "report_path": "reports/report-YYYY-MM-DD-<slug>.html", "deleted_reports": ["reports/<old-file>.html", ...]}`
        (`report_path` is the path relative to the research/ directory so the
        frontend can link to it; `deleted_reports` lists relative paths of
        removed files, empty list if none).

2. `GET /reports`
   - Returns JSON array of all reports in `research/reports/` matching
     `report-*.html`, sorted newest first:
     `[{"filename": "report-2026-08-28-foo.html", "date": "2026-08-28", "title": "<title or slug>", "path": "reports/report-2026-08-28-foo.html"}, ...]`
   - `date` parsed from the filename; `title` from the first `<title>` tag of
     the file (fallback: the slug portion, humanized).

3. `GET /index`
   - Returns the contents of `research/index.html` (text/html). 404 with a
     helpful message if it doesn't exist yet.

4. `GET /reports/{filename}` — serve a single report file from
   `research/reports/` (guard against path traversal: filename must match
   `^report-[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9-]+\.html$` and resolve inside
   the reports dir).

5. `GET /health` — `{"status": "ok"}` (used by compose healthcheck).

CORS: allow all origins (the frontend proxies via nginx, but keep it
permissive for local use).

Server binds `0.0.0.0:8000` (port from paths.json `port`).

## Retention

- `retention_days` in paths.json (default 30).
- Deterministic rule: for each `report-*.html` in the reports dir, parse the
  date from the filename; delete the file if it is older than
  `retention_days` (UTC, compared to today). Collect deleted relative paths.
- Runs as a fallback after every `/run-research` (step d above) AND as part
  of the backend startup (so old reports get cleaned even if no research is
  ever triggered). Startup cleanup does not need to report anywhere; log it.

## Research prompt (`backend/hermes_prompts.md`)

Markdown file, two clearly delimited sections. Section 1 "RESEARCH PROMPT":
a prompt template for Hermes that:
- instructs Hermes it is a web research assistant using the DonSeTch MCP
  tools (`mcp__donsetch__web_search`, `mcp__donsetch__web_fetch`,
  `mcp__donsetch__web_crawl`) for research — multiple searches, fetch the
  most promising sources, prefer recent and authoritative material;
- says to write the finished report as a dated, styled HTML file at the
  absolute target path (placeholders `{{report_path}}`, `{{query}}`,
  `{{today}}`);
- says to fill `frontend/report-template.html` (read it first, keep its
  structure/styles, replace the content placeholders) rather than inventing
  new markup;
- says to regenerate `research/index.html` — a list of all reports in
  `research/reports/` with links `reports/<filename>`, dates, and titles
  (parse `<title>` from each file), newest first, wrapped in a simple
  consistent page (title "AI Research — Index", links to
  `/reports/<filename>`);
- says to delete any report in `research/reports/` older than the retention
  window (state the number of days);
- says to end its final message with a single line:
  `REPORT_PATH: <relative path from research/ dir>` and nothing after it.

Section 2 "HTML GENERATION GUIDELINES": how a report page should look —
clean, readable, single-file HTML embedding CSS (no external assets), header
with title/date/query, a sources section listing the URLs consulted, content
sections with headings, and a footer with the generation date. Emphasize:
real content from the research (never fabricate), citations linked to
sources, and valid HTML.

The backend substitutes `{{query}}`, `{{report_path}}`, `{{today}}`,
`{{retention_days}}` in the RESEARCH PROMPT section before invoking Hermes.

## Config (`backend/config/paths.json`)

```json
{
  "report_dir": "research/reports",
  "index_path": "research/index.html",
  "template_path": "frontend/report-template.html",
  "prompts_path": "backend/hermes_prompts.md",
  "retention_days": 30,
  "port": 8000,
  "hermes_timeout": 600
}
```

## Frontend

### `frontend/index.html`
Single page: header ("AI Research Assistant"), a search form (text input
placeholder "Enter a research query…" + submit button "Run Research"), a
status area (progress messages while a research run is in flight), and a
"Existing reports" section listing reports fetched from the API. References
`assets/style.css` and `assets/app.js`. Accessible: labels, button types.

### `frontend/assets/app.js`
- On load: `fetch('/api/reports')` → render the report list (each item:
  date badge, title, link to the report).
- On form submit: prevent default, disable the button, show "Running
  research…" status, `POST /api/run-research` with
  `{"query": <input value>}`; on success show the new report path + how many
  old reports were deleted, refresh the report list, re-enable the button;
  on error show the error message and re-enable.
- All API calls go through `/api/*` (nginx proxies to the backend), so no
  hardcoded backend hostname.

### `frontend/report-template.html`
A complete standalone HTML template with placeholders Hermes is told to fill:
`{{TITLE}}`, `{{DATE}}`, `{{QUERY}}`, `{{SOURCES}}`, `{{CONTENT}}` (and a
`{{FOOTER_DATE}}`). Includes embedded CSS (dark-on-light, readable typography,
max-width article layout, sources list styling, footer). Keep it neutral —
the generated reports inherit this look.

### `frontend/assets/style.css`
Matches the template's design language. Styling for the header, search box,
status area, report list (cards with date badge), responsive layout.

## Docker

### `docker/Dockerfile.backend`
Multi-stage, self-contained (builds everything from the repo context — no
dependency on host files):

- Stage 1 `builder`: FROM `rust:slim` (Debian trixie), install build deps
  (cmake, g++, gcc, gnupg, libclang-dev, libssl-dev, make, nasm, curl, tar,
  git, pkg-config), install Go (BoringSSL build dep) — mirror the well-known
  donsetch container build: clone `https://github.com/rpmalouin/donsetch`
  at a pinned commit, `cargo build --release --features ocr,rerank --locked`
  (pre-fetch PDFium with retries like the donsetch Dockerfile does), stage
  `vendor/onnx/libonnxruntime.so` beside the binary. Pin the donsetch commit
  via ARG `DONSETCH_COMMIT` with a sensible default; document how to bump it.
- Stage 2 `runtime`: FROM `debian:trixie-slim`. Install python3-venv, pip,
  curl, ca-certificates, git, libgcc-s1. Install Hermes Agent headless:
  `curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash`
  (installs uv + hermes launcher under /root/.local/bin). Copy the donsetch
  binary + `libonnxruntime.so` from builder to `/usr/local/bin/` (trixie's
  glibc 2.41 ≥ 2.38 — the host's LD_PRELOAD shim is NOT needed here; do not
  add it). `ENV DONGHOST_NO_SANDBOX=1` (container escape hatch, same as the
  donsetch image). Pre-seed `~/.hermes/config.yaml` so headless runs work
  with zero interaction: a nested `model:` block with provider `openrouter`
  and model `deepseek/deepseek-v4-flash-0731` (env `OPENROUTER_API_KEY`), and
  register the donsetch MCP server as stdio under the snake_case
  `mcp_servers:` key: `command: /usr/local/bin/donsetch`,
  `args: ["mcp", "--supervised"]`.
  (Document in the Dockerfile comments that `DEEPSEEK_API_KEY` can be used
  instead by flipping `model.provider` — keep the pre-seeded config minimal
  and overridable by env `HERMES_MODEL`, which rewrites the nested
  `model.default` line at runtime in entrypoint.sh.) Make `hermes` and `uv`
  available on PATH (`/root/.local/bin`). `ENV PATH=/root/.local/bin:$PATH`.
- Copy `backend/`, `frontend/`, `backend/config/` into `/app/`, copy
  `docker/backend/entrypoint.sh` as `/app/entrypoint.sh`, chmod +x.
- `WORKDIR /app`, `ENV PYTHONUNBUFFERED=1`.
- Install python deps: `pip install --no-cache-dir fastapi uvicorn` (pin
  sensible versions). `pip install` may need `--break-system-packages` on
  Debian trixie (externally-managed-environment) — handle it.
- `EXPOSE 8000`, `ENTRYPOINT ["/app/entrypoint.sh"]`, default CMD
  `["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000"]`.

### `docker/backend/entrypoint.sh`
- If `~/.hermes/.env` missing: write `OPENROUTER_API_KEY=...` from env
  (or `DEEPSEEK_API_KEY=...` if only that is set) — never overwrite an
  existing .env.
- If `RESEARCH_ROOT` env set, export it for the server.
- `exec "$@"` (runs the uvicorn CMD).

### `docker/Dockerfile.frontend`
FROM `nginx:alpine`. Copy `frontend/index.html` to `/usr/share/nginx/html/`,
`frontend/assets/` to `/usr/share/nginx/html/assets/`, and
`docker/nginx.conf` to `/etc/nginx/conf.d/default.conf`. `EXPOSE 80`.

### `docker/nginx.conf`
Server on port 80. Serves the static files. Proxies:
- `/api/` → `http://backend:8000/` (strip the `/api` prefix)
- `/index` → `http://backend:8000/index`
- `/reports/` → `http://backend:8000/reports/`
- `/health` → `http://backend:8000/health`
Pass the Host header. Reasonable proxy timeouts (proxy_read_timeout 600s for
long research runs).

### `docker/docker-compose.yml`
- `name: ai-research-assistant`
- Service `backend`:
  - build: context `.` (repo root), dockerfile `docker/Dockerfile.backend`
  - ports `"8000:8000"`
  - volumes `./research:/app/research`
  - env: `OPENROUTER_API_KEY: ${OPENROUTER_API_KEY:-}` (and/or
    `DEEPSEEK_API_KEY: ${DEEPSEEK_API_KEY:-}`), `RESEARCH_ROOT: /app/research`
  - healthcheck: `curl -fsS http://localhost:8000/health` (install curl in
    image — already done) with start_period 15s
  - restart: unless-stopped
- Service `frontend`:
  - build: same context, dockerfile `docker/Dockerfile.frontend`
  - ports `"8080:80"`
  - depends_on: backend with `condition: service_healthy`
  - restart: unless-stopped
- Root `.env` file next to docker-compose.yml holds the API keys (documented
  in README; `.env` is gitignored). Compose reads it automatically.
- Note in comments: keys can alternatively come from the shell environment.

## README.md (repo root)

Sections, in order:
1. Title + one-paragraph description of the project.
2. **Architecture** — short description + ASCII diagram of the flow:
   browser → frontend (nginx) → backend (FastAPI) → Hermes Agent →
   DonSeTch MCP (web search/fetch/crawl) → reports on disk.
3. **Repository layout** — the tree above with one-line comments.
4. **Prerequisites** — Docker + Docker Compose (with compose v2 plugin),
   an OpenRouter API key (or DeepSeek API key).
5. **Setup** — copy `.env.example` to `.env` and fill the key(s).
   Provide a `.env.example` at repo root (gitignored .env, committed
   .env.example) with `OPENROUTER_API_KEY=` / `DEEPSEEK_API_KEY=` lines.
6. **Build & run** — `docker compose up -d --build`; open
   http://localhost:8080; API directly at http://localhost:8000
   (list the endpoints). `docker compose logs -f backend`.
7. **How the research workflow works** — walk through: query typed in UI →
   POST /api/run-research → backend substitutes the research prompt → Hermes
   headless run with DonSeTch MCP tools → report HTML written to
   research/reports/ → index regenerated → retention cleanup → response
   returned to the UI.
8. **Retention & cleanup** — the 30-day rule, where it is configured
   (`backend/config/paths.json` `retention_days`), when it runs (after each
   research run + at backend startup), filename date parsing.
9. **Integration: Hermes + DonSeTch + DeepSeek-Harness + CRG** — explain the
   roles: Hermes Agent is the research brain (runs headless in the backend
   container, drives the DonSeTch MCP server for stealth web search/fetch/
   crawl, and generates the HTML); DonSeTch is the Rust MCP web-research
   server (search + semantic reranking, bot-wall bypassing fetch, crawl);
   DeepSeek-Harness (dsh) is the coding agent used to generate and maintain
   this very repo (all code in this repo was produced by `dsh` headless runs
   routed through OpenRouter to `deepseek/deepseek-v4-flash-0731`);
   code-review-graph (CRG) builds a knowledge graph of this repo (graph.db
   under `.code-review-graph/`) used for graph-first exploration and review
   of every change. Include the exact commands: the dsh invocation pattern
   (`OPENROUTER_API_KEY=... pnpm dsh --profile headless --patch
   openrouter.patch.yml "<task>"`) and the CRG build command
   (`build_or_update_graph_tool` with repo_root). Note the glibc story:
   DonSeTch's ONNX Runtime needs glibc ≥ 2.38, which is why the backend
   image is trixie-based and why no LD_PRELOAD shim is needed inside the
   container (unlike the host).
10. **Troubleshooting** — common issues: missing API key (backend logs show
    MISSING_CREDENTIAL), first research run downloads the ONNX rerank model
    (slow first search), long research runs vs nginx proxy timeout, resetting
    the backend (docker compose down -v removes nothing important — reports
    live in ./research), regenerating a report for the same query gets a -2
    suffix.

## AGENTS.md (repo root)

Concise agent rules: this repo's code is generated and maintained with
DeepSeek-Harness (dsh) + code-review-graph (CRG); graph-first exploration
before grep; run dsh from the checkout at /appdata/deepseek-harness with the
OpenRouter patch and the model routing mandate (Flash for codegen/structure,
Pro for reasoning/anomaly); never commit secrets or generated reports
(research/reports/*.html); read MEMORY.md if present before changes.

## GITIGNORE (.gitignore)

```
.env
__pycache__/
*.pyc
research/reports/*.html
.code-review-graph/
```
(keep `research/reports/.gitkeep` tracked)

## Quality bar

- The backend must be runnable as `uvicorn server:app` from /app.
- All endpoints behave exactly as specified; retention is deterministic.
- Frontend works when nginx proxies /api to the backend.
- No secrets anywhere in committed files.
- Shell scripts are `set -euo pipefail` and quoted.
- Comments explain the WHY for anything non-obvious (glibc, DONGHOST_NO_SANDBOX,
  stripped /api prefix, -2 suffix logic).
