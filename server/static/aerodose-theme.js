/**
 * AeroDose Shared Theme, Mode Icon Toggle, Font Theme, Loading, Tooltip & Cross-Tab Sync.
 *
 * Exposes `window.AeroDoseTheme` across Owner Dashboard, Customer Portal,
 * Registry Console, and Mobile App PWA (`/app`). Persists palette (`ad_theme`),
 * light/dark mode (`ad_mode`), sidebar state (`ad_sb_collapsed`), and owner-selected
 * global font theme (`ad_font_theme`) with live cross-tab `storage` event sync.
 */
(function () {
  const THEME_KEY = "ad_theme";
  const MODE_KEY = "ad_mode";
  const FONT_KEY = "ad_font_theme";
  const LOGIN_BG_KEY = "ad_login_bg_idx";
  const SB_KEY = "ad_sb_collapsed";
  const VALID_THEMES = ["signature", "nord", "tokyonight", "gruvbox", "catppuccin"];
  const FONT_THEMES = [
    {
      id: "editorial", name: "Editorial Classic", pair: "Libre Baskerville + Helvetica Neue",
      sampleFont: "'Libre Baskerville', Georgia, serif", href: "",
    },
    {
      id: "newsroom", name: "Digital Newsroom", pair: "Newsreader + Inter",
      sampleFont: "'Newsreader', Georgia, serif",
      href: "https://fonts.googleapis.com/css2?family=Newsreader:ital,opsz,wght@0,6..72,500;0,6..72,700;1,6..72,400&family=Inter:wght@400;500;600;700&display=swap",
    },
    {
      id: "studio", name: "Design Studio", pair: "Instrument Serif + Instrument Sans",
      sampleFont: "'Instrument Serif', Georgia, serif",
      href: "https://fonts.googleapis.com/css2?family=Instrument+Serif:ital@0;1&family=Instrument+Sans:wght@400;500;600;700&display=swap",
    },
    {
      id: "atelier", name: "Warm Atelier", pair: "Fraunces + DM Sans",
      sampleFont: "'Fraunces', Georgia, serif",
      href: "https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,500;9..144,700&family=DM+Sans:wght@400;500;600;700&display=swap",
    },
    {
      id: "classic", name: "Modern Classic", pair: "Playfair Display + Source Sans 3",
      sampleFont: "'Playfair Display', Georgia, serif",
      href: "https://fonts.googleapis.com/css2?family=Playfair+Display:wght@500;700&family=Source+Sans+3:wght@400;600;700&family=IBM+Plex+Mono:wght@400;600&display=swap",
    },
  ];
  const VALID_FONTS = FONT_THEMES.map((f) => f.id);

  function loadFontHref(href, id) {
    if (!href) return;
    const elId = "ad-font-link-" + id;
    if (document.getElementById(elId)) return;
    const link = document.createElement("link");
    link.id = elId;
    link.rel = "stylesheet";
    link.href = href;
    document.head.appendChild(link);
  }

  function applyFontTheme(fontId, saveLocal) {
    const id = VALID_FONTS.includes(fontId) ? fontId : "editorial";
    const meta = FONT_THEMES.find((f) => f.id === id);
    if (meta && meta.href) loadFontHref(meta.href, id);
    document.documentElement.setAttribute("data-font-theme", id);
    if (saveLocal) localStorage.setItem(FONT_KEY, id);
    document.querySelectorAll(".font-swatch-card[data-font-id]").forEach((c) => {
      c.classList.toggle("active", c.dataset.fontId === id);
    });
  }

  async function syncFontThemeFromServer() {
    const cached = localStorage.getItem(FONT_KEY) || "editorial";
    applyFontTheme(cached, false);
    try {
      const r = await fetch("/api/v1/settings/font-theme", { cache: "no-store" });
      if (!r.ok) return;
      const d = await r.json();
      if (d.font_theme) applyFontTheme(d.font_theme, true);
    } catch (_) {}
  }

  function renderFontSwatches(container) {
    if (!container) return;
    // Preload preview fonts lazily inside Owner Profile so every card previews itself!
    FONT_THEMES.forEach((f) => { if (f.href) loadFontHref(f.href, f.id); });
    const current = document.documentElement.getAttribute("data-font-theme") || localStorage.getItem(FONT_KEY) || "editorial";
    container.classList.add("font-swatches");
    container.innerHTML = FONT_THEMES.map((f) => `
      <button type="button" class="font-swatch-card ${f.id === current ? "active" : ""}" data-font-id="${f.id}" data-tip="Set site-wide font pairing to ${f.pair} (Owner only)">
        <span class="fs-sample" style="font-family:${f.sampleFont};">AeroDose</span>
        <span class="fs-name">${f.name}</span>
        <span class="fs-pair">${f.pair}</span>
      </button>`).join("");
    container.querySelectorAll(".font-swatch-card").forEach((card) => {
      card.addEventListener("click", async () => {
        const fid = card.dataset.fontId;
        applyFontTheme(fid, true);
        try {
          const r = await fetch("/api/v1/settings/font-theme", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ font_theme: fid }),
          });
          const msg = document.getElementById("fontThemeMsg");
          if (msg) {
            if (r.ok) { msg.className = "form-msg ok"; msg.textContent = `Global font set to ${FONT_THEMES.find((x) => x.id === fid).name} for all AeroDose portals.`; }
            else { msg.className = "form-msg err"; msg.textContent = "Only the AeroOwner can change global font themes."; }
          }
        } catch (_) {}
      });
    });
  }
  const LOGIN_BGS = [
    "/brand/media/banner-login.webp",
    "/brand/media/banner-login-2.webp",
    "/brand/media/banner-login-3.webp",
    "/brand/media/banner-login-4.webp",
    "/brand/media/banner-login-5.webp",
  ];
  const THEME_META = [
    { id: "signature", name: "AeroDose", dots: ["#06080c", "#00a8f3", "#ff7a2f"] },
    { id: "nord", name: "Nord", dots: ["#12161d", "#88c0d0", "#d08770"] },
    { id: "tokyonight", name: "Tokyo Night", dots: ["#0c0e15", "#7aa2f7", "#ff9e64"] },
    { id: "gruvbox", name: "Gruvbox", dots: ["#121110", "#83a598", "#fe8019"] },
    { id: "catppuccin", name: "Catppuccin", dots: ["#0b0b12", "#89dceb", "#fab387"] },
  ];

  const SUN_SVG = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32 1.41-1.41"/></svg>`;
  const MOON_SVG = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>`;
  const SB_SVG = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/></svg>`;

  function applySidebar(collapsed) {
    document.querySelectorAll(".app-shell").forEach((sh) => sh.classList.toggle("sb-collapsed", collapsed));
    document.querySelectorAll("[data-ad-sb-toggle]").forEach((btn) => {
      if (!btn.innerHTML.trim()) btn.innerHTML = SB_SVG;
      btn.setAttribute("aria-label", collapsed ? "Show sidebar" : "Hide sidebar");
      btn.setAttribute("aria-expanded", String(!collapsed));
      btn.setAttribute("data-tip", collapsed ? "Show navigation sidebar" : "Hide navigation sidebar");
    });
  }

  function initSidebar() {
    const collapsed = localStorage.getItem(SB_KEY) === "1";
    applySidebar(collapsed);
    document.querySelectorAll("[data-ad-sb-toggle]").forEach((btn) => {
      btn.innerHTML = SB_SVG;
      btn.addEventListener("click", () => {
        const next = localStorage.getItem(SB_KEY) !== "1";
        localStorage.setItem(SB_KEY, next ? "1" : "0");
        applySidebar(next);
        setTimeout(() => window.dispatchEvent(new Event("resize")), 260);
      });
    });
  }

  let signatureLocked = false;

  function getSavedTheme() {
    const t = localStorage.getItem(THEME_KEY) || "signature";
    return VALID_THEMES.includes(t) ? t : "signature";
  }
  function getSavedMode(fallback) {
    const m = localStorage.getItem(MODE_KEY);
    return (m === "light" || m === "dark") ? m : (fallback || "light");
  }

  function applyTheme(theme, mode, skipSaveTheme) {
    const effectiveTheme = signatureLocked ? "signature" : theme;
    const root = document.documentElement;
    root.setAttribute("data-theme", effectiveTheme);
    root.setAttribute("data-mode", mode);
    if (!skipSaveTheme && !signatureLocked) localStorage.setItem(THEME_KEY, theme);
    localStorage.setItem(MODE_KEY, mode);

    document.querySelectorAll("[data-ad-theme-select]").forEach((sel) => { sel.value = getSavedTheme(); });
    document.querySelectorAll(".theme-swatch-card[data-theme-id]").forEach((card) => {
      card.classList.toggle("active", card.dataset.themeId === getSavedTheme());
    });
    document.querySelectorAll("[data-ad-mode-toggle]").forEach((btn) => {
      btn.innerHTML = mode === "dark" ? SUN_SVG : MOON_SVG;
      btn.setAttribute("aria-label", mode === "dark" ? "Switch to light mode" : "Switch to dark mode");
      btn.setAttribute("data-tip", mode === "dark"
        ? "Switch to Light mode"
        : "Switch to Dark mode");
    });
    window.dispatchEvent(new CustomEvent("ad-theme-change", { detail: { theme: effectiveTheme, mode } }));
  }

  function lockSignature(lock) {
    signatureLocked = !!lock;
    applyTheme(getSavedTheme(), getSavedMode("light"), true);
  }

  function renderThemeSwatches(container) {
    if (!container) return;
    const current = getSavedTheme();
    container.classList.add("theme-swatches");
    container.innerHTML = THEME_META.map((t) => `
      <button type="button" class="theme-swatch-card ${t.id === current ? "active" : ""}" data-theme-id="${t.id}" data-tip="Switch portal palette to ${t.name}">
        <span class="sw-dots">${t.dots.map((c) => `<span class="sw-dot" style="background:${c}"></span>`).join("")}</span>
        <span>${t.name}</span>
      </button>`).join("");
    container.querySelectorAll(".theme-swatch-card").forEach((card) => {
      card.addEventListener("click", () => applyTheme(card.dataset.themeId, getSavedMode("light"), false));
    });
  }

  function nextLoginBanner() {
    const prev = parseInt(localStorage.getItem(LOGIN_BG_KEY) || "-1", 10);
    const next = Number.isNaN(prev) ? 0 : (prev + 1) % LOGIN_BGS.length;
    localStorage.setItem(LOGIN_BG_KEY, String(next));
    // Preload the following banner during idle time so next login is instant
    const after = LOGIN_BGS[(next + 1) % LOGIN_BGS.length];
    const preload = () => { const img = new Image(); img.decoding = "async"; img.src = after; };
    if (window.requestIdleCallback) requestIdleCallback(preload);
    else setTimeout(preload, 1200);
    return LOGIN_BGS[next];
  }

  function initControls(defaultMode) {
    applyTheme(getSavedTheme(), getSavedMode(defaultMode), true);
    document.querySelectorAll("[data-ad-theme-select]").forEach((sel) => {
      sel.addEventListener("change", () => applyTheme(sel.value, getSavedMode(defaultMode), false));
    });
    document.querySelectorAll("[data-ad-mode-toggle]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const next = getSavedMode(defaultMode) === "dark" ? "light" : "dark";
        applyTheme(getSavedTheme(), next, true);
      });
    });
    document.querySelectorAll("[data-ad-theme-swatches]").forEach((el) => renderThemeSwatches(el));
    document.querySelectorAll("[data-ad-font-swatches]").forEach((el) => renderFontSwatches(el));
    syncFontThemeFromServer();
    initSidebar();
  }

  function cssVar(name, fallback) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback || "";
  }

  function initTooltips() {
    let tip = document.getElementById("floatTip");
    if (!tip) {
      tip = document.createElement("div");
      tip.id = "floatTip";
      document.body.appendChild(tip);
    }

    // Matches VS Code's default editor.hover.delay (300ms) + warm-window chaining (300ms)
    const HOVER_DELAY_MS = 300;
    const WARM_WINDOW_MS = 300;
    let showTimer = null;
    let activeTarget = null;
    let lastClosedAt = 0;
    let lastX = 0;
    let lastY = 0;

    function positionTip(x, y) {
      const w = tip.offsetWidth, h = tip.offsetHeight;
      let left = x + 14, top = y + 14;
      if (left + w > window.innerWidth - 10) left = x - w - 14;
      if (top + h > window.innerHeight - 10) top = y - h - 12;
      tip.style.left = Math.max(6, left) + "px";
      tip.style.top = Math.max(6, top) + "px";
    }

    function openTip(target, instant) {
      tip.textContent = target.dataset.tip;
      tip.classList.toggle("instant", !!instant);
      positionTip(lastX, lastY);
      tip.classList.add("show");
    }

    function closeTip() {
      clearTimeout(showTimer);
      showTimer = null;
      if (tip.classList.contains("show")) {
        lastClosedAt = Date.now();
        tip.classList.remove("show");
      }
      activeTarget = null;
    }

    document.addEventListener("mouseover", (e) => {
      const target = e.target.closest("[data-tip]");
      if (!target || !target.dataset.tip) {
        closeTip();
        return;
      }
      if (target === activeTarget) return; // Moving across child nodes inside same trigger
      clearTimeout(showTimer);
      activeTarget = target;
      lastX = e.clientX;
      lastY = e.clientY;

      const isWarm = tip.classList.contains("show") || (Date.now() - lastClosedAt) < WARM_WINDOW_MS;
      if (isWarm) {
        openTip(target, true);
      } else {
        showTimer = setTimeout(() => {
          if (activeTarget === target) openTip(target, false);
        }, HOVER_DELAY_MS);
      }
    });

    document.addEventListener("mousemove", (e) => {
      lastX = e.clientX;
      lastY = e.clientY;
      if (tip.classList.contains("show")) {
        positionTip(e.clientX, e.clientY);
      }
    });

    document.addEventListener("mouseout", (e) => {
      const from = e.target.closest("[data-tip]");
      if (!from) return;
      const to = e.relatedTarget && e.relatedTarget.closest ? e.relatedTarget.closest("[data-tip]") : null;
      if (to === from) return;
      closeTip();
    });

    document.addEventListener("mousedown", closeTip, { passive: true });
    document.addEventListener("scroll", closeTip, { passive: true, capture: true });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeTip();
    });
  }

  /* Global Top Progress Bar, Slow-Request Pill & Button Loading Helpers */
  let activeFetches = 0;
  let progTimer = null;
  let pillTimer = null;
  let firstLoadDone = false;

  function ensureLoaderEls() {
    let bar = document.getElementById("adProgress");
    if (!bar) {
      bar = document.createElement("div");
      bar.id = "adProgress";
      document.body.appendChild(bar);
    }
    let pill = document.getElementById("adLoaderPill");
    if (!pill) {
      pill = document.createElement("div");
      pill.id = "adLoaderPill";
      pill.innerHTML = `<span class="ad-spin"></span><span id="adLoaderText">Loading…</span>`;
      document.body.appendChild(pill);
    }
    return { bar, pill };
  }

  function beginLoad(label) {
    activeFetches++;
    const { bar, pill } = ensureLoaderEls();
    if (activeFetches === 1) {
      bar.classList.add("active");
      bar.style.width = "18%";
      clearInterval(progTimer);
      let pct = 18;
      progTimer = setInterval(() => {
        pct = Math.min(86, pct + (90 - pct) * 0.14);
        bar.style.width = pct.toFixed(1) + "%";
      }, 180);
      clearTimeout(pillTimer);
      pillTimer = setTimeout(() => {
        if (activeFetches > 0) {
          const txt = document.getElementById("adLoaderText");
          if (txt) txt.textContent = label || "Loading…";
          pill.classList.add("show");
        }
      }, 220);
    }
  }

  function endLoad() {
    activeFetches = Math.max(0, activeFetches - 1);
    if (activeFetches > 0) return;
    firstLoadDone = true;
    clearInterval(progTimer);
    clearTimeout(pillTimer);
    const bar = document.getElementById("adProgress");
    const pill = document.getElementById("adLoaderPill");
    if (pill) pill.classList.remove("show");
    if (bar) {
      bar.style.width = "100%";
      setTimeout(() => {
        if (activeFetches === 0) {
          bar.classList.remove("active");
          setTimeout(() => { if (activeFetches === 0) bar.style.width = "0%"; }, 220);
        }
      }, 160);
    }
  }

  function installFetchTracker() {
    if (window._adFetchHooked || !window.fetch) return;
    window._adFetchHooked = true;
    const origFetch = window.fetch.bind(window);
    window.fetch = function (input, init) {
      const url = typeof input === "string" ? input : (input && input.url) || "";
      const method = ((init && init.method) || "GET").toUpperCase();
      // Skip silent repeating background GET polls after first load so UI never flickers
      const isPoll = method === "GET" && (url.includes("/api/v1/dashboard") || url.includes("/api/v1/portal/data"));
      const shouldShow = !isPoll || !firstLoadDone;
      const label = url.includes("login") ? "Signing in…"
        : url.includes("forgot-password") ? "Generating code…"
        : url.includes("reset-password") ? "Updating password…"
        : url.includes("change-password") ? "Saving password…"
        : url.includes("font-theme") ? "Applying font…"
        : method !== "GET" ? "Saving…"
        : "Loading…";
      if (shouldShow) beginLoad(label);
      return origFetch(input, init).finally(() => {
        if (shouldShow) endLoad();
      });
    };
  }

  function setBtnLoading(btn, on) {
    if (!btn) return;
    btn.classList.toggle("is-loading", !!on);
    btn.disabled = !!on;
  }

  function hideBootSplash() {
    const el = document.getElementById("adBootSplash");
    if (!el) return;
    el.classList.add("hide");
    setTimeout(() => el.remove(), 320);
  }

  document.documentElement.setAttribute("data-theme", getSavedTheme());
  document.documentElement.setAttribute("data-mode", getSavedMode("light"));
  document.documentElement.setAttribute("data-font-theme", localStorage.getItem(FONT_KEY) || "editorial");

  window.AeroDoseTheme = {
    initControls,
    applyTheme,
    applyFontTheme,
    lockSignature,
    renderThemeSwatches,
    renderFontSwatches,
    nextLoginBanner,
    beginLoad,
    endLoad,
    setBtnLoading,
    hideBootSplash,
    getTheme: getSavedTheme,
    getMode: () => getSavedMode("light"),
    cssVar,
  };
  installFetchTracker();
  // Auto-show spinner inside submit button on any form submit until its fetch settles
  document.addEventListener("submit", (e) => {
    const btn = e.target && e.target.querySelector && e.target.querySelector('button[type="submit"]');
    if (!btn) return;
    setBtnLoading(btn, true);
    const stop = () => {
      if (activeFetches === 0) setBtnLoading(btn, false);
      else setTimeout(stop, 120);
    };
    setTimeout(stop, 260);
    setTimeout(() => setBtnLoading(btn, false), 6000);
  }, true);

  window.addEventListener("storage", (e) => {
    if (e.key === THEME_KEY || e.key === MODE_KEY) {
      applyTheme(getSavedTheme(), getSavedMode("light"), true);
    } else if (e.key === FONT_KEY && e.newValue) {
      applyFontTheme(e.newValue, false);
    } else if (e.key === SB_KEY) {
      applySidebar(e.newValue === "1");
    }
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      initTooltips();
      setTimeout(hideBootSplash, 900);
    });
  } else {
    initTooltips();
    setTimeout(hideBootSplash, 900);
  }
})();
