"""Hardened Git cloning, persistent Sprite disk cache, and pure git log parsing."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path

from app.models import MAX_COMMIT_LIMIT, CommitRecord, RepoRef

logger = logging.getLogger(__name__)

DEFAULT_DATA_DIR = Path(os.getenv("COALORGOLD_DATA_DIR", "./data"))
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/\-]+$")
_RECORD_SEP = "\x1e"
_FIELD_SEP = "\x1f"
_LOG_FORMAT = f"--format={_RECORD_SEP}%H{_FIELD_SEP}%h{_FIELD_SEP}%an{_FIELD_SEP}%aI{_FIELD_SEP}%s{_FIELD_SEP}%b{_FIELD_SEP}"


class GitError(RuntimeError):
    """Raised when cloning or inspecting a Git repository fails."""


def validate_branch(branch: str | None) -> str | None:
    if branch is None:
        return None
    cleaned = branch.strip()
    if not cleaned:
        return None
    if cleaned.startswith("-"):
        raise ValueError("Branch name cannot start with '-'.")
    if ".." in cleaned or not _BRANCH_RE.match(cleaned):
        raise ValueError(f"Invalid branch name: {cleaned!r}")
    return cleaned


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ASKPASS"] = "true"
    return env


def _run_git(args: list[str], timeout: int = 90) -> subprocess.CompletedProcess[str]:
    cmd = [
        "git",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "protocol.ext.allow=never",
        *args,
    ]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=_git_env(),
    )


def repo_cache_path(repo: RepoRef, data_dir: Path = DEFAULT_DATA_DIR) -> Path:
    return data_dir / "repos" / repo.cache_dir_name


def audit_cache_path(repo: RepoRef, data_dir: Path = DEFAULT_DATA_DIR) -> Path:
    return data_dir / "cache" / f"{repo.cache_dir_name}.json"


def clone_or_refresh_repo(
    repo: RepoRef,
    branch: str | None = None,
    limit: int = 150,
    data_dir: Path = DEFAULT_DATA_DIR,
) -> tuple[Path, bool]:
    """Shallow-clone or refresh a cached repo on persistent Sprite disk.

    Returns (repo_path, reused_existing_clone).
    """
    safe_branch = validate_branch(branch)
    safe_limit = max(1, min(int(limit), MAX_COMMIT_LIMIT))
    dest = repo_cache_path(repo, data_dir)
    dest.parent.mkdir(parents=True, exist_ok=True)

    if (dest / ".git").exists():
        fetch_args = ["-C", str(dest), "fetch", "--depth", str(safe_limit), "origin"]
        if safe_branch:
            fetch_args.append(safe_branch)
        fetch_result = _run_git(fetch_args, timeout=60)
        if fetch_result.returncode == 0:
            _run_git(["-C", str(dest), "reset", "--hard", "FETCH_HEAD"], timeout=30)
            return dest, True
        logger.warning("git fetch failed for %s; using cached clone: %s", repo.slug, fetch_result.stderr.strip())
        return dest, True

    clone_args = [
        "clone",
        "--depth",
        str(safe_limit),
        "--no-tags",
        "--single-branch",
    ]
    if safe_branch:
        clone_args.extend(["--branch", safe_branch])
    clone_args.extend([repo.clone_url, str(dest)])

    result = _run_git(clone_args, timeout=90)
    if result.returncode != 0:
        raise GitError(f"git clone failed for {repo.slug}: {result.stderr.strip() or 'unknown error'}")

    return dest, False


def parse_git_log_output(raw_output: str, repo: RepoRef) -> list[CommitRecord]:
    """Pure parser for `git log --numstat` output using ASCII record/field separators."""
    commits: list[CommitRecord] = []
    for chunk in raw_output.split(_RECORD_SEP):
        chunk = chunk.strip()
        if not chunk:
            continue

        parts = chunk.split(_FIELD_SEP, 6)
        if len(parts) < 6:
            continue

        full_hash = parts[0].strip()
        short_hash = parts[1].strip() or full_hash[:7]
        author = parts[2].strip() or "unknown"
        iso_date = parts[3].strip()
        subject = parts[4].strip()
        body = parts[5].strip()
        numstat_block = parts[6] if len(parts) > 6 else ""

        if not full_hash or not iso_date:
            continue

        month, hour = _extract_month_hour(iso_date)
        is_late_night = hour >= 23 or hour <= 4

        files_changed, insertions, deletions, file_summary = _parse_numstat(numstat_block)
        combined_message = f"{subject} — {body[:160]}" if body and len(subject) < 80 else subject
        combined_message = " ".join(combined_message.split())[:500] or "(no commit message)"

        commits.append(
            CommitRecord(
                hash=full_hash,
                short_hash=short_hash,
                author=author,
                iso_date=iso_date,
                month=month,
                hour=hour,
                is_late_night=is_late_night,
                message=combined_message,
                files_changed=files_changed,
                insertions=insertions,
                deletions=deletions,
                file_summary=file_summary,
                commit_url=f"{repo.html_url}/commit/{full_hash}",
            )
        )
    return commits


def _extract_month_hour(iso_date: str) -> tuple[int, int]:
    normalized = iso_date.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
        return dt.month, dt.hour
    except ValueError:
        return 1, 12


def _parse_numstat(numstat_block: str) -> tuple[int, int, int, str]:
    files: list[str] = []
    insertions = 0
    deletions = 0

    for line in numstat_block.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        cols = stripped.split("\t")
        if len(cols) < 3:
            continue
        ins_raw, del_raw, filename = cols[0], cols[1], cols[2].strip()
        if ins_raw.isdigit():
            insertions += int(ins_raw)
        if del_raw.isdigit():
            deletions += int(del_raw)
        if filename:
            files.append(filename)

    summary = ", ".join(files[:5])
    if len(files) > 5:
        summary = f"{summary} (+{len(files) - 5} more)"
    return len(files), insertions, deletions, summary


def extract_commits(repo_path: Path, repo: RepoRef, limit: int = 150) -> list[CommitRecord]:
    safe_limit = max(1, min(int(limit), MAX_COMMIT_LIMIT))
    result = _run_git(
        ["-C", str(repo_path), "log", "-n", str(safe_limit), "--numstat", _LOG_FORMAT],
        timeout=45,
    )
    if result.returncode != 0:
        raise GitError(f"git log failed for {repo.slug}: {result.stderr.strip()}")
    return parse_git_log_output(result.stdout, repo)


def load_cached_audit(repo: RepoRef, data_dir: Path = DEFAULT_DATA_DIR) -> dict | None:
    path = audit_cache_path(repo, data_dir)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Ignoring corrupted cache for %s: %s", repo.slug, exc)
        return None


def save_cached_audit(repo: RepoRef, payload: dict, data_dir: Path = DEFAULT_DATA_DIR) -> None:
    path = audit_cache_path(repo, data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def count_cached_audits(data_dir: Path = DEFAULT_DATA_DIR) -> int:
    cache_dir = data_dir / "cache"
    if not cache_dir.exists():
        return 0
    return len(list(cache_dir.glob("*.json")))
