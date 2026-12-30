/**
 * AeroDose Orange Heatmap Calendar Date Picker (`window.AeroDoseCalendar`).
 *
 * GitHub/LeetCode-style activity calendar backed by `/api/v1/calendar/days`
 * and `/api/v1/calendar/readings`. Darker orange tiles indicate higher reading
 * density for that local date; days without records remain disabled.
 */
(function () {
  const MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
  ];
  const DOW = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"];
  const CAL_SVG = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/></svg>`;

  function tzToOffsetMin(tz) {
    if (tz === "UTC") return 0;
    if (tz === "local") return -new Date().getTimezoneOffset();
    return 330; // Asia/Kolkata IST (+05:30)
  }

  function heatLevel(count, maxCount) {
    if (!count || count <= 0) return 0;
    if (maxCount <= 1) return 4;
    const ratio = count / maxCount;
    if (ratio <= 0.25) return 1;
    if (ratio <= 0.5) return 2;
    if (ratio <= 0.75) return 3;
    return 4;
  }

  function pad2(n) { return String(n).padStart(2, "0"); }

  function mount(hostEl, opts) {
    if (!hostEl) return null;
    hostEl.classList.add("ad-cal-host");

    const now = new Date();
    const st = {
      open: false,
      year: now.getFullYear(),
      month: now.getMonth(),
      selectedDate: null,
      days: {},
      years: [now.getFullYear()],
      maxCount: 0,
      total: 0,
      loading: false,
    };

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ad-cal-trigger";
    btn.setAttribute("data-tip", "Open orange activity calendar to inspect past days, months, or years");

    const clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "ad-cal-clear";
    clearBtn.title = "Return to live stream";
    clearBtn.textContent = "×";
    clearBtn.setAttribute("data-tip", "Exit historical date view and return to live stream");

    const pop = document.createElement("div");
    pop.className = "ad-cal-pop";
    pop.setAttribute("role", "dialog");
    pop.setAttribute("aria-label", "Measurement Activity Calendar");

    hostEl.innerHTML = "";
    hostEl.appendChild(btn);
    hostEl.appendChild(clearBtn);
    document.body.appendChild(pop);

    function updateTrigger() {
      if (st.selectedDate) {
        btn.innerHTML = `${CAL_SVG}<span>${st.selectedDate}</span>`;
        btn.classList.add("has-date");
        clearBtn.style.display = "inline-grid";
      } else {
        btn.innerHTML = `${CAL_SVG}<span>Live</span>`;
        btn.classList.remove("has-date");
        clearBtn.style.display = "none";
      }
    }

    function positionPopup() {
      const r = btn.getBoundingClientRect();
      const pw = Math.min(316, window.innerWidth - 20);
      pop.style.width = pw + "px";
      let left = r.right - pw;
      if (left < 10) left = 10;
      if (left + pw > window.innerWidth - 10) left = window.innerWidth - pw - 10;
      let top = r.bottom + 8;
      if (top + 370 > window.innerHeight && r.top > 380) top = r.top - 368;
      pop.style.left = left + "px";
      pop.style.top = Math.max(10, top) + "px";
    }

    async function fetchDays() {
      st.loading = true;
      renderPopup();
      const chipId = (opts.getChipId && opts.getChipId()) || "";
      const tzOff = tzToOffsetMin((opts.getTz && opts.getTz()) || "Asia/Kolkata");
      try {
        const q = new URLSearchParams({ tz_offset: String(tzOff) });
        if (chipId) q.set("aerochip_id", chipId);
        const r = await fetch(`/api/v1/calendar/days?${q.toString()}`, { cache: "no-store" });
        if (r.ok) {
          const d = await r.json();
          st.days = d.days || {};
          st.maxCount = d.max_count || 0;
          st.total = d.total || 0;
          const yrs = new Set(d.years || []);
          yrs.add(new Date().getFullYear());
          st.years = Array.from(yrs).sort((a, b) => a - b);
          if (!st.selectedDate && d.max_date) {
            const parts = d.max_date.split("-").map(Number);
            if (parts.length === 3) { st.year = parts[0]; st.month = parts[1] - 1; }
          }
        }
      } catch (_) {}
      st.loading = false;
      renderPopup();
    }

    async function selectDate(dateStr) {
      if (!dateStr) {
        st.selectedDate = null;
        updateTrigger();
        close();
        if (opts.onSelectDate) opts.onSelectDate(null, null);
        return;
      }
      const chipId = (opts.getChipId && opts.getChipId()) || "";
      const tzOff = tzToOffsetMin((opts.getTz && opts.getTz()) || "Asia/Kolkata");
      const q = new URLSearchParams({ date: dateStr, tz_offset: String(tzOff) });
      if (chipId) q.set("aerochip_id", chipId);
      const r = await fetch(`/api/v1/calendar/readings?${q.toString()}`, { cache: "no-store" });
      if (!r.ok) return;
      const d = await r.json();
      st.selectedDate = dateStr;
      updateTrigger();
      close();
      if (opts.onSelectDate) opts.onSelectDate(dateStr, d.readings || []);
    }

    function renderPopup() {
      const firstDay = new Date(st.year, st.month, 1).getDay();
      const daysInMonth = new Date(st.year, st.month + 1, 0).getDate();
      const monthPrefix = `${st.year}-${pad2(st.month + 1)}-`;
      const monthTotal = Object.entries(st.days)
        .filter(([k]) => k.startsWith(monthPrefix))
        .reduce((a, [, v]) => a + v, 0);

      let cells = "";
      for (let i = 0; i < firstDay; i++) cells += `<span class="ad-cal-pad"></span>`;
      for (let d = 1; d <= daysInMonth; d++) {
        const key = `${monthPrefix}${pad2(d)}`;
        const count = st.days[key] || 0;
        const lvl = heatLevel(count, st.maxCount);
        const isSel = key === st.selectedDate;
        const tip = count > 0 ? `${key} — ${count} reading${count === 1 ? "" : "s"}` : `${key} — No records`;
        cells += `<button type="button" class="ad-cal-day lv-${lvl} ${isSel ? "selected" : ""}" data-date="${key}" ${count === 0 ? "disabled" : ""} data-tip="${tip}">${d}</button>`;
      }

      pop.innerHTML = `
        <div class="ad-cal-head">
          <button type="button" class="ad-cal-nav" data-nav="-1" data-tip="Previous month">&lsaquo;</button>
          <div class="ad-cal-selects">
            <select class="ad-cal-sel" data-sel="month" data-tip="Jump to month">${MONTHS.map((m, i) => `<option value="${i}" ${i === st.month ? "selected" : ""}>${m}</option>`).join("")}</select>
            <select class="ad-cal-sel" data-sel="year" data-tip="Jump to year">${st.years.map((y) => `<option value="${y}" ${y === st.year ? "selected" : ""}>${y}</option>`).join("")}</select>
          </div>
          <button type="button" class="ad-cal-nav" data-nav="1" data-tip="Next month">&rsaquo;</button>
        </div>
        <div class="ad-cal-dow">${DOW.map((d) => `<span>${d}</span>`).join("")}</div>
        <div class="ad-cal-grid ${st.loading ? "is-loading" : ""}">${cells}</div>
        <div class="ad-cal-foot">
          <div class="ad-cal-legend" data-tip="Darker orange indicates more recorded readings on that date">
            <span>Less</span>
            <i class="lv-0"></i><i class="lv-1"></i><i class="lv-2"></i><i class="lv-3"></i><i class="lv-4"></i>
            <span>More</span>
          </div>
          <span class="ad-cal-meta">${monthTotal} rec${monthTotal === 1 ? "" : "s"}</span>
        </div>
        <div class="ad-cal-actions">
          <button type="button" class="btn btn-sm" data-act="live" style="width:100%;justify-content:center;">Back to Live Stream</button>
        </div>`;

      pop.querySelectorAll("[data-nav]").forEach((nb) => {
        nb.addEventListener("click", (e) => {
          e.stopPropagation();
          st.month += parseInt(nb.dataset.nav, 10);
          if (st.month < 0) { st.month = 11; st.year--; }
          if (st.month > 11) { st.month = 0; st.year++; }
          if (!st.years.includes(st.year)) st.years.push(st.year);
          st.years.sort((a, b) => a - b);
          renderPopup();
        });
      });
      pop.querySelector('[data-sel="month"]').addEventListener("change", (e) => {
        st.month = parseInt(e.target.value, 10); renderPopup();
      });
      pop.querySelector('[data-sel="year"]').addEventListener("change", (e) => {
        st.year = parseInt(e.target.value, 10); renderPopup();
      });
      pop.querySelectorAll(".ad-cal-day:not([disabled])").forEach((db) => {
        db.addEventListener("click", () => selectDate(db.dataset.date));
      });
      pop.querySelector('[data-act="live"]').addEventListener("click", () => selectDate(null));
    }

    function open() {
      st.open = true;
      pop.classList.add("show");
      positionPopup();
      fetchDays();
    }
    function close() {
      st.open = false;
      pop.classList.remove("show");
    }

    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (st.open) close(); else open();
    });
    clearBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      selectDate(null);
    });
    document.addEventListener("click", (e) => {
      if (st.open && !pop.contains(e.target) && !hostEl.contains(e.target)) close();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && st.open) close();
    });
    window.addEventListener("resize", () => { if (st.open) positionPopup(); });

    updateTrigger();

    return {
      getSelectedDate: () => st.selectedDate,
      clear: () => { st.selectedDate = null; updateTrigger(); },
      reloadIfSelected: () => { if (st.selectedDate) selectDate(st.selectedDate); },
      refreshCounts: () => { if (st.open) fetchDays(); },
    };
  }

  window.AeroDoseCalendar = { mount, tzToOffsetMin };
})();
