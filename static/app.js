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

  let currentAudit = null;
  let chatHistory = [];
  let snowEnabled = true;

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
    $("redeem-title").value = preview.title || "";
    $("redeem-body").value = preview.body || "";
    $("redeem-result").classList.add("hidden");
  }

  async function runAudit(event) {
    event.preventDefault();
    const repo = $("repo-input").value.trim();
    const branch = $("branch-input").value.trim() || null;
    const limit = Math.max(10, Math.min(300, Number($("limit-input").value || 80)));
    const forceRefresh = $("force-refresh-input").checked;

    const btn = $("audit-btn");
    btn.disabled = true;
    setStatus(`⏳ Cloning/checking ${repo}, embedding commits with Pinecone llama-text-embed-v2, and running 3 semantic passes...`);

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
    } catch (err) {
      appendChat(`<strong>SantaBot_2026:</strong> My sleigh lost signal: ${escapeHtml(err.message)}`, "santa-msg");
    } finally {
      btn.disabled = false;
    }
  }

  async function submitRedeem() {
    if (!currentAudit) return;
    const dryRun = $("dry-run-toggle").checked;
    const customTitle = $("redeem-title").value.trim();
    const customBody = $("redeem-body").value.trim();
    const btn = $("redeem-btn");
    const resultEl = $("redeem-result");

    btn.disabled = true;
    resultEl.classList.remove("hidden", "status-error");
    resultEl.textContent = dryRun ? "Generating dry-run issue preview..." : "Filing issue via GitHub Sprites Connector...";

    try {
      const resp = await fetch("/api/redeem", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          repo: currentAudit.repo,
          dry_run: dryRun,
          custom_title: customTitle,
          custom_body: customBody,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        resultEl.classList.add("status-error");
        resultEl.textContent = `Error: ${data.detail || resp.statusText}`;
        return;
      }

      if (data.dry_run) {
        resultEl.innerHTML =
          `✅ <strong>DRY-RUN OK:</strong> Ready to post to <code>${escapeHtml(data.repo)}</code> as "<strong>${escapeHtml(data.title)}</strong>" (${(data.items || []).length} checklist items). Uncheck Dry-Run Mode to file a real GitHub issue.`;
        return;
      }

      resultEl.innerHTML =
        `🎉 <strong>ISSUE FILED!</strong> <a href="${escapeHtml(safeUrl(data.issue_url))}" target="_blank" rel="noopener noreferrer">#${escapeHtml(data.issue_number)} — ${escapeHtml(data.title)}</a>`;
    } catch (err) {
      resultEl.classList.add("status-error");
      resultEl.textContent = `Network error: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  }

  function init() {
    initSnow();
    initClockAndCounter();
    refreshHealth();

    $("audit-form").addEventListener("submit", runAudit);
    $("plead-form").addEventListener("submit", submitPlea);
    $("redeem-btn").addEventListener("click", submitRedeem);

    document.querySelectorAll(".preset-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("repo-input").value = btn.dataset.repo || "";
      });
    });
  }

  document.addEventListener("DOMContentLoaded", init);
})();
