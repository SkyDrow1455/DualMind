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
    quotaPill: document.getElementById("quotaPill"),
    quotaDot: document.getElementById("quotaDot"),
    quotaLabel: document.getElementById("quotaLabel"),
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
    tabGeneralBtn: document.getElementById("tabGeneralBtn"),
    tabProvidersBtn: document.getElementById("tabProvidersBtn"),
    tabGeneralPanel: document.getElementById("tabGeneralPanel"),
    tabProvidersPanel: document.getElementById("tabProvidersPanel"),
    quotaList: document.getElementById("quotaList"),
    resetQuotaBtn: document.getElementById("resetQuotaBtn"),
    autoFailoverCheck: document.getElementById("autoFailoverCheck"),
    rotateGeminiCheck: document.getElementById("rotateGeminiCheck"),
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
    // Chart modal
    chartModal: document.getElementById("chartModal"),
    chartModalTitle: document.getElementById("chartModalTitle"),
    chartModalBody: document.getElementById("chartModalBody"),
    closeChartModalBtn: document.getElementById("closeChartModalBtn"),
  };

  // Initialize Mermaid in dark theme matching DualMind
  if (window.mermaid) {
    window.mermaid.initialize({
      startOnLoad: false,
      theme: "dark",
      securityLevel: "strict",
      themeVariables: {
        primaryColor: "#1f2940",
        primaryTextColor: "#e8ecf5",
        primaryBorderColor: "#5b8cff",
        lineColor: "#7c95c9",
        secondaryColor: "#172030",
        tertiaryColor: "#111827",
        background: "#0c0f17",
        mainBkg: "#171d2c",
        nodeBorder: "#5b8cff",
      },
    });
  }

  const CHART_PALETTE = [
    "#5b8cff",
    "#34d399",
    "#fbbf24",
    "#f472b6",
    "#a78bfa",
    "#38bdf8",
    "#fb923c",
  ];

  // Safe math expression evaluator for function plots (no arbitrary JS allowed)
  function compileMathExpr(rawExpr) {
    let expr = String(rawExpr || "")
      .trim()
      .replace(/−/g, "-")
      .replace(/×/g, "*")
      .replace(/÷/g, "/")
      .replace(/\^/g, "**");

    // Strip leading "y =" or "f(x) =" if model included it
    expr = expr.replace(/^[a-zA-Z]\s*(\(\s*x\s*\))?\s*=\s*/, "");

    // Allow only digits, operators, parentheses, spaces, commas, decimal points, and letters
    if (!expr || /[^0-9a-zA-Z_+\-*/().,\s]/.test(expr)) {
      throw new Error("Expresión matemática no válida");
    }

    // Handle implicit multiplication: 2x -> 2*x, 2(x+1) -> 2*(x+1), )( -> )*(, x( -> x*(
    expr = expr
      .replace(/(\d)([a-zA-Z(])/g, "$1*$2")
      .replace(/\)(\d|[a-zA-Z(])/g, ")*$1")
      .replace(/\b(x|pi|e)\(/gi, "$1*(");

    const allowedIds = new Set([
      "x", "pi", "e",
      "sin", "cos", "tan", "asin", "acos", "atan",
      "sinh", "cosh", "tanh", "sqrt", "cbrt", "abs",
      "ln", "log", "log10", "log2", "exp",
      "floor", "ceil", "round", "sign", "pow", "min", "max",
    ]);

    const foundIds = expr.match(/[a-zA-Z_]\w*/g) || [];
    for (const id of foundIds) {
      if (!allowedIds.has(id.toLowerCase())) {
        throw new Error(`Identificador no permitido: ${id}`);
      }
    }

    // Map math identifiers to Math.*
    const jsExpr = expr.replace(/[a-zA-Z_]\w*/g, (token) => {
      const low = token.toLowerCase();
      if (low === "x") return "x";
      if (low === "pi") return "Math.PI";
      if (low === "e") return "Math.E";
      if (low === "ln") return "Math.log";
      if (low === "log") return "Math.log10";
      return `Math.${low}`;
    });

    const fn = new Function("x", `"use strict"; return (${jsExpr});`);
    return (x) => {
      try {
        const y = fn(x);
        return typeof y === "number" && Number.isFinite(y) ? y : null;
      } catch {
        return null;
      }
    };
  }

  function buildPlotlySpec(spec) {
    const baseLayout = {
      paper_bgcolor: "rgba(0,0,0,0)",
      plot_bgcolor: "#0c0f17",
      font: { color: "#d5def0", family: "Segoe UI, system-ui, sans-serif", size: 12 },
      margin: { t: 22, r: 22, b: 46, l: 54 },
      xaxis: {
        title: spec.xLabel || "",
        gridcolor: "#1e2536",
        zerolinecolor: "#3c4a6b",
        zerolinewidth: 1.5,
      },
      yaxis: {
        title: spec.yLabel || "",
        gridcolor: "#1e2536",
        zerolinecolor: "#3c4a6b",
        zerolinewidth: 1.5,
      },
      legend: {
        orientation: "h",
        y: -0.22,
        x: 0.5,
        xanchor: "center",
        font: { size: 11.5 },
      },
      hoverlabel: {
        bgcolor: "#171c28",
        bordercolor: "#5b8cff",
        font: { color: "#eef3ff", size: 12 },
      },
    };

    // Pass-through if raw Plotly { data, layout } provided
    if (Array.isArray(spec.data)) {
      return {
        data: spec.data,
        layout: { ...baseLayout, ...(spec.layout || {}) },
      };
    }

    // Mode A: Mathematical Function Plot
    if (spec.mode === "function" || Array.isArray(spec.functions)) {
      const range = Array.isArray(spec.xRange) && spec.xRange.length === 2
        ? [Number(spec.xRange[0]), Number(spec.xRange[1])]
        : [-6, 6];
      const xMin = Number.isFinite(range[0]) ? range[0] : -6;
      const xMax = Number.isFinite(range[1]) && range[1] > xMin ? range[1] : xMin + 12;
      const samples = 320;
      const step = (xMax - xMin) / samples;
      const traces = [];
      const fns = Array.isArray(spec.functions) ? spec.functions : [];

      fns.forEach((fItem, idx) => {
        const evalFn = compileMathExpr(fItem.expr || fItem.formula || "");
        const color = fItem.color || CHART_PALETTE[idx % CHART_PALETTE.length];
        const xs = [];
        const ys = [];
        let prevY = null;
        for (let i = 0; i <= samples; i++) {
          const x = xMin + i * step;
          let y = evalFn(x);
          // Break curve cleanly across vertical asymptotes (e.g., 1/x or tan(x))
          if (y !== null && Math.abs(y) > 1e4) y = null;
          if (prevY !== null && y !== null && Math.abs(y - prevY) > 50 && Math.sign(y) !== Math.sign(prevY)) {
            xs.push(x);
            ys.push(null);
          }
          xs.push(Number(x.toFixed(4)));
          ys.push(y !== null ? Number(y.toFixed(5)) : null);
          prevY = y;
        }

        // Optional shaded integral region [a, b]
        if (Array.isArray(fItem.shadeRange) && fItem.shadeRange.length === 2) {
          const a = Math.max(xMin, Number(fItem.shadeRange[0]));
          const b = Math.min(xMax, Number(fItem.shadeRange[1]));
          if (b > a) {
            const sxs = [];
            const sys = [];
            const sSamples = 120;
            for (let i = 0; i <= sSamples; i++) {
              const x = a + (i * (b - a)) / sSamples;
              const y = evalFn(x);
              sxs.push(Number(x.toFixed(4)));
              sys.push(y !== null && Math.abs(y) <= 1e4 ? Number(y.toFixed(5)) : null);
            }
            traces.push({
              x: sxs,
              y: sys,
              type: "scatter",
              mode: "lines",
              line: { width: 0 },
              fill: "tozeroy",
              fillcolor: "rgba(91, 140, 255, 0.22)",
              name: `Área [${a}, ${b}]`,
              hoverinfo: "skip",
            });
          }
        }

        traces.push({
          x: xs,
          y: ys,
          type: "scatter",
          mode: "lines",
          name: fItem.label || fItem.expr,
          line: { color, width: 2.6 },
          fill: fItem.fill ? "tozeroy" : "none",
        });
      });

      // Highlighted points (roots, vertices, intersections)
      if (Array.isArray(spec.points) && spec.points.length > 0) {
        traces.push({
          x: spec.points.map((p) => Number(p.x)),
          y: spec.points.map((p) => Number(p.y)),
          text: spec.points.map((p) => p.label || `(${p.x}, ${p.y})`),
          type: "scatter",
          mode: "markers+text",
          textposition: "top center",
          textfont: { color: "#fde68a", size: 11 },
          marker: { color: "#fbbf24", size: 8, line: { color: "#0c0f17", width: 1.5 } },
          name: "Puntos clave",
        });
      }

      if (Array.isArray(spec.yRange) && spec.yRange.length === 2) {
        baseLayout.yaxis.range = [Number(spec.yRange[0]), Number(spec.yRange[1])];
      }
      baseLayout.hovermode = "closest";
      return { data: traces, layout: baseLayout };
    }

    // Mode B: Standard Data Charts (bar, line, area, scatter, pie)
    const chartType = String(spec.type || "line").toLowerCase();
    const labels = Array.isArray(spec.labels) ? spec.labels : [];
    const series = Array.isArray(spec.series) ? spec.series : [];

    if (chartType === "pie") {
      const first = series[0] || { values: spec.values || [] };
      return {
        data: [
          {
            type: "pie",
            labels,
            values: first.values || [],
            hole: 0.35,
            marker: { colors: CHART_PALETTE },
            textinfo: "label+percent",
            textfont: { color: "#f1f5f9", size: 11.5 },
          },
        ],
        layout: {
          ...baseLayout,
          margin: { t: 18, r: 18, b: 28, l: 18 },
          showlegend: true,
        },
      };
    }

    const traces = series.map((s, idx) => {
      const color = s.color || CHART_PALETTE[idx % CHART_PALETTE.length];
      if (chartType === "bar") {
        return {
          type: "bar",
          name: s.name || `Serie ${idx + 1}`,
          x: s.x || labels,
          y: s.values || s.y || [],
          marker: { color, opacity: 0.9 },
        };
      }
      if (chartType === "scatter") {
        return {
          type: "scatter",
          mode: "markers",
          name: s.name || `Serie ${idx + 1}`,
          x: s.x || labels,
          y: s.values || s.y || [],
          marker: { color, size: 8 },
        };
      }
      return {
        type: "scatter",
        mode: "lines+markers",
        name: s.name || `Serie ${idx + 1}`,
        x: s.x || labels,
        y: s.values || s.y || [],
        line: { color, width: 2.5 },
        marker: { color, size: 6 },
        fill: chartType === "area" ? "tozeroy" : "none",
      };
    });

    baseLayout.barmode = spec.stacked ? "stack" : "group";
    baseLayout.hovermode = chartType === "scatter" ? "closest" : "x unified";
    return { data: traces, layout: baseLayout };
  }

  let visualSeq = 0;
  async function hydrateVisuals(container) {
    // 1. Render Plotly interactive charts
    const chartNodes = container.querySelectorAll(".dm-chart-placeholder:not([data-rendered])");
    for (const node of chartNodes) {
      node.dataset.rendered = "1";
      const rawJson = decodeURIComponent(node.dataset.payload || "");
      try {
        const spec = JSON.parse(rawJson);
        const { data, layout } = buildPlotlySpec(spec);
        const title = spec.title || (spec.mode === "function" ? "Gráfica de función" : "Gráfica interactiva");
        const hostId = `plotly-${++visualSeq}`;

        node.innerHTML = `
          <div class="visual-card">
            <div class="visual-header">
              <span>📊 ${escapeHtml(title)}</span>
              <div class="visual-actions">
                <button class="visual-btn btn-zoom-chart" type="button">Ampliar</button>
                <button class="visual-btn btn-png-chart" type="button">PNG</button>
              </div>
            </div>
            <div id="${hostId}" class="plotly-host"></div>
          </div>
        `;

        const host = node.querySelector(`#${hostId}`);
        if (window.Plotly && host) {
          const plotConfig = {
            responsive: true,
            displaylogo: false,
            modeBarButtonsToRemove: ["lasso2d", "select2d", "autoScale2d"],
          };
          await window.Plotly.newPlot(host, data, layout, plotConfig);

          node.querySelector(".btn-png-chart").addEventListener("click", () => {
            window.Plotly.downloadImage(host, {
              format: "png",
              width: 1200,
              height: 700,
              filename: title.replace(/[^\w\-]+/g, "_").slice(0, 40) || "dualmind_grafica",
            });
          });

          node.querySelector(".btn-zoom-chart").addEventListener("click", async () => {
            els.chartModalTitle.textContent = title;
            els.chartModalBody.innerHTML = `<div class="plotly-modal-host"></div>`;
            els.chartModal.classList.remove("hidden");
            const modalHost = els.chartModalBody.querySelector(".plotly-modal-host");
            await window.Plotly.newPlot(
              modalHost,
              data,
              { ...layout, margin: { t: 28, r: 30, b: 54, l: 60 } },
              plotConfig
            );
          });
        } else {
          host.innerHTML = `<pre><code>${escapeHtml(rawJson)}</code></pre>`;
        }
      } catch (err) {
        node.innerHTML = `<pre><code>${escapeHtml(rawJson)}</code></pre>`;
      }
    }

    // 2. Render Mermaid diagrams
    const mermaidNodes = container.querySelectorAll(".dm-mermaid-placeholder:not([data-rendered])");
    for (const node of mermaidNodes) {
      node.dataset.rendered = "1";
      const code = decodeURIComponent(node.dataset.payload || "");
      const mId = `mermaid-svg-${++visualSeq}`;
      try {
        if (!window.mermaid) throw new Error("Mermaid no disponible");
        const { svg } = await window.mermaid.render(mId, code);
        node.innerHTML = `
          <div class="visual-card">
            <div class="visual-header">
              <span>🔀 Diagrama</span>
              <div class="visual-actions">
                <button class="visual-btn btn-zoom-mermaid" type="button">Ampliar</button>
              </div>
            </div>
            <div class="mermaid-host">${svg}</div>
          </div>
        `;
        node.querySelector(".btn-zoom-mermaid").addEventListener("click", () => {
          els.chartModalTitle.textContent = "Diagrama";
          els.chartModalBody.innerHTML = svg;
          els.chartModal.classList.remove("hidden");
        });
      } catch {
        node.innerHTML = `<pre><code>${escapeHtml(code)}</code></pre>`;
      }
    }
  }

  // --- Markdown + KaTeX Rendering ---
  function escapeHtml(text) {
    return text
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function renderMarkdownWithMath(rawText, { isStreaming = false } = {}) {
    if (!rawText) return "";

    // 1. Extract completed ```chart and ```mermaid blocks first
    const visualBlocks = [];
    const stashVisual = (kind, payload) => {
      const idx = visualBlocks.length;
      visualBlocks.push({ kind, payload: payload.trim() });
      return `\n@@VISUAL_BLOCK_${idx}@@\n`;
    };

    let textForParse = rawText
      .replace(/```chart\s*?\r?\n([\s\S]*?)```/gi, (_, body) => stashVisual("chart", body))
      .replace(/```mermaid\s*?\r?\n([\s\S]*?)```/gi, (_, body) => stashVisual("mermaid", body));

    // 2. Replace any still-unclosed trailing ```chart or ```mermaid block while streaming
    if (isStreaming) {
      textForParse = textForParse
        .replace(/```chart\b[\s\S]*$/i, "\n@@VISUAL_LOADING_CHART@@\n")
        .replace(/```mermaid\b[\s\S]*$/i, "\n@@VISUAL_LOADING_MERMAID@@\n");
    }

    // 2. Protect remaining code blocks & inline code so $vars inside code are never treated as LaTeX
    const codeBlocks = [];
    const stashCode = (code) => {
      const idx = codeBlocks.length;
      codeBlocks.push(code);
      return `@@CODE_BLOCK_${idx}@@`;
    };

    let processed = textForParse
      .replace(/```[\s\S]*?```/g, (m) => stashCode(m))
      .replace(/`[^`\n]+`/g, (m) => stashCode(m));

    // 3. Protect LaTeX math expressions before Markdown parsing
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

    // 4. Restore code blocks so marked formats them normally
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

    // 5. Restore math blocks via KaTeX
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

    // 6. Restore completed visual placeholders & streaming indicators
    html = html
      .replace(/@@VISUAL_LOADING_CHART@@/g, '<div class="visual-loading">📊 Generando gráfica interactiva…</div>')
      .replace(/@@VISUAL_LOADING_MERMAID@@/g, '<div class="visual-loading">🔀 Generando diagrama…</div>')
      .replace(/@@VISUAL_BLOCK_(\d+)@@/g, (_, idxStr) => {
        const item = visualBlocks[Number(idxStr)];
        if (!item) return "";
        const encoded = encodeURIComponent(item.payload);
        if (item.kind === "chart") {
          return `<div class="dm-chart-placeholder" data-payload="${encoded}"><div class="visual-loading">📊 Cargando gráfica interactiva…</div></div>`;
        }
        return `<div class="dm-mermaid-placeholder" data-payload="${encoded}"><div class="visual-loading">🔀 Cargando diagrama…</div></div>`;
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

    els.apiBanner.classList.toggle("hidden", !!(cfg.has_any_api_key || cfg.has_api_key));
    if (cfg.has_api_key && !els.apiKeyInput.value) {
      els.apiKeyInput.placeholder = `Guardada (${cfg.api_key_masked}) · pega una nueva para cambiarla`;
    }

    if (els.autoFailoverCheck) els.autoFailoverCheck.checked = cfg.auto_failover !== false;
    if (els.rotateGeminiCheck) els.rotateGeminiCheck.checked = cfg.rotate_gemini_models !== false;

    for (const pid of ["groq", "openrouter", "github", "mistral"]) {
      const kInput = document.getElementById(`${pid}KeyInput`);
      const mInput = document.getElementById(`${pid}ModelInput`);
      if (kInput && cfg[`has_${pid}_key`] && !kInput.value) {
        kInput.placeholder = `Guardada (${cfg[`${pid}_key_masked`]}) · pega nueva para cambiar`;
      }
      if (mInput && document.activeElement !== mInput && cfg[`${pid}_model`]) {
        mInput.value = cfg[`${pid}_model`];
      }
    }

    if (cfg.model && !state.modelsLoaded) {
      els.modelSelect.innerHTML = `<option value="${cfg.model}">${cfg.model}</option>`;
      els.modelSelect.value = cfg.model;
    }
  }

  function applyQuota(quota) {
    if (!quota) return;
    state.quota = quota;
    if (els.quotaDot) {
      els.quotaDot.className = "quota-dot " + (quota.summary_state || "");
    }
    if (els.quotaLabel) {
      els.quotaLabel.textContent = quota.summary_label || "Cuota";
    }
    if (els.quotaList) {
      els.quotaList.innerHTML = (quota.providers || [])
        .map((p) => {
          const dotCls =
            p.status === "ready"
              ? "ready"
              : p.status === "cooldown"
              ? "cooldown"
              : p.status === "exhausted"
              ? "exhausted"
              : "";
          const errHint = p.last_error ? ` title="${escapeHtml(p.last_error)}"` : "";
          return `
            <div class="quota-row"${errHint}>
              <div class="quota-row-left">
                <span class="quota-dot ${dotCls}"></span>
                <strong>${escapeHtml(p.name)}</strong>
                <span class="help-text">${escapeHtml(p.status_text)}</span>
              </div>
              <div class="quota-row-right">
                <span>${p.requests_today} hoy</span>
              </div>
            </div>
          `;
        })
        .join("");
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

      const modelLabel = [entry.provider, entry.model].filter(Boolean).join(" · ");
      card.innerHTML = `
        <div class="entry-meta">
          <div class="entry-meta-left">
            <span class="source-badge ${badge.cls}">${badge.text}</span>
            <span>${entry.timestamp || ""}</span>
            <span class="entry-model-label">${modelLabel ? `· ${escapeHtml(modelLabel)}` : ""}</span>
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
    const modelLabelEl = card.querySelector(".entry-model-label");
    if (modelLabelEl) {
      const ml = [entry.provider, entry.model].filter(Boolean).join(" · ");
      modelLabelEl.textContent = ml ? `· ${ml}` : "";
    }

    if (entry.error) {
      errEl.textContent = entry.error;
      errEl.classList.remove("hidden");
    } else {
      errEl.classList.add("hidden");
    }

    if (entry.text) {
      bodyEl.innerHTML =
        renderMarkdownWithMath(entry.text, { isStreaming: !entry.done }) +
        (entry.done ? "" : '<span class="streaming-cursor"></span>');
      if (entry.done) {
        highlightCodeBlocks(bodyEl);
        hydrateVisuals(bodyEl);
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
          applyQuota(msg.quota);
          applyStatus(msg.status);
          renderAllEntries(msg.entries);
          break;
        case "status":
          applyStatus(msg.status);
          break;
        case "config":
          applyConfig(msg.config);
          break;
        case "quota":
          applyQuota(msg.quota);
          break;
        case "analysis_start":
          state.entries.set(msg.entry.id, msg.entry);
          renderEntryCard(msg.entry);
          break;
        case "analysis_meta": {
          const entry = state.entries.get(msg.id);
          if (entry) {
            if (msg.provider) entry.provider = msg.provider;
            if (msg.model) entry.model = msg.model;
            renderEntryCard(entry);
          }
          break;
        }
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
            if (msg.provider) entry.provider = msg.provider;
            if (msg.model) entry.model = msg.model;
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
    if (!state.config?.has_any_api_key && !state.config?.has_api_key) {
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

  function switchSettingsTab(tab) {
    const isProviders = tab === "providers";
    els.tabGeneralBtn?.classList.toggle("active", !isProviders);
    els.tabProvidersBtn?.classList.toggle("active", isProviders);
    els.tabGeneralPanel?.classList.toggle("hidden", isProviders);
    els.tabProvidersPanel?.classList.toggle("hidden", !isProviders);
    if (isProviders) {
      api("/api/quota").then((r) => applyQuota(r.quota)).catch(() => {});
    }
  }

  function openSettings(tab = "general") {
    els.settingsModal.classList.remove("hidden");
    els.keyStatusMsg.textContent = "";
    switchSettingsTab(tab);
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
    if (enabled && !state.config?.has_any_api_key && !state.config?.has_api_key) {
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
  els.settingsBtn.addEventListener("click", () => openSettings("general"));
  els.quotaPill?.addEventListener("click", () => openSettings("providers"));
  els.openSettingsFromBanner.addEventListener("click", () => openSettings("general"));
  els.tabGeneralBtn?.addEventListener("click", () => switchSettingsTab("general"));
  els.tabProvidersBtn?.addEventListener("click", () => switchSettingsTab("providers"));
  els.closeSettingsBtn.addEventListener("click", closeSettings);
  els.settingsModal.addEventListener("click", (e) => {
    if (e.target === els.settingsModal) closeSettings();
  });

  els.resetQuotaBtn?.addEventListener("click", async () => {
    try {
      const res = await api("/api/quota/reset", {
        method: "POST",
        body: JSON.stringify({}),
      });
      applyQuota(res.quota);
    } catch {}
  });

  document.querySelectorAll(".btn-test-provider").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const pid = btn.dataset.provider;
      const keyInput = document.getElementById(`${pid}KeyInput`);
      const modelInput = document.getElementById(`${pid}ModelInput`);
      const msgEl = document.getElementById(`${pid}TestMsg`);
      if (!msgEl) return;
      msgEl.textContent = "Probando conexión y cuota…";
      msgEl.className = "inline-status";
      btn.disabled = true;
      try {
        const res = await api("/api/providers/test", {
          method: "POST",
          body: JSON.stringify({
            provider_id: pid,
            api_key: keyInput?.value.trim() || null,
            model: modelInput?.value.trim() || null,
          }),
        });
        if (keyInput) keyInput.value = "";
        if (res.config) applyConfig(res.config);
        if (res.quota) applyQuota(res.quota);
        msgEl.textContent = `✓ ${res.message}`;
        msgEl.className = "inline-status ok";
      } catch (err) {
        msgEl.textContent = err.message;
        msgEl.className = "inline-status err";
      } finally {
        btn.disabled = false;
      }
    });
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
      auto_failover: els.autoFailoverCheck ? els.autoFailoverCheck.checked : true,
      rotate_gemini_models: els.rotateGeminiCheck ? els.rotateGeminiCheck.checked : true,
    };
    const typedKey = els.apiKeyInput.value.trim();
    if (typedKey) {
      payload.api_key = typedKey;
    }
    if (els.modelSelect.value) {
      payload.model = els.modelSelect.value;
    }
    for (const pid of ["groq", "openrouter", "github", "mistral"]) {
      const kEl = document.getElementById(`${pid}KeyInput`);
      const mEl = document.getElementById(`${pid}ModelInput`);
      if (kEl && kEl.value.trim()) {
        payload[`${pid}_api_key`] = kEl.value.trim();
      }
      if (mEl && mEl.value.trim()) {
        payload[`${pid}_model`] = mEl.value.trim();
      }
    }
    try {
      await api("/api/config", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      els.apiKeyInput.value = "";
      for (const pid of ["groq", "openrouter", "github", "mistral"]) {
        const kEl = document.getElementById(`${pid}KeyInput`);
        if (kEl) kEl.value = "";
      }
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

  // Chart Fullscreen Modal
  els.closeChartModalBtn.addEventListener("click", () => {
    els.chartModal.classList.add("hidden");
    els.chartModalBody.innerHTML = "";
  });
  els.chartModal.addEventListener("click", (e) => {
    if (e.target === els.chartModal) {
      els.chartModal.classList.add("hidden");
      els.chartModalBody.innerHTML = "";
    }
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
      applyQuota(data.quota);
      applyStatus(data.status);
      renderAllEntries(data.entries);
    } catch (err) {
      els.statusLabel.textContent = "Error al iniciar: " + err.message;
    }
    connectWebSocket();

    // Refresh cooldown countdown badge every 5s when any provider is cooling down
    setInterval(() => {
      const anyCooldown = (state.quota?.providers || []).some(
        (p) => p.status === "cooldown" || p.status === "exhausted"
      );
      if (anyCooldown) {
        api("/api/quota").then((r) => applyQuota(r.quota)).catch(() => {});
      }
    }, 5000);
  }

  init();
})();
