"""Proportional unit tests for CoalOrGold pure domain, parser, scoring, and RAG helpers."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.git_parser import parse_git_log_output, validate_branch
from app.models import CommitRecord, EvidenceCommit, RepoRef, RubricFinding
from app.pinecone_engine import PineconeEngine, cluster_ghost_matches, compute_nice_score, extract_plea_filter
from app.santa_agent import build_redemption_plan, normalize_santa_output


def test_repo_ref_parse_valid_and_rejects_injection() -> None:
    slug = RepoRef.parse("pallets/click")
    assert slug.slug == "pallets/click"
    assert slug.cache_dir_name == "pallets__click"
    assert slug.namespace == "repo-pallets-click"

    url_ref = RepoRef.parse("https://github.com/Tiangolo/FastAPI.git/")
    assert url_ref.slug == "Tiangolo/FastAPI"
    assert url_ref.namespace == "repo-tiangolo-fastapi"

    with pytest.raises(ValueError):
        RepoRef.parse("--upload-pack=evil/repo")
    with pytest.raises(ValueError):
        RepoRef.parse("../etc/passwd")
    with pytest.raises(ValueError):
        validate_branch("--exec=bad")


def test_parse_git_log_output_boundaries() -> None:
    raw = (
        "\x1eaaa111111\x1faaa1111\x1fAlice\x1f2026-10-14T23:30:00Z\x1fhotfix prod crash\x1f\x1f"
        "12\t3\tapp/main.py\n4\t1\tapp/auth.py\n"
        "\x1ebbb222222\x1fbbb2222\x1fBob\x1f2026-10-15T04:59:00Z\x1fstill debugging\x1f\x1f"
        "1\t1\tapp/auth.py\n"
        "\x1eccc333333\x1fccc3333\x1fCarol\x1f2026-10-15T05:00:00Z\x1fmorning docs\x1f\x1f"
        "20\t0\tREADME.md\n"
        "\x1eddd444444\x1fddd4444\x1fDan\x1f2026-10-15T22:59:00Z\x1fevening refactor\x1f\x1f"
        "5\t10\tapp/util.py\n"
    )
    repo = RepoRef.parse("acme/widget")
    commits = parse_git_log_output(raw, repo)
    assert len(commits) == 4
    assert commits[0].is_late_night is True
    assert commits[0].month == 10
    assert commits[0].files_changed == 2
    assert commits[0].insertions == 16
    assert commits[0].deletions == 4
    assert commits[1].is_late_night is True
    assert commits[2].is_late_night is False
    assert commits[3].is_late_night is False


def test_compute_nice_score_and_ghost_clustering() -> None:
    sin = [RubricFinding(id="s1", kind="sin", title="Hack", description="hack", score=0.72)]
    virtue = [RubricFinding(id="v1", kind="virtue", title="Docs", description="docs", score=0.45)]
    coal_score = compute_nice_score(sin, virtue, late_night_ratio=0.4, chaos_dump_count=5, total_commits=20)
    gold_score = compute_nice_score(virtue, sin, late_night_ratio=0.0, chaos_dump_count=0, total_commits=20)
    assert coal_score < 40
    assert gold_score > 75

    seed = CommitRecord(
        hash="h1", short_hash="h1", author="Dev", iso_date="2026-03-02T01:00:00Z",
        month=3, hour=1, is_late_night=True, message="fix auth token loop",
        files_changed=2, insertions=10, deletions=4, file_summary="auth.py", commit_url="https://example/1",
    )
    neighbor_sets = [
        (
            seed,
            [
                {"id": "h1", "score": 1.0, "metadata": seed.to_metadata()},
                {
                    "id": "h2", "score": 0.84,
                    "metadata": {**seed.to_metadata(), "hash": "h2", "short_hash": "h2", "iso_date": "2026-11-11T02:00:00Z", "month": 11, "message": "fix auth token loop again"},
                },
                {
                    "id": "h3", "score": 0.42,
                    "metadata": {**seed.to_metadata(), "hash": "h3", "short_hash": "h3", "message": "update readme logo"},
                },
            ],
        )
    ]
    clusters = cluster_ghost_matches(neighbor_sets, min_similarity=0.70)
    assert len(clusters) == 1
    assert len(clusters[0].commits) == 2
    assert "Mar 2026 - Nov 2026" in clusters[0].span_label


def test_extract_plea_filter() -> None:
    flt, label = extract_plea_filter("I refactored the API in October!")
    assert flt == {"month": {"$eq": 10}}
    assert label is not None and "October" in label

    flt2, _ = extract_plea_filter("That 3am massive commit was an emergency")
    assert flt2 == {"$and": [{"is_late_night": {"$eq": True}}, {"files_changed": {"$gte": 15}}]}

    flt3, label3 = extract_plea_filter("Please be nice to me Santa")
    assert flt3 is None and label3 is None


def test_normalize_santa_output_and_redemption_plan() -> None:
    evidence = [
        EvidenceCommit(
            hash="abc1234567", short_hash="abc1234", author="Kevin", iso_date="2026-10-05T14:00:00Z",
            month=10, hour=14, is_late_night=False, message="refactor auth middleware",
            files_changed=4, insertions=50, deletions=40, score=0.81, commit_url="https://example/abc1234",
        )
    ]
    verdict, delta, cited = normalize_santa_output(
        {"verdict": "Fair point!", "score_delta": 99, "cited_hashes": ["abc1234", "deadbeef"]},
        evidence,
    )
    assert verdict == "Fair point!"
    assert delta == 5
    assert [c.short_hash for c in cited] == ["abc1234"]

    plan = build_redemption_plan({
        "repo": "acme/widget",
        "nice_score": 41,
        "verdict_badge": "COAL",
        "top_sins": [{"title": "Temp Hack", "commits": [{"short_hash": "abc1234", "iso_date": "2026-10-05T14:00:00Z"}]}],
        "ghosts": [],
        "midnight_panic": {"total_count": 3},
        "chaos_dumps": {"total_count": 1},
    })
    assert "COAL" in plan.body
    assert "abc1234" in plan.body
    assert plan.body.count("- [ ]") >= 3


def test_pinecone_query_retries_transient_502() -> None:
    class _FakeRegistry:
        def gateway_url(self, provider: str) -> str | None:
            return "http://sprite.internal/v1/gateway/pinecone/test" if provider == "pinecone" else None

    calls: list[tuple[str, str]] = []
    query_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal query_attempts
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/indexes/coalorgold/query"):
            query_attempts += 1
            if query_attempts == 1:
                return httpx.Response(502, json={"error": "could not resolve the upstream target"})
            return httpx.Response(200, json={"matches": [{"id": "abc1234", "score": 0.91, "metadata": {"hash": "abc1234"}}]})
        if request.url.path.endswith("/indexes/coalorgold") and request.method == "GET":
            return httpx.Response(200, json={"status": {"ready": True}})
        return httpx.Response(404)

    async def _run() -> list[dict[str, object]]:
        engine = PineconeEngine(_FakeRegistry())
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await engine._query(client, "repo-test", vector=[0.1, 0.2], top_k=3)

    matches = asyncio.run(_run())
    assert len(matches) == 1
    assert matches[0]["id"] == "abc1234"
    assert ("GET", "/v1/gateway/pinecone/test/indexes/coalorgold") in calls
    assert query_attempts == 2
