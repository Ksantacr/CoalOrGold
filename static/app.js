(() => {
  "use strict";

  const ASCII_GOLD = [
    '   .-""""-.',
    "  /        \\",
    " (_..----.._)",
    "  | ^    ^ |",
    "  |  (__)  |  HO!",
    " / \\______/ \\",
    "/  /******\\  \\",
    "  (  GOLD  )",
  ].join("\n");

  const ASCII_COAL = [
    '   .-""""-.',
    "  /  ####  \\",
    " (_..----.._)",
    "  | >    < |",
    "  |  ~~~~  |  COAL!",
    " / \\______/ \\",
    "/  /######\\  \\",
    "  (NAUGHTY!)",
  ].join("\n");

  const MAX_ISSUE_URL_LENGTH = 7500;
  const MIN_COMMIT_LIMIT = 10;
  const MAX_COMMIT_LIMIT = 200;
  const URL_TRUNCATION_NOTICE =
    "\n\n---\n*(Checklist truncated to fit GitHub URL limit — full Markdown was copied to your clipboard.)*";

  let currentAudit = null;
  let chatHistory = [];
  let snowEnabled = true;
  let redeemUserEdited = false;

  const $ = (id) => document.getElementById(id);

  function escapeHtml(text) {
    return String(text ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function safeUrl(url) {
    const str = String(url ?? "");
    if (str.startsWith("https://") || str.startsWith("http://")) {
      return str;
    }
    return "#";
  }

  function makeIssueUrl(base, title, body) {
    const parsed = new URL(base);
    parsed.searchParams.set("title", title);
    parsed.searchParams.set("body", body);
    return parsed.toString();
  }

  function buildGitHubIssueUrl(repoSlug, title, body) {
    const base = `https://github.com/${repoSlug}/issues/new`;
    const cleanTitle = String(title ?? "").trim();
    const cleanBody = String(body ?? "").trim();
    const fullUrl = makeIssueUrl(base, cleanTitle, cleanBody);
    if (fullUrl.length <= MAX_ISSUE_URL_LENGTH) {
      return { url: fullUrl, truncated: false };
    }

    let low = 0;
    let high = cleanBody.length;
    let best = makeIssueUrl(base, cleanTitle, URL_TRUNCATION_NOTICE.trim());
    while (low <= high) {
      const mid = Math.floor((low + high) / 2);
      const candidateBody = `${cleanBody.slice(0, mid).trimEnd()}${URL_TRUNCATION_NOTICE}`;
      const candidateUrl = makeIssueUrl(base, cleanTitle, candidateBody);
      if (candidateUrl.length <= MAX_ISSUE_URL_LENGTH) {
        best = candidateUrl;
        low = mid + 1;
        continue;
      }
      high = mid - 1;
    }
    return { url: best, truncated: true };
  }

  async function copyTextToClipboard(text) {
    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (_) {
        // Fall through to legacy textarea copy
      }
    }

    const helper = document.createElement("textarea");
    helper.value = text;
    helper.setAttribute("readonly", "");
    helper.style.position = "fixed";
    helper.style.left = "-9999px";
    document.body.appendChild(helper);
    helper.select();
    let copied = false;
    try {
      copied = document.execCommand("copy");
    } catch (_) {
      copied = false;
    }
    document.body.removeChild(helper);
    return copied;
  }

  function setStatus(message, isError = false) {
    const el = $("status-bar");
    el.textContent = message;
    el.classList.toggle("status-error", isError);
  }

  // Pixel Snow Canvas
  function initSnow() {
    const canvas = $("snow-canvas");
    const ctx = canvas.getContext("2d");
    let width = 0;
    let height = 0;
    const flakes = [];

    function resize() {
      width = canvas.width = window.innerWidth;
      height = canvas.height = window.innerHeight;
    }

    resize();
    window.addEventListener("resize", resize);

    for (let i = 0; i < 65; i += 1) {
      flakes.push({
        x: Math.random() * width,
        y: Math.random() * height,
        size: Math.random() > 0.5 ? 4 : 3,
        speed: 0.7 + Math.random() * 1.4,
        drift: (Math.random() - 0.5) * 0.6,
      });
    }

    function tick() {
      ctx.clearRect(0, 0, width, height);
      if (snowEnabled) {
        ctx.fillStyle = "rgba(255, 255, 255, 0.85)";
        for (const f of flakes) {
          f.y += f.speed;
          f.x += f.drift;
          if (f.y > height) {
            f.y = -6;
            f.x = Math.random() * width;
          }
          if (f.x < 0) f.x = width;
          if (f.x > width) f.x = 0;
          ctx.fillRect(Math.floor(f.x), Math.floor(f.y), f.size, f.size);
        }
      }
      requestAnimationFrame(tick);
    }

    requestAnimationFrame(tick);

    $("snow-toggle-btn").addEventListener("click", () => {
      snowEnabled = !snowEnabled;
      $("snow-toggle-btn").textContent = snowEnabled ? "❄️ Melt Snow" : "🌨️ Let It Snow";
    });
  }

  function initClockAndCounter() {
    const updateClock = () => {
      const now = new Date();
      $("taskbar-clock").textContent = now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    };
    updateClock();
    setInterval(updateClock, 15000);

    const key = "coalorgold_hits";
    const hits = Number(localStorage.getItem(key) || "1996") + 1;
    localStorage.setItem(key, String(hits));
    $("visitor-counter").textContent = String(hits).padStart(6, "0");

    $("start-btn").addEventListener("click", () => {
      alert(
        "CoalOrGold.exe (1997 North Pole Edition)\n" +
          "• All Pinecone, GitHub & Gemini calls go through Fly.io Sprites Connectors.\n" +
          "• Zero raw API keys live inside this VM."
      );
    });
  }

  async function refreshHealth() {
    try {
      const resp = await fetch("/api/health");
      if (!resp.ok) return;
      const data = await resp.json();
      const providers = data.connectors?.providers || {};

      for (const name of ["pinecone", "github", "gemini"]) {
        const el = $(`led-${name}`);
        const ok = Boolean(providers[name]?.connected);
        el.textContent = `${name.toUpperCase()}: ${ok ? "GATEWAY OK" : "OFFLINE"}`;
        el.classList.toggle("led-ok", ok);
        el.classList.toggle("led-err", !ok);
      }

      $("cache-pill").textContent = `Cached on Sprite: ${data.cached_repos ?? 0}`;
    } catch (_) {
      // Non-fatal UI status poll
    }
  }

  function renderCommitLine(commit) {
    const dt = escapeHtml(String(commit.iso_date || "").slice(0, 10));
    const url = escapeHtml(safeUrl(commit.commit_url));
    const shortHash = escapeHtml(commit.short_hash);
    const author = escapeHtml(commit.author);
    const msg = escapeHtml(commit.message);
    const sim = typeof commit.score === "number" ? ` | sim ${commit.score.toFixed(2)}` : "";
    const files = `${commit.files_changed ?? 0} files (+${commit.insertions ?? 0}/-${commit.deletions ?? 0})`;
    const nightTag = commit.is_late_night ? " 🌙" : "";

    return `
      <div class="commit-item">
        <a class="commit-hash" href="${url}" target="_blank" rel="noopener noreferrer">${shortHash}</a>
        <span>${msg}</span>${nightTag}
        <div class="commit-meta">${dt} • ${author} • ${escapeHtml(files)}${escapeHtml(sim)}</div>
      </div>
    `;
  }

  function renderFindings(containerId, findings, emptyMsg) {
    const el = $(containerId);
    if (!findings || findings.length === 0) {
      el.innerHTML = `<div class="finding-card">${escapeHtml(emptyMsg)}</div>`;
      return;
    }

    el.innerHTML = findings
      .map((f) => {
        const commitsHtml = (f.commits || []).map(renderCommitLine).join("");
        return `
          <div class="finding-card">
            <div class="finding-header">
              <span>${escapeHtml(f.title)}</span>
              <span class="finding-score">sim ${Number(f.score || 0).toFixed(2)}</span>
            </div>
            <div class="finding-desc">${escapeHtml(f.description)}</div>
            ${commitsHtml}
          </div>
        `;
      })
      .join("");
  }

  function renderGhosts(ghosts) {
    const el = $("ghosts-list");
    if (!ghosts || ghosts.length === 0) {
      el.innerHTML = `<div class="finding-card">No strong repeat-offender clusters detected in this commit window!</div>`;
      return;
    }
    el.innerHTML = ghosts
      .map((g) => {
        const commitsHtml = (g.commits || []).map(renderCommitLine).join("");
        return `
          <div class="finding-card">
            <div class="finding-header">
              <span>👻 ${escapeHtml(g.title)}</span>
              <span class="finding-score">${escapeHtml(g.span_label)}</span>
            </div>
            <div class="finding-desc">${escapeHtml(g.summary)}</div>
            ${commitsHtml}
          </div>
        `;
      })
      .join("");
  }

  function renderScoreBadge(score, badge) {
    const clamped = Math.max(0, Math.min(100, Number(score || 0)));
    $("score-readout").textContent = `Nice Score: ${clamped}/100`;
    $("meter-fill").style.width = `${clamped}%`;

    const stamp = $("verdict-stamp");
    stamp.textContent = badge;
    stamp.classList.toggle("stamp-gold", badge === "GOLD");
    stamp.classList.toggle("stamp-coal", badge !== "GOLD");

    $("ascii-santa").textContent = badge === "GOLD" ? ASCII_GOLD : ASCII_COAL;
  }

  function renderAudit(data) {
    currentAudit = data;
    chatHistory = [];
    $("certificate-section").classList.remove("hidden");

    const repoLink = $("cert-repo-link");
    repoLink.textContent = data.repo;
    repoLink.href = safeUrl(data.repo_meta?.html_url || `https://github.com/${data.repo}`);

    const sourceLabel = data.cache_hit
      ? "SPRITE DISK CACHE HIT"
      : data.reused_clone
      ? "REUSED CLONE + LIVE PINECONE"
      : "FRESH CLONE + LIVE PINECONE";
    $("cert-source-pill").textContent = sourceLabel;

    $("cert-stats-row").innerHTML = [
      `Commits: ${data.commit_count}`,
      `Authors: ${data.author_count}`,
      `Window: ${data.date_range?.oldest || "?"} → ${data.date_range?.newest || "?"}`,
      `Midnight Panic: ${data.midnight_panic?.total_count ?? 0} (${data.midnight_panic?.percentage ?? 0}%)`,
      `Chaos Dumps: ${data.chaos_dumps?.total_count ?? 0}`,
      `Index: ${data.pinecone_index}`,
    ]
      .map((s) => `<span class="stat-chip">${escapeHtml(s)}</span>`)
      .join("");

    renderScoreBadge(data.nice_score, data.verdict_badge);
    $("namespace-tag").textContent = `ns: ${data.namespace}`;

    // Marquee worst commits
    const worst = (data.marquee_messages || []).join("   🎄   ");
    $("worst-marquee").textContent = worst
      ? `NAUGHTY RECEIPTS FOR ${data.repo.toUpperCase()}:   ${worst}   ***`
      : `*** CLEAN SLATE FOR ${data.repo.toUpperCase()} ***`;

    renderFindings("sins-list", data.top_sins, "Zero sins matched — suspiciously saintly repo.");
    renderFindings("virtues-list", data.top_virtues, "No virtues stood out yet.");
    renderGhosts(data.ghosts);

    const mp = data.midnight_panic || {};
    $("midnight-panel").innerHTML =
      `<div class="finding-card"><strong>${mp.total_count ?? 0}</strong> commits pushed between 23:00 and 04:59 (<strong>${mp.percentage ?? 0}%</strong>)</div>` +
      ((mp.commits || []).length
        ? mp.commits.map(renderCommitLine).join("")
        : `<div class="finding-card">Everyone slept soundly! No midnight panic commits found.</div>`);

    const cd = data.chaos_dumps || {};
    $("chaos-panel").innerHTML =
      `<div class="finding-card"><strong>${cd.total_count ?? 0}</strong> commits touching 15+ files at once</div>` +
      ((cd.commits || []).length
        ? cd.commits.map(renderCommitLine).join("")
        : `<div class="finding-card">No massive chaos dumps in this window!</div>`);

    // Reset chat & redemption preview
    $("chat-log").innerHTML = `
      <div class="chat-msg santa-msg">
        <strong>SantaBot_2026:</strong> Ho ho ho! I just audited <code>${escapeHtml(data.repo)}</code> (${escapeHtml(data.nice_score)}/100 — <strong>${escapeHtml(data.verdict_badge)}</strong>). Plead your case below — mention a month (e.g. "October"), "late night", or "massive commit" to trigger Pinecone metadata filtering!
      </div>
    `;

    const preview = data.redemption_preview || {};
    redeemUserEdited = false;
    $("redeem-title").value = preview.title || "";
    $("redeem-body").value = preview.body || "";

    const hasIssues = data.repo_meta?.has_issues !== false;
    $("redeem-open-btn").disabled = !hasIssues;
    const resultEl = $("redeem-result");
    resultEl.classList.remove("status-error");
    if (!hasIssues) {
      resultEl.classList.remove("hidden");
      resultEl.textContent = `⚠️ GitHub Issues are disabled on ${data.repo} — use "Copy Markdown" instead.`;
      return;
    }
    resultEl.classList.add("hidden");
    resultEl.textContent = "";
  }

  async function runAudit(event) {
    event.preventDefault();
    const repo = $("repo-input").value.trim();
    const branch = $("branch-input").value.trim() || null;
    const rawLimit = Math.trunc(Number($("limit-input").value || 80));
    const limit = Math.max(MIN_COMMIT_LIMIT, Math.min(MAX_COMMIT_LIMIT, Number.isFinite(rawLimit) ? rawLimit : 80));
    const forceRefresh = $("force-refresh-input").checked;

    let limitNote = "";
    if (limit !== rawLimit) {
      $("limit-input").value = String(limit);
      limitNote = `Limit adjusted to ${limit} (allowed range: ${MIN_COMMIT_LIMIT}–${MAX_COMMIT_LIMIT}). `;
    }

    const btn = $("audit-btn");
    btn.disabled = true;
    setStatus(`${limitNote}⏳ Cloning/checking ${repo}, embedding commits with Pinecone llama-text-embed-v2, and running 3 semantic passes...`);

    try {
      const resp = await fetch("/api/audit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ repo, branch, limit, force_refresh: forceRefresh }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        setStatus(`Error: ${data.detail || resp.statusText}`, true);
        return;
      }
      renderAudit(data);
      const cacheNote = data.cache_hit ? "Served instantly from Sprite disk cache!" : `Upserted ${data.vectors_upserted} commits into Pinecone namespace '${data.namespace}'.`;
      setStatus(`✅ Audit complete for ${data.repo}: ${data.verdict_badge} (${data.nice_score}/100). ${cacheNote}`);
      refreshHealth();
    } catch (err) {
      setStatus(`Network error: ${err.message}`, true);
    } finally {
      btn.disabled = false;
    }
  }

  function appendChat(html, className) {
    const log = $("chat-log");
    const div = document.createElement("div");
    div.className = `chat-msg ${className}`;
    div.innerHTML = html;
    log.appendChild(div);
    log.scrollTop = log.scrollHeight;
  }

  async function submitPlea(event) {
    event.preventDefault();
    if (!currentAudit) return;
    const input = $("plead-input");
    const message = input.value.trim();
    if (!message) return;

    input.value = "";
    const btn = $("plead-btn");
    btn.disabled = true;

    appendChat(`<strong>You:</strong> ${escapeHtml(message)}`, "user-msg");
    chatHistory.push({ role: "user", content: message });

    try {
      const resp = await fetch("/api/plead", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          repo: currentAudit.repo,
          message,
          history: chatHistory.slice(-4),
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        appendChat(`<strong>SantaBot_2026:</strong> Error checking receipts: ${escapeHtml(data.detail || resp.statusText)}`, "santa-msg");
        return;
      }

      const delta = Number(data.score_delta || 0);
      const deltaClass = delta >= 0 ? "delta-pos" : "delta-neg";
      const deltaText = delta >= 0 ? `+${delta} pts` : `${delta} pts`;
      const filterBadge = data.applied_filter
        ? `<span class="stat-chip">Filter: ${escapeHtml(data.applied_filter)} (${data.filter_matched ? "matched" : "0 hits → fallback"})</span>`
        : `<span class="stat-chip">Filter: none (semantic RAG)</span>`;
      const citations = (data.cited_commits || [])
        .map((c) => `<a class="commit-hash" href="${escapeHtml(safeUrl(c.commit_url))}" target="_blank" rel="noopener noreferrer">${escapeHtml(c.short_hash)}</a>`)
        .join(" ");

      appendChat(
        `<strong>SantaBot_2026:</strong> ${escapeHtml(data.verdict)}
         <div class="chat-meta-row">
           <span class="${deltaClass}">${escapeHtml(deltaText)}</span>
           ${filterBadge}
           ${citations ? `<span>Receipts: ${citations}</span>` : ""}
           <span class="stat-chip">${data.llm_used ? `LLM: ${escapeHtml(data.model)}` : "Deterministic fallback"}</span>
         </div>`,
        "santa-msg"
      );

      chatHistory.push({ role: "assistant", content: String(data.verdict || "") });
      renderScoreBadge(data.new_score, data.new_verdict_badge);
      currentAudit.nice_score = data.new_score;
      currentAudit.verdict_badge = data.new_verdict_badge;
      if (data.redemption_preview) {
        currentAudit.redemption_preview = data.redemption_preview;
        if (!redeemUserEdited) {
          $("redeem-title").value = data.redemption_preview.title || "";
          $("redeem-body").value = data.redemption_preview.body || "";
        }
      }
    } catch (err) {
      appendChat(`<strong>SantaBot_2026:</strong> My sleigh lost signal: ${escapeHtml(err.message)}`, "santa-msg");
    } finally {
      btn.disabled = false;
    }
  }

  function openRedemptionIssue() {
    if (!currentAudit || currentAudit.repo_meta?.has_issues === false) return;
    const title = $("redeem-title").value.trim();
    const body = $("redeem-body").value.trim();
    const { url, truncated } = buildGitHubIssueUrl(currentAudit.repo, title, body);
    const linkHtml = `<a href="${escapeHtml(safeUrl(url))}" target="_blank" rel="noopener noreferrer">Open pre-filled GitHub issue</a>`;
    const resultEl = $("redeem-result");

    // Open synchronously inside the click handler so popup blockers allow it.
    window.open(url, "_blank", "noopener,noreferrer");
    resultEl.classList.remove("hidden", "status-error");

    if (!truncated) {
      resultEl.innerHTML =
        `✅ Opened GitHub issue composer for <code>${escapeHtml(currentAudit.repo)}</code> under your own profile. If a new tab didn't open: ${linkHtml}.`;
      return;
    }

    resultEl.innerHTML =
      `⚠️ Checklist exceeded GitHub's URL limit and was trimmed. Copying full Markdown to your clipboard... ${linkHtml}`;
    copyTextToClipboard(body).then((copied) => {
      const note = copied
        ? "Full Markdown was copied to your clipboard — paste it into GitHub before submitting."
        : "Couldn't auto-copy — click \"Copy Markdown\" and paste it into GitHub before submitting.";
      resultEl.innerHTML = `⚠️ Checklist trimmed to fit GitHub's URL limit. ${escapeHtml(note)} ${linkHtml}`;
    });
  }

  async function copyRedemptionMarkdown() {
    const body = $("redeem-body").value.trim();
    const resultEl = $("redeem-result");
    resultEl.classList.remove("hidden", "status-error");
    if (!body) {
      resultEl.classList.add("status-error");
      resultEl.textContent = "Nothing to copy yet — run an audit first.";
      return;
    }
    const copied = await copyTextToClipboard(body);
    if (!copied) {
      resultEl.classList.add("status-error");
      resultEl.textContent = "Clipboard copy was blocked by the browser — select the textarea and press Ctrl+C.";
      return;
    }
    resultEl.textContent = "📋 Copied Redemption Plan Markdown to your clipboard!";
  }

  function init() {
    initSnow();
    initClockAndCounter();
    refreshHealth();

    $("audit-form").addEventListener("submit", runAudit);
    $("plead-form").addEventListener("submit", submitPlea);
    $("redeem-open-btn").addEventListener("click", openRedemptionIssue);
    $("redeem-copy-btn").addEventListener("click", copyRedemptionMarkdown);
    $("redeem-title").addEventListener("input", () => {
      redeemUserEdited = true;
    });
    $("redeem-body").addEventListener("input", () => {
      redeemUserEdited = true;
    });

    document.querySelectorAll(".preset-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("repo-input").value = btn.dataset.repo || "";
      });
    });
  }

  document.addEventListener("DOMContentLoaded", init);
})();
