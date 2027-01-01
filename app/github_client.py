"""GitHub Sprites Connector adapter — zero tokens stored inside the Sprite."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

import httpx

from app.connectors import ConnectorRegistry
from app.models import CommitRecord, RepoRef

logger = logging.getLogger(__name__)


class GitHubConnectorError(RuntimeError):
    """Raised when a GitHub API call via the Sprites Connector fails."""


class GitHubClient:
    """Calls GitHub REST API exclusively through the Fly.io Sprites Connector gateway."""

    def __init__(self, registry: ConnectorRegistry, timeout: float = 20.0) -> None:
        self._registry = registry
        self._timeout = timeout

    def _base_url(self) -> str:
        url = self._registry.gateway_url("github")
        if not url:
            raise GitHubConnectorError("GitHub Sprites Connector is not connected or authorized for this Sprite.")
        return url

    async def get_repo(self, repo: RepoRef) -> dict[str, object]:
        base = self._base_url()
        url = f"{base}/repos/{repo.owner}/{repo.name}"
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(url, headers={"Accept": "application/vnd.github+json"})

        if resp.status_code == 404:
            raise GitHubConnectorError(f"Repository '{repo.slug}' was not found on GitHub (or is inaccessible).")
        if resp.status_code >= 400:
            raise GitHubConnectorError(f"GitHub API error ({resp.status_code}): {resp.text[:240]}")

        data = resp.json()
        return {
            "full_name": str(data.get("full_name", repo.slug)),
            "default_branch": str(data.get("default_branch", "main")),
            "private": bool(data.get("private", False)),
            "description": str(data.get("description") or ""),
            "stargazers_count": int(data.get("stargazers_count") or 0),
            "html_url": str(data.get("html_url") or repo.html_url),
        }

    async def fetch_commits_via_api(
        self,
        repo: RepoRef,
        branch: str | None = None,
        limit: int = 100,
    ) -> list[CommitRecord]:
        """Fallback for private repos cloned via API when unauthenticated git clone cannot read."""
        base = self._base_url()
        per_page = max(1, min(int(limit), 100))
        params: dict[str, str | int] = {"per_page": per_page}
        if branch:
            params["sha"] = branch

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(
                f"{base}/repos/{repo.owner}/{repo.name}/commits",
                params=params,
                headers={"Accept": "application/vnd.github+json"},
            )
            if resp.status_code >= 400:
                raise GitHubConnectorError(f"GitHub commits API error ({resp.status_code}): {resp.text[:240]}")

            items = resp.json()
            if not isinstance(items, list):
                return []

            detail_limit = min(len(items), 30)
            sem = asyncio.Semaphore(6)

            async def _fetch_detail(sha: str) -> dict:
                async with sem:
                    detail_resp = await client.get(
                        f"{base}/repos/{repo.owner}/{repo.name}/commits/{sha}",
                        headers={"Accept": "application/vnd.github+json"},
                    )
                    if detail_resp.status_code != 200:
                        return {}
                    return detail_resp.json()

            details = await asyncio.gather(
                *(_fetch_detail(str(item.get("sha", ""))) for item in items[:detail_limit]),
                return_exceptions=False,
            )

        records: list[CommitRecord] = []
        for idx, item in enumerate(items):
            sha = str(item.get("sha", "")).strip()
            if not sha:
                continue
            commit_obj = item.get("commit") or {}
            author_obj = commit_obj.get("author") or {}
            iso_date = str(author_obj.get("date") or "2026-01-01T12:00:00Z")
            month, hour = _parse_iso_month_hour(iso_date)
            author_name = str(author_obj.get("name") or (item.get("author") or {}).get("login") or "unknown")
            message = " ".join(str(commit_obj.get("message") or "(no commit message)").splitlines()[:2])[:500]

            detail = details[idx] if idx < len(details) and isinstance(details[idx], dict) else {}
            stats = detail.get("stats") or {}
            files = detail.get("files") or []
            filenames = [str(f.get("filename", "")) for f in files[:5] if f.get("filename")]
            file_summary = ", ".join(filenames)
            if len(files) > 5:
                file_summary = f"{file_summary} (+{len(files) - 5} more)"

            records.append(
                CommitRecord(
                    hash=sha,
                    short_hash=sha[:7],
                    author=author_name,
                    iso_date=iso_date,
                    month=month,
                    hour=hour,
                    is_late_night=(hour >= 23 or hour <= 4),
                    message=message,
                    files_changed=len(files),
                    insertions=int(stats.get("additions") or 0),
                    deletions=int(stats.get("deletions") or 0),
                    file_summary=file_summary,
                    commit_url=f"{repo.html_url}/commit/{sha}",
                )
            )
        return records

    async def create_redemption_issue(self, repo: RepoRef, title: str, body: str) -> dict[str, object]:
        base = self._base_url()
        url = f"{base}/repos/{repo.owner}/{repo.name}/issues"
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                url,
                headers={"Accept": "application/vnd.github+json"},
                json={"title": title, "body": body},
            )
        if resp.status_code >= 400:
            raise GitHubConnectorError(f"Failed to create GitHub issue ({resp.status_code}): {resp.text[:280]}")
        data = resp.json()
        return {
            "issue_number": int(data.get("number") or 0),
            "issue_url": str(data.get("html_url") or ""),
            "title": str(data.get("title") or title),
            "state": str(data.get("state") or "open"),
        }


def _parse_iso_month_hour(iso_date: str) -> tuple[int, int]:
    try:
        dt = datetime.fromisoformat(iso_date.replace("Z", "+00:00"))
        return dt.month, dt.hour
    except ValueError:
        return 1, 12
