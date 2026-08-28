#!/usr/bin/env python3
"""FastAPI backend for the AI Research Assistant.

The backend is the thin control plane of the stack. It turns a user query
into a headless Hermes Agent run (`hermes chat -q "<prompt>"`) that does real
web research through the DonSeTch MCP server and writes a dated HTML report
to disk. On top of that it owns two deterministic guarantees that hold
regardless of what Hermes does: retention cleanup (delete reports older than
`retention_days`, judged by the date encoded in the filename) and a fresh
`research/index.html` whenever reports exist on disk.

Configuration comes from `backend/config/paths.json` (see the CONFIG section
of the SPEC). Path values are relative to the repo root — `/app` inside the
container, the working directory — unless `RESEARCH_ROOT` is set (see
`resolve_path`).
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
import subprocess
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

logger = logging.getLogger("ai_research")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

# Path to the config file, relative to the working directory. The container
# WORKDIR is /app with the repo layout mirrored (/app/backend/..., PYTHONPATH
# includes /app/backend), and a local run's working directory is the repo
# root, so this single relative path resolves correctly in both worlds.
CONFIG_RELPATH = Path("backend/config/paths.json")

# A report filename encodes the date and the query slug:
#   report-YYYY-MM-DD-<slug>.html
# The first regex also drives listing/retention (group(1)=date, group(2)=slug);
# the second is the strict pattern the traversal guard in GET /reports/{name}
# requires, exactly as specified in the SPEC.
REPORT_NAME_RE = re.compile(r"^report-([0-9]{4}-[0-9]{2}-[0-9]{2})-([a-z0-9-]+)\.html$")
SAFE_REPORT_NAME_RE = re.compile(r"^report-[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9-]+\.html$")

TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class Config:
    """Validated runtime configuration resolved to absolute paths."""

    report_dir: Path          # where dated report HTML files live
    index_path: Path          # research/index.html, regenerated from reports
    template_path: Path       # frontend/report-template.html (Hermes reads it)
    prompts_path: Path        # backend/hermes_prompts.md (research prompt source)
    retention_days: int       # delete reports older than this many days
    port: int                 # uvicorn port (Dockerfile CMD passes 8000)
    hermes_timeout: int       # seconds to allow a headless Hermes run


def resolve_path(rel: str, repo_root: Path, research_root: Optional[Path]) -> Path:
    """Resolve a config path against the repo root, honoring RESEARCH_ROOT.

    `RESEARCH_ROOT` overrides the base of the *research area*: a relative
    path whose first segment is "research" (e.g. "research/reports") is
    resolved under `research_root` with that prefix stripped, while
    frontend/ and backend/ paths always resolve under the repo root.

    Why this split: in the container the Dockerfile bakes backend/ and
    frontend/ into /app, but only ./research is bind-mounted (at
    /app/research) so generated reports persist on the host. docker-compose
    therefore sets RESEARCH_ROOT=/app/research; resolving "research/reports"
    against /app/research gives /app/research/reports — inside the mount —
    instead of the wrong /app/research/research/reports a naive join would
    produce.
    """
    parts = rel.replace("\\", "/").split("/")
    if research_root is not None and parts and parts[0] == "research":
        return research_root.joinpath(*parts[1:])
    return repo_root.joinpath(*parts)


def load_config() -> Config:
    """Load, validate and resolve backend/config/paths.json.

    The spec wants misconfiguration to fail loud: a missing file, a missing
    key, or a non-positive integer is a hard startup error, not a runtime
    surprise.
    """
    repo_root = Path.cwd()
    research_root = Path(os.environ["RESEARCH_ROOT"]) if os.environ.get("RESEARCH_ROOT") else None
    cfg_path = repo_root / CONFIG_RELPATH
    if not cfg_path.is_file():
        raise RuntimeError(
            f"config file not found at {cfg_path} (run the server from the repo root, "
            "or /app inside the container)"
        )
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))

    required = {
        "report_dir", "index_path", "template_path", "prompts_path",
        "retention_days", "port", "hermes_timeout",
    }
    missing = required - set(raw)
    if missing:
        raise RuntimeError(f"{cfg_path} is missing keys: {sorted(missing)}")

    for key in ("retention_days", "port", "hermes_timeout"):
        if not isinstance(raw[key], int) or raw[key] <= 0:
            raise RuntimeError(f"{cfg_path} key {key!r} must be a positive integer")

    return Config(
        report_dir=resolve_path(raw["report_dir"], repo_root, research_root),
        index_path=resolve_path(raw["index_path"], repo_root, research_root),
        template_path=resolve_path(raw["template_path"], repo_root, research_root),
        prompts_path=resolve_path(raw["prompts_path"], repo_root, research_root),
        retention_days=raw["retention_days"],
        port=raw["port"],
        hermes_timeout=raw["hermes_timeout"],
    )


CONFIG = load_config()


def ensure_layout(cfg: Config) -> None:
    """Create the reports directory if it does not exist yet.

    The compose bind-mount provides /app/research, but a fresh checkout (or a
    dev run without the mount) may lack the reports subdirectory; retention
    and report writes need it to exist.
    """
    cfg.report_dir.mkdir(parents=True, exist_ok=True)


def today_utc() -> date:
    """The date used everywhere age is judged: UTC, as the spec requires."""
    return datetime.now(timezone.utc).date()


def compute_slug(query: str) -> str:
    """Turn free-form user input into a filesystem-safe slug.

    The rule from the spec: lowercase, alphanumerics plus hyphens, strip
    non-alphanumerics, cap at ~48 chars. A degenerate query like "!!!" would
    produce an empty slug and a broken filename, so fall back to a constant —
    the suffix logic below still guarantees the run never overwrites.
    """
    slug = re.sub(r"[^a-z0-9]+", "-", query.lower()).strip("-")
    slug = slug[:48].rstrip("-")
    return slug or "research"


def pick_report_target(report_dir: Path, today: str, slug: str) -> Path:
    """Choose the report path, appending -2, -3, ... when the name is taken.

    Repeated runs for the same query on the same day must never overwrite an
    earlier report ("-2 suffix" behaviour, called out in the README
    troubleshooting section), so the first free numbered variant wins.
    """
    target = report_dir / f"report-{today}-{slug}.html"
    n = 2
    while target.exists():
        target = report_dir / f"report-{today}-{slug}-{n}.html"
        n += 1
    return target


def extract_research_prompt(prompts_path: Path) -> str:
    """Return the RESEARCH PROMPT section of backend/hermes_prompts.md.

    The file has two `## `-delimited sections; only the first is a prompt to
    substitute into. Returning the whole file would leak the guidelines block
    into the model context, so we cut at the next level-2 heading.
    """
    text = prompts_path.read_text(encoding="utf-8")
    sections: dict[str, list[str]] = {}
    current: Optional[str] = None
    for line in text.splitlines():
        heading = re.match(r"^##\s+(.+?)\s*$", line)
        if heading:
            current = heading.group(1)
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(line)
    if "RESEARCH PROMPT" not in sections:
        raise RuntimeError(
            f"{prompts_path} has no '## RESEARCH PROMPT' section (checked headings "
            "matching /^## /)"
        )
    return "\n".join(sections["RESEARCH PROMPT"]).strip()


def humanize_slug(slug: str) -> str:
    """'figma-context-tokens' -> 'Figma Context Tokens' — the title fallback."""
    return slug.replace("-", " ").strip().title()


def extract_title(report: Path) -> Optional[str]:
    """First <title> tag of a report file, or None if missing/unreadable.

    Reading the file is best-effort by design: a report that is not valid
    UTF-8 or lacks a title must not break the listing — it falls back to the
    humanized slug instead.
    """
    try:
        text = report.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = TITLE_RE.search(text)
    if not m:
        return None
    title = re.sub(r"\s+", " ", m.group(1)).strip()
    return title or None


def list_reports(cfg: Config) -> list[dict]:
    """All reports in the reports dir, newest first.

    Returns the API shape directly: {filename, date, title, path}. Title comes
    from the file's first <title> tag, falling back to the humanized slug.
    Files whose names do not match the report pattern are skipped — they are
    not ours to claim.
    """
    reports: list[dict] = []
    for f in sorted(cfg.report_dir.glob("report-*.html"), reverse=True):
        m = REPORT_NAME_RE.match(f.name)
        if not m:
            continue
        date_str, slug = m.group(1), m.group(2)
        reports.append(
            {
                "filename": f.name,
                "date": date_str,
                "title": extract_title(f) or humanize_slug(slug),
                "path": f"reports/{f.name}",
            }
        )
    return reports


def run_retention(cfg: Config) -> list[str]:
    """Deterministic retention cleanup; returns deleted paths relative to research/.

    The age is the date parsed from the filename, compared against today (UTC)
    — NOT the file mtime. That is what makes the rule deterministic: the same
    directory state always yields the same deletions, regardless of when files
    were copied, touched, or restored. A file is deleted when its date is
    strictly older than retention_days.
    """
    deleted: list[str] = []
    cutoff = today_utc() - timedelta(days=cfg.retention_days)
    for f in sorted(cfg.report_dir.glob("report-*.html")):
        m = REPORT_NAME_RE.match(f.name)
        if not m:
            continue
        try:
            file_date = datetime.strptime(m.group(1), "%Y-%m-%d").date()
        except ValueError:
            # A name matching the pattern but with an impossible date (e.g.
            # 2026-13-99) cannot be judged; leave the file alone.
            continue
        if file_date < cutoff:
            f.unlink(missing_ok=True)
            deleted.append(f"reports/{f.name}")
    return deleted


_INDEX_CSS = """\
* { box-sizing: border-box; }
body { font-family: -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
       margin: 0; background: #f7f5f2; color: #222; line-height: 1.6; }
main { max-width: 860px; margin: 0 auto; padding: 2rem 1.25rem 3rem; }
header.site { border-bottom: 3px solid #2c3e50; padding-bottom: .75rem; margin-bottom: 1.5rem; }
h1 { font-size: 1.6rem; margin: 0; color: #2c3e50; }
ul.reports { list-style: none; padding: 0; margin: 0; }
li.report { display: flex; align-items: baseline; gap: .75rem; padding: .75rem .5rem; border-bottom: 1px solid #ddd; }
.date { flex: none; font-size: .78rem; color: #fff; background: #2c3e50; border-radius: 999px; padding: .15rem .6rem; }
a { color: #155e75; text-decoration: none; }
a:hover { text-decoration: underline; }
footer { margin-top: 2rem; font-size: .85rem; color: #666; }
"""


def regenerate_index(cfg: Config) -> bool:
    """Rewrite research/index.html from the current reports on disk.

    Hermes is the primary author of this file (its prompt demands it), but the
    index is part of the API surface (GET /index) and must not go stale when a
    Hermes run fails or skips it — so the backend regenerates it from the same
    `list_reports` data after every run and at startup. It is a no-op (False)
    when nothing exists to list yet.
    """
    reports = list_reports(cfg)
    # The repo ships an EMPTY research/index.html (per SPEC: generated at
    # runtime, do not commit content). An empty file counts as "not generated",
    # so /index 404s helpfully before the first run; once anything exists to
    # list (or a previous run left real content), keep the index current.
    index_generated = cfg.index_path.is_file() and cfg.index_path.stat().st_size > 0
    if not reports and not index_generated:
        return False
    items = "\n".join(
        f'<li class="report"><span class="date">{r["date"]}</span>'
        f'<a href="reports/{r["filename"]}">{html.escape(r["title"])}</a></li>'
        for r in reports
    )
    page = (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
        "<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        "<title>AI Research — Index</title>\n"
        f"<style>{_INDEX_CSS}</style>\n</head>\n<body>\n<main>\n"
        "<header class=\"site\"><h1>AI Research — Index</h1></header>\n"
        f"<ul class=\"reports\">\n{items}\n</ul>\n"
        f"<footer>Generated {today_utc().isoformat()} (UTC) by the AI Research Assistant.</footer>\n"
        "</main>\n</body>\n</html>\n"
    )
    cfg.index_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.index_path.write_text(page, encoding="utf-8")
    return True


def stderr_tail(proc: subprocess.CompletedProcess) -> str:
    """Human-readable error tail for a failed Hermes run.

    The spec says the 500 message is the stderr tail; when Hermes produced no
    stderr the stdout tail carries the useful signal, and when it produced
    neither the exit code is all we have.
    """
    tail = (proc.stderr or "").strip() or (proc.stdout or "").strip()
    if not tail:
        return f"hermes exited with status {proc.returncode} and produced no output"
    if len(tail) > 2000:
        tail = "… (truncated) " + tail[-2000:]
    return tail


class ResearchRequest(BaseModel):
    # Untyped on purpose: pydantic would reject a non-string with 422, but the
    # SPEC's contract is "400 otherwise" for anything that is not a non-empty
    # string — so the endpoint itself validates and answers 400 uniformly.
    query: object


def error_response(status: int, message: str) -> JSONResponse:
    """One consistent error shape for every non-2xx response."""
    return JSONResponse(status_code=status, content={"status": "error", "message": message})


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Startup housekeeping: layout, retention, and a fresh index.

    Retention runs at startup so old reports are cleaned even if no research
    is ever triggered (spec: "Startup cleanup does not need to report
    anywhere; log it").
    """
    ensure_layout(CONFIG)
    deleted = run_retention(CONFIG)
    if deleted:
        logger.info("startup retention deleted %d report(s): %s", len(deleted), ", ".join(deleted))
    if regenerate_index(CONFIG):
        logger.info("startup regenerated %s from reports on disk", CONFIG.index_path)
    logger.info(
        "config: report_dir=%s index=%s retention_days=%d hermes_timeout=%ds",
        CONFIG.report_dir, CONFIG.index_path, CONFIG.retention_days, CONFIG.hermes_timeout,
    )
    yield


app = FastAPI(title="AI Research Assistant", version="1.0.0", lifespan=lifespan)

# Permissive CORS: the frontend normally reaches the API through the nginx
# proxy (same origin), but the API must stay usable from any local tool
# without proxy configuration. No credentials are used, so a wildcard origin
# is safe here.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health() -> dict:
    """Liveness probe used by the compose healthcheck."""
    return {"status": "ok"}


@app.post("/run-research")
def run_research(payload: ResearchRequest) -> JSONResponse:
    """Run one research query end to end.

    Flow: validate -> slug + target path (never overwrite) -> substitute the
    research prompt -> `hermes chat -q "<prompt>"` -> deterministic retention
    fallback -> fresh index -> verify the report exists -> answer.
    """
    query = payload.query
    if not isinstance(query, str) or not query.strip():
        return error_response(400, "query must be a non-empty string")
    query = query.strip()

    slug = compute_slug(query)
    today_str = today_utc().isoformat()
    target = pick_report_target(CONFIG.report_dir, today_str, slug)

    prompt = extract_research_prompt(CONFIG.prompts_path)
    prompt = (
        prompt.replace("{{query}}", query)
        .replace("{{report_path}}", str(target.resolve()))
        .replace("{{today}}", today_str)
        .replace("{{retention_days}}", str(CONFIG.retention_days))
    )

    # Sync endpoint: the blocking subprocess call runs in FastAPI's threadpool,
    # keeping the event loop free. The env is passed through untouched — the
    # API keys the container was started with (OPENROUTER_API_KEY and friends)
    # must reach Hermes, which also reads its own ~/.hermes/.env written by
    # entrypoint.sh. The timeout is generous (600s) because real web research
    # with crawls is slow, and configurable in paths.json.
    hermes_error: Optional[str] = None
    try:
        proc = subprocess.run(
            ["hermes", "chat", "-q", prompt],
            capture_output=True,
            text=True,
            timeout=CONFIG.hermes_timeout,
            env=os.environ.copy(),
        )
        if proc.returncode != 0:
            hermes_error = stderr_tail(proc)
            logger.error("hermes exited %d: %s", proc.returncode, hermes_error)
    except subprocess.TimeoutExpired:
        hermes_error = f"hermes timed out after {CONFIG.hermes_timeout}s"
        logger.error(hermes_error)
    except FileNotFoundError:
        hermes_error = "hermes executable not found on PATH (is Hermes Agent installed?)"
        logger.error(hermes_error)

    # Deterministic fallbacks, run whether Hermes succeeded or failed: the API
    # contract (deleted list, fresh index) must hold even when Hermes skipped
    # its housekeeping.
    deleted = run_retention(CONFIG)
    regenerate_index(CONFIG)

    if hermes_error is not None:
        return error_response(500, hermes_error)

    if not target.is_file():
        return error_response(
            500,
            "report file was not created at " + str(target.resolve())
            + " — the Hermes run finished but produced no report",
        )

    return JSONResponse(
        status_code=200,
        content={
            "status": "ok",
            "report_path": f"reports/{target.name}",
            "deleted_reports": deleted,
        },
    )


@app.get("/reports")
def reports_list() -> list[dict]:
    """All reports, newest first, in the API listing shape."""
    return list_reports(CONFIG)


@app.get("/index")
def index_page() -> Response:
    """Serve research/index.html raw, or a helpful 404 before the first run.

    The repo ships an empty index.html (content is generated at runtime, per
    the SPEC) — an empty file counts as "not generated yet".
    """
    if not CONFIG.index_path.is_file() or CONFIG.index_path.stat().st_size == 0:
        return error_response(
            404,
            "research/index.html has not been generated yet — run a research query first",
        )
    return Response(
        content=CONFIG.index_path.read_text(encoding="utf-8", errors="replace"),
        media_type="text/html",
    )


@app.get("/reports/{filename}")
def report_file(filename: str) -> Response:
    """Serve a single report.

    The strict name pattern is the traversal guard: only real report
    filenames pass it (no "..", no slashes, no symlinkable free text), and as
    a second layer the resolved path must still sit inside the reports dir.
    Non-matching names 404 as if unknown — revealing why a name was rejected
    would itself leak information about the layout.
    """
    if not SAFE_REPORT_NAME_RE.fullmatch(filename):
        return error_response(404, "report not found")
    candidate = (CONFIG.report_dir / filename).resolve()
    if not candidate.is_file() or not candidate.is_relative_to(CONFIG.report_dir.resolve()):
        return error_response(404, "report not found")
    return FileResponse(candidate, media_type="text/html")


if __name__ == "__main__":
    import uvicorn

    # Direct launch (`python server.py`): bind everything, on the configured
    # port. The container instead runs the uvicorn CMD from the Dockerfile.
    uvicorn.run(app, host="0.0.0.0", port=CONFIG.port)