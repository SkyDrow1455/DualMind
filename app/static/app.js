(() => {
  const state = {
    config: null,
    monitors: [],
    entries: new Map(),
    pendingImages: [], // { id, mime_type, data, previewUrl }
    ws: null,
    contextSaveTimer: null,
    modelsLoaded: false,
  };

  // DOM elements
  const els = {
    statusDot: document.getElementById("statusDot"),
    statusLabel: document.getElementById("statusLabel"),
    monitorSelect: document.getElementById("monitorSelect"),
    previewMonitorBtn: document.getElementById("previewMonitorBtn"),
    autoModeToggle: document.getElementById("autoModeToggle"),
    autoRunBtn: document.getElementById("autoRunBtn"),
    labelManual: document.getElementById("labelManual"),
    labelAuto: document.getElementById("labelAuto"),
    clearBtn: document.getElementById("clearBtn"),
    settingsBtn: document.getElementById("settingsBtn"),
    contextInput: document.getElementById("contextInput"),
    contextSaved: document.getElementById("contextSaved"),
    apiBanner: document.getElementById("apiBanner"),
    openSettingsFromBanner: document.getElementById("openSettingsFromBanner"),
    feed: document.getElementById("feed"),
    emptyState: document.getElementById("emptyState"),
    attachmentStrip: document.getElementById("attachmentStrip"),
    analyzeScreenBtn: document.getElementById("analyzeScreenBtn"),
    stopBtn: document.getElementById("stopBtn"),
    includeScreenCheck: document.getElementById("includeScreenCheck"),
    fileInput: document.getElementById("fileInput"),
    attachBtn: document.getElementById("attachBtn"),
    promptInput: document.getElementById("promptInput"),
    sendBtn: document.getElementById("sendBtn"),
    dropOverlay: document.getElementById("dropOverlay"),
    // Settings modal
    settingsModal: document.getElementById("settingsModal"),
    closeSettingsBtn: document.getElementById("closeSettingsBtn"),
    apiKeyInput: document.getElementById("apiKeyInput"),
    toggleKeyVisBtn: document.getElementById("toggleKeyVisBtn"),
    validateKeyBtn: document.getElementById("validateKeyBtn"),
    keyStatusMsg: document.getElementById("keyStatusMsg"),
    modelSelect: document.getElementById("modelSelect"),
    debounceRange: document.getElementById("debounceRange"),
    debounceValue: document.getElementById("debounceValue"),
    periodicRange: document.getElementById("periodicRange"),
    periodicValue: document.getElementById("periodicValue"),
    sensitivitySelect: document.getElementById("sensitivitySelect"),
    webSearchCheck: document.getElementById("webSearchCheck"),
    ignoreTaskbarCheck: document.getElementById("ignoreTaskbarCheck"),
    saveSettingsBtn: document.getElementById("saveSettingsBtn"),
    // Image modal
    imageModal: document.getElementById("imageModal"),
    imageModalTitle: document.getElementById("imageModalTitle"),
    lightboxImg: document.getElementById("lightboxImg"),
    closeImageModalBtn: document.getElementById("closeImageModalBtn"),
  };

  // --- Markdown + KaTeX Rendering ---
  function escapeHtml(text) {
    return text
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function renderMarkdownWithMath(rawText) {
    if (!rawText) return "";

    // 1. Protect code blocks & inline code so $vars inside code are never treated as LaTeX
    const codeBlocks = [];
    const stashCode = (code) => {
      const idx = codeBlocks.length;
      codeBlocks.push(code);
      return `@@CODE_BLOCK_${idx}@@`;
    };

    let processed = rawText
      .replace(/```[\s\S]*?```/g, (m) => stashCode(m))
      .replace(/`[^`\n]+`/g, (m) => stashCode(m));

    // 2. Protect LaTeX math expressions before Markdown parsing
    const mathBlocks = [];
    const stashMath = (tex, displayMode) => {
      const idx = mathBlocks.length;
      mathBlocks.push({ tex, displayMode });
      return `@@MATH_BLOCK_${idx}@@`;
    };

    processed = processed
      // Display math: $$...$$ and \[...\]
      .replace(/\$\$([\s\S]+?)\$\$/g, (_, tex) => stashMath(tex.trim(), true))
      .replace(/\\\[([\s\S]+?)\\\]/g, (_, tex) => stashMath(tex.trim(), true))
      // Inline math: \(...\)
      .replace(/\\\(([\s\S]+?)\\\)/g, (_, tex) => stashMath(tex.trim(), false))
      // Inline math: $...$ (Pandoc/KaTeX rule: no space right after opening $ or before closing $)
      .replace(/(^|[^\w\\$])\$(?=\S)([^$\n]+?)(?<=\S)\$(?!\d)/g, (m, pre, tex) => {
        return pre + stashMath(tex.trim(), false);
      });

    // 3. Restore code blocks so marked formats them normally
    processed = processed.replace(
      /@@CODE_BLOCK_(\d+)@@/g,
      (_, idxStr) => codeBlocks[Number(idxStr)] || ""
    );

    let html;
    if (window.marked) {
      html = window.marked.parse(processed, { breaks: true, gfm: true });
    } else {
      html = `<p>${escapeHtml(processed).replace(/\n/g, "<br>")}</p>`;
    }

    // 4. Restore math blocks via KaTeX (clean fallback removes {,} if offline)
    html = html.replace(/@@MATH_BLOCK_(\d+)@@/g, (_, idxStr) => {
      const item = mathBlocks[Number(idxStr)];
      if (!item) return "";
      if (window.katex) {
        try {
          return window.katex.renderToString(item.tex, {
            displayMode: item.displayMode,
            throwOnError: false,
          });
        } catch {}
      }
      const cleanFallback = item.tex.replace(/\{,\}/g, ",");
      return `<code>${escapeHtml(cleanFallback)}</code>`;
    });

    return html;
  }

  function highlightCodeBlocks(container) {
    if (!window.hljs) return;
    container.querySelectorAll("pre code").forEach((block) => {
      if (!block.dataset.highlighted) {
        window.hljs.highlightElement(block);
      }
    });
  }

  // --- API Helper ---
  async function api(path, options = {}) {
    const resp = await fetch(path, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    if (!resp.ok) {
      let msg = `Error ${resp.status}`;
      try {
        const err = await resp.json();
        msg = err.detail || msg;
      } catch {}
      throw new Error(msg);
    }
    return resp.json();
  }

  // --- UI Sync ---
  function applyStatus(status) {
    if (!status) return;
    els.statusLabel.textContent = status.label || "";
    els.statusDot.className = "brand-dot " + (status.phase || "idle");
    const analyzing = status.phase === "analyzing";
    els.stopBtn.classList.toggle("hidden", !analyzing);
  }

  function applyConfig(cfg) {
    if (!cfg) return;
    state.config = cfg;

    els.autoModeToggle.checked = !!cfg.auto_mode;
    els.labelAuto.classList.toggle("active", !!cfg.auto_mode);
    els.labelManual.classList.toggle("active", !cfg.auto_mode);

    // Show Start / Stop monitoring button whenever Auto mode is selected
    els.autoRunBtn.classList.toggle("hidden", !cfg.auto_mode);
    const paused = !!cfg.auto_paused;
    els.autoRunBtn.classList.toggle("paused", paused);
    els.autoRunBtn.textContent = paused
      ? "▶ Iniciar monitoreo"
      : "⏸ Detener monitoreo";

    if (document.activeElement !== els.contextInput) {
      els.contextInput.value = cfg.context || "";
    }

    if (els.monitorSelect.options.length > 0) {
      els.monitorSelect.value = String(cfg.monitor_index || 1);
    }

    els.debounceRange.value = String(cfg.debounce_seconds || 3.5);
    els.debounceValue.textContent = `${Number(cfg.debounce_seconds || 3.5).toFixed(1)} s`;
    const periodicVal = Number(cfg.periodic_check_seconds ?? 10);
    els.periodicRange.value = String(periodicVal);
    els.periodicValue.textContent = periodicVal <= 0 ? "Desactivada" : `${periodicVal} s`;
    els.sensitivitySelect.value = cfg.sensitivity || "medium";
    els.webSearchCheck.checked = cfg.web_search !== false;
    els.ignoreTaskbarCheck.checked = cfg.ignore_taskbar !== false;

    els.apiBanner.classList.toggle("hidden", !!cfg.has_api_key);
    if (cfg.has_api_key && !els.apiKeyInput.value) {
      els.apiKeyInput.placeholder = `Guardada (${cfg.api_key_masked}) · pega una nueva para cambiarla`;
    }

    if (cfg.model && !state.modelsLoaded) {
      els.modelSelect.innerHTML = `<option value="${cfg.model}">${cfg.model}</option>`;
      els.modelSelect.value = cfg.model;
    }
  }

  function populateMonitors(monitors) {
    state.monitors = monitors || [];
    els.monitorSelect.innerHTML = "";
    for (const mon of state.monitors) {
      const opt = document.createElement("option");
      opt.value = String(mon.index);
      opt.textContent = mon.name;
      els.monitorSelect.appendChild(opt);
    }
    if (state.config) {
      els.monitorSelect.value = String(state.config.monitor_index || 1);
    }
  }

  function sourceMeta(source) {
    switch (source) {
      case "auto":
        return { text: "Automático", cls: "auto" };
      case "manual_upload":
        return { text: "Imagen adjunta", cls: "upload" };
      case "manual_chat":
        return { text: "Consulta", cls: "" };
      default:
        return { text: "Monitor", cls: "" };
    }
  }

  function renderEntryCard(entry) {
    els.emptyState.classList.add("hidden");
    let card = document.getElementById(`entry-${entry.id}`);
    if (!card) {
      card = document.createElement("article");
      card.className = "entry-card";
      card.id = `entry-${entry.id}`;

      const badge = sourceMeta(entry.source);
      const thumbsHtml = (entry.thumbnails || [])
        .map(
          (src, idx) =>
            `<img class="entry-thumb" src="${src}" data-full="${src}" alt="Captura ${idx + 1}" title="Clic para ampliar" />`
        )
        .join("");

      const promptHtml = entry.prompt
        ? `<div class="entry-prompt">${escapeHtml(entry.prompt)}</div>`
        : "";

      card.innerHTML = `
        <div class="entry-meta">
          <div class="entry-meta-left">
            <span class="source-badge ${badge.cls}">${badge.text}</span>
            <span>${entry.timestamp || ""}</span>
            <span>· ${escapeHtml(entry.model || "")}</span>
          </div>
          <button class="copy-btn" type="button">Copiar</button>
        </div>
        ${thumbsHtml ? `<div class="entry-thumbs">${thumbsHtml}</div>` : ""}
        ${promptHtml}
        <div class="entry-body"></div>
        <div class="entry-sources hidden"></div>
        <div class="entry-error hidden"></div>
      `;

      // Click thumbnail to zoom
      card.querySelectorAll(".entry-thumb").forEach((img) => {
        img.addEventListener("click", () => openLightbox("Captura analizada", img.src));
      });

      // Copy button
      const copyBtn = card.querySelector(".copy-btn");
      copyBtn.addEventListener("click", async () => {
        const current = state.entries.get(entry.id);
        if (!current || !current.text) return;
        try {
          await navigator.clipboard.writeText(current.text);
          copyBtn.textContent = "Copiado ✓";
          setTimeout(() => (copyBtn.textContent = "Copiar"), 1500);
        } catch {}
      });

      els.feed.appendChild(card);
    }

    const bodyEl = card.querySelector(".entry-body");
    const sourcesEl = card.querySelector(".entry-sources");
    const errEl = card.querySelector(".entry-error");

    if (entry.error) {
      errEl.textContent = entry.error;
      errEl.classList.remove("hidden");
    } else {
      errEl.classList.add("hidden");
    }

    if (entry.text) {
      bodyEl.innerHTML =
        renderMarkdownWithMath(entry.text) +
        (entry.done ? "" : '<span class="streaming-cursor"></span>');
      if (entry.done) {
        highlightCodeBlocks(bodyEl);
      }
    } else if (!entry.done) {
      bodyEl.innerHTML = '<span class="streaming-cursor"></span>';
    }

    if (entry.sources && entry.sources.length > 0) {
      const linksHtml = entry.sources
        .map(
          (s) =>
            `<a class="source-link" href="${escapeHtml(s.uri)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(s.title)}">🌐 ${escapeHtml(s.title)}</a>`
        )
        .join("");
      sourcesEl.innerHTML = `<span>Fuentes:</span>${linksHtml}`;
      sourcesEl.classList.remove("hidden");
    } else {
      sourcesEl.classList.add("hidden");
    }

    // Auto-scroll smoothly if user is near bottom
    const nearBottom =
      els.feed.scrollHeight - els.feed.scrollTop - els.feed.clientHeight < 140;
    if (nearBottom || !entry.done) {
      els.feed.scrollTop = els.feed.scrollHeight;
    }
  }

  function renderAllEntries(entriesList) {
    state.entries.clear();
    els.feed.querySelectorAll(".entry-card").forEach((n) => n.remove());
    if (!entriesList || entriesList.length === 0) {
      els.emptyState.classList.remove("hidden");
      return;
    }
    for (const e of entriesList) {
      state.entries.set(e.id, e);
      renderEntryCard(e);
    }
    els.feed.scrollTop = els.feed.scrollHeight;
  }

  // --- WebSocket Live Connection ---
  function connectWebSocket() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws`);
    state.ws = ws;

    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      switch (msg.type) {
        case "init":
          applyConfig(msg.config);
          applyStatus(msg.status);
          renderAllEntries(msg.entries);
          break;
        case "status":
          applyStatus(msg.status);
          break;
        case "config":
          applyConfig(msg.config);
          break;
        case "analysis_start":
          state.entries.set(msg.entry.id, msg.entry);
          renderEntryCard(msg.entry);
          break;
        case "analysis_chunk": {
          const entry = state.entries.get(msg.id);
          if (entry) {
            entry.text = (entry.text || "") + msg.delta;
            renderEntryCard(entry);
          }
          break;
        }
        case "analysis_done": {
          const entry = state.entries.get(msg.id);
          if (entry) {
            entry.text = msg.text ?? entry.text;
            if (msg.sources) entry.sources = msg.sources;
            entry.done = true;
            renderEntryCard(entry);
          }
          break;
        }
        case "analysis_error": {
          const entry = state.entries.get(msg.id);
          if (entry) {
            entry.error = msg.error;
            entry.done = true;
            renderEntryCard(entry);
          }
          break;
        }
        case "history_cleared":
          renderAllEntries([]);
          break;
      }
    };

    ws.onclose = () => {
      setTimeout(connectWebSocket, 1500);
    };
  }

  // --- Manual Attachments (File picker, Ctrl+V paste, Drag & Drop) ---
  function addImageFile(file) {
    if (!file || !file.type.startsWith("image/")) return;
    const reader = new FileReader();
    reader.onload = () => {
      const dataUrl = String(reader.result || "");
      const base64 = dataUrl.split(",", 1)[0] ? dataUrl.split(",")[1] : dataUrl;
      state.pendingImages.push({
        id: Math.random().toString(36).slice(2, 9),
        mime_type: file.type || "image/png",
        data: base64,
        previewUrl: dataUrl,
      });
      // When user manually attaches an image, uncheck "Incluir monitor" by default
      // so they can send just that image (they can always re-check it).
      els.includeScreenCheck.checked = false;
      renderAttachments();
    };
    reader.readAsDataURL(file);
  }

  function renderAttachments() {
    els.attachmentStrip.innerHTML = "";
    if (state.pendingImages.length === 0) {
      els.attachmentStrip.classList.add("hidden");
      return;
    }
    els.attachmentStrip.classList.remove("hidden");
    for (const img of state.pendingImages) {
      const chip = document.createElement("div");
      chip.className = "attach-chip";
      chip.innerHTML = `
        <img src="${img.previewUrl}" alt="Adjunto" />
        <button class="attach-remove" type="button" title="Quitar">×</button>
      `;
      chip.querySelector(".attach-remove").addEventListener("click", () => {
        state.pendingImages = state.pendingImages.filter((x) => x.id !== img.id);
        if (state.pendingImages.length === 0) {
          els.includeScreenCheck.checked = true;
        }
        renderAttachments();
      });
      els.attachmentStrip.appendChild(chip);
    }
  }

  // --- Actions ---
  async function sendManualAnalysis({ forceScreen = false } = {}) {
    if (!state.config?.has_api_key) {
      openSettings();
      return;
    }
    const prompt = els.promptInput.value.trim();
    const images = state.pendingImages.map(({ mime_type, data }) => ({
      mime_type,
      data,
    }));
    const include_screen = forceScreen ? true : els.includeScreenCheck.checked;

    if (!include_screen && images.length === 0 && !prompt) {
      return;
    }

    try {
      await api("/api/analyze", {
        method: "POST",
        body: JSON.stringify({ include_screen, prompt, images }),
      });
      if (!forceScreen) {
        els.promptInput.value = "";
        state.pendingImages = [];
        els.includeScreenCheck.checked = true;
        renderAttachments();
      }
    } catch (err) {
      alert(err.message);
    }
  }

  async function loadModelsFromApi(overrideKey = null) {
    els.keyStatusMsg.textContent = "Consultando modelos…";
    els.keyStatusMsg.className = "inline-status";
    try {
      const res = await api("/api/models", {
        method: "POST",
        body: JSON.stringify({ api_key: overrideKey }),
      });
      state.modelsLoaded = true;
      els.modelSelect.innerHTML = "";
      for (const m of res.models) {
        const opt = document.createElement("option");
        opt.value = m.id;
        opt.textContent = `${m.display_name} (${m.id})`;
        els.modelSelect.appendChild(opt);
      }
      if (res.selected_model) {
        els.modelSelect.value = res.selected_model;
      }
      if (res.config) {
        applyConfig(res.config);
      }
      els.keyStatusMsg.textContent = `✓ ${res.models.length} modelos cargados`;
      els.keyStatusMsg.className = "inline-status ok";
    } catch (err) {
      els.keyStatusMsg.textContent = err.message;
      els.keyStatusMsg.className = "inline-status err";
    }
  }

  function openSettings() {
    els.settingsModal.classList.remove("hidden");
    els.keyStatusMsg.textContent = "";
    if (state.config?.has_api_key && !state.modelsLoaded) {
      loadModelsFromApi(null);
    }
  }

  function closeSettings() {
    els.settingsModal.classList.add("hidden");
  }

  function openLightbox(title, src) {
    els.imageModalTitle.textContent = title;
    els.lightboxImg.src = src;
    els.imageModal.classList.remove("hidden");
  }

  // --- Event Listeners ---
  els.autoModeToggle.addEventListener("change", async () => {
    const enabled = els.autoModeToggle.checked;
    if (enabled && !state.config?.has_api_key) {
      els.autoModeToggle.checked = false;
      openSettings();
      return;
    }
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({ auto_mode: enabled }),
    });
  });

  els.autoRunBtn.addEventListener("click", async () => {
    const nextPaused = !state.config?.auto_paused;
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({ auto_paused: nextPaused }),
    });
  });

  els.monitorSelect.addEventListener("change", async () => {
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({ monitor_index: Number(els.monitorSelect.value) }),
    });
  });

  els.previewMonitorBtn.addEventListener("click", () => {
    const idx = Number(els.monitorSelect.value || 1);
    openLightbox(
      `Vista previa · Monitor ${idx}`,
      `/api/monitors/${idx}/preview?t=${Date.now()}`
    );
  });

  // Auto-save context with gentle debounce
  function scheduleContextSave() {
    els.contextSaved.textContent = "Guardando…";
    clearTimeout(state.contextSaveTimer);
    state.contextSaveTimer = setTimeout(async () => {
      try {
        await api("/api/config", {
          method: "POST",
          body: JSON.stringify({ context: els.contextInput.value }),
        });
        els.contextSaved.textContent = "Guardado ✓";
        setTimeout(() => {
          if (els.contextSaved.textContent === "Guardado ✓") {
            els.contextSaved.textContent = "";
          }
        }, 1800);
      } catch {
        els.contextSaved.textContent = "Error al guardar";
      }
    }, 500);
  }

  els.contextInput.addEventListener("input", scheduleContextSave);

  document.querySelectorAll(".preset-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      els.contextInput.value = chip.dataset.preset || "";
      scheduleContextSave();
    });
  });

  els.analyzeScreenBtn.addEventListener("click", () =>
    sendManualAnalysis({ forceScreen: true })
  );

  els.sendBtn.addEventListener("click", () =>
    sendManualAnalysis({ forceScreen: false })
  );

  els.stopBtn.addEventListener("click", async () => {
    await api("/api/cancel", { method: "POST" });
  });

  els.clearBtn.addEventListener("click", async () => {
    await api("/api/history/clear", { method: "POST" });
  });

  els.promptInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendManualAnalysis({ forceScreen: false });
    }
  });

  // Attach image button
  els.attachBtn.addEventListener("click", () => els.fileInput.click());
  els.fileInput.addEventListener("change", () => {
    for (const file of els.fileInput.files) {
      addImageFile(file);
    }
    els.fileInput.value = "";
  });

  // Paste image with Ctrl+V anywhere
  window.addEventListener("paste", (e) => {
    const items = e.clipboardData?.items;
    if (!items) return;
    for (const item of items) {
      if (item.type && item.type.startsWith("image/")) {
        const file = item.getAsFile();
        if (file) {
          addImageFile(file);
        }
      }
    }
  });

  // Drag & Drop images anywhere on window
  let dragDepth = 0;
  window.addEventListener("dragenter", (e) => {
    e.preventDefault();
    dragDepth++;
    els.dropOverlay.classList.remove("hidden");
  });
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) els.dropOverlay.classList.add("hidden");
  });
  window.addEventListener("drop", (e) => {
    e.preventDefault();
    dragDepth = 0;
    els.dropOverlay.classList.add("hidden");
    const files = e.dataTransfer?.files || [];
    for (const file of files) {
      addImageFile(file);
    }
  });

  // Settings Modal controls
  els.settingsBtn.addEventListener("click", openSettings);
  els.openSettingsFromBanner.addEventListener("click", openSettings);
  els.closeSettingsBtn.addEventListener("click", closeSettings);
  els.settingsModal.addEventListener("click", (e) => {
    if (e.target === els.settingsModal) closeSettings();
  });

  els.toggleKeyVisBtn.addEventListener("click", () => {
    const isPass = els.apiKeyInput.type === "password";
    els.apiKeyInput.type = isPass ? "text" : "password";
    els.toggleKeyVisBtn.textContent = isPass ? "Ocultar" : "Ver";
  });

  els.validateKeyBtn.addEventListener("click", () => {
    const typed = els.apiKeyInput.value.trim();
    loadModelsFromApi(typed || null);
  });

  els.debounceRange.addEventListener("input", () => {
    els.debounceValue.textContent = `${Number(els.debounceRange.value).toFixed(1)} s`;
  });

  els.periodicRange.addEventListener("input", () => {
    const v = Number(els.periodicRange.value);
    els.periodicValue.textContent = v <= 0 ? "Desactivada" : `${v} s`;
  });

  els.saveSettingsBtn.addEventListener("click", async () => {
    const payload = {
      debounce_seconds: Number(els.debounceRange.value),
      periodic_check_seconds: Number(els.periodicRange.value),
      sensitivity: els.sensitivitySelect.value,
      web_search: els.webSearchCheck.checked,
      ignore_taskbar: els.ignoreTaskbarCheck.checked,
    };
    const typedKey = els.apiKeyInput.value.trim();
    if (typedKey) {
      payload.api_key = typedKey;
    }
    if (els.modelSelect.value) {
      payload.model = els.modelSelect.value;
    }
    try {
      await api("/api/config", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      els.apiKeyInput.value = "";
      closeSettings();
    } catch (err) {
      alert(err.message);
    }
  });

  const checkUpdateBtn = document.getElementById("checkUpdateBtn");
  if (checkUpdateBtn) {
    checkUpdateBtn.addEventListener("click", async () => {
      checkUpdateBtn.disabled = true;
      checkUpdateBtn.textContent = "Buscando…";
      try {
        const res = await api("/api/update/check");
        if (res.update_available) {
          checkUpdateBtn.textContent = `Nueva v${res.latest_version} disponible`;
          if (
            confirm(
              `Hay una nueva versión disponible: DualMind v${res.latest_version} (actual: v${res.current_version}).\n\nReinicia DualMind para actualizar automáticamente, o pulsa Aceptar para abrir la página del Release.`
            )
          ) {
            window.open(res.html_url, "_blank");
          }
        } else {
          checkUpdateBtn.textContent = "Al día ✓";
          setTimeout(() => {
            checkUpdateBtn.textContent = "Buscar actualizaciones";
          }, 2500);
        }
      } catch {
        checkUpdateBtn.textContent = "Error al verificar";
        setTimeout(() => {
          checkUpdateBtn.textContent = "Buscar actualizaciones";
        }, 2500);
      } finally {
        checkUpdateBtn.disabled = false;
      }
    });
  }

  // Lightbox Modal
  els.closeImageModalBtn.addEventListener("click", () =>
    els.imageModal.classList.add("hidden")
  );
  els.imageModal.addEventListener("click", (e) => {
    if (e.target === els.imageModal) els.imageModal.classList.add("hidden");
  });

  // Keyboard shortcut: Ctrl+Shift+Enter -> Analyze Monitor Now
  window.addEventListener("keydown", (e) => {
    if (e.ctrlKey && e.shiftKey && e.key === "Enter") {
      e.preventDefault();
      sendManualAnalysis({ forceScreen: true });
    }
  });

  // --- Bootstrap ---
  async function init() {
    try {
      const data = await api("/api/state");
      if (data.version) {
        const vb = document.getElementById("appVersionBadge");
        if (vb) vb.textContent = `DualMind v${data.version}`;
      }
      populateMonitors(data.monitors);
      applyConfig(data.config);
      applyStatus(data.status);
      renderAllEntries(data.entries);
    } catch (err) {
      els.statusLabel.textContent = "Error al iniciar: " + err.message;
    }
    connectWebSocket();
  }

  init();
})();
