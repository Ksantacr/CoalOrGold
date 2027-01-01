"""CoalOrGold FastAPI server (runs on 0.0.0.0:8080 inside Fly.io Sprite)."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.connectors import ConnectorRegistry
from app.git_parser import (
    DEFAULT_DATA_DIR,
    GitError,
    clone_or_refresh_repo,
    count_cached_audits,
    extract_commits,
    load_cached_audit,
    save_cached_audit,
    validate_branch,
)
from app.github_client import GitHubClient, GitHubConnectorError
from app.models import EvidenceCommit, RepoRef, verdict_badge_for_score
from app.pinecone_engine import PineconeConnectorError, PineconeEngine, RUBRIC_ITEMS
from app.santa_agent import SantaAgent, build_redemption_plan

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("coalorgold")

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

registry = ConnectorRegistry()
github_client = GitHubClient(registry)
pinecone_engine = PineconeEngine(registry)
santa_agent = SantaAgent(registry)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await registry.refresh()
    if registry.gateway_url("pinecone"):
        await pinecone_engine.initialize()
    yield


app = FastAPI(
    title="CoalOrGold — Semantic Naughty-or-Nice Git Auditor",
    version="1.0.0",
    lifespan=lifespan,
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class AuditRequest(BaseModel):
    repo: str = Field(..., min_length=3, max_length=200)
    branch: str | None = Field(default=None, max_length=120)
    limit: int = Field(default=150, ge=10, le=300)
    force_refresh: bool = False


class ChatTurn(BaseModel):
    role: str = Field(..., max_length=20)
    content: str = Field(..., max_length=800)


class PleadRequest(BaseModel):
    repo: str = Field(..., min_length=3, max_length=200)
    message: str = Field(..., min_length=2, max_length=800)
    history: list[ChatTurn] = Field(default_factory=list)


class RedeemRequest(BaseModel):
    repo: str = Field(..., min_length=3, max_length=200)
    dry_run: bool = True
    custom_title: str | None = Field(default=None, max_length=200)
    custom_body: str | None = Field(default=None, max_length=12000)


@app.get("/")
async def index() -> FileResponse:
    html_path = STATIC_DIR / "index.html"
    if not html_path.exists():
        raise HTTPException(status_code=404, detail="Frontend assets missing.")
    return FileResponse(html_path)


@app.get("/api/health")
async def health() -> dict[str, object]:
    if not registry.gateway_url("pinecone"):
        await registry.refresh()
    return {
        "status": "ok",
        "service": "coalorgold",
        "connectors": registry.status_summary(),
        "pinecone": {
            "index_name": pinecone_engine.index_name,
            "index_ready": pinecone_engine.index_ready,
            "rubric_seeded": pinecone_engine.rubric_seeded,
            "rubric_count": len(RUBRIC_ITEMS),
            "last_error": pinecone_engine.last_error,
        },
        "gemini_model": santa_agent.model,
        "cached_repos": count_cached_audits(DEFAULT_DATA_DIR),
    }


@app.post("/api/audit")
async def audit_repo(req: AuditRequest) -> dict[str, object]:
    try:
        repo = RepoRef.parse(req.repo)
        safe_branch = validate_branch(req.branch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not req.force_refresh:
        cached = load_cached_audit(repo, DEFAULT_DATA_DIR)
        if cached and cached.get("limit_requested") == req.limit and (cached.get("branch_requested") == safe_branch):
            return {**cached, "cache_hit": True}

    await registry.refresh()

    # Optional GitHub Connector metadata check (gives repo stars, default branch, privacy flag).
    repo_meta: dict[str, object] = {
        "full_name": repo.slug,
        "default_branch": safe_branch or "main",
        "private": False,
        "description": "",
        "stargazers_count": 0,
        "html_url": repo.html_url,
    }
    if registry.gateway_url("github"):
        try:
            repo_meta = await github_client.get_repo(repo)
        except GitHubConnectorError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    reused_clone = False
    ingest_source = "git_clone"
    commits = []

    if bool(repo_meta.get("private")):
        try:
            commits = await github_client.fetch_commits_via_api(
                repo,
                branch=safe_branch or str(repo_meta.get("default_branch") or "main"),
                limit=req.limit,
            )
            ingest_source = "github_connector_api"
        except GitHubConnectorError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    if not commits:
        try:
            repo_path, reused_clone = clone_or_refresh_repo(
                repo,
                branch=safe_branch,
                limit=req.limit,
                data_dir=DEFAULT_DATA_DIR,
            )
            commits = extract_commits(repo_path, repo, limit=req.limit)
        except (GitError, ValueError) as exc:
            if registry.gateway_url("github"):
                try:
                    commits = await github_client.fetch_commits_via_api(repo, branch=safe_branch, limit=req.limit)
                    ingest_source = "github_connector_api"
                except GitHubConnectorError:
                    raise HTTPException(status_code=502, detail=str(exc)) from exc
            if not commits:
                raise HTTPException(status_code=502, detail=str(exc)) from exc

    if not commits:
        raise HTTPException(status_code=422, detail=f"No commits found in '{repo.slug}'.")

    try:
        semantic = await pinecone_engine.run_full_audit(repo.namespace, commits)
    except PineconeConnectorError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    authors = sorted({c.author for c in commits})
    payload: dict[str, object] = {
        "repo": repo.slug,
        "repo_meta": repo_meta,
        "branch_requested": safe_branch,
        "limit_requested": req.limit,
        "ingest_source": ingest_source,
        "reused_clone": reused_clone,
        "cache_hit": False,
        "commit_count": len(commits),
        "author_count": len(authors),
        "date_range": {
            "oldest": commits[-1].iso_date[:10],
            "newest": commits[0].iso_date[:10],
        },
        "audited_at": datetime.now(timezone.utc).isoformat(),
        **semantic,
    }
    plan = build_redemption_plan(payload)
    payload["redemption_preview"] = plan.to_dict()

    save_cached_audit(repo, payload, DEFAULT_DATA_DIR)
    return payload


@app.post("/api/plead")
async def plead_case(req: PleadRequest) -> dict[str, object]:
    try:
        repo = RepoRef.parse(req.repo)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    cached = load_cached_audit(repo, DEFAULT_DATA_DIR)
    if not cached:
        raise HTTPException(status_code=404, detail=f"Run an audit for '{repo.slug}' before pleading your case.")

    try:
        evidence, applied_filter, filter_matched = await pinecone_engine.query_plea_evidence(
            repo.namespace,
            req.message,
        )
    except PineconeConnectorError as exc:
        logger.warning("Falling back to cached audit evidence for %s plea: %s", repo.slug, exc)
        evidence = _cached_evidence_fallback(cached)
        applied_filter = "cache fallback (Pinecone gateway 502)"
        filter_matched = False

    history_dicts = [{"role": t.role, "content": t.content} for t in req.history]
    santa_reply = await santa_agent.plead(
        audit_data=cached,
        plea_message=req.message,
        evidence=evidence,
        applied_filter=applied_filter,
        filter_matched=filter_matched,
        history=history_dicts,
    )

    delta = int(santa_reply.get("score_delta") or 0)
    old_score = int(cached.get("nice_score") or 50)
    new_score = max(0, min(100, old_score + delta))
    new_badge = verdict_badge_for_score(new_score)

    cached["nice_score"] = new_score
    cached["verdict_badge"] = new_badge
    cached["redemption_preview"] = build_redemption_plan(cached).to_dict()
    save_cached_audit(repo, cached, DEFAULT_DATA_DIR)

    return {
        **santa_reply,
        "previous_score": old_score,
        "new_score": new_score,
        "new_verdict_badge": new_badge,
        "applied_filter": applied_filter,
        "filter_matched": filter_matched,
        "retrieved_count": len(evidence),
    }


@app.post("/api/redeem")
async def redeem(req: RedeemRequest) -> dict[str, object]:
    try:
        repo = RepoRef.parse(req.repo)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    cached = load_cached_audit(repo, DEFAULT_DATA_DIR)
    if not cached:
        raise HTTPException(status_code=404, detail=f"Run an audit for '{repo.slug}' first.")

    plan = build_redemption_plan(cached)
    title = (req.custom_title or plan.title).strip()
    body = (req.custom_body or plan.body).strip()

    if req.dry_run:
        return {
            "dry_run": True,
            "repo": repo.slug,
            "title": title,
            "body": body,
            "items": plan.items,
            "message": "Dry-run preview only — no GitHub issue was created.",
        }

    try:
        created = await github_client.create_redemption_issue(repo, title=title, body=body)
    except GitHubConnectorError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return {
        "dry_run": False,
        "repo": repo.slug,
        **created,
        "title": title,
        "body": body,
    }


def _cached_evidence_fallback(cached: dict[str, object], limit: int = 6) -> list[EvidenceCommit]:
    """Collect unique real commit citations from the cached audit when Pinecone is transiently unreachable."""
    raw_items: list[dict[str, object]] = []
    for section_key in ("top_sins", "top_virtues"):
        for finding in cached.get(section_key) or []:
            if isinstance(finding, dict):
                raw_items.extend(c for c in (finding.get("commits") or []) if isinstance(c, dict))
    midnight = cached.get("midnight_panic")
    if isinstance(midnight, dict):
        raw_items.extend(c for c in (midnight.get("commits") or []) if isinstance(c, dict))

    seen: set[str] = set()
    results: list[EvidenceCommit] = []
    for item in raw_items:
        full_hash = str(item.get("hash") or "")
        if not full_hash or full_hash in seen:
            continue
        seen.add(full_hash)
        results.append(
            EvidenceCommit(
                hash=full_hash,
                short_hash=str(item.get("short_hash") or full_hash[:7]),
                author=str(item.get("author") or "unknown"),
                iso_date=str(item.get("iso_date") or ""),
                month=int(item.get("month") or 1),
                hour=int(item.get("hour") or 12),
                is_late_night=bool(item.get("is_late_night") or False),
                message=str(item.get("message") or "(no commit message)"),
                files_changed=int(item.get("files_changed") or 0),
                insertions=int(item.get("insertions") or 0),
                deletions=int(item.get("deletions") or 0),
                score=float(item.get("score") or 0.0),
                commit_url=str(item.get("commit_url") or ""),
            )
        )
        if len(results) >= limit:
            break
    return results
