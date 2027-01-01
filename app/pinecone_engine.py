"""Pinecone semantic judgment engine routed through the Sprites Connector gateway."""

from __future__ import annotations

import asyncio
import calendar
import logging
import os
import re
from collections import defaultdict
from datetime import datetime

import httpx

from app.connectors import ConnectorRegistry
from app.models import (
    CommitRecord,
    EvidenceCommit,
    GhostCluster,
    RubricFinding,
    RubricItem,
    verdict_badge_for_score,
)

logger = logging.getLogger(__name__)

PINECONE_API_VERSION = "2025-10"
EMBED_MODEL = "llama-text-embed-v2"
EMBED_DIMENSION = 1024
RUBRIC_NAMESPACE = "rubric"
DEFAULT_INDEX_NAME = os.getenv("PINECONE_INDEX_NAME", "coalorgold")

RUBRIC_ITEMS: tuple[RubricItem, ...] = (
    # 12 Classic Developer Sins
    RubricItem(
        id="sin-late-hotfix",
        kind="sin",
        title="Midnight Panic Hotfix",
        description="desperate late-night hotfix or emergency patch pushed to main or production",
        severity=1.35,
    ),
    RubricItem(
        id="sin-skip-tests",
        kind="sin",
        title="Test Skipper",
        description="commenting out, disabling, ignoring, or skipping failing unit tests or CI checks",
        severity=1.40,
    ),
    RubricItem(
        id="sin-temp-hack",
        kind="sin",
        title="Permanent Temporary Hack",
        description="temporary hack, workaround, quick band-aid, FIXME, or TODO promised to be cleaned up later",
        severity=1.20,
    ),
    RubricItem(
        id="sin-vague-msg",
        kind="sin",
        title="Mystery Commit Message",
        description="unhelpful vague commit messages like fix, wip, misc, stuff, changes, update, or test",
        severity=1.10,
    ),
    RubricItem(
        id="sin-mega-commit",
        kind="sin",
        title="Chaos Dump Mega-Commit",
        description="massive risky commit changing too many unrelated files and modules at once",
        severity=1.30,
    ),
    RubricItem(
        id="sin-broken-revert",
        kind="sin",
        title="Deploy Regret Revert",
        description="reverting a broken deploy, rolling back a faulty change, or undoing a bad merge",
        severity=1.25,
    ),
    RubricItem(
        id="sin-debug-leftovers",
        kind="sin",
        title="Debug Leftovers",
        description="leaving debug print statements, console logs, commented-out code, or test flags behind",
        severity=1.05,
    ),
    RubricItem(
        id="sin-typo-spam",
        kind="sin",
        title="Oops Typo Cascade",
        description="repeated tiny typo fixes, formatting oops commits, or forgetting to include a file",
        severity=0.90,
    ),
    RubricItem(
        id="sin-silent-errors",
        kind="sin",
        title="Error Swallower",
        description="swallowing exceptions, empty catch blocks, or ignoring failures silently without handling",
        severity=1.30,
    ),
    RubricItem(
        id="sin-hardcoded-config",
        kind="sin",
        title="Hardcoded Magic Values",
        description="hardcoding URLs, magic numbers, local paths, or environment settings directly in source",
        severity=1.15,
    ),
    RubricItem(
        id="sin-ci-fighting",
        kind="sin",
        title="CI Roulette Fighter",
        description="blindly tweaking GitHub Actions workflow YAML, Dockerfile, or CI config repeatedly hoping it passes",
        severity=1.05,
    ),
    RubricItem(
        id="sin-merge-chaos",
        kind="sin",
        title="Merge Conflict Mayhem",
        description="messy merge conflict resolution, broken rebase, or panicked force push repair",
        severity=1.15,
    ),
    # 6 Classic Developer Virtues
    RubricItem(
        id="virtue-clean-refactor",
        kind="virtue",
        title="Clean Refactor + Tests",
        description="clean modular refactor with unit tests, improved readability, and verified behavior",
        severity=1.35,
    ),
    RubricItem(
        id="virtue-error-handling",
        kind="virtue",
        title="Thoughtful Edge-Case Guards",
        description="thoughtful edge-case validation, defensive error handling, and clear failure messages",
        severity=1.25,
    ),
    RubricItem(
        id="virtue-docs-clarity",
        kind="virtue",
        title="Documentation Saint",
        description="clear documentation updates, README improvements, examples, and helpful code comments",
        severity=1.15,
    ),
    RubricItem(
        id="virtue-tech-debt",
        kind="virtue",
        title="Tech Debt Slayer",
        description="removing dead code, dropping unused dependencies, and cleaning up legacy technical debt",
        severity=1.30,
    ),
    RubricItem(
        id="virtue-perf-security",
        kind="virtue",
        title="Performance & Security Guard",
        description="security hardening, vulnerability fix, or measurable performance optimization",
        severity=1.40,
    ),
    RubricItem(
        id="virtue-atomic-feature",
        kind="virtue",
        title="Atomic Feature Craft",
        description="well-scoped atomic feature commit with clear intent, focused diff, and passing tests",
        severity=1.20,
    ),
)

_RUBRIC_BY_ID = {item.id: item for item in RUBRIC_ITEMS}

_MONTH_PATTERNS: list[tuple[re.Pattern[str], int, str]] = []
for _m in range(1, 13):
    _full = calendar.month_name[_m].lower()
    _abbr = calendar.month_abbr[_m].lower()
    _MONTH_PATTERNS.append((re.compile(rf"\b(?:{_full}|{_abbr})\b", re.IGNORECASE), _m, calendar.month_name[_m]))

_LATE_NIGHT_RE = re.compile(r"\b(?:midnight|late[\s-]?night|after[\s-]?hours|3\s*am|2\s*am|4\s*am|1\s*am)\b", re.IGNORECASE)
_CHAOS_DUMP_RE = re.compile(r"\b(?:massive|huge|giant|chaos\s+dump|big\s+commit|mega[\s-]?commit)\b", re.IGNORECASE)
_GHOST_HINT_RE = re.compile(r"\b(?:fix|bug|revert|hotfix|patch|broken|retry|again|oops|typo|ci|workflow|flaky)\b", re.IGNORECASE)


class PineconeConnectorError(RuntimeError):
    """Raised when a Pinecone API call through the Sprites Connector fails."""


def extract_plea_filter(plea_text: str) -> tuple[dict[str, object] | None, str | None]:
    """Extract Pinecone metadata filter and human label from a user's plea."""
    clauses: list[dict[str, object]] = []
    labels: list[str] = []

    for pattern, month_num, month_name in _MONTH_PATTERNS:
        if pattern.search(plea_text):
            clauses.append({"month": {"$eq": month_num}})
            labels.append(f"month == {month_name} ({month_num})")
            break

    if _LATE_NIGHT_RE.search(plea_text):
        clauses.append({"is_late_night": {"$eq": True}})
        labels.append("is_late_night == true")

    if _CHAOS_DUMP_RE.search(plea_text):
        clauses.append({"files_changed": {"$gte": 15}})
        labels.append("files_changed >= 15")

    if not clauses:
        return None, None
    if len(clauses) == 1:
        return clauses[0], labels[0]
    return {"$and": clauses}, " AND ".join(labels)


def compute_nice_score(
    sin_findings: list[RubricFinding],
    virtue_findings: list[RubricFinding],
    late_night_ratio: float,
    chaos_dump_count: int,
    total_commits: int,
) -> int:
    """Compute a balanced 0-100 Naughty-or-Nice score from semantic evidence and stats."""
    sin_strength = sum(f.score for f in sin_findings) / max(len(sin_findings), 1)
    virtue_strength = sum(f.score for f in virtue_findings) / max(len(virtue_findings), 1)
    diff = virtue_strength - sin_strength

    # Map semantic contrast smoothly around neutral 56 so real repos span both COAL and GOLD.
    score = 56.0 + (diff * 150.0)
    score -= min(18.0, late_night_ratio * 42.0)

    if total_commits > 0:
        chaos_ratio = chaos_dump_count / total_commits
        score -= min(12.0, chaos_ratio * 55.0)

    return max(5, min(98, int(round(score))))


def _match_to_evidence(match: dict[str, object]) -> EvidenceCommit:
    meta = match.get("metadata") if isinstance(match.get("metadata"), dict) else {}
    full_hash = str(meta.get("hash") or match.get("id") or "")
    return EvidenceCommit(
        hash=full_hash,
        short_hash=str(meta.get("short_hash") or full_hash[:7]),
        author=str(meta.get("author") or "unknown"),
        iso_date=str(meta.get("iso_date") or ""),
        month=int(meta.get("month") or 1),
        hour=int(meta.get("hour") or 12),
        is_late_night=bool(meta.get("is_late_night") or False),
        message=str(meta.get("message") or "(no commit message)"),
        files_changed=int(meta.get("files_changed") or 0),
        insertions=int(meta.get("insertions") or 0),
        deletions=int(meta.get("deletions") or 0),
        score=float(match.get("score") or 0.0),
        commit_url=str(meta.get("commit_url") or ""),
    )


def cluster_ghost_matches(
    neighbor_sets: list[tuple[CommitRecord, list[dict[str, object]]]],
    min_similarity: float = 0.70,
    max_clusters: int = 3,
) -> list[GhostCluster]:
    """Group semantically recurring commits ("Ghosts of Commits Past") without duplicates."""
    seen_hashes: set[str] = set()
    clusters: list[GhostCluster] = []

    ranked_sets = sorted(
        neighbor_sets,
        key=lambda pair: max(
            (
                float(m.get("score") or 0.0)
                for m in pair[1]
                if str(m.get("id") or "") != pair[0].hash
            ),
            default=0.0,
        ),
        reverse=True,
    )

    for seed_commit, matches in ranked_sets:
        if seed_commit.hash in seen_hashes:
            continue

        group: list[EvidenceCommit] = [
            EvidenceCommit(
                hash=seed_commit.hash,
                short_hash=seed_commit.short_hash,
                author=seed_commit.author,
                iso_date=seed_commit.iso_date,
                month=seed_commit.month,
                hour=seed_commit.hour,
                is_late_night=seed_commit.is_late_night,
                message=seed_commit.message,
                files_changed=seed_commit.files_changed,
                insertions=seed_commit.insertions,
                deletions=seed_commit.deletions,
                score=1.0,
                commit_url=seed_commit.commit_url,
            )
        ]

        sim_scores: list[float] = []
        for match in matches:
            match_id = str(match.get("id") or "")
            score = float(match.get("score") or 0.0)
            if not match_id or match_id == seed_commit.hash or match_id in seen_hashes:
                continue
            if score < min_similarity:
                continue
            group.append(_match_to_evidence(match))
            sim_scores.append(score)

        if len(group) < 2:
            continue

        for ev in group:
            seen_hashes.add(ev.hash)

        span_label = _format_date_span(group)
        avg_sim = sum(sim_scores) / len(sim_scores)
        headline = _short_theme_title(seed_commit.message)
        summary = (
            f"Deja vu alert! {len(group)} semantically similar commits "
            f"({span_label}, avg similarity {avg_sim:.2f}) echoed: \"{seed_commit.message[:110]}\""
        )
        clusters.append(
            GhostCluster(
                title=headline,
                summary=summary,
                similarity=avg_sim,
                span_label=span_label,
                commits=group[:5],
            )
        )
        if len(clusters) >= max_clusters:
            break

    return clusters


def _format_date_span(commits: list[EvidenceCommit]) -> str:
    parsed: list[datetime] = []
    for item in commits:
        try:
            parsed.append(datetime.fromisoformat(item.iso_date.replace("Z", "+00:00")))
        except ValueError:
            continue
    if not parsed:
        return "multiple commits"
    earliest = min(parsed)
    latest = max(parsed)
    if earliest.year == latest.year and earliest.month == latest.month:
        return earliest.strftime("%b %Y")
    return f"{earliest.strftime('%b %Y')} - {latest.strftime('%b %Y')}"


def _short_theme_title(message: str) -> str:
    cleaned = " ".join(message.split())
    if len(cleaned) <= 52:
        return cleaned
    return f"{cleaned[:49]}..."


class PineconeEngine:
    """Manages Pinecone index lifecycle, rubric seeding, dual-namespace audits, and RAG."""

    def __init__(
        self,
        registry: ConnectorRegistry,
        index_name: str = DEFAULT_INDEX_NAME,
        timeout: float = 30.0,
    ) -> None:
        self._registry = registry
        self.index_name = index_name
        self._timeout = timeout
        self._rubric_vectors: dict[str, list[float]] = {}
        self.index_ready: bool = False
        self.rubric_seeded: bool = False
        self.last_error: str | None = None

    def _base_url(self) -> str:
        url = self._registry.gateway_url("pinecone")
        if not url:
            raise PineconeConnectorError("Pinecone Sprites Connector is not connected or authorized for this Sprite.")
        return url

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "X-Pinecone-Api-Version": PINECONE_API_VERSION,
        }

    async def _post_json_with_retry(
        self,
        client: httpx.AsyncClient,
        path: str,
        payload: dict[str, object],
        *,
        warm_index_on_502: bool = False,
        max_attempts: int = 3,
    ) -> httpx.Response:
        base = self._base_url()
        delays = (0.6, 1.5, 2.5)
        last_exc: Exception | None = None

        for attempt in range(max_attempts):
            try:
                resp = await client.post(f"{base}{path}", headers=self._headers(), json=payload)
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt + 1 >= max_attempts:
                    raise PineconeConnectorError(f"Pinecone transport error on {path}: {exc}") from exc
                await asyncio.sleep(delays[min(attempt, len(delays) - 1)])
                continue

            if resp.status_code not in {502, 503, 504} or attempt + 1 >= max_attempts:
                return resp

            logger.warning(
                "Transient Pinecone gateway HTTP %d on %s (attempt %d/%d); retrying",
                resp.status_code,
                path,
                attempt + 1,
                max_attempts,
            )
            if warm_index_on_502 and resp.status_code == 502:
                try:
                    await client.get(f"{base}/indexes/{self.index_name}", headers=self._headers())
                except httpx.HTTPError:
                    pass
            await asyncio.sleep(delays[min(attempt, len(delays) - 1)])

        raise PineconeConnectorError(f"Pinecone request failed on {path}: {last_exc}")

    async def initialize(self) -> None:
        """Ensure target serverless index exists and `rubric` namespace is seeded."""
        try:
            await self.ensure_index()
            await self.seed_rubric()
            self.last_error = None
        except Exception as exc:
            self.last_error = str(exc)
            logger.warning("Pinecone initialization deferred: %s", exc)

    async def ensure_index(self) -> None:
        base = self._base_url()
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(f"{base}/indexes", headers=self._headers())
            if resp.status_code >= 400:
                raise PineconeConnectorError(f"Pinecone list indexes failed ({resp.status_code}): {resp.text[:240]}")
            indexes = resp.json().get("indexes", [])
            exists = any(str(idx.get("name")) == self.index_name for idx in indexes)

            if not exists:
                create_body = {
                    "name": self.index_name,
                    "dimension": EMBED_DIMENSION,
                    "metric": "cosine",
                    "spec": {
                        "serverless": {
                            "cloud": "aws",
                            "region": "us-east-1",
                        }
                    },
                }
                create_resp = await client.post(
                    f"{base}/indexes",
                    headers=self._headers(),
                    json=create_body,
                )
                if create_resp.status_code >= 400 and create_resp.status_code != 409:
                    raise PineconeConnectorError(
                        f"Pinecone create index failed ({create_resp.status_code}): {create_resp.text[:280]}"
                    )
                logger.info("Created Pinecone serverless index '%s' (aws/us-east-1, dim=%d)", self.index_name, EMBED_DIMENSION)

            for _ in range(30):
                desc_resp = await client.get(f"{base}/indexes/{self.index_name}", headers=self._headers())
                if desc_resp.status_code == 200:
                    status = desc_resp.json().get("status") or {}
                    if bool(status.get("ready")):
                        self.index_ready = True
                        return
                await asyncio.sleep(2.0)

        raise PineconeConnectorError(f"Pinecone index '{self.index_name}' did not become ready in time.")

    async def embed_texts(self, texts: list[str], input_type: str = "passage") -> list[list[float]]:
        """Generate dense 1024-d embeddings via Pinecone hosted inference (`llama-text-embed-v2`)."""
        if not texts:
            return []
        base = self._base_url()
        vectors: list[list[float]] = []

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            for start in range(0, len(texts), 90):
                batch = texts[start : start + 90]
                body = {
                    "model": EMBED_MODEL,
                    "parameters": {
                        "input_type": input_type,
                        "truncate": "END",
                    },
                    "inputs": [{"text": text[:1200] or "commit"} for text in batch],
                }
                resp = await self._post_json_with_retry(
                    client,
                    "/embed",
                    body,
                    warm_index_on_502=False,
                )
                if resp.status_code >= 400:
                    raise PineconeConnectorError(f"Pinecone embed failed ({resp.status_code}): {resp.text[:280]}")
                data = resp.json().get("data", [])
                for row in data:
                    values = row.get("values") or []
                    vectors.append([float(v) for v in values])

        if len(vectors) != len(texts):
            raise PineconeConnectorError(f"Embedding count mismatch: expected {len(texts)}, got {len(vectors)}.")
        return vectors

    async def seed_rubric(self) -> None:
        """Seed the 12 Sins + 6 Virtues into Pinecone's `rubric` namespace (idempotent)."""
        if not self.index_ready:
            await self.ensure_index()

        rubric_texts = [item.to_embed_text() for item in RUBRIC_ITEMS]
        embeddings = await self.embed_texts(rubric_texts, input_type="passage")
        self._rubric_vectors = {item.id: vec for item, vec in zip(RUBRIC_ITEMS, embeddings)}

        base = self._base_url()
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            fetch_resp = await client.get(
                f"{base}/indexes/{self.index_name}/vectors/fetch",
                params={"ids": [item.id for item in RUBRIC_ITEMS], "namespace": RUBRIC_NAMESPACE},
                headers=self._headers(),
            )
            existing_vectors = fetch_resp.json().get("vectors", {}) if fetch_resp.status_code == 200 else {}
            if len(existing_vectors) >= len(RUBRIC_ITEMS):
                self.rubric_seeded = True
                return

            upsert_payload = {
                "namespace": RUBRIC_NAMESPACE,
                "vectors": [
                    {
                        "id": item.id,
                        "values": self._rubric_vectors[item.id],
                        "metadata": item.to_metadata(),
                    }
                    for item in RUBRIC_ITEMS
                ],
            }
            upsert_resp = await client.post(
                f"{base}/indexes/{self.index_name}/vectors/upsert",
                headers=self._headers(),
                json=upsert_payload,
            )
            if upsert_resp.status_code >= 400:
                raise PineconeConnectorError(
                    f"Pinecone rubric upsert failed ({upsert_resp.status_code}): {upsert_resp.text[:280]}"
                )

        self.rubric_seeded = True
        logger.info("Seeded %d rubric items into namespace '%s'", len(RUBRIC_ITEMS), RUBRIC_NAMESPACE)

    async def _ensure_ready_and_rubric(self) -> None:
        if not self.index_ready:
            await self.ensure_index()
        if not self.rubric_seeded or not self._rubric_vectors:
            await self.seed_rubric()

    async def upsert_commits(self, namespace: str, commits: list[CommitRecord]) -> list[list[float]]:
        """Embed and upsert all parsed commits into the repo's Pinecone namespace."""
        await self._ensure_ready_and_rubric()
        texts = [c.to_embed_text() for c in commits]
        vectors = await self.embed_texts(texts, input_type="passage")

        base = self._base_url()
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            for start in range(0, len(commits), 50):
                batch_commits = commits[start : start + 50]
                batch_vecs = vectors[start : start + 50]
                payload = {
                    "namespace": namespace,
                    "vectors": [
                        {
                            "id": commit.hash,
                            "values": vec,
                            "metadata": commit.to_metadata(),
                        }
                        for commit, vec in zip(batch_commits, batch_vecs)
                    ],
                }
                resp = await self._post_json_with_retry(
                    client,
                    f"/indexes/{self.index_name}/vectors/upsert",
                    payload,
                    warm_index_on_502=True,
                )
                if resp.status_code >= 400:
                    raise PineconeConnectorError(
                        f"Pinecone commit upsert failed ({resp.status_code}): {resp.text[:280]}"
                    )

            # Wait briefly for eventual consistency so immediate queries see fresh commits.
            for _ in range(5):
                stats_resp = await client.post(
                    f"{base}/indexes/{self.index_name}/describe_index_stats",
                    headers=self._headers(),
                    json={},
                )
                if stats_resp.status_code == 200:
                    ns_info = (stats_resp.json().get("namespaces") or {}).get(namespace) or {}
                    if int(ns_info.get("vectorCount") or 0) >= min(len(commits), 1):
                        break
                await asyncio.sleep(1.0)

        return vectors

    async def _query(
        self,
        client: httpx.AsyncClient,
        namespace: str,
        *,
        vector: list[float] | None = None,
        record_id: str | None = None,
        top_k: int = 5,
        metadata_filter: dict[str, object] | None = None,
    ) -> list[dict[str, object]]:
        body: dict[str, object] = {
            "namespace": namespace,
            "topK": top_k,
            "includeMetadata": True,
        }
        if vector is not None:
            body["vector"] = vector
        if record_id is not None:
            body["id"] = record_id
        if metadata_filter is not None:
            body["filter"] = metadata_filter

        resp = await self._post_json_with_retry(
            client,
            f"/indexes/{self.index_name}/query",
            body,
            warm_index_on_502=True,
        )
        if resp.status_code >= 400:
            raise PineconeConnectorError(f"Pinecone query failed ({resp.status_code}): {resp.text[:280]}")
        matches = resp.json().get("matches", [])
        return matches if isinstance(matches, list) else []

    async def run_full_audit(
        self,
        namespace: str,
        commits: list[CommitRecord],
    ) -> dict[str, object]:
        """Upsert commits and execute all 3 Pinecone semantic operations."""
        commit_vectors = await self.upsert_commits(namespace, commits)

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            # Retry gently once if freshly upserted vectors aren't visible yet.
            rubric_hits = await self._score_against_rubric(client, namespace, commits, commit_vectors)
            if not rubric_hits["sins"] and commits:
                await asyncio.sleep(2.0)
                rubric_hits = await self._score_against_rubric(client, namespace, commits, commit_vectors)

            ghosts = await self._detect_ghosts(client, namespace, commits)
            breakdowns = await self._metadata_breakdowns(client, namespace)

        late_night_total = sum(1 for c in commits if c.is_late_night)
        chaos_total = sum(1 for c in commits if c.files_changed >= 15)
        late_night_ratio = late_night_total / max(len(commits), 1)

        nice_score = compute_nice_score(
            sin_findings=rubric_hits["sins"],
            virtue_findings=rubric_hits["virtues"],
            late_night_ratio=late_night_ratio,
            chaos_dump_count=chaos_total,
            total_commits=len(commits),
        )

        # Build ticker of the juiciest/worst commit messages for the GeoCities marquee.
        worst_commits: list[str] = []
        seen_ticker: set[str] = set()
        for finding in rubric_hits["sins"]:
            for ev in finding.commits[:2]:
                if ev.short_hash not in seen_ticker:
                    seen_ticker.add(ev.short_hash)
                    worst_commits.append(f"[{ev.short_hash}] {ev.message}")
        if not worst_commits:
            worst_commits = [f"[{c.short_hash}] {c.message}" for c in commits[:6]]

        return {
            "pinecone_index": self.index_name,
            "namespace": namespace,
            "rubric_namespace": RUBRIC_NAMESPACE,
            "vectors_upserted": len(commits),
            "nice_score": nice_score,
            "verdict_badge": verdict_badge_for_score(nice_score),
            "top_sins": [f.to_dict() for f in rubric_hits["sins"]],
            "top_virtues": [f.to_dict() for f in rubric_hits["virtues"]],
            "ghosts": [g.to_dict() for g in ghosts],
            "midnight_panic": {
                "total_count": late_night_total,
                "percentage": round(late_night_ratio * 100, 1),
                "filter": {"is_late_night": {"$eq": True}},
                "commits": [c.to_dict() for c in breakdowns["midnight_commits"]],
            },
            "chaos_dumps": {
                "total_count": chaos_total,
                "filter": {"files_changed": {"$gte": 15}},
                "commits": [c.to_dict() for c in breakdowns["chaos_commits"]],
            },
            "marquee_messages": worst_commits[:10],
        }

    async def _score_against_rubric(
        self,
        client: httpx.AsyncClient,
        namespace: str,
        commits: list[CommitRecord],
        commit_vectors: list[list[float]],
    ) -> dict[str, list[RubricFinding]]:
        # 1) Query repo namespace with each rubric vector (18 targeted searches in parallel).
        sem = asyncio.Semaphore(6)

        async def _query_rubric_item(item: RubricItem) -> tuple[RubricItem, list[dict[str, object]]]:
            async with sem:
                vec = self._rubric_vectors[item.id]
                matches = await self._query(client, namespace, vector=vec, top_k=4)
                return item, matches

        rubric_results = await asyncio.gather(*(_query_rubric_item(item) for item in RUBRIC_ITEMS))

        # 2) Also query the `rubric` namespace from up to 12 representative commits to cross-validate.
        rep_indices = _pick_representative_indices(commits, max_items=12)
        commit_to_rubric_boost: dict[str, float] = defaultdict(float)

        async def _query_from_commit(idx: int) -> None:
            async with sem:
                matches = await self._query(client, RUBRIC_NAMESPACE, vector=commit_vectors[idx], top_k=2)
                for match in matches:
                    rid = str(match.get("id") or "")
                    commit_to_rubric_boost[rid] += float(match.get("score") or 0.0) * 0.04

        await asyncio.gather(*(_query_from_commit(i) for i in rep_indices))

        sins: list[RubricFinding] = []
        virtues: list[RubricFinding] = []

        for item, matches in rubric_results:
            evidences = [_match_to_evidence(m) for m in matches]
            if not evidences:
                continue
            top_avg = sum(e.score for e in evidences[:3]) / min(len(evidences), 3)
            adjusted = top_avg * (0.9 + 0.1 * item.severity) + min(0.08, commit_to_rubric_boost.get(item.id, 0.0))
            finding = RubricFinding(
                id=item.id,
                kind=item.kind,
                title=item.title,
                description=item.description,
                score=adjusted,
                commits=evidences[:3],
            )
            if item.kind == "sin":
                sins.append(finding)
                continue
            virtues.append(finding)

        sins.sort(key=lambda f: f.score, reverse=True)
        virtues.sort(key=lambda f: f.score, reverse=True)
        return {"sins": sins[:3], "virtues": virtues[:3]}

    async def _detect_ghosts(
        self,
        client: httpx.AsyncClient,
        namespace: str,
        commits: list[CommitRecord],
    ) -> list[GhostCluster]:
        # Prioritize fix/revert/hotfix/late-night commits as repeat-offender seeds.
        candidates = [
            c for c in commits
            if c.is_late_night or _GHOST_HINT_RE.search(c.message) or c.files_changed >= 10
        ]
        if len(candidates) < 6:
            candidates = commits[:10]
        seeds = candidates[:10]

        sem = asyncio.Semaphore(5)

        async def _neighbors(commit: CommitRecord) -> tuple[CommitRecord, list[dict[str, object]]]:
            async with sem:
                matches = await self._query(client, namespace, record_id=commit.hash, top_k=6)
                return commit, matches

        neighbor_sets = await asyncio.gather(*(_neighbors(c) for c in seeds))
        clusters = cluster_ghost_matches(neighbor_sets, min_similarity=0.68, max_clusters=3)
        if not clusters:
            clusters = cluster_ghost_matches(neighbor_sets, min_similarity=0.58, max_clusters=3)
        return clusters

    async def _metadata_breakdowns(
        self,
        client: httpx.AsyncClient,
        namespace: str,
    ) -> dict[str, list[EvidenceCommit]]:
        panic_vec = self._rubric_vectors["sin-late-hotfix"]
        mega_vec = self._rubric_vectors["sin-mega-commit"]

        midnight_raw, chaos_raw = await asyncio.gather(
            self._query(
                client,
                namespace,
                vector=panic_vec,
                top_k=8,
                metadata_filter={"is_late_night": {"$eq": True}},
            ),
            self._query(
                client,
                namespace,
                vector=mega_vec,
                top_k=8,
                metadata_filter={"files_changed": {"$gte": 15}},
            ),
        )
        return {
            "midnight_commits": [_match_to_evidence(m) for m in midnight_raw],
            "chaos_commits": [_match_to_evidence(m) for m in chaos_raw],
        }

    async def query_plea_evidence(
        self,
        namespace: str,
        plea_text: str,
    ) -> tuple[list[EvidenceCommit], str | None, bool]:
        """RAG query against the repo namespace with automatic metadata filter extraction."""
        await self._ensure_ready_and_rubric()
        [query_vec] = await self.embed_texts([plea_text], input_type="query")
        metadata_filter, filter_label = extract_plea_filter(plea_text)

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            if metadata_filter is not None:
                filtered = await self._query(
                    client,
                    namespace,
                    vector=query_vec,
                    top_k=6,
                    metadata_filter=metadata_filter,
                )
                if filtered:
                    return [_match_to_evidence(m) for m in filtered], filter_label, True

                unfiltered = await self._query(client, namespace, vector=query_vec, top_k=5)
                return [_match_to_evidence(m) for m in unfiltered], filter_label, False

            matches = await self._query(client, namespace, vector=query_vec, top_k=6)
            return [_match_to_evidence(m) for m in matches], None, True


def _pick_representative_indices(commits: list[CommitRecord], max_items: int = 12) -> list[int]:
    if not commits:
        return []
    scored = sorted(
        range(len(commits)),
        key=lambda i: (
            (2 if commits[i].is_late_night else 0)
            + (2 if commits[i].files_changed >= 15 else 0)
            + (1 if _GHOST_HINT_RE.search(commits[i].message) else 0)
        ),
        reverse=True,
    )
    selected: list[int] = []
    for idx in scored:
        selected.append(idx)
        if len(selected) >= max_items:
            break
    return selected
