(() => {
  const API_BASE = window.location.origin;
  const KEY_STORAGE = "article_clipper_api_key";
  const CATEGORIES = [
    "competitor_analysis", "market_research", "technology", "business_model",
    "management", "product", "ai_ml", "fintech", "reference", "other",
  ];

  // ---- 状態 ----
  const state = {
    apiKey: localStorage.getItem(KEY_STORAGE) || "",
    clips: [],
    selectedId: null,
    currentClip: null,
    contentTab: "original", // "original" | "ja"
    filterCategory: "",
    searchQuery: "",
    pollTimer: null,
  };

  // ---- DOM refs ----
  const $ = (id) => document.getElementById(id);
  const els = {
    search: $("search-input"),
    categoryFilter: $("category-filter"),
    newClipBtn: $("new-clip-btn"),
    settingsBtn: $("settings-btn"),
    refreshBtn: $("refresh-btn"),
    list: $("clip-list"),
    listCount: $("list-count"),
    listStatus: $("list-status"),
    detail: $("detail-pane"),
    apiKeyModal: $("apikey-modal"),
    apiKeyInput: $("apikey-input"),
    apiKeySave: $("apikey-save"),
    apiKeyError: $("apikey-error"),
    newClipModal: $("newclip-modal"),
    newClipUrl: $("newclip-url"),
    newClipMemo: $("newclip-memo"),
    newClipCategory: $("newclip-category"),
    newClipCancel: $("newclip-cancel"),
    newClipSubmit: $("newclip-submit"),
    newClipStatus: $("newclip-status"),
    settingsModal: $("settings-modal"),
    settingsServer: $("settings-server"),
    settingsApiKey: $("settings-apikey"),
    settingsClose: $("settings-close"),
    settingsSave: $("settings-save"),
  };

  // ---- API ----
  async function apiFetch(path, options = {}) {
    const headers = {
      "Authorization": `Bearer ${state.apiKey}`,
      ...(options.headers || {}),
    };
    if (options.body && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const res = await fetch(API_BASE + path, { ...options, headers });
    if (res.status === 401) {
      showApiKeyModal("APIキーが無効です。再入力してください。");
      throw new Error("Unauthorized");
    }
    return res;
  }

  async function listClips() {
    const params = new URLSearchParams({ limit: "50" });
    if (state.filterCategory) params.set("category", state.filterCategory);
    const res = await apiFetch(`/api/clips?${params}`);
    if (!res.ok) throw new Error(`List failed: ${res.status}`);
    return await res.json();
  }

  async function searchClips(q) {
    const params = new URLSearchParams({ q, limit: "50" });
    const res = await apiFetch(`/api/search?${params}`);
    if (!res.ok) throw new Error(`Search failed: ${res.status}`);
    return await res.json();
  }

  async function getClip(id) {
    const res = await apiFetch(`/api/clips/${encodeURIComponent(id)}`);
    if (!res.ok) {
      if (res.status === 404) return null;
      throw new Error(`Get failed: ${res.status}`);
    }
    const data = await res.json();
    return data.clip || null;
  }

  async function createClip({ url, memo, category }) {
    const res = await apiFetch("/api/clip", {
      method: "POST",
      headers: { "Prefer": "respond-async" },
      body: JSON.stringify({ url, memo, category }),
    });
    return { status: res.status, body: await res.json() };
  }

  async function translateClip(id) {
    const res = await apiFetch(`/api/clips/${encodeURIComponent(id)}/translate`, { method: "POST" });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.message || `Translate failed: ${res.status}`);
    }
    return await res.json();
  }

  async function resummarizeClip(id) {
    const res = await apiFetch(`/api/clips/${encodeURIComponent(id)}/resummarize`, { method: "POST" });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.message || `Resummarize failed: ${res.status}`);
    }
    return await res.json();
  }

  // ---- レンダリング ----
  function renderList(clips) {
    state.clips = clips;
    els.list.innerHTML = "";
    if (!clips.length) {
      els.listCount.textContent = "0 件";
      els.listStatus.textContent = "クリップがありません。";
      return;
    }
    els.listCount.textContent = `${clips.length} 件`;
    els.listStatus.textContent = "";

    for (const clip of clips) {
      const li = document.createElement("li");
      li.className = "clip-item";
      if (clip.id === state.selectedId) li.classList.add("active");
      li.dataset.id = clip.id;

      const title = clip.title || "(無題)";
      const domain = extractDomain(clip.url);
      const date = formatDate(clip.clipped_at);
      const status = clip.processing_status || "ready";

      li.innerHTML = `
        <h3></h3>
        <div class="meta">
          <span class="domain"></span>
          <span class="date"></span>
          ${clip.category ? `<span class="badge"></span>` : ""}
          ${status !== "ready" ? `<span class="badge ${escapeAttr(status)}"></span>` : ""}
        </div>
      `;
      li.querySelector("h3").textContent = title;
      li.querySelector(".domain").textContent = domain;
      li.querySelector(".date").textContent = date;
      const catBadge = li.querySelector(".badge:not(.pending):not(.failed)");
      if (catBadge && clip.category) catBadge.textContent = clip.category;
      const statusBadge = li.querySelector(`.badge.${CSS.escape(status)}`);
      if (statusBadge) statusBadge.textContent = statusLabel(status);

      li.addEventListener("click", () => selectClip(clip.id));
      els.list.appendChild(li);
    }
  }

  function renderDetail(clip) {
    state.currentClip = clip;
    if (!clip) {
      els.detail.innerHTML = `<div class="placeholder"><p>クリップが見つかりません。</p></div>`;
      return;
    }

    const title = clip.title || "(無題)";
    const hasJa = !!clip.content_md_ja;
    const tab = state.contentTab === "ja" && hasJa ? "ja" : "original";
    state.contentTab = tab;

    const meta = [];
    if (clip.url) meta.push(`<a href="${escapeAttr(clip.url)}" target="_blank" rel="noopener">${escapeHtml(extractDomain(clip.url))} ↗</a>`);
    if (clip.author) meta.push(`著者: ${escapeHtml(clip.author)}`);
    if (clip.published_date) meta.push(`公開: ${escapeHtml(clip.published_date)}`);
    if (clip.clipped_at) meta.push(`クリップ日時: ${escapeHtml(formatDate(clip.clipped_at))}`);
    if (clip.category) meta.push(`カテゴリ: <span class="badge">${escapeHtml(clip.category)}</span>`);
    if (clip.language) meta.push(`言語: ${escapeHtml(clip.language)}`);
    const tags = Array.isArray(clip.tags) ? clip.tags : [];
    if (tags.length) meta.push(`タグ: ${tags.map(t => `<span class="badge">${escapeHtml(t)}</span>`).join(" ")}`);

    const processing = clip.processing_status || "ready";
    const isPending = processing === "pending";
    const isFailed = processing === "failed";

    const bodyMd = tab === "ja" ? (clip.content_md_ja || "") : (clip.content_md || "");

    els.detail.innerHTML = `
      <h1 class="detail-title"></h1>
      <div class="detail-meta">${meta.join(" · ")}</div>
      ${isPending ? `<p class="status">⏳ 処理中…</p>` : ""}
      ${isFailed ? `<p class="status" style="color:var(--danger)">❌ 処理失敗</p>` : ""}
      <div class="detail-actions">
        <button class="action-translate" ${!clip.content_md ? "disabled" : ""}>
          ${hasJa ? "🈯 翻訳を再表示" : "🈯 日本語翻訳"}
        </button>
        <button class="action-resummarize" ${!clip.content_md ? "disabled" : ""}>🔄 要約再生成</button>
      </div>
      ${clip.summary ? `
        <div class="summary-box">
          <h3>要約</h3>
          <div class="summary-text"></div>
        </div>
      ` : ""}
      ${clip.memo ? `<div class="memo-box"><strong>メモ:</strong> <span class="memo-text"></span></div>` : ""}
      ${hasJa ? `
        <div class="tabs">
          <button data-tab="original" ${tab === "original" ? "class='active'" : ""}>原文</button>
          <button data-tab="ja" ${tab === "ja" ? "class='active'" : ""}>日本語訳</button>
        </div>
      ` : ""}
      <article class="content-body" id="content-body"></article>
    `;

    els.detail.querySelector(".detail-title").textContent = title;
    const summaryText = els.detail.querySelector(".summary-text");
    if (summaryText) summaryText.textContent = clip.summary;
    const memoText = els.detail.querySelector(".memo-text");
    if (memoText) memoText.textContent = clip.memo;

    const body = els.detail.querySelector("#content-body");
    body.innerHTML = bodyMd ? marked.parse(bodyMd) : "<p style='color:var(--text-muted)'>本文がありません。</p>";

    // イベント
    els.detail.querySelector(".action-translate")?.addEventListener("click", onTranslate);
    els.detail.querySelector(".action-resummarize")?.addEventListener("click", onResummarize);
    els.detail.querySelectorAll(".tabs button").forEach(btn => {
      btn.addEventListener("click", () => {
        state.contentTab = btn.dataset.tab;
        renderDetail(state.currentClip);
      });
    });
  }

  // ---- アクション ----
  async function selectClip(id) {
    state.selectedId = id;
    window.location.hash = `#/clip/${id}`;
    // アクティブ表示
    els.list.querySelectorAll(".clip-item").forEach(el => {
      el.classList.toggle("active", el.dataset.id === id);
    });
    els.detail.innerHTML = `<div class="placeholder"><p>読み込み中…</p></div>`;
    try {
      const clip = await getClip(id);
      renderDetail(clip);
    } catch (e) {
      els.detail.innerHTML = `<div class="placeholder"><p style="color:var(--danger)">読み込み失敗: ${escapeHtml(e.message)}</p></div>`;
    }
  }

  async function refreshList() {
    els.listStatus.textContent = "読み込み中…";
    try {
      let data;
      if (state.searchQuery) {
        data = await searchClips(state.searchQuery);
      } else {
        data = await listClips();
      }
      renderList(data.clips || []);
      // category selectを更新
      if (data.available_categories) {
        updateCategoryOptions(data.available_categories);
      }
    } catch (e) {
      els.listStatus.textContent = `エラー: ${e.message}`;
    }
  }

  function updateCategoryOptions(cats) {
    const current = els.categoryFilter.value;
    els.categoryFilter.innerHTML = '<option value="">すべてのカテゴリ</option>';
    for (const c of cats) {
      const opt = document.createElement("option");
      opt.value = c;
      opt.textContent = c;
      els.categoryFilter.appendChild(opt);
    }
    els.categoryFilter.value = current;
  }

  async function onTranslate() {
    if (!state.currentClip) return;
    const btn = els.detail.querySelector(".action-translate");
    const original = btn.textContent;
    btn.disabled = true;
    btn.textContent = "翻訳中…";
    try {
      await translateClip(state.currentClip.id);
      const updated = await getClip(state.currentClip.id);
      state.contentTab = "ja";
      renderDetail(updated);
    } catch (e) {
      alert(`翻訳失敗: ${e.message}`);
      btn.disabled = false;
      btn.textContent = original;
    }
  }

  async function onResummarize() {
    if (!state.currentClip) return;
    const btn = els.detail.querySelector(".action-resummarize");
    const original = btn.textContent;
    btn.disabled = true;
    btn.textContent = "再要約中…";
    try {
      await resummarizeClip(state.currentClip.id);
      const updated = await getClip(state.currentClip.id);
      renderDetail(updated);
    } catch (e) {
      alert(`再要約失敗: ${e.message}`);
      btn.disabled = false;
      btn.textContent = original;
    }
  }

  async function onSubmitNewClip() {
    const url = els.newClipUrl.value.trim();
    if (!url) return;
    const memo = els.newClipMemo.value.trim() || undefined;
    const category = els.newClipCategory.value || undefined;
    els.newClipSubmit.disabled = true;
    els.newClipStatus.hidden = false;
    els.newClipStatus.className = "hint";
    els.newClipStatus.textContent = "クリップ中…";
    try {
      const { status, body } = await createClip({ url, memo, category });
      const clipId = body?.clip?.id;
      if (status === 202 && clipId) {
        els.newClipStatus.textContent = "クリップ受付。バックグラウンドで処理中…";
        closeModal(els.newClipModal);
        // 一覧更新してポーリング開始
        await refreshList();
        state.selectedId = clipId;
        await selectClip(clipId);
        startPolling(clipId);
      } else if (body.status === "already_exists") {
        els.newClipStatus.textContent = "既にクリップ済み";
        setTimeout(() => closeModal(els.newClipModal), 800);
        await refreshList();
      } else if (body.status === "clipped") {
        els.newClipStatus.textContent = "クリップ完了";
        setTimeout(() => closeModal(els.newClipModal), 600);
        await refreshList();
      } else {
        els.newClipStatus.className = "hint error";
        els.newClipStatus.textContent = body.message || "失敗";
      }
    } catch (e) {
      els.newClipStatus.className = "hint error";
      els.newClipStatus.textContent = `エラー: ${e.message}`;
    } finally {
      els.newClipSubmit.disabled = false;
    }
  }

  function startPolling(clipId) {
    if (state.pollTimer) clearInterval(state.pollTimer);
    let attempts = 0;
    state.pollTimer = setInterval(async () => {
      attempts++;
      if (attempts > 15) { // 最大30秒（2秒×15）
        clearInterval(state.pollTimer);
        state.pollTimer = null;
        return;
      }
      try {
        const clip = await getClip(clipId);
        if (clip && clip.processing_status === "ready") {
          clearInterval(state.pollTimer);
          state.pollTimer = null;
          await refreshList();
          if (state.selectedId === clipId) renderDetail(clip);
        } else if (clip && clip.processing_status === "failed") {
          clearInterval(state.pollTimer);
          state.pollTimer = null;
          await refreshList();
          if (state.selectedId === clipId) renderDetail(clip);
        }
      } catch (_) {
        /* ignore transient errors */
      }
    }, 2000);
  }

  // ---- モーダル ----
  function showApiKeyModal(errorMsg) {
    els.apiKeyInput.value = state.apiKey || "";
    els.apiKeyError.hidden = !errorMsg;
    els.apiKeyError.textContent = errorMsg || "";
    els.apiKeyError.className = errorMsg ? "hint error" : "hint";
    els.apiKeyModal.hidden = false;
    els.apiKeyInput.focus();
  }
  function hideApiKeyModal() { els.apiKeyModal.hidden = true; }

  function openModal(modal) {
    modal.hidden = false;
    const input = modal.querySelector("input:not([readonly])");
    if (input) input.focus();
  }
  function closeModal(modal) { modal.hidden = true; }

  // ---- ユーティリティ ----
  function extractDomain(url) {
    if (!url) return "";
    try { return new URL(url).hostname.replace(/^www\./, ""); } catch { return url; }
  }
  function formatDate(iso) {
    if (!iso) return "";
    try {
      const d = new Date(iso);
      if (isNaN(d)) return iso;
      const now = new Date();
      const diffMs = now - d;
      const diffHr = diffMs / (1000 * 60 * 60);
      if (diffHr < 24) return `${Math.floor(diffHr)}時間前`;
      if (diffHr < 24 * 30) return `${Math.floor(diffHr / 24)}日前`;
      return d.toLocaleDateString("ja-JP");
    } catch { return iso; }
  }
  function statusLabel(s) {
    return { pending: "処理中", failed: "失敗", ready: "" }[s] || s;
  }
  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }
  function escapeAttr(str) { return escapeHtml(str); }

  // ---- 初期化 ----
  function initCategoryOptions() {
    els.newClipCategory.innerHTML = "";
    for (const c of CATEGORIES) {
      const opt = document.createElement("option");
      opt.value = c;
      opt.textContent = c;
      els.newClipCategory.appendChild(opt);
    }
    els.newClipCategory.value = "other";
  }

  function bindEvents() {
    // APIキー
    els.apiKeySave.addEventListener("click", () => {
      const v = els.apiKeyInput.value.trim();
      if (!v) {
        els.apiKeyError.hidden = false;
        els.apiKeyError.className = "hint error";
        els.apiKeyError.textContent = "APIキーを入力してください。";
        return;
      }
      state.apiKey = v;
      localStorage.setItem(KEY_STORAGE, v);
      hideApiKeyModal();
      boot();
    });
    els.apiKeyInput.addEventListener("keydown", (e) => { if (e.key === "Enter") els.apiKeySave.click(); });

    // 検索 (300msデバウンス)
    let searchTimer;
    els.search.addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        state.searchQuery = els.search.value.trim();
        refreshList();
      }, 300);
    });

    // カテゴリフィルタ
    els.categoryFilter.addEventListener("change", () => {
      state.filterCategory = els.categoryFilter.value;
      refreshList();
    });

    // 更新ボタン
    els.refreshBtn.addEventListener("click", refreshList);

    // 新規クリップ
    els.newClipBtn.addEventListener("click", () => {
      els.newClipUrl.value = "";
      els.newClipMemo.value = "";
      els.newClipCategory.value = "other";
      els.newClipStatus.hidden = true;
      openModal(els.newClipModal);
    });
    els.newClipCancel.addEventListener("click", () => closeModal(els.newClipModal));
    els.newClipSubmit.addEventListener("click", onSubmitNewClip);

    // 設定
    els.settingsBtn.addEventListener("click", () => {
      els.settingsServer.value = API_BASE;
      els.settingsApiKey.value = "";
      openModal(els.settingsModal);
    });
    els.settingsClose.addEventListener("click", () => closeModal(els.settingsModal));
    els.settingsSave.addEventListener("click", () => {
      const v = els.settingsApiKey.value.trim();
      if (v) {
        state.apiKey = v;
        localStorage.setItem(KEY_STORAGE, v);
      }
      closeModal(els.settingsModal);
      refreshList();
    });

    // ハッシュルーティング（deep-link）
    window.addEventListener("hashchange", handleHashRoute);
  }

  function handleHashRoute() {
    const m = window.location.hash.match(/^#\/clip\/(.+)$/);
    if (m && m[1] !== state.selectedId) {
      selectClip(m[1]);
    }
  }

  async function boot() {
    if (!state.apiKey) {
      showApiKeyModal();
      return;
    }
    await refreshList();
    handleHashRoute();
  }

  // ---- 起動 ----
  initCategoryOptions();
  bindEvents();
  boot();
})();
