"""Domain value objects and DTOs for CoalOrGold (framework-independent)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlencode

DEFAULT_MAX_ISSUE_URL_LENGTH = 7500
MIN_COMMIT_LIMIT = 10
MAX_COMMIT_LIMIT = 200
_TRUNCATION_NOTICE = (
    "\n\n---\n*(Checklist truncated to fit GitHub URL limit — "
    "paste the full Markdown copied from CoalOrGold.)*"
)

_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_NAMESPACE_SANITIZE_RE = re.compile(r"[^a-z0-9-]+")
_GITHUB_URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?github\.com/([^/\s]+)/([^/\s#?]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)


def _validate_segment(value: str, label: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"Repository {label} cannot be empty.")
    if cleaned.startswith("-"):
        raise ValueError(f"Repository {label} cannot start with '-'.")
    if ".." in cleaned:
        raise ValueError(f"Repository {label} cannot contain '..'.")
    if not _SEGMENT_RE.match(cleaned):
        raise ValueError(f"Invalid characters in repository {label}: {cleaned!r}")
    return cleaned


@dataclass(frozen=True)
class RepoRef:
    """Validated GitHub repository reference."""

    owner: str
    name: str

    @classmethod
    def parse(cls, raw: str) -> "RepoRef":
        candidate = (raw or "").strip()
        if not candidate:
            raise ValueError("Repository is required (use 'owner/repo' or GitHub URL).")

        url_match = _GITHUB_URL_RE.match(candidate)
        if url_match:
            owner = _validate_segment(url_match.group(1), "owner")
            name = _validate_segment(url_match.group(2), "name")
            return cls(owner=owner, name=name)

        if "://" in candidate:
            raise ValueError("Only GitHub repository URLs (https://github.com/owner/repo) are supported.")

        trimmed = candidate.strip("/")
        if trimmed.endswith(".git"):
            trimmed = trimmed[:-4]

        parts = trimmed.split("/")
        if len(parts) != 2:
            raise ValueError("Expected repository format 'owner/repo' or a GitHub URL.")

        owner = _validate_segment(parts[0], "owner")
        name = _validate_segment(parts[1], "name")
        return cls(owner=owner, name=name)

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.name}"

    @property
    def cache_dir_name(self) -> str:
        return f"{self.owner}__{self.name}"

    @property
    def clone_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.name}.git"

    @property
    def html_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.name}"

    @property
    def namespace(self) -> str:
        raw_ns = f"repo-{self.owner}-{self.name}".lower()
        sanitized = _NAMESPACE_SANITIZE_RE.sub("-", raw_ns).strip("-")
        return re.sub(r"-{2,}", "-", sanitized)


@dataclass(frozen=True)
class CommitRecord:
    """Parsed Git commit enriched with temporal and diff summary metadata."""

    hash: str
    short_hash: str
    author: str
    iso_date: str
    month: int
    hour: int
    is_late_night: bool
    message: str
    files_changed: int
    insertions: int
    deletions: int
    file_summary: str
    commit_url: str

    def to_embed_text(self) -> str:
        timing = "late-night commit" if self.is_late_night else f"hour {self.hour:02d} commit"
        scale = (
            f"{self.files_changed} files changed, "
            f"+{self.insertions}/-{self.deletions} lines"
        )
        summary = f" | files: {self.file_summary}" if self.file_summary else ""
        return f"{self.message} | {timing} | {scale}{summary}"[:1200]

    def to_metadata(self) -> dict[str, str | int | bool]:
        return {
            "hash": self.hash,
            "short_hash": self.short_hash,
            "author": self.author[:120],
            "iso_date": self.iso_date,
            "month": int(self.month),
            "hour": int(self.hour),
            "is_late_night": bool(self.is_late_night),
            "message": self.message[:500],
            "files_changed": int(self.files_changed),
            "insertions": int(self.insertions),
            "deletions": int(self.deletions),
            "file_summary": self.file_summary[:400],
            "commit_url": self.commit_url,
        }

    def to_dict(self) -> dict[str, str | int | bool]:
        return self.to_metadata()


@dataclass(frozen=True)
class RubricItem:
    """Semantic audit rule stored inside Pinecone's `rubric` namespace."""

    id: str
    kind: Literal["sin", "virtue"]
    title: str
    description: str
    severity: float

    def to_embed_text(self) -> str:
        return f"{self.kind}: {self.title}. {self.description}"

    def to_metadata(self) -> dict[str, str | float]:
        return {
            "kind": self.kind,
            "title": self.title,
            "description": self.description,
            "severity": float(self.severity),
        }


@dataclass(frozen=True)
class EvidenceCommit:
    """A commit citation returned from Pinecone similarity or metadata search."""

    hash: str
    short_hash: str
    author: str
    iso_date: str
    month: int
    hour: int
    is_late_night: bool
    message: str
    files_changed: int
    insertions: int
    deletions: int
    score: float
    commit_url: str

    def to_dict(self) -> dict[str, str | int | float | bool]:
        return {
            "hash": self.hash,
            "short_hash": self.short_hash,
            "author": self.author,
            "iso_date": self.iso_date,
            "month": self.month,
            "hour": self.hour,
            "is_late_night": self.is_late_night,
            "message": self.message,
            "files_changed": self.files_changed,
            "insertions": self.insertions,
            "deletions": self.deletions,
            "score": round(self.score, 4),
            "commit_url": self.commit_url,
        }


@dataclass(frozen=True)
class RubricFinding:
    """Top semantic sin or virtue backed by real commit citations."""

    id: str
    kind: Literal["sin", "virtue"]
    title: str
    description: str
    score: float
    commits: list[EvidenceCommit] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "description": self.description,
            "score": round(self.score, 4),
            "commits": [c.to_dict() for c in self.commits],
        }


@dataclass(frozen=True)
class GhostCluster:
    """Recurring bad-habit cluster surfaced by self-querying Pinecone."""

    title: str
    summary: str
    similarity: float
    span_label: str
    commits: list[EvidenceCommit] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "title": self.title,
            "summary": self.summary,
            "similarity": round(self.similarity, 4),
            "span_label": self.span_label,
            "commits": [c.to_dict() for c in self.commits],
        }


@dataclass(frozen=True)
class RedemptionPlan:
    """Markdown checklist of 2027 engineering resolutions."""

    repo: str
    title: str
    body: str
    items: list[str]
    issue_url: str = ""
    truncated: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "repo": self.repo,
            "title": self.title,
            "body": self.body,
            "items": self.items,
            "issue_url": self.issue_url,
            "truncated": self.truncated,
        }


def _issue_url_for_body(base: str, title: str, body: str) -> str:
    return f"{base}?{urlencode({'title': title, 'body': body})}"


def _truncate_body_for_url(
    base: str,
    title: str,
    body: str,
    max_url_length: int,
) -> str:
    low = 0
    high = len(body)
    best = _issue_url_for_body(base, title, _TRUNCATION_NOTICE.strip())
    while low <= high:
        mid = (low + high) // 2
        candidate_body = f"{body[:mid].rstrip()}{_TRUNCATION_NOTICE}"
        candidate_url = _issue_url_for_body(base, title, candidate_body)
        if len(candidate_url) <= max_url_length:
            best = candidate_url
            low = mid + 1
            continue
        high = mid - 1
    return best


def build_github_issue_url(
    repo: RepoRef,
    title: str,
    body: str,
    max_url_length: int = DEFAULT_MAX_ISSUE_URL_LENGTH,
) -> tuple[str, bool]:
    """Build a pre-filled GitHub `/issues/new` URL, truncating body if over URL limit."""
    base = f"{repo.html_url}/issues/new"
    clean_title = title.strip()
    clean_body = body.strip()
    full_url = _issue_url_for_body(base, clean_title, clean_body)
    if len(full_url) <= max_url_length:
        return full_url, False
    return _truncate_body_for_url(base, clean_title, clean_body, max_url_length), True


def verdict_badge_for_score(score: int) -> str:
    return "GOLD" if score >= 55 else "COAL"
