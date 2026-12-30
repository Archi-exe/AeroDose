/* AeroDose Shared Theme, Mode & Editorial Tooltip Controller */
(function () {
  const THEME_KEY = "ad_theme";
  const MODE_KEY = "ad_mode";
  const VALID_THEMES = ["signature", "nord", "tokyonight", "gruvbox", "catppuccin"];

  function getSavedTheme() {
    const t = localStorage.getItem(THEME_KEY) || "signature";
    return VALID_THEMES.includes(t) ? t : "signature";
  }
  function getSavedMode(fallback) {
    const m = localStorage.getItem(MODE_KEY);
    return (m === "light" || m === "dark") ? m : (fallback || "light");
  }

  function applyTheme(theme, mode) {
    const root = document.documentElement;
    root.setAttribute("data-theme", theme);
    root.setAttribute("data-mode", mode);
    localStorage.setItem(THEME_KEY, theme);
    localStorage.setItem(MODE_KEY, mode);
    document.querySelectorAll("[data-ad-theme-select]").forEach((sel) => { sel.value = theme; });
    document.querySelectorAll("[data-ad-mode-toggle]").forEach((btn) => {
      btn.textContent = mode === "dark" ? "Light Mode" : "Dark Mode";
      btn.setAttribute("data-tip", mode === "dark"
        ? "Switch interface to Light mode while keeping your chosen palette"
        : "Switch interface to Dark mode using calibrated dark palette colors");
    });
    window.dispatchEvent(new CustomEvent("ad-theme-change", { detail: { theme, mode } }));
  }

  function initControls(defaultMode) {
    applyTheme(getSavedTheme(), getSavedMode(defaultMode));
    document.querySelectorAll("[data-ad-theme-select]").forEach((sel) => {
      sel.addEventListener("change", () => applyTheme(sel.value, getSavedMode(defaultMode)));
    });
    document.querySelectorAll("[data-ad-mode-toggle]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const next = getSavedMode(defaultMode) === "dark" ? "light" : "dark";
        applyTheme(getSavedTheme(), next);
      });
    });
  }

  function cssVar(name, fallback) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback || "";
  }

  // Global floating tooltip in Courier Prime matching the editorial font system
  function initTooltips() {
    let tip = document.getElementById("floatTip");
    if (!tip) {
      tip = document.createElement("div");
      tip.id = "floatTip";
      document.body.appendChild(tip);
    }
    document.addEventListener("mouseover", (e) => {
      const target = e.target.closest("[data-tip]");
      if (!target || !target.dataset.tip) return;
      tip.textContent = target.dataset.tip;
      tip.classList.add("show");
    });
    document.addEventListener("mousemove", (e) => {
      if (!tip.classList.contains("show")) return;
      const w = tip.offsetWidth, h = tip.offsetHeight;
      let x = e.clientX + 14, y = e.clientY + 14;
      if (x + w > window.innerWidth - 10) x = e.clientX - w - 14;
      if (y + h > window.innerHeight - 10) y = e.clientY - h - 12;
      tip.style.left = Math.max(6, x) + "px";
      tip.style.top = Math.max(6, y) + "px";
    });
    document.addEventListener("mouseout", (e) => {
      if (e.target.closest("[data-tip]")) tip.classList.remove("show");
    });
  }

  // Apply immediately before first paint to prevent flash
  document.documentElement.setAttribute("data-theme", getSavedTheme());
  document.documentElement.setAttribute("data-mode", getSavedMode("light"));

  window.AeroDoseTheme = { initControls, applyTheme, getTheme: getSavedTheme, getMode: () => getSavedMode("light"), cssVar };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => initTooltips());
  } else {
    initTooltips();
  }
})();
