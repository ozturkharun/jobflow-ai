let token = localStorage.getItem("jobflow_token") || "";
    let currentLang = localStorage.getItem("jobflow_lang") || "en";
    let i18nMessages = {};
    let seenNotifIds = new Set();
    let notificationsHydrated = false;
    let allJobs = [];
    let activeJobFilter = "ALL";
    let cvVersionsByJob = {};
    let currentCVStatus = null;
    let currentCompanies = [];
    let currentRuntimeSettings = null;
    let currentNotifications = [];
    let currentQAMemory = [];
    let currentScanRuns = [];
    let healthInfo = { auth_mode: "none", deployment_mode: "local", dry_run: true };
    let savedLlmProvider = "gemini";
    let savedLlmHasKey = false;
    let savedLlmKeyMasked = "";

    function t(key, vars = {}, fallback = "") {
      let val = i18nMessages;
      for (const part of String(key).split(".")) {
        if (val && typeof val === "object" && part in val) {
          val = val[part];
        } else {
          val = null;
          break;
        }
      }
      let out = typeof val === "string" ? val : (fallback || key);
      if (vars && typeof vars === "object") {
        for (const [k, v] of Object.entries(vars)) {
          out = out.replaceAll(`{${k}}`, String(v ?? ""));
        }
      }
      return out;
    }

    async function loadSupportedLocales() {
      try {
        const res = await fetch("/api/i18n/locales");
        if (!res.ok) return;
        const data = await res.json();
        if (!localStorage.getItem("jobflow_lang") && data.default) {
          currentLang = data.default;
        }
      } catch (_) {}
    }

    function updateLangToggleButton() {
      const btn = document.getElementById("langToggleBtn");
      if (!btn) return;
      const isTr = currentLang === "tr";
      btn.textContent = isTr ? "TR" : "EN";
      const label = isTr ? "Dili değiştir (EN)" : "Switch language (TR)";
      btn.title = label;
      btn.setAttribute("aria-label", label);
    }

    async function loadLocale(lang) {
      try {
        const res = await fetch(`/api/i18n/${encodeURIComponent(lang)}`);
        if (!res.ok) return;
        const data = await res.json();
        currentLang = data.lang || lang;
        i18nMessages = data.messages || {};
        localStorage.setItem("jobflow_lang", currentLang);
        updateLangToggleButton();
        applyTranslations();
      } catch (_) {}
    }

    function applyTranslations() {
      document.documentElement.lang = currentLang;
      document.title = t("ui.title", {}, "JobFlow AI — Job Application Panel");

      document.querySelectorAll("[data-i18n]").forEach(el => {
        const key = el.getAttribute("data-i18n");
        const txt = t(key, {}, "");
        if (txt) el.textContent = txt;
      });
      document.querySelectorAll("[data-i18n-placeholder]").forEach(el => {
        const key = el.getAttribute("data-i18n-placeholder");
        const txt = t(key, {}, "");
        if (txt) el.placeholder = txt;
      });
      document.querySelectorAll("[data-i18n-title]").forEach(el => {
        const key = el.getAttribute("data-i18n-title");
        const txt = t(key, {}, "");
        if (txt) {
          el.title = txt;
          el.setAttribute("aria-label", txt);
        }
      });

      const theme = document.documentElement.getAttribute("data-theme") || "dark";
      const themeBtn = document.getElementById("themeToggleBtn");
      if (themeBtn) {
        themeBtn.textContent = theme === "dark" ? t("ui.header.theme_dark", {}, "🌙 Dark") : t("ui.header.theme_light", {}, "☀️ Light");
      }

      renderDryRunBadge();

      renderJobFilters();
      renderJobs();
      loadAnalyticsSummary();
      if (currentCVStatus) renderCVBadge(currentCVStatus);
      renderCVVersions();
      renderNotifications();
      renderQAMemory();
      renderScanRuns();
      renderPrefCategories();
      renderAPIPool();
      renderAIFeatures();
      syncSystemToggleLabels();
      renderCompaniesLists();
      updateNotifPermBadge();
      if (lastScanLiveData && !document.getElementById("scanLivePanel")?.classList.contains("hidden")) {
        renderScanLivePanel(lastScanLiveData);
      }
    }

    async function changeLanguage(lang) {
      await loadLocale(lang);
    }

    async function setLanguage(lang) {
      await loadLocale(lang);
    }

    async function toggleLanguage() {
      await setLanguage(currentLang === "tr" ? "en" : "tr");
    }

    function escapeHtml(val) {
      return String(val ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    }

    function safeUrl(url) {
      if (!url) return "#";
      try {
        const u = new URL(url, window.location.origin);
        if (u.protocol === "http:" || u.protocol === "https:") return u.href;
      } catch (_) {}
      return "#";
    }

    function formatDate(iso) {
      if (!iso) return "-";
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return escapeHtml(iso);
      return d.toLocaleString(currentLang === "tr" ? "tr-TR" : "en-US", { dateStyle: "short", timeStyle: "short" });
    }

    function showToast(msg, type = "info") {
      const container = document.getElementById("toastContainer");
      const el = document.createElement("div");
      el.className = `toast ${type}`;
      el.textContent = msg;
      container.appendChild(el);
      setTimeout(() => el.remove(), 3500);
    }

    function showError(msg) {
      const el = document.getElementById("alertBanner");
      if (!msg) {
        el.classList.add("hidden");
        el.innerHTML = "";
        return;
      }
      const closeTxt = escapeHtml(t("ui.cv.cancel_btn", {}, "Close"));
      el.innerHTML = `<span>${escapeHtml(msg)}</span><button class="ghost sm" onclick="showError('')" title="${closeTxt}" aria-label="${closeTxt}">✕</button>`;
      el.classList.remove("hidden");
    }

    function authHeaders() {
      return token ? { "Authorization": "Bearer " + token } : {};
    }

    let hasInitialized = false;

    function showTab(name) {
      const valid = ["jobs", "cv", "notifications", "settings"];
      const target = valid.includes(name) ? name : "jobs";
      valid.forEach(tName => {
        document.getElementById("tab-" + tName).classList.toggle("hidden", tName !== target);
        const navBtn = document.getElementById("nav-" + tName);
        if (navBtn) navBtn.classList.toggle("active", tName === target);
      });
      const goCvBtn = document.getElementById("onboardingGoCvBtn");
      if (goCvBtn) goCvBtn.classList.toggle("hidden", target === "cv");
      localStorage.setItem("jobflow_tab", target);
      if (target === "settings") {
        window.location.hash = `#settings/${activePrefCategory}`;
      } else {
        window.location.hash = `#${target}`;
      }
      if (hasInitialized) {
        if (target === "jobs") loadJobs();
        else if (target === "cv") loadCVVersions();
        else if (target === "notifications") {
          loadNotifications();
          loadQAMemory();
          loadScanRuns();
        } else if (target === "settings") loadSettingsAndBlacklist();
      }
    }

    function showInlineError(id, msg) {
      const el = document.getElementById(id);
      if (!el) return;
      if (!msg) {
        el.classList.add("hidden");
        el.textContent = "";
        return;
      }
      el.textContent = msg;
      el.classList.remove("hidden");
    }

    async function api(url, opts = {}) {
      opts.headers = Object.assign({ "X-Lang": currentLang }, authHeaders(), opts.headers || {});
      const res = await fetch(url, opts);
      if (res.status === 401) {
        document.getElementById("authCard").classList.remove("hidden");
      }
      if (!res.ok) {
        let msg = `${t("ui.toast.error_generic", {}, "Operation failed.")} (${res.status})`;
        try {
          const err = await res.clone().json();
          if (err && err.detail) {
            msg = typeof err.detail === "string" ? err.detail : JSON.stringify(err.detail);
          }
        } catch (_) {
          try {
            const txt = (await res.clone().text()).trim();
            if (txt) msg = `HTTP ${res.status}: ${txt.slice(0, 200)}`;
          } catch (_) {}
        }
        res._errorMessage = msg;
        showError(msg);
      } else if (opts.method && opts.method !== "GET") {
        showError("");
      }
      return res;
    }

    function renderDryRunBadge() {
      const badge = document.getElementById("dryRunBadge");
      if (!badge) return;
      if (healthInfo.dry_run) {
        badge.textContent = t("ui.header.dry_run_badge", {}, "Test Mode");
        badge.className = "badge badge-blue";
      } else {
        badge.textContent = t("ui.header.live_mode", {}, "LIVE MODE");
        badge.className = "badge badge-green";
      }
    }

    async function loadHealth() {
      try {
        const res = await fetch("/api/health");
        if (!res.ok) return;
        healthInfo = await res.json();
        renderDryRunBadge();
        if (healthInfo.requires_setup) {
          const skipBtn = document.getElementById("setupSkipBtn");
          if (skipBtn) skipBtn.classList.toggle("hidden", healthInfo.allow_passwordless_setup === false);
          const setupModal = document.getElementById("securitySetupModal");
          if (setupModal) setupModal.classList.remove("hidden");
        } else if (healthInfo.auth_mode !== "none") {
          document.getElementById("logoutBtn").classList.toggle("hidden", !token);
        }
      } catch (_) {}
    }

    async function loginUser() {
      const res = await api("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: document.getElementById("authEmail").value,
          password: document.getElementById("authPassword").value
        })
      });
      if (res.ok) {
        const data = await res.json();
        token = data.access_token;
        localStorage.setItem("jobflow_token", token);
        document.getElementById("authCard").classList.add("hidden");
        document.getElementById("logoutBtn").classList.remove("hidden");
        showToast(t("ui.toast.saved", {}, "Saved."), "success");
        refreshAll();
      }
    }

    async function registerUser() {
      const res = await api("/api/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: document.getElementById("authEmail").value,
          password: document.getElementById("authPassword").value,
          full_name: document.getElementById("authFullName").value
        })
      });
      if (res.ok) {
        token = "";
        localStorage.removeItem("jobflow_token");
        document.getElementById("authCard").classList.add("hidden");
        document.getElementById("logoutBtn").classList.remove("hidden");
        showToast(t("ui.toast.saved", {}, "Saved."), "success");
        refreshAll();
      }
    }

    async function submitSecuritySetup(mode) {
      const errEl = document.getElementById("securitySetupError");
      if (errEl) { errEl.classList.add("hidden"); errEl.textContent = ""; }
      const pw = (document.getElementById("setupOwnerPassword")?.value || "").trim();
      if (mode === "password" && pw.length < 8) {
        const msg = t("ui.security_setup.short_pw_error", {}, "Password must be at least 8 characters.");
        if (errEl) { errEl.textContent = msg; errEl.classList.remove("hidden"); }
        return;
      }
      const res = await fetch("/api/auth/setup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(mode === "password" ? { mode: "password", password: pw } : { mode: "none" })
      });
      if (res.ok) {
        document.getElementById("securitySetupModal")?.classList.add("hidden");
        if (mode === "password") {
          document.getElementById("logoutBtn")?.classList.remove("hidden");
        }
        showToast(t("ui.toast.saved", {}, "Saved."), "success");
        refreshAll();
      } else {
        let msg = t("ui.toast.error_generic", {}, "Operation failed.");
        try { const d = await res.json(); if (d?.detail) msg = d.detail; } catch (_) {}
        if (errEl) { errEl.textContent = msg; errEl.classList.remove("hidden"); }
      }
    }

    async function logoutUser() {
      try { await fetch("/api/auth/logout", { method: "POST" }); } catch (_) {}
      token = "";
      localStorage.removeItem("jobflow_token");
      document.getElementById("logoutBtn").classList.add("hidden");
      document.getElementById("authCard").classList.remove("hidden");
    }

    function isScanCurrentlyRunning() {
      return Boolean(lastScanLiveData && lastScanLiveData.status === "running");
    }

    function createLogoFallback(initial, size) {
      const span = document.createElement("span");
      span.style.cssText = `width:${size}px;height:${size}px;border-radius:8px;background:var(--surface-2);border:1px solid var(--border);display:inline-flex;align-items:center;justify-content:center;font-weight:700;font-size:${Math.max(11, Math.round(size * 0.42))}px;color:var(--text-soft);flex-shrink:0;`;
      span.textContent = initial || "?";
      return span;
    }

    function companyLogoHtml(name, logoUrl, size = 36) {
      const cleanName = String(name || "").trim();
      const initial = cleanName ? cleanName.charAt(0).toUpperCase() : "?";
      const url = String(logoUrl || "").trim();
      if (/^https?:\/\//i.test(url)) {
        return `<img src="${escapeHtml(url)}" alt="${escapeHtml(cleanName)}" loading="lazy" style="width:${size}px;height:${size}px;border-radius:8px;object-fit:contain;background:#fff;border:1px solid var(--border);flex-shrink:0;" onerror="this.replaceWith(createLogoFallback('${escapeHtml(initial)}', ${size}))" />`;
      }
      return `<span style="width:${size}px;height:${size}px;border-radius:8px;background:var(--surface-2);border:1px solid var(--border);display:inline-flex;align-items:center;justify-content:center;font-weight:700;font-size:${Math.max(11, Math.round(size * 0.42))}px;color:var(--text-soft);flex-shrink:0;">${escapeHtml(initial)}</span>`;
    }

    function scoreBadgeHtml(score) {
      if (score === null || score === undefined) {
        if (isScanCurrentlyRunning()) {
          return `<span class="badge badge-blue"><span class="spinner"></span> ${escapeHtml(t("ui.scan.live_ai_scoring", {}, "Scoring..."))}</span>`;
        }
        return "";
      }
      const n = Math.round(Number(score));
      const cls = n >= 75 ? "badge-green" : n >= 50 ? "badge-amber" : "badge-red";
      return `<span class="badge ${cls}">${escapeHtml(t("ui.jobs.match_score_label", {}, "Job Match"))}: ${n}</span>`;
    }

    function companyScoreBadgeClass(score) {
      const n = Number(score);
      return n >= 75 ? "badge-green" : n >= 45 ? "badge-amber" : "badge-red";
    }

    function renderScoreBreakdownPills(bd) {
      if (!bd || typeof bd !== "object") return "";
      const items = [
        { key: "whitelist_fit", labelKey: "ui.companies.breakdown_whitelist", fallback: "Whitelist Fit" },
        { key: "blacklist_safety", labelKey: "ui.companies.breakdown_blacklist", fallback: "Blacklist Safety" },
        { key: "profile_clarity", labelKey: "ui.companies.breakdown_clarity", fallback: "Profile Clarity" }
      ].filter(item => bd[item.key] !== null && bd[item.key] !== undefined);
      if (!items.length) return "";
      return `
        <div class="row" style="gap: 6px; margin-top: 6px; flex-wrap: wrap;">
          ${items.map(item => `<span class="badge">${escapeHtml(t(item.labelKey, {}, item.fallback))}: ${Number(bd[item.key])}/100</span>`).join("")}
        </div>
      `;
    }

    let companyAiEnabled = false;

    function companyScoreBadgeHtml(j) {
      const aiOn = companyAiEnabled || Boolean((currentCompanyPolicy.whitelist_prompt || "").trim() || (currentCompanyPolicy.blacklist_prompt || "").trim());
      if (!aiOn || !j.company) return "";
      if (j.company.ai_score === null || j.company.ai_score === undefined) {
        if (isScanCurrentlyRunning()) {
          return `<span class="badge"><span class="spinner"></span></span>`;
        }
        return "";
      }
      const s = Number(j.company.ai_score);
      const cls = companyScoreBadgeClass(s);
      const conf = j.company.ai_confidence;
      const lowConf = conf !== null && conf !== undefined && Number(conf) < 60;
      const tip = lowConf
        ? ` <span class="tooltip-wrap"><span class="info-tip" tabindex="0">ⓘ</span><span class="tooltip-bubble" role="tooltip">${escapeHtml(t("ui.jobs.company_low_conf_hint", { confidence: Number(conf) }, `Limited data · Confidence: ${Number(conf)}%`))}</span></span>`
        : "";
      return `<span class="badge ${cls}">${escapeHtml(t("ui.jobs.company_score_label", {}, "Company Match"))}: ${s}</span>${tip}`;
    }

    function statusBadgeHtml(statusVal) {
      const clsMap = {
        DISCOVERED: "badge-blue",
        OPEN: "badge",
        NEEDS_HUMAN_INPUT: "badge-amber",
        APPLYING: "badge-blue",
        APPLIED: "badge-green",
        SKIPPED_BY_USER: "badge",
        FAILED: "badge-red"
      };
      const label = t(`ui.jobs.status.${statusVal}`, {}, statusVal);
      return `<span class="badge ${clsMap[statusVal] || "badge"}">${escapeHtml(label)}</span>`;
    }

    function applicationSourceBadgeHtml(src) {
      const key = src || "not_applied";
      const clsMap = {
        already_applied_external: "badge-blue",
        applied_by_app: "badge-green",
        applied_by_user: "badge-green",
        not_applied: "badge"
      };
      const label = t(`ui.jobs.source.${key}`, {}, key);
      return `<span class="badge ${clsMap[key] || "badge"}">${escapeHtml(label)}</span>`;
    }

    function getFilteredJobs(filterKey = activeJobFilter) {
      const minScore = Number(document.getElementById("scanMinScore")?.value || 60);
      switch (filterKey) {
        case "RECOMMENDED":
          return allJobs.filter(j => (j.status === "OPEN" || j.status === "DISCOVERED") && j.passed_prefilter !== false && (j.score == null || j.score >= minScore));
        case "NEEDS_HUMAN_INPUT":
          return allJobs.filter(j => j.status === "NEEDS_HUMAN_INPUT");
        case "APPLIED":
          return allJobs.filter(j => j.status === "APPLIED" && j.application_source !== "already_applied_external");
        case "ALREADY_APPLIED":
          return allJobs.filter(j => j.status === "APPLIED" && j.application_source === "already_applied_external");
        case "SKIPPED_BY_USER":
          return allJobs.filter(j => j.status === "SKIPPED_BY_USER");
        case "ALL":
        default:
          return allJobs;
      }
    }

    const JOB_SORT_KEYS = ["job_score_desc", "combined_desc", "company_score_desc", "posted_newest", "scanned_newest"];
    const _savedSort = localStorage.getItem("jobflow_job_sort");
    let activeJobSort = JOB_SORT_KEYS.includes(_savedSort) ? _savedSort : "job_score_desc";

    function renderJobSortOptions() {
      const sel = document.getElementById("jobSortSelect");
      if (!sel) return;
      sel.setAttribute("aria-label", t("ui.jobs.sort_label", {}, "Sort jobs"));
      sel.setAttribute("title", t("ui.jobs.sort_label", {}, "Sort jobs"));
      const opts = [
        ["job_score_desc", t("ui.jobs.sort_job_score_desc", {}, "Job Match (High → Low)")],
        ["combined_desc", t("ui.jobs.sort_combined_desc", {}, "Best Overall (Job + Company)")],
        ["company_score_desc", t("ui.jobs.sort_company_score_desc", {}, "Company Match (High → Low)")],
        ["posted_newest", t("ui.jobs.sort_posted_newest", {}, "Posted Date (Newest)")],
        ["scanned_newest", t("ui.jobs.sort_scanned_newest", {}, "Recently Found")]
      ];
      sel.innerHTML = opts.map(([val, label]) => `<option value="${val}" ${activeJobSort === val ? "selected" : ""}>${escapeHtml(label)}</option>`).join("");
    }

    function setJobSort(val) {
      activeJobSort = JOB_SORT_KEYS.includes(val) ? val : "job_score_desc";
      localStorage.setItem("jobflow_job_sort", activeJobSort);
      renderJobs();
    }

    function sortJobsList(jobs) {
      const numOrNeg = (v) => (typeof v === "number" && !Number.isNaN(v)) ? v : -1;
      const combinedScore = (j) => {
        const js = (typeof j.score === "number" && !Number.isNaN(j.score)) ? j.score : null;
        const cs = (typeof j.company?.ai_score === "number" && !Number.isNaN(j.company.ai_score)) ? j.company.ai_score : null;
        if (js !== null && cs !== null) return js * 0.65 + cs * 0.35;
        if (js !== null) return js;
        if (cs !== null) return cs;
        return -1;
      };
      const cmpDateDesc = (a, b) => {
        const da = a.posted_date || "";
        const db = b.posted_date || "";
        if (da === db) return 0;
        if (!da) return 1;
        if (!db) return -1;
        return db.localeCompare(da);
      };
      return [...jobs].sort((a, b) => {
        if (activeJobSort === "combined_desc") {
          return (combinedScore(b) - combinedScore(a)) || (numOrNeg(b.score) - numOrNeg(a.score)) || (numOrNeg(b.company?.ai_score) - numOrNeg(a.company?.ai_score)) || (b.id - a.id);
        }
        if (activeJobSort === "company_score_desc") {
          return (numOrNeg(b.company?.ai_score) - numOrNeg(a.company?.ai_score)) || (numOrNeg(b.score) - numOrNeg(a.score)) || cmpDateDesc(a, b) || (b.id - a.id);
        }
        if (activeJobSort === "posted_newest") {
          return cmpDateDesc(a, b) || (numOrNeg(b.score) - numOrNeg(a.score)) || (b.id - a.id);
        }
        if (activeJobSort === "scanned_newest") {
          return b.id - a.id;
        }
        // Default: job_score_desc
        return (numOrNeg(b.score) - numOrNeg(a.score)) || (numOrNeg(b.company?.ai_score) - numOrNeg(a.company?.ai_score)) || cmpDateDesc(a, b) || (b.id - a.id);
      });
    }

    function renderJobFilters() {
      const defs = [
        ["ALL", t("ui.jobs.filter_all", {}, "All")],
        ["RECOMMENDED", t("ui.jobs.filter_recommended", {}, "Recommended")],
        ["NEEDS_HUMAN_INPUT", t("ui.jobs.filter_human_input", {}, "Needs Input")],
        ["APPLIED", t("ui.jobs.filter_applied", {}, "Applied")],
        ["ALREADY_APPLIED", t("ui.jobs.filter_already_applied", {}, "Already Applied")],
        ["SKIPPED_BY_USER", t("ui.jobs.filter_skipped", {}, "Skipped")]
      ];
      document.getElementById("jobFilters").innerHTML = defs.map(([key, label]) => `
        <button class="filter-pill ${activeJobFilter === key ? "active" : ""}" onclick="setJobFilter('${key}')">
          ${escapeHtml(label)} (${getFilteredJobs(key).length})
        </button>
      `).join("");
      const hasListed = getFilteredJobs(activeJobFilter).length > 0;
      const toolbarActions = document.getElementById("jobToolbarActions");
      if (toolbarActions) {
        toolbarActions.classList.toggle("hidden", !hasListed);
      }
      renderJobSortOptions();
      const bulkWrap = document.getElementById("jobBulkActions");
      if (bulkWrap) {
        bulkWrap.classList.toggle("hidden", !hasListed);
      }
    }

    function setJobFilter(key) {
      activeJobFilter = key;
      renderJobFilters();
      renderJobs();
      loadAnalyticsSummary();
    }

    function renderHumanInputForm(job) {
      const snap = job.form_snapshot || {};
      const fields = snap.unanswered_fields || [];
      if (job.status !== "NEEDS_HUMAN_INPUT" && !snap.needs_human_input) return "";
      const items = fields.length ? fields : [{ id: "custom_note", label: "Note" }];
      const inputsHtml = items.map((f, idx) => {
        const fid = typeof f === "string" ? f : (f.field_id || f.id || f.name || `field_${idx}`);
        const label = typeof f === "string" ? f : (f.label || f.question || fid);
        return `
          <div class="field" style="margin-top: 8px;">
            <label for="ans-${job.id}-${escapeHtml(fid)}">${escapeHtml(label)}</label>
            <input
              id="ans-${job.id}-${escapeHtml(fid)}"
              data-job-id="${job.id}"
              data-field-id="${escapeHtml(fid)}"
              data-field-label="${escapeHtml(label)}"
              type="text"
              placeholder="${escapeHtml(t("ui.jobs.answer_placeholder", {}, "Enter your answer..."))}"
            />
          </div>
        `;
      }).join("");
      return `
        <div class="human-input-box">
          <p class="muted" style="margin:0 0 6px;font-size:12px;">${escapeHtml(t("ui.jobs.qa_memory_hint", {}, "Your answers are saved to Q&A Memory and automatically reused in future applications."))}</p>
          ${inputsHtml}
          <div class="row" style="margin-top: 10px;">
            <button class="sm" onclick="submitJobAnswers(${job.id})">${escapeHtml(t("ui.jobs.submit_answer_btn", {}, "Save Answer"))}</button>
          </div>
        </div>
      `;
    }

    let applyModalJobId = null;
    let applyModalTailoredVersionId = null;
    let enrichmentPollTimer = null;

    function jobPrimaryStatusBadgeHtml(j) {
      if (j.status === "OPEN" || j.status === "DISCOVERED") return "";
      if (j.status === "APPLIED") {
        const src = j.application_source || (j.display_status === "already_applied_external" ? "already_applied_external" : "applied_by_app");
        if (src === "already_applied_external") {
          return `<span class="badge badge-blue">${escapeHtml(t("ui.jobs.source.already_applied_external", {}, "Already Applied"))}</span>`;
        }
        if (src === "applied_by_user") {
          if (j.apply_type === "external") return "";
          return `<span class="badge badge-green">${escapeHtml(t("ui.jobs.source.applied_by_user", {}, "Applied by You"))}</span>`;
        }
        return `<span class="badge badge-green">${escapeHtml(t("ui.jobs.source.applied_by_app", {}, "Applied by App"))}</span>`;
      }
      return statusBadgeHtml(j.status);
    }

    function formatPostedDateHtml(j) {
      if (!j || !j.posted_date) return "";
      const parts = String(j.posted_date).split("-");
      if (parts.length !== 3) return "";
      let formattedDate = j.posted_date;
      if (currentLang === "tr") {
        formattedDate = `${parts[2]}.${parts[1]}.${parts[0]}`;
      } else {
        const dt = new Date(Date.UTC(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2])));
        if (!Number.isNaN(dt.getTime())) {
          formattedDate = new Intl.DateTimeFormat("en-US", {
            month: "short",
            day: "numeric",
            year: "numeric",
            timeZone: "UTC"
          }).format(dt);
        }
      }
      const d = j.days_since_posted;
      let agoText = "";
      if (d === 0) agoText = t("ui.jobs.posted_today", {}, "today");
      else if (d === 1) agoText = t("ui.jobs.posted_1_day_ago", {}, "1 day ago");
      else if (typeof d === "number" && d > 1) agoText = t("ui.jobs.posted_days_ago", { days: d }, `${d} days ago`);
      const label = agoText ? `${formattedDate} (${agoText})` : formattedDate;
      return `<span class="muted" title="${escapeHtml(t("ui.jobs.posted_date_title", {}, "Posted date"))}">• ${escapeHtml(label)}</span>`;
    }

    function applyTypeBadgeHtml(applyType) {
      if (applyType === "external") {
        return `<span class="badge">${escapeHtml(t("ui.jobs.apply_type_external", {}, "External"))}</span>`;
      }
      if (applyType === "easy_apply") {
        return `<span class="badge badge-blue">${escapeHtml(t("ui.jobs.apply_type_easy", {}, "Easy Apply"))}</span>`;
      }
      if (activeTab === "outreach") {
        const uiLang = currentLang === "en" ? "en" : "tr";
        const outreach = (j.outreach && j.outreach[uiLang]) ? j.outreach[uiLang] : null;
        const prep = (j.interview_prep && j.interview_prep[uiLang]) ? j.interview_prep[uiLang] : null;
        const genOutreach = generatingOutreachJobs.has(j.id);
        const genPrep = generatingInterviewPrepJobs.has(j.id);

        const outreachHtml = outreach ? `
          <div class="kv-box" style="margin-bottom: 12px;">
            <div class="row" style="justify-content: space-between; align-items: center; margin-bottom: 6px;">
              <strong>${escapeHtml(t("ui.jobs.outreach_cover_letter", {}, "Cover Letter"))}</strong>
              <div class="row" style="gap: 6px;">
                <button type="button" class="secondary sm" onclick="copyJobOutreachText(${j.id}, 'cover_letter')">${escapeHtml(t("ui.jobs.outreach_copy_btn", {}, "Copy"))}</button>
                <button type="button" class="secondary sm" ${genOutreach ? "disabled" : ""} onclick="generateJobOutreach(${j.id}, true)">
                  ${genOutreach ? `<span class="spinner"></span> ` : ""}${escapeHtml(t("ui.jobs.outreach_regenerate_btn", {}, "Regenerate"))}
                </button>
              </div>
            </div>
            <div style="white-space: pre-wrap; font-size: 13px; line-height: 1.5; margin-bottom: 12px;">${escapeHtml(outreach.cover_letter || "")}</div>
            <div class="row" style="justify-content: space-between; align-items: center; margin-bottom: 6px; padding-top: 8px; border-top: 1px solid var(--border);">
              <strong>${escapeHtml(t("ui.jobs.outreach_recruiter_msg", {}, "Recruiter Intro Message"))}</strong>
              <button type="button" class="secondary sm" onclick="copyJobOutreachText(${j.id}, 'recruiter_message')">${escapeHtml(t("ui.jobs.outreach_copy_btn", {}, "Copy"))}</button>
            </div>
            <div style="white-space: pre-wrap; font-size: 13px; line-height: 1.5;">${escapeHtml(outreach.recruiter_message || "")}</div>
          </div>
        ` : `
          <div class="kv-box" style="margin-bottom: 12px;">
            <div class="row" style="justify-content: space-between; align-items: center;">
              <strong>${escapeHtml(t("ui.jobs.outreach_cover_letter", {}, "Cover Letter"))}</strong>
              <button type="button" class="sm" ${genOutreach ? "disabled" : ""} onclick="generateJobOutreach(${j.id}, false)">
                ${genOutreach ? `<span class="spinner"></span> ${escapeHtml(t("ui.jobs.outreach_generating", {}, "Generating..."))}` : escapeHtml(t("ui.jobs.outreach_generate_btn", {}, "Generate Cover Letter & Message"))}
              </button>
            </div>
          </div>
        `;

        const prepListHtml = (title, items) => {
          if (!Array.isArray(items) || !items.length) return "";
          return `<div style="margin-top: 8px;"><strong>${escapeHtml(title)}</strong><ul style="margin: 4px 0 0 18px; padding: 0; font-size: 13px;">${items.map(x => `<li>${escapeHtml(x)}</li>`).join("")}</ul></div>`;
        };
        const prepHtml = prep ? `
          <div class="kv-box">
            <div class="row" style="justify-content: space-between; align-items: center; margin-bottom: 6px;">
              <strong>${escapeHtml(t("ui.jobs.interview_prep_title", {}, "Interview Prep & Company Brief"))}</strong>
              <button type="button" class="secondary sm" ${genPrep ? "disabled" : ""} onclick="generateJobInterviewPrep(${j.id}, true)">
                ${genPrep ? `<span class="spinner"></span> ` : ""}${escapeHtml(t("ui.jobs.interview_prep_regenerate_btn", {}, "Regenerate Prep"))}
              </button>
            </div>
            ${prep.company_brief ? `<div style="font-size: 13px; line-height: 1.5;"><strong>${escapeHtml(t("ui.jobs.interview_prep_company_brief", {}, "Company Brief"))}:</strong> ${escapeHtml(prep.company_brief)}</div>` : ""}
            ${prepListHtml(t("ui.jobs.interview_prep_questions", {}, "Likely Questions"), prep.likely_questions)}
            ${prepListHtml(t("ui.jobs.interview_prep_talking_points", {}, "Talking Points"), prep.talking_points)}
            ${prepListHtml(t("ui.jobs.interview_prep_ask", {}, "Questions to Ask"), prep.questions_to_ask)}
          </div>
        ` : `
          <div class="kv-box">
            <div class="row" style="justify-content: space-between; align-items: center;">
              <strong>${escapeHtml(t("ui.jobs.interview_prep_title", {}, "Interview Prep & Company Brief"))}</strong>
              <button type="button" class="secondary sm" ${genPrep ? "disabled" : ""} onclick="generateJobInterviewPrep(${j.id}, false)">
                ${genPrep ? `<span class="spinner"></span> ${escapeHtml(t("ui.jobs.interview_prep_generating", {}, "Generating..."))}` : escapeHtml(t("ui.jobs.interview_prep_generate_btn", {}, "Generate Interview Prep"))}
              </button>
            </div>
          </div>
        `;
        return `<div class="job-tab-panel">${outreachHtml}${prepHtml}</div>`;
      }
      return "";
    }

    const openJobCardTab = {};
    const reevaluatingJobs = new Set();
    const reevaluatingCompanies = new Set();
    const translatingJobs = new Set();
    const generatingOutreachJobs = new Set();
    const generatingInterviewPrepJobs = new Set();

    async function generateJobOutreach(jobId, force = false) {
      if (generatingOutreachJobs.has(jobId)) return;
      generatingOutreachJobs.add(jobId);
      renderJobs();
      try {
        const uiLang = currentLang === "en" ? "en" : "tr";
        const res = await api(`/api/jobs/${jobId}/outreach`, {
          method: "POST",
          body: JSON.stringify({ lang: uiLang, force: Boolean(force) }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast(data.detail || "Failed to generate cover letter.", "error");
          return;
        }
        const job = allJobs.find(x => x.id === jobId);
        if (job) {
          if (!job.outreach || typeof job.outreach !== "object") job.outreach = {};
          job.outreach[data.lang || uiLang] = {
            cover_letter: data.cover_letter || "",
            recruiter_message: data.recruiter_message || "",
          };
        }
        loadAIUsage();
      } catch (err) {
        showToast(String(err), "error");
      } finally {
        generatingOutreachJobs.delete(jobId);
        renderJobs();
      }
    }

    async function copyJobOutreachText(jobId, field) {
      const uiLang = currentLang === "en" ? "en" : "tr";
      const job = allJobs.find(x => x.id === jobId);
      const text = job?.outreach?.[uiLang]?.[field] || "";
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text);
        showToast(t("ui.jobs.outreach_copied", {}, "Copied to clipboard."), "success");
      } catch (_) {
        showToast(t("ui.jobs.outreach_copied", {}, "Copied to clipboard."), "info");
      }
    }

    async function generateJobInterviewPrep(jobId, force = false) {
      if (generatingInterviewPrepJobs.has(jobId)) return;
      generatingInterviewPrepJobs.add(jobId);
      renderJobs();
      try {
        const uiLang = currentLang === "en" ? "en" : "tr";
        const res = await api(`/api/jobs/${jobId}/interview-prep`, {
          method: "POST",
          body: JSON.stringify({ lang: uiLang, force: Boolean(force) }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast(data.detail || "Failed to generate interview prep.", "error");
          return;
        }
        const job = allJobs.find(x => x.id === jobId);
        if (job) {
          if (!job.interview_prep || typeof job.interview_prep !== "object") job.interview_prep = {};
          job.interview_prep[data.lang || uiLang] = {
            company_brief: data.company_brief || "",
            likely_questions: data.likely_questions || [],
            talking_points: data.talking_points || [],
            questions_to_ask: data.questions_to_ask || [],
          };
        }
        loadAIUsage();
      } catch (err) {
        showToast(String(err), "error");
      } finally {
        generatingInterviewPrepJobs.delete(jobId);
        renderJobs();
      }
    }

    async function loadAnalyticsSummary() {
      const card = document.getElementById("analyticsSummaryCard");
      const kpiGrid = document.getElementById("analyticsKpiGrid");
      const details = document.getElementById("analyticsDetails");
      const detailsBody = document.getElementById("analyticsDetailsBody");
      if (!card || !kpiGrid) return;
      try {
        const res = await api("/api/analytics/summary");
        if (!res.ok) return;
        const d = await res.json();
        const f = d.funnel || {};
        const total = Number(f.total_jobs || 0);
        if (total === 0) {
          card.classList.add("hidden");
          return;
        }
        card.classList.remove("hidden");
        const avgScore = d.avg_match_score !== null && d.avg_match_score !== undefined ? `${d.avg_match_score}` : "—";
        kpiGrid.innerHTML = `
          <div class="kv-box"><div class="kv-label">${escapeHtml(t("ui.analytics.total_jobs", {}, "Total"))}</div><div class="kv-value">${total}</div></div>
          <div class="kv-box"><div class="kv-label">${escapeHtml(t("ui.analytics.open", {}, "Open"))}</div><div class="kv-value">${Number(f.open || 0)}</div></div>
          <div class="kv-box"><div class="kv-label">${escapeHtml(t("ui.analytics.applied", {}, "Applied"))}</div><div class="kv-value">${Number(f.applied || 0)}</div></div>
          <div class="kv-box"><div class="kv-label">${escapeHtml(t("ui.analytics.avg_score", {}, "Avg Score"))}</div><div class="kv-value">${escapeHtml(avgScore)}</div></div>
        `;
        const top = Array.isArray(d.top_companies) ? d.top_companies.slice(0, 5) : [];
        const cvAb = Array.isArray(d.cv_ab_stats) ? d.cv_ab_stats : [];
        if ((top.length || cvAb.length) && details && detailsBody) {
          details.classList.remove("hidden");
          const topHtml = top.length ? `
            <div style="margin-bottom: 8px;">
              <strong style="font-size: 12px;">${escapeHtml(t("ui.analytics.top_companies_title", {}, "Top Companies"))}</strong>
              <div class="row" style="gap: 6px; flex-wrap: wrap; margin-top: 4px;">
                ${top.map(c => `<span class="badge">${escapeHtml(c.company_name)} (${Number(c.job_count)}${c.avg_score !== null && c.avg_score !== undefined ? ` · ${c.avg_score}` : ""})</span>`).join("")}
              </div>
            </div>
          ` : "";
          const cvHtml = cvAb.length ? `
            <div>
              <strong style="font-size: 12px;">${escapeHtml(t("ui.analytics.cv_ab_title", {}, "CV A/B Breakdown"))}</strong>
              <div class="row" style="gap: 6px; flex-wrap: wrap; margin-top: 4px;">
                ${cvAb.map(v => `<span class="badge badge-blue">${escapeHtml(v.label || ("CV #" + v.resume_version_id))}: ${Number(v.applications || v.count || 0)} ${escapeHtml(t("ui.analytics.cv_ab_apps", {}, "Applications"))}</span>`).join("")}
              </div>
            </div>
          ` : `<div class="muted" style="font-size: 12px;">${escapeHtml(t("ui.analytics.cv_ab_empty", {}, "No application data yet."))}</div>`;
          detailsBody.innerHTML = topHtml + cvHtml;
        } else if (details) {
          details.classList.add("hidden");
        }
      } catch (_) {}
    }

    async function loadAIUsage() {
      const card = document.getElementById("aiUsageCard");
      const body = document.getElementById("aiUsageBody");
      if (!card || !body) return;
      try {
        const res = await api("/api/settings/ai/usage");
        if (!res.ok) return;
        const u = await res.json();
        const calls = Number(u.total_calls || 0);
        card.classList.remove("hidden");
        if (calls === 0) {
          body.textContent = t("ui.prefs.usage_empty", {}, "No AI usage recorded yet.");
          return;
        }
        const totalTok = Number(u.input_tokens || 0) + Number(u.output_tokens || 0);
        const estCost = Number(u.estimated_cost_usd || 0).toFixed(4);
        const byFeat = u.by_feature && typeof u.by_feature === "object" ? Object.entries(u.by_feature) : [];
        const chips = byFeat.map(([k, v]) => `<span class="badge">${escapeHtml(k)}: ${Number(v.calls || 0)}</span>`).join("");
        body.innerHTML = `
          <div class="row" style="gap: 12px; flex-wrap: wrap; align-items: center;">
            <span><strong>${escapeHtml(t("ui.prefs.usage_calls", {}, "Calls"))}:</strong> ${calls}</span>
            <span><strong>${escapeHtml(t("ui.prefs.usage_tokens", {}, "Tokens"))}:</strong> ${totalTok.toLocaleString()}</span>
            <span><strong>${escapeHtml(t("ui.prefs.usage_est_cost", {}, "Est. Cost"))}:</strong> $${estCost}</span>
          </div>
          ${chips ? `<div class="row" style="gap: 6px; flex-wrap: wrap; margin-top: 8px;">${chips}</div>` : ""}
        `;
      } catch (_) {}
    }
    const jobDescShowTranslation = {};
    let batchReevaluating = false;

    function toggleJobTranslationView(jobId) {
      const current = jobDescShowTranslation[jobId] !== false;
      jobDescShowTranslation[jobId] = !current;
      renderJobs();
    }

    async function translateJobDescription(jobId) {
      if (translatingJobs.has(jobId)) return;
      const targetLang = currentLang === "en" ? "en" : "tr";
      translatingJobs.add(jobId);
      renderJobs();
      try {
        const res = await api(`/api/jobs/${jobId}/translate`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target_lang: targetLang })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast(t("ui.toast.translate_failed", { error: data.detail || res.statusText }, `Translation failed: ${data.detail || res.statusText}`), "error");
          return;
        }
        jobDescShowTranslation[jobId] = true;
        if (data.job) {
          replaceJobInState(data.job);
        }
        if (!data.cached) {
          showToast(t("ui.toast.translate_done", {}, "Job description translated."), "success");
        }
      } catch (err) {
        showToast(t("ui.toast.translate_failed", { error: err?.message || String(err) }, `Translation failed: ${err}`), "error");
      } finally {
        translatingJobs.delete(jobId);
        renderJobs();
      }
    }

    function closeAllReevalMenus() {
      document.querySelectorAll(".reeval-menu").forEach(el => el.classList.add("hidden"));
    }

    function toggleReevalMenu(event, key) {
      if (event) event.stopPropagation();
      const target = document.getElementById(`reevalMenu-${key}`);
      if (!target) return;
      const wasHidden = target.classList.contains("hidden");
      closeAllReevalMenus();
      if (wasHidden) target.classList.remove("hidden");
    }

    function toggleJobCardTab(jobId, tabKey) {
      const current = openJobCardTab[jobId] === undefined ? "ai" : openJobCardTab[jobId];
      openJobCardTab[jobId] = current === tabKey ? null : tabKey;
      renderJobs();
    }

    function replaceJobInState(updatedJob) {
      if (!updatedJob || !updatedJob.id) return;
      const idx = allJobs.findIndex(x => x.id === updatedJob.id);
      if (idx >= 0) {
        allJobs[idx] = updatedJob;
      }
      renderJobFilters();
      renderJobs();
      loadAnalyticsSummary();
    }

    async function reevaluateJob(jobId, scope) {
      closeAllReevalMenus();
      if (reevaluatingJobs.has(jobId)) return;
      reevaluatingJobs.add(jobId);
      renderJobs();
      const minScore = Number(document.getElementById("scanMinScore")?.value || 60);
      try {
        const res = await api(`/api/jobs/${jobId}/reevaluate`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ scope, min_score: minScore })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast(t("ui.toast.reevaluate_failed", { error: data.detail || res.statusText }, `Re-evaluation failed: ${data.detail || res.statusText}`), "error");
          return;
        }
        if (data.job) {
          replaceJobInState(data.job);
          // Sync other jobs sharing the same company if company fit was updated
          if ((scope === "company" || scope === "both") && data.job.company) {
            const cKey = (data.job.company_name || "").trim().toLowerCase();
            allJobs.forEach(item => {
              if ((item.company_name || "").trim().toLowerCase() === cKey) {
                item.company = data.job.company;
              }
            });
            renderJobs();
          }
        }
        showToast(t("ui.toast.reevaluate_done", {}, "Re-evaluation completed."), "success");
      } catch (err) {
        showToast(t("ui.toast.reevaluate_failed", { error: err?.message || String(err) }, `Re-evaluation failed: ${err}`), "error");
      } finally {
        reevaluatingJobs.delete(jobId);
        renderJobs();
      }
    }

    async function bulkReevaluate(scope) {
      closeAllReevalMenus();
      if (batchReevaluating) return;
      const list = sortJobsList(getFilteredJobs(activeJobFilter));
      if (!list.length) return;
      batchReevaluating = true;
      const btn = document.getElementById("bulkReevalBtn");
      if (btn) btn.disabled = true;
      list.forEach(j => reevaluatingJobs.add(j.id));
      renderJobs();
      const minScore = Number(document.getElementById("scanMinScore")?.value || 60);
      try {
        const res = await api("/api/jobs/reevaluate-batch", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ scope, job_ids: list.map(j => j.id), min_score: minScore })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast(t("ui.toast.reevaluate_failed", { error: data.detail || res.statusText }, `Re-evaluation failed: ${data.detail || res.statusText}`), "error");
          return;
        }
        if (Array.isArray(data.jobs)) {
          const map = new Map(data.jobs.map(u => [u.id, u]));
          allJobs = allJobs.map(item => map.get(item.id) || item);
        }
        showToast(
          t("ui.toast.reevaluate_batch_done", { count: data.count ?? list.length }, `Re-evaluated ${data.count ?? list.length} job(s).`),
          data.failed ? "info" : "success"
        );
      } catch (err) {
        showToast(t("ui.toast.reevaluate_failed", { error: err?.message || String(err) }, `Re-evaluation failed: ${err}`), "error");
      } finally {
        batchReevaluating = false;
        if (btn) btn.disabled = false;
        list.forEach(j => reevaluatingJobs.delete(j.id));
        renderJobFilters();
        renderJobs();
      }
    }

    async function reevaluateCompanyById(companyId) {
      const comp = (typeof cachedCompanies !== "undefined" && Array.isArray(cachedCompanies))
        ? cachedCompanies.find(x => x.id === companyId)
        : null;
      return reevaluateCompanyByName(companyId, comp ? comp.name : "");
    }

    async function reevaluateCompanyByName(companyId, companyName) {
      if (reevaluatingCompanies.has(companyId)) return;
      reevaluatingCompanies.add(companyId);
      renderCompaniesLists();
      try {
        const res = await api("/api/companies/qualify", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ company_name: companyName, context_text: "" })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast(t("ui.toast.reevaluate_failed", { error: data.detail || res.statusText }, `Re-evaluation failed: ${data.detail || res.statusText}`), "error");
          return;
        }
        showToast(t("ui.toast.reevaluate_done", {}, "Re-evaluation completed."), "success");
        await Promise.all([loadSettingsAndBlacklist(), loadJobs()]);
      } catch (err) {
        showToast(t("ui.toast.reevaluate_failed", { error: err?.message || String(err) }, `Re-evaluation failed: ${err}`), "error");
      } finally {
        reevaluatingCompanies.delete(companyId);
        renderCompaniesLists();
      }
    }

    const JOB_DESC_HEADING_RE = /^(?:pozisyon özeti|iş tanımı|görev tanımı|sorumluluklar|temel sorumluluklar|aranan nitelikler|genel nitelikler|beklentiler|sunduklarımız|yan haklar|hakkımızda|şirket hakkında|about(?: the role| us| the company)?|role summary|summary|overview|responsibilities|key responsibilities|what you(?:'ll| will) do|what we(?:'re| are) looking for|requirements|qualifications|required qualifications|preferred qualifications|nice to have|bonus points|benefits|perks|what we offer|who you are)$/i;

    function renderJobDescriptionHtml(rawDesc) {
      const normalized = String(rawDesc || "")
        .replace(/\r\n/g, "\n")
        .replace(/\r/g, "\n")
        .replace(/\u00a0/g, " ")
        .replace(/[\u200b\u200c\u200d\ufeff]/g, "")
        .replace(/\n{3,}/g, "\n\n")
        .trim();
      if (!normalized) return "";

      const lines = normalized.split("\n");
      const out = [];
      let listItems = [];
      let paraLines = [];

      const flushPara = () => {
        if (!paraLines.length) return;
        out.push(`<p class="job-desc-p">${paraLines.map(escapeHtml).join(" ")}</p>`);
        paraLines = [];
      };
      const flushList = () => {
        if (!listItems.length) return;
        out.push(`<ul class="job-desc-list">${listItems.map(li => `<li>${escapeHtml(li)}</li>`).join("")}</ul>`);
        listItems = [];
      };

      for (const rawLine of lines) {
        const line = rawLine.replace(/[ \t]{2,}/g, " ").trim();
        if (!line) {
          flushList();
          flushPara();
          continue;
        }
        const bulletMatch = line.match(/^(?:[•▪▫‣◦●–—*]|-)\s+(.+)$/);
        if (bulletMatch) {
          flushPara();
          listItems.push(bulletMatch[1].trim());
          continue;
        }
        const isHeading =
          line.length <= 70 &&
          !line.endsWith(".") &&
          (line.endsWith(":") || JOB_DESC_HEADING_RE.test(line));
        if (isHeading) {
          flushList();
          flushPara();
          out.push(`<h4 class="job-desc-heading">${escapeHtml(line)}</h4>`);
          continue;
        }
        flushList();
        paraLines.push(line);
      }
      flushList();
      flushPara();
      return out.join("");
    }

    function renderJobTabPanel(j, activeTab) {
      if (!activeTab) return "";
      if (activeTab === "ai") {
        const matched = Array.isArray(j.matched_skills) ? j.matched_skills : [];
        const missing = Array.isArray(j.missing_skills) ? j.missing_skills : [];
        const isPrefiltered = j.passed_prefilter === false;
        const reasoningHtml = j.reasoning
          ? `<div>${isPrefiltered ? `<span class="badge badge-amber" style="margin-right: 6px;">${escapeHtml(t("ui.jobs.prefilter_label", {}, "Pre-Filter Notice"))}</span>` : ""}${escapeHtml(j.reasoning)}</div>`
          : `<div class="muted">${escapeHtml(t("ui.jobs.no_ai_analysis", {}, "Not evaluated yet. Click Re-evaluate to score this job."))}</div>`;
        const matchedHtml = matched.length ? `
          <div class="skills-group">
            <div class="skills-group-label">${escapeHtml(t("ui.jobs.matched_skills_label", {}, "Matched Skills"))} (${matched.length})</div>
            <div class="chip-list" style="margin-top: 4px;">
              ${matched.map(s => `<span class="chip chip-match">+ ${escapeHtml(s)}</span>`).join("")}
            </div>
          </div>
        ` : "";
        const missingHtml = missing.length ? `
          <div class="skills-group">
            <div class="skills-group-label">${escapeHtml(t("ui.jobs.missing_skills_label", {}, "Missing / Gaps"))} (${missing.length})</div>
            <div class="chip-list" style="margin-top: 4px;">
              ${missing.map(s => `<span class="chip chip-miss">- ${escapeHtml(s)}</span>`).join("")}
            </div>
          </div>
        ` : "";
        return `<div class="job-tab-panel">${reasoningHtml}${matchedHtml}${missingHtml}</div>`;
      }
      if (activeTab === "desc") {
        const desc = (j.description || "").trim();
        const hasSummary = Boolean((j.role_summary || "").trim() || (j.key_responsibilities || []).length || (j.core_requirements || []).length);
        let summaryHtml = "";
        if (hasSummary) {
          const rs = (j.role_summary || "").trim();
          const resp = (j.key_responsibilities || []).map(x => `<li>${escapeHtml(x)}</li>`).join("");
          const reqs = (j.core_requirements || []).map(x => `<li>${escapeHtml(x)}</li>`).join("");
          const nice = (j.nice_to_have || []).map(x => `<li>${escapeHtml(x)}</li>`).join("");
          summaryHtml = `
            <div class="kv-box" style="margin-bottom: 12px;">
              ${rs ? `<div style="margin-bottom:8px;"><strong>${escapeHtml(t("ui.jobs.summary_role", {}, "Role Summary"))}:</strong> ${escapeHtml(rs)}</div>` : ""}
              ${resp ? `<div style="margin-bottom:6px;"><strong>${escapeHtml(t("ui.jobs.summary_responsibilities", {}, "Key Responsibilities"))}</strong><ul style="margin:4px 0 0 18px;padding:0;">${resp}</ul></div>` : ""}
              ${reqs ? `<div style="margin-bottom:6px;"><strong>${escapeHtml(t("ui.jobs.summary_requirements", {}, "Core Requirements"))}</strong><ul style="margin:4px 0 0 18px;padding:0;">${reqs}</ul></div>` : ""}
              ${nice ? `<div><strong>${escapeHtml(t("ui.jobs.summary_nice_to_have", {}, "Nice to Have"))}</strong><ul style="margin:4px 0 0 18px;padding:0;">${nice}</ul></div>` : ""}
            </div>
          `;
        }
        if (!desc) {
          return `<div class="job-tab-panel">${summaryHtml}<div class="muted">${escapeHtml(t("ui.jobs.no_description", {}, "Job description was not captured for this listing. Open the job link to view full details."))}</div></div>`;
        }
        const uiLang = currentLang === "en" ? "en" : "tr";
        const descLang = j.description_lang || null;
        const cachedText = (j.translations && j.translations[uiLang]) ? String(j.translations[uiLang]).trim() : "";
        const isTranslating = translatingJobs.has(j.id);
        const showingTranslated = Boolean(cachedText) && jobDescShowTranslation[j.id] !== false;
        const showBar = Boolean(descLang && descLang !== uiLang) || Boolean(cachedText);

        let barHtml = "";
        if (showBar) {
          if (showingTranslated) {
            barHtml = `
              <div class="row" style="justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 10px; padding-bottom: 8px; border-bottom: 1px solid var(--border);">
                <span class="badge badge-blue">${escapeHtml(t("ui.jobs.translated_badge", {}, "Translated"))}</span>
                <button type="button" class="secondary sm" onclick="toggleJobTranslationView(${j.id})">${escapeHtml(t("ui.jobs.show_original", {}, "Show Original"))}</button>
              </div>
            `;
          } else if (cachedText) {
            barHtml = `
              <div class="row" style="justify-content: flex-end; align-items: center; gap: 8px; margin-bottom: 10px; padding-bottom: 8px; border-bottom: 1px solid var(--border);">
                <button type="button" class="secondary sm" onclick="toggleJobTranslationView(${j.id})">${escapeHtml(t("ui.jobs.show_translation", {}, "Show Translation"))}</button>
              </div>
            `;
          } else {
            const btnLabel = uiLang === "tr"
              ? t("ui.jobs.translate_to_tr", {}, "Translate to Turkish")
              : t("ui.jobs.translate_to_en", {}, "Translate to English");
            barHtml = `
              <div class="row" style="justify-content: flex-end; align-items: center; gap: 8px; margin-bottom: 10px; padding-bottom: 8px; border-bottom: 1px solid var(--border);">
                <button type="button" class="secondary sm" ${isTranslating ? "disabled" : ""} onclick="translateJobDescription(${j.id})">
                  ${isTranslating ? `<span class="spinner"></span> ${escapeHtml(t("ui.jobs.translating", {}, "Translating..."))}` : escapeHtml(btnLabel)}
                </button>
              </div>
            `;
          }
        }
        return `<div class="job-tab-panel">${barHtml}<div class="job-description-body">${renderJobDescriptionHtml(showingTranslated ? cachedText : desc)}</div></div>`;
      }
      if (activeTab === "company") {
        const comp = j.company;
        if (!comp) {
          return `<div class="job-tab-panel"><div class="muted">${escapeHtml(t("ui.jobs.no_company_info", {}, "No company details collected yet. Re-evaluate company fit to analyze."))}</div></div>`;
        }
        const status = comp.enrichment_status || "completed";
        const enrichingHtml = status === "enriching"
          ? `<div class="row" style="margin-bottom: 8px;"><span class="badge badge-blue"><span class="spinner"></span> ${escapeHtml(t("ui.companies.gathering_info", {}, "Gathering company info..."))}</span></div>`
          : "";
        const p = comp.company_profile_json && typeof comp.company_profile_json === "object" ? comp.company_profile_json : {};
        const industry = p.industry || "";
        const employees = p.company_size || p.employees || "";
        const locations = Array.isArray(p.locations) ? p.locations.join(", ") : (p.headquarters || p.locations || "");
        const about = p.about || p.summary || "";
        const assessment = comp.notes || p.ai_assessment || "";
        const hasAiScore = comp.ai_score !== null && comp.ai_score !== undefined;
        if (!enrichingHtml && !hasAiScore && !industry && !employees && !locations && !about && !assessment) {
          return `<div class="job-tab-panel"><div class="muted">${escapeHtml(t("ui.jobs.no_company_info", {}, "No company details collected yet. Re-evaluate company fit to analyze."))}</div></div>`;
        }
        const aiScoreHtml = hasAiScore ? `
          <div style="margin-bottom: 8px;">
            <div class="row" style="gap: 6px; flex-wrap: wrap;">
              <span class="badge ${companyScoreBadgeClass(comp.ai_score)}">${escapeHtml(t("ui.companies.ai_score_label", {}, "AI Score"))}: ${Number(comp.ai_score)}/100</span>
              ${(comp.ai_confidence !== null && comp.ai_confidence !== undefined) ? `<span class="badge ${Number(comp.ai_confidence) < 60 ? "badge-amber" : ""}">${escapeHtml(t("ui.companies.confidence_label", {}, "Confidence"))}: ${Number(comp.ai_confidence)}%</span>` : ""}
            </div>
            ${renderScoreBreakdownPills(comp.ai_score_breakdown_json)}
          </div>
        ` : "";
        const gridCells = [
          industry ? `<div class="company-info-cell"><div class="label">${escapeHtml(t("ui.companies.industry", {}, "Industry"))}</div><div>${escapeHtml(industry)}</div></div>` : "",
          employees ? `<div class="company-info-cell"><div class="label">${escapeHtml(t("ui.companies.employees", {}, "Employees"))}</div><div>${escapeHtml(employees)}</div></div>` : "",
          locations ? `<div class="company-info-cell"><div class="label">${escapeHtml(t("ui.companies.locations", {}, "Locations"))}</div><div>${escapeHtml(locations)}</div></div>` : ""
        ].filter(Boolean).join("");
        return `
          <div class="job-tab-panel">
            ${enrichingHtml}
            ${aiScoreHtml}
            ${gridCells ? `<div class="company-info-grid">${gridCells}</div>` : ""}
            ${about ? `<div style="margin-top: 8px;"><strong>${escapeHtml(t("ui.companies.about", {}, "About"))}:</strong> ${escapeHtml(about)}</div>` : ""}
            ${assessment ? `<div style="margin-top: 6px;"><strong>${escapeHtml(t("ui.companies.ai_assessment", {}, "AI Assessment"))}:</strong> ${escapeHtml(assessment)}</div>` : ""}
          </div>
        `;
      }
      if (activeTab === "outreach") {
        const uiLang = currentLang === "en" ? "en" : "tr";
        const outreach = (j.outreach && j.outreach[uiLang]) ? j.outreach[uiLang] : null;
        const prep = (j.interview_prep && j.interview_prep[uiLang]) ? j.interview_prep[uiLang] : null;
        const genOutreach = generatingOutreachJobs.has(j.id);
        const genPrep = generatingInterviewPrepJobs.has(j.id);

        const outreachHtml = outreach ? `
          <div class="kv-box" style="margin-bottom: 12px;">
            <div class="row" style="justify-content: space-between; align-items: center; margin-bottom: 6px;">
              <strong>${escapeHtml(t("ui.jobs.outreach_cover_letter", {}, "Cover Letter"))}</strong>
              <div class="row" style="gap: 6px;">
                <button type="button" class="secondary sm" onclick="copyJobOutreachText(${j.id}, 'cover_letter')">${escapeHtml(t("ui.jobs.outreach_copy_btn", {}, "Copy"))}</button>
                <button type="button" class="secondary sm" ${genOutreach ? "disabled" : ""} onclick="generateJobOutreach(${j.id}, true)">
                  ${genOutreach ? `<span class="spinner"></span> ` : ""}${escapeHtml(t("ui.jobs.outreach_regenerate_btn", {}, "Regenerate"))}
                </button>
              </div>
            </div>
            <div style="white-space: pre-wrap; font-size: 13px; line-height: 1.5; margin-bottom: 12px;">${escapeHtml(outreach.cover_letter || "")}</div>
            <div class="row" style="justify-content: space-between; align-items: center; margin-bottom: 6px; padding-top: 8px; border-top: 1px solid var(--border);">
              <strong>${escapeHtml(t("ui.jobs.outreach_recruiter_msg", {}, "Recruiter Intro Message"))}</strong>
              <button type="button" class="secondary sm" onclick="copyJobOutreachText(${j.id}, 'recruiter_message')">${escapeHtml(t("ui.jobs.outreach_copy_btn", {}, "Copy"))}</button>
            </div>
            <div style="white-space: pre-wrap; font-size: 13px; line-height: 1.5;">${escapeHtml(outreach.recruiter_message || "")}</div>
          </div>
        ` : `
          <div class="kv-box" style="margin-bottom: 12px;">
            <div class="row" style="justify-content: space-between; align-items: center;">
              <strong>${escapeHtml(t("ui.jobs.outreach_cover_letter", {}, "Cover Letter"))}</strong>
              <button type="button" class="sm" ${genOutreach ? "disabled" : ""} onclick="generateJobOutreach(${j.id}, false)">
                ${genOutreach ? `<span class="spinner"></span> ${escapeHtml(t("ui.jobs.outreach_generating", {}, "Generating..."))}` : escapeHtml(t("ui.jobs.outreach_generate_btn", {}, "Generate Cover Letter & Message"))}
              </button>
            </div>
          </div>
        `;

        const prepListHtml = (title, items) => {
          if (!Array.isArray(items) || !items.length) return "";
          return `<div style="margin-top: 8px;"><strong>${escapeHtml(title)}</strong><ul style="margin: 4px 0 0 18px; padding: 0; font-size: 13px;">${items.map(x => `<li>${escapeHtml(x)}</li>`).join("")}</ul></div>`;
        };
        const prepHtml = prep ? `
          <div class="kv-box">
            <div class="row" style="justify-content: space-between; align-items: center; margin-bottom: 6px;">
              <strong>${escapeHtml(t("ui.jobs.interview_prep_title", {}, "Interview Prep & Company Brief"))}</strong>
              <button type="button" class="secondary sm" ${genPrep ? "disabled" : ""} onclick="generateJobInterviewPrep(${j.id}, true)">
                ${genPrep ? `<span class="spinner"></span> ` : ""}${escapeHtml(t("ui.jobs.interview_prep_regenerate_btn", {}, "Regenerate Prep"))}
              </button>
            </div>
            ${prep.company_brief ? `<div style="font-size: 13px; line-height: 1.5;"><strong>${escapeHtml(t("ui.jobs.interview_prep_company_brief", {}, "Company Brief"))}:</strong> ${escapeHtml(prep.company_brief)}</div>` : ""}
            ${prepListHtml(t("ui.jobs.interview_prep_questions", {}, "Likely Questions"), prep.likely_questions)}
            ${prepListHtml(t("ui.jobs.interview_prep_talking_points", {}, "Talking Points"), prep.talking_points)}
            ${prepListHtml(t("ui.jobs.interview_prep_ask", {}, "Questions to Ask"), prep.questions_to_ask)}
          </div>
        ` : `
          <div class="kv-box">
            <div class="row" style="justify-content: space-between; align-items: center;">
              <strong>${escapeHtml(t("ui.jobs.interview_prep_title", {}, "Interview Prep & Company Brief"))}</strong>
              <button type="button" class="secondary sm" ${genPrep ? "disabled" : ""} onclick="generateJobInterviewPrep(${j.id}, false)">
                ${genPrep ? `<span class="spinner"></span> ${escapeHtml(t("ui.jobs.interview_prep_generating", {}, "Generating..."))}` : escapeHtml(t("ui.jobs.interview_prep_generate_btn", {}, "Generate Interview Prep"))}
              </button>
            </div>
          </div>
        `;
        return `<div class="job-tab-panel">${outreachHtml}${prepHtml}</div>`;
      }
      return "";
    }

    function renderJobs() {
      const box = document.getElementById("jobsList");
      const list = sortJobsList(getFilteredJobs(activeJobFilter));
      if (!list.length) {
        box.innerHTML = `<div class="card"><p class="muted" style="margin:0;">${escapeHtml(t("ui.jobs.empty", {}, "No jobs found for this filter."))}</p></div>`;
        return;
      }
      box.innerHTML = list.map(j => {
        const jobUrl = safeUrl(j.url);
        const isOpen = j.status === "OPEN" || j.status === "DISCOVERED";
        const isReeval = reevaluatingJobs.has(j.id);
        const activeTab = openJobCardTab[j.id] === undefined ? "ai" : openJobCardTab[j.id];
        const isCompEnriching = j.company && j.company.enrichment_status === "enriching";
        const isAppliedByUser = j.status === "APPLIED" && j.application_source === "applied_by_user";
        const isSkipped = j.status === "SKIPPED_BY_USER";
        const isFailed = j.status === "FAILED";
        const isReady = j.status === "READY_TO_SUBMIT";
        const primaryActionHtml = isOpen
          ? (j.apply_type === "external"
            ? `<button class="success sm" onclick="markJobApplied(${j.id})">${escapeHtml(t("ui.jobs.mark_applied_btn", {}, "Mark Applied"))}</button>`
            : `<button class="success sm" onclick="openApplyModal(${j.id})">${escapeHtml(t("ui.jobs.choose_cv_apply_btn", {}, "Easy Apply"))}</button>`)
          : (isReady
            ? `<button class="success sm" onclick="confirmJobSubmitted(${j.id})">${escapeHtml(t("ui.jobs.confirm_submitted_btn", {}, "✓ Submitted"))}</button>
               <button class="secondary sm" onclick="cancelJobReady(${j.id})">${escapeHtml(t("ui.jobs.cancel_ready_btn", {}, "Cancel"))}</button>`
            : (isAppliedByUser && j.apply_type === "external"
              ? `<button class="sm btn-applied-undo" onclick="unmarkJobApplied(${j.id})" title="${escapeHtml(t("ui.jobs.unmark_applied_title", {}, "Click to undo applied status"))}">✓ ${escapeHtml(t("ui.jobs.unmark_applied_btn", {}, "Undo Applied"))}</button>`
              : (isFailed
                ? (j.apply_type === "external"
                  ? `<button class="success sm" onclick="markJobApplied(${j.id})">${escapeHtml(t("ui.jobs.retry_btn", {}, "Retry"))}</button>`
                  : `<button class="success sm" onclick="openApplyModal(${j.id})">↻ ${escapeHtml(t("ui.jobs.retry_btn", {}, "Retry"))}</button>`)
                : "")));
        const skipBtnHtml = isSkipped
          ? `<button class="secondary sm" onclick="unskipJob(${j.id})" title="${escapeHtml(t("ui.jobs.unskip_title", {}, "Restore this job back to open"))}">↩ ${escapeHtml(t("ui.jobs.unskip_btn", {}, "Undo Skip"))}</button>`
          : (j.status !== "APPLIED"
            ? `<button class="danger sm" onclick="skipJob(${j.id})">${escapeHtml(t("ui.jobs.skip_btn", {}, "Skip"))}</button>`
            : "");
        const failedErrorHtml = (isFailed && j.last_error)
          ? `<div class="inline-error" style="margin-top:8px;"><strong>${escapeHtml(t("ui.jobs.failed_prefix", {}, "Failed:"))}</strong> ${escapeHtml(j.last_error)}</div>`
          : "";
        const reevalBtnHtml = `
          <div class="reeval-menu-wrap">
            <button type="button" class="secondary sm" ${isReeval ? "disabled" : ""} onclick="toggleReevalMenu(event, 'job-${j.id}')" title="${escapeHtml(t("ui.jobs.reevaluate_btn", {}, "Re-evaluate"))}">
              ${isReeval ? `<span class="spinner"></span> ` : "↻ "}${escapeHtml(t("ui.jobs.reevaluate_btn", {}, "Re-evaluate"))} ▾
            </button>
            <div id="reevalMenu-job-${j.id}" class="reeval-menu hidden" role="menu">
              <button type="button" class="reeval-menu-item" onclick="reevaluateJob(${j.id}, 'job')">${escapeHtml(t("ui.jobs.reevaluate_job", {}, "Job Match Only"))}</button>
              <button type="button" class="reeval-menu-item" onclick="reevaluateJob(${j.id}, 'company')">${escapeHtml(t("ui.jobs.reevaluate_company", {}, "Company Fit Only"))}</button>
              <button type="button" class="reeval-menu-item" onclick="reevaluateJob(${j.id}, 'both')">${escapeHtml(t("ui.jobs.reevaluate_both", {}, "Both (Job + Company)"))}</button>
            </div>
          </div>
        `;
        return `
          <div class="card">
            <div class="row" style="justify-content: space-between; align-items: flex-start;">
              <div class="row" style="gap: 10px; align-items: flex-start; flex: 1 1 260px; min-width: 0; flex-wrap: nowrap;">
                ${companyLogoHtml(j.company_name, j.company?.logo_url, 36)}
                <div style="flex: 1; min-width: 0;">
                  <div class="row" style="gap: 8px; align-items: center;">
                    <a href="${jobUrl}" target="_blank" rel="noopener noreferrer" style="font-size: 16px; font-weight: 700;">${escapeHtml(j.title)} ↗</a>
                    ${isReeval ? `<span class="badge badge-blue"><span class="spinner"></span> ${escapeHtml(t("ui.jobs.reevaluating", {}, "Re-evaluating..."))}</span>` : scoreBadgeHtml(j.score)}
                    ${jobPrimaryStatusBadgeHtml(j)}
                  </div>
                  <div class="row" style="gap: 8px; align-items: center; flex-wrap: wrap; margin-top: 4px; font-size: 13px; color: var(--text-soft);">
                    <strong>${escapeHtml(j.company_name || "")}</strong>
                    ${companyScoreBadgeHtml(j)}
                    ${applyTypeBadgeHtml(j.apply_type)}
                    ${j.location ? `<span class="muted">• ${escapeHtml(j.location)}</span>` : ""}
                    ${formatPostedDateHtml(j)}
                  </div>
                </div>
              </div>
              <div class="row">
                ${primaryActionHtml}
                ${reevalBtnHtml}
                ${skipBtnHtml}
              </div>
            </div>
            <div class="job-tabs-bar" role="tablist">
              <button type="button" class="job-tab-btn ${activeTab === "ai" ? "active" : ""}" onclick="toggleJobCardTab(${j.id}, 'ai')">
                ${escapeHtml(t("ui.jobs.tab_ai_match", {}, "AI Match Analysis"))}
              </button>
              <button type="button" class="job-tab-btn ${activeTab === "desc" ? "active" : ""}" onclick="toggleJobCardTab(${j.id}, 'desc')">
                ${escapeHtml(t("ui.jobs.tab_description", {}, "Job Description"))}
              </button>
              <button type="button" class="job-tab-btn ${activeTab === "company" ? "active" : ""}" onclick="toggleJobCardTab(${j.id}, 'company')">
                ${isCompEnriching ? `<span class="spinner"></span>` : ""}${escapeHtml(t("ui.jobs.tab_company", {}, "Company Info"))}
              </button>
              <button type="button" class="job-tab-btn ${activeTab === "outreach" ? "active" : ""}" onclick="toggleJobCardTab(${j.id}, 'outreach')">
                ${escapeHtml(t("ui.jobs.tab_outreach", {}, "Cover Letter"))}
              </button>
            </div>
            ${failedErrorHtml}
            ${renderJobTabPanel(j, activeTab)}
            ${renderHumanInputForm(j)}
            <div id="transitions-${j.id}" class="audit-box hidden"></div>
          </div>
        `;
      }).join("");
    }

    async function loadJobs() {
      const res = await api("/api/jobs");
      if (!res.ok) return;
      const data = await res.json();
      companyAiEnabled = Boolean(data.company_ai_enabled);
      allJobs = data.jobs || [];
      renderJobFilters();
      renderJobs();
      loadAnalyticsSummary();

      const hasPending = allJobs.some(j => j.company && j.company.enrichment_status === "enriching");
      if (hasPending && !enrichmentPollTimer) {
        enrichmentPollTimer = setTimeout(() => {
          enrichmentPollTimer = null;
          loadJobs();
        }, 6000);
      }
    }

    async function submitJobAnswers(jobId) {
      const inputs = document.querySelectorAll(`input[data-job-id="${jobId}"]`);
      const answers = {};
      const labels = {};
      inputs.forEach(inp => {
        const fid = inp.getAttribute("data-field-id");
        const label = inp.getAttribute("data-field-label");
        if (inp.value.trim()) {
          answers[fid] = inp.value.trim();
          labels[fid] = label;
        }
      });
      if (!Object.keys(answers).length) return;
      const res = await api(`/api/jobs/${jobId}/answer`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ answers, labels })
      });
      if (res.ok) {
        showToast(t("ui.toast.answer_saved", {}, "Answer saved to Q&A memory."), "success");
        await Promise.all([loadJobs(), loadQAMemory()]);
      }
    }

    async function toggleTransitions(jobId) {
      const box = document.getElementById(`transitions-${jobId}`);
      if (!box) return;
      if (!box.classList.contains("hidden")) {
        box.classList.add("hidden");
        return;
      }
      box.innerHTML = `<span class="muted">...</span>`;
      box.classList.remove("hidden");
      const res = await api(`/api/jobs/${jobId}/transitions`);
      if (!res.ok) {
        box.classList.add("hidden");
        return;
      }
      const data = await res.json();
      const rows = data.transitions || [];
      box.innerHTML = rows.map(tRow => `
        <div class="audit-item">
          <div class="row" style="justify-content: space-between;">
            <span><strong>${escapeHtml(tRow.from_status || "-")}</strong> → <strong>${escapeHtml(tRow.to_status)}</strong></span>
            <span class="muted" style="font-size: 11px;">${formatDate(tRow.created_at)} • ${escapeHtml(tRow.actor || "")}</span>
          </div>
          ${tRow.reason ? `<div class="muted" style="font-size: 12px;">${escapeHtml(tRow.reason)}</div>` : ""}
        </div>
      `).join("") || `<span class="muted">-</span>`;
    }

    let linkedInResumesState = { resumes: [], synced_at: null };

    function renderLinkedinCvOptions() {
      const sel = document.getElementById("applyLinkedinCvSelect");
      if (!sel) return;
      const prevVal = sel.value;
      const items = Array.isArray(linkedInResumesState.resumes) ? linkedInResumesState.resumes : [];
      sel.innerHTML = [
        `<option value="">${escapeHtml(t("ui.jobs.linkedin_cv_last_used", {}, "Last used CV on LinkedIn (default)"))}</option>`,
        ...items.map(r => `<option value="${escapeHtml(r.name)}">${escapeHtml(r.name)}</option>`)
      ].join("");
      if (prevVal && items.some(r => r.name === prevVal)) {
        sel.value = prevVal;
      }
      const tsEl = document.getElementById("applyLinkedinSyncedAt");
      if (tsEl) {
        tsEl.textContent = linkedInResumesState.synced_at
          ? `${formatDate(linkedInResumesState.synced_at)} • ${items.length} CV`
          : "";
      }
    }

    async function loadLinkedinResumes() {
      try {
        const res = await api("/api/linkedin/resumes");
        if (!res.ok) return;
        linkedInResumesState = await res.json();
        renderLinkedinCvOptions();
      } catch (_err) {}
    }

    async function syncLinkedinResumes() {
      const btn = document.getElementById("syncLinkedinCvsBtn");
      showInlineError("applyModalError", "");
      if (btn) {
        btn.disabled = true;
        btn.innerHTML = `<span class="spinner"></span> ${escapeHtml(t("ui.jobs.syncing_linkedin_cvs", {}, "Syncing..."))}`;
      }
      try {
        const res = await api("/api/linkedin/resumes/sync", { method: "POST" });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          const msg = t("ui.toast.linkedin_cvs_sync_failed", { error: data.detail || res.statusText }, `Could not sync LinkedIn CVs: ${data.detail || res.statusText}`);
          showInlineError("applyModalError", msg);
          showToast(msg, "error");
          return;
        }
        linkedInResumesState = { resumes: data.resumes || [], synced_at: data.synced_at || null };
        renderLinkedinCvOptions();
        showToast(t("ui.toast.linkedin_cvs_synced", { count: data.count ?? (data.resumes || []).length }, `Synced ${data.count ?? 0} LinkedIn CV(s).`), "success");
      } catch (err) {
        const msg = t("ui.toast.linkedin_cvs_sync_failed", { error: err?.message || String(err) }, `Could not sync LinkedIn CVs: ${err}`);
        showInlineError("applyModalError", msg);
        showToast(msg, "error");
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.innerHTML = `↻ <span>${escapeHtml(t("ui.jobs.sync_linkedin_cvs_btn", {}, "Sync LinkedIn CVs"))}</span>`;
        }
      }
    }

    async function openApplyModal(jobId) {
      applyModalJobId = jobId;
      applyModalTailoredVersionId = cvVersionsByJob[jobId]?.id || null;
      showInlineError("applyModalError", "");
      const job = allJobs.find(j => j.id === jobId);
      document.getElementById("applyModalJobSubtitle").textContent = job ? `${job.title} — ${job.company_name}` : "";
      const sel = document.getElementById("applyExistingCvSelect");
      const versions = Object.values(window.cvVersionsMap || {}).sort((a, b) => b.id - a.id);
      sel.innerHTML = versions.map(v => `<option value="${v.id}">${escapeHtml(v.name)}${v.is_tailored ? " (Tailored)" : ""}</option>`).join("")
        || `<option value="">${escapeHtml(t("ui.cv.empty_versions", {}, "No CV versions saved yet."))}</option>`;
      if (applyModalTailoredVersionId) {
        sel.value = String(applyModalTailoredVersionId);
        document.getElementById("applyModalTailorPreviewBtn").classList.remove("hidden");
      } else {
        document.getElementById("applyModalTailorPreviewBtn").classList.add("hidden");
      }
      document.getElementById("applyTailorStatus").textContent = "";
      document.querySelector('input[name="applyCvMode"][value="linkedin"]').checked = true;
      renderLinkedinCvOptions();
      onApplyModeChange();
      document.getElementById("applyModal").classList.remove("hidden");
      loadLinkedinResumes();
    }

    function closeApplyModal() {
      document.getElementById("applyModal").classList.add("hidden");
      applyModalJobId = null;
    }

    function onApplyModeChange() {
      const mode = document.querySelector('input[name="applyCvMode"]:checked')?.value || "linkedin";
      document.getElementById("applyLinkedinPanel").classList.toggle("hidden", mode !== "linkedin");
      document.getElementById("applyExistingPanel").classList.toggle("hidden", mode !== "existing");
      document.getElementById("applyTailorPanel").classList.toggle("hidden", mode !== "tailor");
    }

    function previewSelectedApplyCV() {
      const vid = Number(document.getElementById("applyExistingCvSelect").value);
      if (vid) openPdfPreviewModal(vid);
    }

    function previewTailoredApplyCV() {
      if (applyModalTailoredVersionId) openPdfPreviewModal(applyModalTailoredVersionId);
    }

    async function tailorInApplyModal() {
      if (!applyModalJobId) return;
      showInlineError("applyModalError", "");
      const btn = document.getElementById("applyModalTailorBtn");
      const st = document.getElementById("applyTailorStatus");
      btn.disabled = true;
      btn.innerHTML = `<span class="spinner"></span> ...`;
      try {
        const res = await api(`/api/cv/tailor/${applyModalJobId}`, { method: "POST" });
        if (!res.ok) {
          const errMsg = res._errorMessage || t("ui.toast.error_generic", {}, "Operation failed.");
          showInlineError("applyModalError", errMsg);
          showToast(errMsg, "error");
          return;
        }
        const data = await res.json();
        applyModalTailoredVersionId = data.resume_version_id;
        await loadCVVersions();
        document.getElementById("applyModalTailorPreviewBtn").classList.remove("hidden");
        st.textContent = t("ui.toast.cv_tailored", {}, "Tailored CV generated.");
        showToast(t("ui.toast.cv_tailored", {}, "Tailored CV generated."), "success");
      } catch (err) {
        const errMsg = err?.message || t("ui.toast.error_generic", {}, "Operation failed.");
        showInlineError("applyModalError", errMsg);
        showToast(errMsg, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = t("ui.jobs.tailor_btn", {}, "Tailor CV");
      }
    }

    async function submitApplyModal() {
      if (!applyModalJobId) return;
      showInlineError("applyModalError", "");
      const mode = document.querySelector('input[name="applyCvMode"]:checked')?.value || "linkedin";
      let bodyPayload;
      if (mode === "linkedin") {
        const liName = (document.getElementById("applyLinkedinCvSelect")?.value || "").trim();
        bodyPayload = liName
          ? { resume_source: "linkedin_named", linkedin_resume_name: liName }
          : { resume_source: "linkedin_default" };
      } else {
        const rvId = mode === "tailor"
          ? applyModalTailoredVersionId
          : (Number(document.getElementById("applyExistingCvSelect").value) || null);
        bodyPayload = { resume_source: "app_cv", resume_version_id: rvId };
      }
      const btn = document.getElementById("applyModalConfirmBtn");
      btn.disabled = true;
      btn.innerHTML = `<span class="spinner"></span> ...`;
      try {
        const res = await api(`/api/jobs/${applyModalJobId}/approve`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(bodyPayload)
        });
        if (res.ok) {
          const data = await res.json();
          if (data.dry_run) {
            showToast(t("ui.toast.dry_run_preview_done", {}, "Test mode preview completed — no real application was sent."), "info");
          } else if (data.status === "READY_TO_SUBMIT") {
            showToast(t("ui.toast.ready_to_submit_done", {}, "Prepared for submission. Confirm once you submit on LinkedIn."), "success");
          } else {
            showToast(t("ui.toast.job_approved", {}, "Application processed."), "success");
          }
          closeApplyModal();
          loadJobs();
        } else {
          const errMsg = res._errorMessage || t("ui.toast.error_generic", {}, "Operation failed.");
          showInlineError("applyModalError", errMsg);
          showToast(errMsg, "error");
        }
      } catch (err) {
        const errMsg = err?.message || t("ui.toast.error_generic", {}, "Operation failed.");
        showInlineError("applyModalError", errMsg);
        showToast(errMsg, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = t("ui.jobs.apply_now_btn", {}, "Apply Now");
      }
    }

    async function approveJob(id) {
      const res = await api(`/api/jobs/${id}/approve`, { method: "POST" });
      if (res.ok) {
        showToast(t("ui.toast.job_approved", {}, "Application processed."), "success");
        loadJobs();
      }
    }

    async function confirmJobSubmitted(jobId) {
      const res = await api(`/api/jobs/${jobId}/confirm-submitted`, { method: "POST" });
      if (res.ok) {
        showToast(t("ui.toast.job_approved", {}, "Application processed."), "success");
        await loadJobs();
      }
    }

    async function cancelJobReady(jobId) {
      const res = await api(`/api/jobs/${jobId}/cancel-ready`, { method: "POST" });
      if (res.ok) {
        await loadJobs();
      }
    }

    async function markJobApplied(jobId) {
      const res = await api(`/api/jobs/${jobId}/mark-applied`, { method: "POST" });
      if (res.ok) {
        await loadJobs();
      }
    }

    async function unmarkJobApplied(jobId) {
      const res = await api(`/api/jobs/${jobId}/unmark-applied`, { method: "POST" });
      if (res.ok) {
        await loadJobs();
      }
    }

    async function skipJob(id) {
      const res = await api(`/api/jobs/${id}/skip`, { method: "POST" });
      if (res.ok) {
        showToast(t("ui.toast.job_skipped", {}, "Job skipped."));
        loadJobs();
      }
    }

    async function unskipJob(id) {
      const res = await api(`/api/jobs/${id}/unskip`, { method: "POST" });
      if (res.ok) {
        showToast(t("ui.toast.job_unskipped", {}, "Job restored to open."), "success");
        loadJobs();
      }
    }

    async function tailorCV(id) {
      const res = await api(`/api/cv/tailor/${id}`, { method: "POST" });
      if (res.ok) {
        showToast(t("ui.toast.cv_tailored", {}, "Tailored CV generated."), "success");
        await loadCVVersions();
        renderJobs();
      }
    }

    function openCvUploadModal() {
      document.getElementById("cvFile").value = "";
      showInlineError("cvUploadError", "");
      document.getElementById("cvEditorWrap").classList.add("hidden");
      document.getElementById("cvUploadModal").classList.remove("hidden");
    }

    function closeCvUploadModal() {
      document.getElementById("cvUploadModal").classList.add("hidden");
    }

    let currentPreviewBlobUrl = null;

    async function openPdfPreviewModal(versionId) {
      const v = (window.cvVersionsMap || {})[versionId];
      document.getElementById("pdfPreviewTitle").textContent = v ? `${v.name}` : t("ui.cv.preview_title", {}, "CV Preview");
      document.getElementById("pdfPreviewDownloadBtn").onclick = () => downloadCVVersion(versionId);
      showInlineError("pdfPreviewError", "");
      const frame = document.getElementById("pdfPreviewFrame");
      frame.classList.remove("hidden");
      frame.src = "about:blank";
      document.getElementById("pdfPreviewModal").classList.remove("hidden");
      try {
        const res = await api(`/api/cv/preview/${versionId}`);
        if (!res.ok) {
          const errMsg = res._errorMessage || t("ui.toast.error_generic", {}, "Operation failed.");
          frame.classList.add("hidden");
          showInlineError("pdfPreviewError", errMsg);
          showToast(errMsg, "error");
          return;
        }
        const blob = await res.blob();
        if (currentPreviewBlobUrl) URL.revokeObjectURL(currentPreviewBlobUrl);
        currentPreviewBlobUrl = URL.createObjectURL(blob);
        frame.src = currentPreviewBlobUrl;
      } catch (err) {
        const errMsg = err?.message || t("ui.toast.error_generic", {}, "Operation failed.");
        frame.classList.add("hidden");
        showInlineError("pdfPreviewError", errMsg);
        showToast(errMsg, "error");
      }
    }

    function closePdfPreviewModal() {
      document.getElementById("pdfPreviewModal").classList.add("hidden");
      document.getElementById("pdfPreviewFrame").src = "about:blank";
      if (currentPreviewBlobUrl) {
        URL.revokeObjectURL(currentPreviewBlobUrl);
        currentPreviewBlobUrl = null;
      }
    }

    async function deleteCVVersion(versionId) {
      if (!window.confirm(t("ui.cv.delete_confirm", {}, "Delete this CV version? Past application records will be kept."))) {
        return;
      }
      const res = await api(`/api/cv/versions/${versionId}`, { method: "DELETE" });
      if (res.ok) {
        showToast(t("ui.toast.cv_deleted", {}, "CV version deleted."), "success");
        await Promise.all([loadCVVersions(), loadCVStatus()]);
      }
    }

    async function uploadCV() {
      showInlineError("cvUploadError", "");
      const file = document.getElementById("cvFile").files[0];
      if (!file) {
        const msg = t("ui.cv.select_file_first", {}, "Please select a CV file first.");
        showInlineError("cvUploadError", msg);
        showToast(msg, "error");
        return;
      }
      const btn = document.getElementById("uploadCvBtn");
      btn.disabled = true;
      btn.innerHTML = `<span class="spinner"></span> ...`;
      try {
        const fd = new FormData();
        fd.append("file", file);
        const res = await api("/api/cv/upload", { method: "POST", body: fd });
        if (res.ok) {
          const uploadData = await res.json();
          populateCVEditor({ has_profile: true, parsed_resume_json: uploadData.canonical_resume });
          showToast(t("ui.toast.cv_uploaded", {}, "CV uploaded and parsed."), "success");
          await loadCVStatus();
        } else {
          const errMsg = res._errorMessage || t("ui.toast.error_generic", {}, "Operation failed.");
          showInlineError("cvUploadError", errMsg);
          showToast(errMsg, "error");
        }
      } catch (err) {
        const errMsg = err?.message || t("ui.toast.error_generic", {}, "Operation failed.");
        showInlineError("cvUploadError", errMsg);
        showToast(errMsg, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = t("ui.cv.upload_btn", {}, "Upload & Parse");
      }
    }

    function populateCVEditor(data) {
      const wrap = document.getElementById("cvEditorWrap");
      if (!data.has_profile) {
        wrap.classList.add("hidden");
        return;
      }
      wrap.classList.remove("hidden");
      let parsed = data.parsed_resume_json;
      if (typeof parsed === "string") {
        try { parsed = JSON.parse(parsed); } catch (_) { parsed = {}; }
      }
      parsed = parsed && typeof parsed === "object" ? parsed : {};
      document.getElementById("cvFullName").value = parsed.full_name || data.full_name || "";
      document.getElementById("cvEmail").value = parsed.email || data.email || "";
      document.getElementById("cvPhone").value = parsed.phone || data.phone || "";
      document.getElementById("cvLocation").value = parsed.location || data.location || "";
      document.getElementById("cvSummary").value = parsed.summary || parsed.headline || "";
      const skillsArr = Array.isArray(parsed.skills) ? parsed.skills : [];
      document.getElementById("cvSkills").value = skillsArr.join(", ");
      currentParsedCV = JSON.parse(JSON.stringify(parsed));
    }

    let onboardingHealthOk = false;
    let sseConnection = null;
    let sseRefreshTimer = null;

    function dismissOnboardingBanner() {
      localStorage.setItem("jobflow_onboarding_dismissed", "1");
      const banner = document.getElementById("onboardingBanner");
      if (banner) banner.classList.add("hidden");
    }

    function openOnboardingStep(stepNum) {
      if (stepNum === 1) {
        if (healthInfo && healthInfo.in_docker) {
          const host = window.location.hostname || "localhost";
          window.open(`http://${host}:6080/`, "_blank", "noopener,noreferrer");
        } else {
          showTab("settings");
          if (typeof checkSingleHealth === "function") {
            checkSingleHealth("linkedin");
          }
        }
      } else if (stepNum === 2) {
        showTab("settings");
      } else if (stepNum === 3) {
        showTab("cv");
      } else if (stepNum === 4) {
        showTab("jobs");
        const kw = document.getElementById("scanKeywords");
        if (kw) kw.focus();
      }
    }

    function updateOnboardingBanner(cvData) {
      const banner = document.getElementById("onboardingBanner");
      if (!banner) return;
      if (localStorage.getItem("jobflow_onboarding_dismissed") === "1") {
        banner.classList.add("hidden");
        return;
      }
      const cv = cvData || currentCVStatus || {};
      const hasLinkedIn = Boolean(
        onboardingHealthOk ||
        (Array.isArray(allJobs) && allJobs.length > 0) ||
        (typeof linkedInResumesState !== "undefined" && Array.isArray(linkedInResumesState?.resumes) && linkedInResumesState.resumes.length > 0)
      );
      const apis = (typeof aiSettingsState !== "undefined" && aiSettingsState && Array.isArray(aiSettingsState.apis)) ? aiSettingsState.apis : [];
      const hasApi = apis.some(a => a && (a.has_key || a.api_key_masked || a.provider === "ollama"));
      const hasCvConfirmed = Boolean(cv.is_confirmed);
      const hasScanned = Boolean((Array.isArray(allJobs) && allJobs.length > 0));

      const doneFlags = [hasLinkedIn, hasApi, hasCvConfirmed, hasScanned];
      if (doneFlags.every(Boolean)) {
        banner.classList.add("hidden");
        return;
      }
      banner.classList.remove("hidden");
      const firstPendingIdx = doneFlags.findIndex(v => !v);
      doneFlags.forEach((isDone, idx) => {
        const el = document.getElementById(`step-${idx + 1}`);
        if (!el) return;
        const numEl = el.querySelector(".step-num");
        el.className = `step ${isDone ? "done" : (idx === firstPendingIdx ? "active" : "")}`;
        if (numEl) numEl.textContent = isDone ? "✓" : String(idx + 1);
      });
    }

    function renderBrowserBusyPill(status) {
      const pill = document.getElementById("browserBusyPill");
      if (!pill) return;
      if (!status || !status.busy || !status.active) {
        pill.classList.add("hidden");
        pill.textContent = "";
        return;
      }
      const typeKey = `ui.jobs.browser_task_${status.active.task_type}`;
      const taskLabel = t(typeKey, {}, status.active.label || status.active.task_type || "Working");
      const prefix = t("ui.jobs.browser_busy_label", {}, "Browser");
      const queuedPart = status.queued_count > 0
        ? ` (${t("ui.jobs.browser_queued_suffix", { count: status.queued_count }, `+${status.queued_count} queued`)})`
        : "";
      pill.textContent = `${prefix}: ${taskLabel}${queuedPart}`;
      pill.classList.remove("hidden");
    }

    function connectEventStream() {
      if (typeof EventSource === "undefined" || sseConnection) return;
      try {
        const es = new EventSource("/api/events");
        sseConnection = es;
        es.addEventListener("browser_status", (e) => {
          try {
            renderBrowserBusyPill(JSON.parse(e.data));
          } catch (_) {}
        });
        es.addEventListener("job_updated", () => {
          if (sseRefreshTimer) clearTimeout(sseRefreshTimer);
          sseRefreshTimer = setTimeout(() => { loadJobs(); }, 250);
        });
        es.addEventListener("company_updated", () => {
          if (sseRefreshTimer) clearTimeout(sseRefreshTimer);
          sseRefreshTimer = setTimeout(() => { loadJobs(); }, 350);
        });
        es.addEventListener("scan_progress", (e) => {
          try {
            const payload = JSON.parse(e.data);
            if (typeof renderScanLivePanel === "function") renderScanLivePanel(payload);
          } catch (_) {}
        });
        es.onerror = () => {
          try { es.close(); } catch (_) {}
          sseConnection = null;
          setTimeout(connectEventStream, 5000);
        };
      } catch (_) {}
    }

    function renderCVBadge(data) {
      const badge = document.getElementById("cvConfirmedBadge");
      if (!badge) return;
      if (!data.has_profile) {
        badge.textContent = t("ui.cv.unconfirmed_badge", {}, "Pending Confirmation");
        badge.className = "badge";
      } else if (data.is_confirmed) {
        badge.textContent = t("ui.cv.confirmed_badge", {}, "Confirmed");
        badge.className = "badge badge-green";
      } else {
        badge.textContent = t("ui.cv.unconfirmed_badge", {}, "Pending Confirmation");
        badge.className = "badge badge-amber";
      }
    }

    let currentParsedCV = null;

    async function confirmCV() {
      showInlineError("cvUploadError", "");
      let overrides = currentParsedCV ? JSON.parse(JSON.stringify(currentParsedCV)) : {};
      const fullName = document.getElementById("cvFullName").value.trim();
      const email = document.getElementById("cvEmail").value.trim();
      const phone = document.getElementById("cvPhone").value.trim();
      const location = document.getElementById("cvLocation").value.trim();
      const summary = document.getElementById("cvSummary").value.trim();
      const skillsText = document.getElementById("cvSkills").value.trim();

      if (fullName) overrides.full_name = fullName;
      if (email) overrides.email = email;
      if (phone) overrides.phone = phone;
      if (location) overrides.location = location;
      if (summary) overrides.summary = summary;
      if (skillsText) {
        overrides.skills = skillsText.split(",").map(s => s.trim()).filter(Boolean);
      }

      const btn = document.getElementById("confirmCvBtn");
      btn.disabled = true;
      btn.innerHTML = `<span class="spinner"></span> ...`;
      try {
        const res = await api("/api/cv/confirm", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ overrides })
        });
        if (res.ok) {
          showToast(t("ui.toast.cv_confirmed", {}, "Profile confirmed."), "success");
          closeCvUploadModal();
          await Promise.all([loadCVStatus(), loadCVVersions()]);
        } else {
          const errMsg = res._errorMessage || t("ui.toast.error_generic", {}, "Operation failed.");
          showInlineError("cvUploadError", errMsg);
          showToast(errMsg, "error");
        }
      } catch (err) {
        const errMsg = err?.message || t("ui.toast.error_generic", {}, "Operation failed.");
        showInlineError("cvUploadError", errMsg);
        showToast(errMsg, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = t("ui.cv.confirm_btn", {}, "Confirm Profile");
      }
    }

    async function loadCVStatus() {
      const res = await api("/api/cv/status");
      if (!res.ok) return;
      const data = await res.json();
      currentCVStatus = data;
      renderCVBadge(data);
      populateCVEditor(data);
      updateOnboardingBanner(data);
    }

    function renderCVVersions() {
      const versions = Object.values(window.cvVersionsMap || {}).sort((a, b) => b.id - a.id);
      const countEl = document.getElementById("cvVersionsCount");
      if (countEl) countEl.textContent = versions.length > 0 ? `(${versions.length})` : "";
      const box = document.getElementById("cvVersionsList");
      if (!box) return;
      if (!versions.length) {
        box.innerHTML = `<p class="muted" style="margin:0;">${escapeHtml(t("ui.cv.empty_versions", {}, "No CV versions saved yet."))}</p>`;
        return;
      }
      box.innerHTML = versions.map(v => `
        <div class="list-row" id="cvRow-${v.id}">
          <div style="flex: 1 1 220px; min-width: 0;">
            <div class="row" style="gap: 6px; align-items: center;">
              <span id="cvTitleWrap-${v.id}" class="row" style="gap: 6px; align-items: center;">
                <a
                  href="#"
                  id="cvNameText-${v.id}"
                  onclick="event.preventDefault(); openPdfPreviewModal(${v.id})"
                  title="${escapeHtml(t("ui.cv.preview_btn", {}, "Preview"))}"
                  style="font-weight: 700;"
                >${escapeHtml(v.name)}</a>
                <button
                  type="button"
                  class="ghost sm"
                  onclick="startRenameCV(${v.id})"
                  title="${escapeHtml(t("ui.cv.rename_title", {}, "Rename"))}"
                  aria-label="${escapeHtml(t("ui.cv.rename_title", {}, "Rename"))}"
                  style="padding: 2px 6px; border: none; font-size: 13px;"
                >✏️</button>
              </span>
              <span class="badge ${v.is_tailored ? "badge-blue" : "badge-green"}">
                ${v.is_tailored ? `${escapeHtml(t("ui.cv.tailored_badge", {}, "Tailored"))}${v.job_id ? ` (#${v.job_id})` : ""}` : escapeHtml(t("ui.cv.base_badge", {}, "Base CV"))}
              </span>
              ${v.page_count ? `<span class="badge">${Number(v.page_count)} ${escapeHtml(t("ui.cv.pages_suffix", {}, "pages"))}</span>` : ""}
            </div>
            <div class="muted" style="font-size: 12px; margin-top: 2px;">${formatDate(v.created_at)}</div>
          </div>
          <button
            type="button"
            class="danger sm"
            onclick="deleteCVVersion(${v.id})"
            title="${escapeHtml(t("ui.cv.delete_btn", {}, "Delete"))}"
            aria-label="${escapeHtml(t("ui.cv.delete_btn", {}, "Delete"))}"
          >🗑️</button>
        </div>
      `).join("");
    }

    async function loadCVVersions() {
      const res = await api("/api/cv/versions");
      if (!res.ok) return;
      const data = await res.json();
      const versions = data.versions || [];
      cvVersionsByJob = {};
      window.cvVersionsMap = {};
      versions.forEach(v => {
        window.cvVersionsMap[v.id] = v;
        if (v.job_id && !cvVersionsByJob[v.job_id]) {
          cvVersionsByJob[v.job_id] = v;
        }
      });
      renderCVVersions();
    }

    function startRenameCV(versionId) {
      const v = (window.cvVersionsMap || {})[versionId];
      const currentName = v ? v.name : "";
      const wrap = document.getElementById(`cvTitleWrap-${versionId}`);
      if (!wrap) return;
      wrap.innerHTML = `
        <input
          id="cvRenameInput-${versionId}"
          type="text"
          value="${escapeHtml(currentName)}"
          style="padding: 4px 8px; font-size: 13px; width: 200px; max-width: 100%;"
          onkeydown="handleRenameKey(event, ${versionId})"
          onblur="commitRenameCV(${versionId})"
        />
        <button
          type="button"
          class="success sm"
          onmousedown="event.preventDefault(); commitRenameCV(${versionId})"
          title="${escapeHtml(t("ui.cv.save_btn", {}, "Save"))}"
          aria-label="${escapeHtml(t("ui.cv.save_btn", {}, "Save"))}"
          style="padding: 4px 8px;"
        >✓</button>
        <button
          type="button"
          class="ghost sm"
          onmousedown="event.preventDefault(); cancelRenameCV(${versionId})"
          title="${escapeHtml(t("ui.cv.cancel_btn", {}, "Cancel"))}"
          aria-label="${escapeHtml(t("ui.cv.cancel_btn", {}, "Cancel"))}"
          style="padding: 4px 8px;"
        >✕</button>
      `;
      const inp = document.getElementById(`cvRenameInput-${versionId}`);
      if (inp) {
        inp.focus();
        inp.select();
      }
    }

    function handleRenameKey(event, versionId) {
      if (event.key === "Enter") {
        event.preventDefault();
        commitRenameCV(versionId);
      } else if (event.key === "Escape") {
        event.preventDefault();
        cancelRenameCV(versionId);
      }
    }

    function cancelRenameCV(versionId) {
      const v = (window.cvVersionsMap || {})[versionId];
      const originalName = v ? v.name : "";
      const wrap = document.getElementById(`cvTitleWrap-${versionId}`);
      if (!wrap) return;
      wrap.innerHTML = `
        <a
          href="#"
          id="cvNameText-${versionId}"
          onclick="event.preventDefault(); openPdfPreviewModal(${versionId})"
          title="${escapeHtml(t("ui.cv.preview_btn", {}, "Preview"))}"
          style="font-weight: 700;"
        >${escapeHtml(originalName)}</a>
        <button
          type="button"
          class="ghost sm"
          onclick="startRenameCV(${versionId})"
          title="${escapeHtml(t("ui.cv.rename_title", {}, "Rename"))}"
          aria-label="${escapeHtml(t("ui.cv.rename_title", {}, "Rename"))}"
          style="padding: 2px 6px; border: none; font-size: 13px;"
        >✏️</button>
      `;
    }

    async function commitRenameCV(versionId) {
      const inp = document.getElementById(`cvRenameInput-${versionId}`);
      if (!inp) return;
      const v = (window.cvVersionsMap || {})[versionId];
      const originalName = v ? v.name : "";
      const newName = inp.value.trim();
      if (!newName || newName === originalName) {
        cancelRenameCV(versionId);
        return;
      }
      inp.disabled = true;
      const res = await api(`/api/cv/versions/${versionId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: newName })
      });
      if (res.ok) {
        showToast(t("ui.toast.cv_renamed", {}, "CV version renamed."), "success");
        await loadCVVersions();
      } else {
        cancelRenameCV(versionId);
      }
    }

    async function downloadCVVersion(versionId, name) {
      const v = (window.cvVersionsMap || {})[versionId];
      const fileName = name || (v ? v.name : "resume");
      const res = await api(`/api/cv/download/${versionId}`);
      if (!res.ok) return;
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${fileName}.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    }

    let inAppAlertsEnabled = localStorage.getItem("jobflow_in_app_alerts") !== "0";
    let browserNotifsEnabled = localStorage.getItem("jobflow_browser_notifs") !== "0";

    function playInAppChime() {
      try {
        const Ctx = window.AudioContext || window.webkitAudioContext;
        if (!Ctx) return;
        const ctx = new Ctx();
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "sine";
        osc.frequency.setValueAtTime(880, ctx.currentTime);
        gain.gain.setValueAtTime(0.05, ctx.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.18);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start();
        osc.stop(ctx.currentTime + 0.18);
      } catch (_) {}
    }

    function updateTabTitleBadge(unreadCount) {
      const baseTitle = t("ui.title", {}, "JobFlow AI — Job Application Panel");
      document.title = unreadCount > 0 ? `(${unreadCount}) ${baseTitle}` : baseTitle;
    }

    function renderNotifications() {
      const box = document.getElementById("notificationsList");
      if (!box) return;
      const items = currentNotifications;
      const unread = items.filter(n => !n.is_read);
      document.getElementById("notifCount").textContent = unread.length;
      updateTabTitleBadge(unread.length);
      box.innerHTML = items.map(n => `
        <div class="list-row">
          <div style="flex: 1 1 240px;">
            <strong>${escapeHtml(n.title)}</strong>
            <div style="font-size: 13px; color: var(--text-soft);">${escapeHtml(n.message)}</div>
            <div class="muted" style="font-size: 11px;">${formatDate(n.created_at)}</div>
          </div>
          ${!n.is_read
            ? `<button class="secondary sm" onclick="markRead(${n.id})">${escapeHtml(t("ui.notifications.mark_read_btn", {}, "Mark as Read"))}</button>`
            : `<span class="badge badge-green">${escapeHtml(t("ui.notifications.read_badge", {}, "Read"))}</span>`}
        </div>
      `).join("") || `<p class="muted" style="margin:0;">${escapeHtml(t("ui.notifications.empty", {}, "No notifications yet."))}</p>`;
    }

    async function loadNotifications() {
      updateNotifPermBadge();
      const res = await api("/api/notifications");
      if (!res.ok) return;
      const data = await res.json();
      currentNotifications = data.notifications || [];
      const unread = currentNotifications.filter(n => !n.is_read);
      if (!notificationsHydrated) {
        currentNotifications.forEach(n => seenNotifIds.add(n.id));
        notificationsHydrated = true;
      } else {
        const newlyArrived = [];
        unread.forEach(n => {
          if (!seenNotifIds.has(n.id)) {
            seenNotifIds.add(n.id);
            newlyArrived.push(n);
          }
        });
        if (newlyArrived.length > 0) {
          const useNative = window.isSecureContext && window.Notification && Notification.permission === "granted" && browserNotifsEnabled;
          const useInApp = inAppAlertsEnabled && (!window.isSecureContext || !window.Notification || Notification.permission !== "granted");
          const toShow = newlyArrived.slice(0, 2);
          toShow.forEach(n => {
            if (useNative) {
              new Notification(n.title, { body: n.message });
            } else if (useInApp) {
              showToast(`${n.title}: ${n.message}`, "info");
            }
          });
          if (useInApp) {
            playInAppChime();
          }
        }
      }
      renderNotifications();
    }

    async function markRead(id) {
      const res = await api(`/api/notifications/${id}/read`, { method: "POST" });
      if (res.ok) {
        showToast(t("ui.toast.notification_read", {}, "Notification marked as read."));
        loadNotifications();
      }
    }

    function updateNotifPermBadge() {
      const el = document.getElementById("notifPermBadge");
      const hintEl = document.getElementById("httpNotifHint");
      const btnEl = document.getElementById("enableNotifBtn");
      if (!el) return;
      if (!window.isSecureContext || !window.Notification) {
        if (hintEl) hintEl.classList.remove("hidden");
        if (inAppAlertsEnabled) {
          el.textContent = t("ui.notifications.in_app_alerts_active", {}, "In-App Live Alerts: On");
          el.className = "badge badge-green";
          if (btnEl) {
            btnEl.disabled = false;
            btnEl.textContent = t("ui.notifications.in_app_alerts_disable_btn", {}, "Disable Alerts");
          }
        } else {
          el.textContent = t("ui.notifications.in_app_alerts_off", {}, "In-App Live Alerts: Off");
          el.className = "badge";
          if (btnEl) {
            btnEl.disabled = false;
            btnEl.textContent = t("ui.notifications.in_app_alerts_enable_btn", {}, "Enable Alerts");
          }
        }
        return;
      }
      if (hintEl) hintEl.classList.add("hidden");
      if (Notification.permission === "granted") {
        if (browserNotifsEnabled) {
          el.textContent = t("ui.notifications.browser_enabled", {}, "Browser Notifications: On");
          el.className = "badge badge-green";
          if (btnEl) {
            btnEl.disabled = false;
            btnEl.textContent = t("ui.notifications.browser_disable_btn", {}, "Disable Notifications");
          }
        } else {
          el.textContent = t("ui.notifications.browser_off", {}, "Browser Notifications: Off");
          el.className = "badge";
          if (btnEl) {
            btnEl.disabled = false;
            btnEl.textContent = t("ui.notifications.enable_browser_btn", {}, "Enable Browser Notifications");
          }
        }
      } else if (Notification.permission === "denied") {
        el.textContent = t("ui.notifications.browser_denied", {}, "Browser Notifications Blocked");
        el.className = "badge badge-red";
        if (btnEl) {
          btnEl.disabled = true;
          btnEl.textContent = t("ui.notifications.browser_denied", {}, "Browser Notifications Blocked");
        }
      } else {
        el.textContent = t("ui.notifications.browser_off", {}, "Browser Notifications: Off");
        el.className = "badge badge-amber";
        if (btnEl) {
          btnEl.disabled = false;
          btnEl.textContent = t("ui.notifications.enable_browser_btn", {}, "Enable Browser Notifications");
        }
      }
    }

    async function enableBrowserNotifs() {
      if (!window.isSecureContext || !window.Notification) {
        inAppAlertsEnabled = !inAppAlertsEnabled;
        localStorage.setItem("jobflow_in_app_alerts", inAppAlertsEnabled ? "1" : "0");
        updateNotifPermBadge();
        showToast(
          inAppAlertsEnabled
            ? t("ui.notifications.in_app_alerts_turned_on", {}, "In-app live alerts enabled.")
            : t("ui.notifications.in_app_alerts_turned_off", {}, "In-app live alerts disabled."),
          inAppAlertsEnabled ? "success" : "info"
        );
        return;
      }
      if (Notification.permission === "granted") {
        browserNotifsEnabled = !browserNotifsEnabled;
        localStorage.setItem("jobflow_browser_notifs", browserNotifsEnabled ? "1" : "0");
        updateNotifPermBadge();
        showToast(
          browserNotifsEnabled
            ? t("ui.notifications.browser_turned_on", {}, "Browser notifications enabled.")
            : t("ui.notifications.browser_turned_off", {}, "Browser notifications disabled."),
          browserNotifsEnabled ? "success" : "info"
        );
        return;
      }
      const perm = await Notification.requestPermission();
      if (perm === "granted") {
        browserNotifsEnabled = true;
        localStorage.setItem("jobflow_browser_notifs", "1");
        showToast(t("ui.notifications.browser_turned_on", {}, "Browser notifications enabled."), "success");
      }
      updateNotifPermBadge();
    }

    function renderQAMemory() {
      const box = document.getElementById("qaMemoryList");
      if (!box) return;
      if (!currentQAMemory.length) {
        box.innerHTML = `<p class="muted" style="margin:0;">${escapeHtml(t("ui.notifications.qa_empty", {}, "No saved Q&A pairs yet."))}</p>`;
        return;
      }
      box.innerHTML = currentQAMemory.map(q => `
        <div class="list-row">
          <div style="flex: 1 1 240px;">
            <strong>${escapeHtml(q.question_label)}</strong>
            <span class="badge" style="margin-left: 6px;">${escapeHtml(t("ui.notifications.qa_usage_prefix", {}, "Used"))}: ${q.usage_count}</span>
            <div style="font-size: 13px; color: var(--text-soft); margin-top: 2px;">${escapeHtml(q.answer)}</div>
          </div>
          <button class="danger sm" onclick="deleteQAMemory(${q.id})">${escapeHtml(t("ui.notifications.qa_delete_btn", {}, "Delete"))}</button>
        </div>
      `).join("");
    }

    async function loadQAMemory() {
      const res = await api("/api/qa-memory");
      if (!res.ok) return;
      const data = await res.json();
      currentQAMemory = data.items || [];
      renderQAMemory();
    }

    async function deleteQAMemory(id) {
      const res = await api(`/api/qa-memory/${id}`, { method: "DELETE" });
      if (res.ok) loadQAMemory();
    }

    function renderScanRuns() {
      const box = document.getElementById("scanRunsList");
      if (!box) return;
      if (!currentScanRuns.length) {
        box.innerHTML = `<p class="muted" style="margin:0;">${escapeHtml(t("ui.notifications.runs_empty", {}, "No scan runs recorded yet."))}</p>`;
        return;
      }
      box.innerHTML = currentScanRuns.map(r => `
        <div class="list-row">
          <div>
            <strong>#${r.id} • ${escapeHtml(r.source)}</strong>
            <span class="badge ${r.status === "completed" ? "badge-green" : r.status === "failed" ? "badge-red" : "badge-amber"}" style="margin-left: 6px;">
              ${escapeHtml(r.status)}
            </span>
            <div class="muted" style="font-size: 12px;">
              ${escapeHtml(t("ui.notifications.runs_col_found", {}, "Found"))}: ${r.jobs_found} • ${escapeHtml(t("ui.notifications.runs_col_new", {}, "New"))}: ${r.jobs_new} • ${formatDate(r.started_at)}
            </div>
            ${r.error_message ? `<div style="font-size:12px;color:var(--badge-red-text);">${escapeHtml(r.error_message)}</div>` : ""}
          </div>
        </div>
      `).join("");
    }

    async function loadScanRuns() {
      const res = await api("/api/scan/runs");
      if (!res.ok) return;
      const data = await res.json();
      currentScanRuns = data.runs || [];
      renderScanRuns();
    }

    function renderCompanyProfileSummary(profileJson) {
      if (!profileJson || typeof profileJson !== "object") return "";
      const entries = Object.entries(profileJson).filter(([, v]) => v !== null && v !== undefined && v !== "");
      if (!entries.length) return "";
      const summary = entries.slice(0, 4).map(([k, v]) => {
        const val = Array.isArray(v) ? v.join(", ") : (typeof v === "object" ? JSON.stringify(v) : String(v));
        return `${escapeHtml(k)}: ${escapeHtml(val)}`;
      }).join(" • ");
      return `<div class="muted" style="font-size: 11px; margin-top: 4px;">${summary}</div>`;
    }

    const PREF_CATEGORIES = [
      { id: "pref-ai", labelKey: "ui.prefs.cat_ai", fallback: "AI" },
      { id: "pref-system", labelKey: "ui.prefs.cat_system", fallback: "System" }
    ];
    let activePrefCategory = localStorage.getItem("jobflow_pref_cat") || "pref-ai";
    let featureFallbackOpen = {};
    let aiSettingsState = {
      apis: [],
      max_apis: 10,
      feature_order: ["cv_parser", "company_qualifier", "job_matcher", "translator", "cv_tailor", "form_filler"],
      features: {},
      web_search_providers: { gemini: "google_search", openai: "web_search", anthropic: "web_search" }
    };
    let currentCompanyPolicy = { filter_mode: "blacklist_only", whitelist_prompt: "", blacklist_prompt: "", auto_add: true };
    let featureScannedModels = {};

    function renderPrefCategories() {
      const bar = document.getElementById("prefCategoryBar");
      if (!bar) return;
      bar.innerHTML = PREF_CATEGORIES.map(cat => `
        <button
          id="btn-${cat.id}"
          type="button"
          class="secondary tab-btn ${activePrefCategory === cat.id ? "active" : ""}"
          onclick="showPrefCategory('${cat.id}')"
        >${escapeHtml(t(cat.labelKey, {}, cat.fallback))}</button>
      `).join("");
    }

    function showPrefCategory(catId) {
      const valid = PREF_CATEGORIES.map(c => c.id);
      activePrefCategory = valid.includes(catId) ? catId : "pref-ai";
      localStorage.setItem("jobflow_pref_cat", activePrefCategory);
      if (localStorage.getItem("jobflow_tab") === "settings") {
        window.location.hash = `#settings/${activePrefCategory}`;
      }
      PREF_CATEGORIES.forEach(cat => {
        const el = document.getElementById(cat.id);
        if (el) el.classList.toggle("hidden", cat.id !== activePrefCategory);
      });
      renderPrefCategories();
    }

    function restoreSavedNavigation() {
      let tab = localStorage.getItem("jobflow_tab") || "jobs";
      let prefCat = localStorage.getItem("jobflow_pref_cat") || "pref-ai";
      const h = (window.location.hash || "").replace(/^#/, "");
      if (h.startsWith("settings/")) {
        tab = "settings";
        prefCat = h.split("/")[1] || prefCat;
      } else if (["jobs", "cv", "notifications", "settings"].includes(h)) {
        tab = h;
      }
      showPrefCategory(prefCat);
      showTab(tab);
    }

    function providerDisplayLabel(provider) {
      const map = {
        gemini: "Gemini",
        openai: "OpenAI",
        ollama: "Ollama",
        anthropic: "Anthropic",
        other: "Other"
      };
      return map[provider] || provider || "Gemini";
    }

    function formatApiDisplayName(apiObj, idx) {
      const num = apiObj.index || (idx + 1);
      const prov = providerDisplayLabel(apiObj.provider);
      const lbl = (apiObj.label || "").trim();
      return lbl ? `#${num} · ${prov} (${lbl})` : `#${num} · ${prov}`;
    }

    function renderAPIPool() {
      const container = document.getElementById("apiPoolContainer");
      if (!container) return;
      const apis = aiSettingsState.apis || [];
      const countBadge = document.getElementById("apiPoolCountBadge");
      if (countBadge) countBadge.textContent = `${apis.length} API`;
      const maxApis = aiSettingsState.max_apis || 10;
      const addBtn = document.getElementById("addApiBtn");
      if (addBtn) {
        addBtn.disabled = apis.length >= maxApis;
        addBtn.title = apis.length >= maxApis ? t("ui.prefs.api_max_reached", {}, "Maximum 10 API connections reached.") : "";
      }

      container.innerHTML = apis.map((apiObj, idx) => {
        const needsUrl = apiObj.provider === "ollama" || apiObj.provider === "other";
        const st = getAPIStatusInfo(apiObj);
        const keyBadge = apiObj.has_api_key
          ? `<span class="badge badge-green">${escapeHtml(t("ui.settings.key_saved_badge", {}, "Key Saved"))} (${escapeHtml(apiObj.api_key_masked || "***")})</span>`
          : (apiObj.provider === "ollama"
            ? `<span class="badge badge-blue">${escapeHtml(t("ui.settings.key_optional_badge", {}, "Local (Key optional)"))}</span>`
            : `<span class="badge badge-amber">${escapeHtml(t("ui.settings.key_missing_badge", {}, "No Key Configured"))}</span>`);

        return `
          <div class="api-row" data-api-index="${idx}">
            <div class="row" style="justify-content: space-between; margin-bottom: 8px;">
              <div class="row" style="gap: 8px; align-items: center;">
                <span class="badge badge-blue">#${idx + 1}</span>
                <span id="apiStatusDot-${idx}" class="api-status-dot ${st.state}" title="${escapeHtml(st.title)}" aria-label="${escapeHtml(st.title)}"></span>
                ${keyBadge}
              </div>
              ${apis.length > 1 ? `<button type="button" class="danger sm" onclick="removeAPIRow(${idx})">${escapeHtml(t("ui.prefs.remove_api_btn", {}, "Remove"))}</button>` : ""}
            </div>
            <div class="grid-3">
              <div class="field">
                <label>${escapeHtml(t("ui.settings.provider_label", {}, "Provider"))}</label>
                <select onchange="onPoolAPIChange(${idx}, 'provider', this.value)">
                  <option value="gemini" ${apiObj.provider === "gemini" ? "selected" : ""}>${escapeHtml(t("ui.settings.provider_gemini", {}, "Gemini (Google AI Studio)"))}</option>
                  <option value="openai" ${apiObj.provider === "openai" ? "selected" : ""}>${escapeHtml(t("ui.settings.provider_openai", {}, "OpenAI"))}</option>
                  <option value="ollama" ${apiObj.provider === "ollama" ? "selected" : ""}>${escapeHtml(t("ui.settings.provider_ollama", {}, "Ollama (Local)"))}</option>
                  <option value="anthropic" ${apiObj.provider === "anthropic" ? "selected" : ""}>${escapeHtml(t("ui.settings.provider_anthropic", {}, "Anthropic Claude"))}</option>
                  <option value="other" ${apiObj.provider === "other" ? "selected" : ""}>${escapeHtml(t("ui.settings.provider_other", {}, "Other (OpenAI-Compatible / Custom API)"))}</option>
                </select>
              </div>
              <div class="field">
                <label>${escapeHtml(t("ui.settings.api_key_label", {}, "API Key"))}</label>
                <input
                  type="password"
                  autocomplete="new-password"
                  value="${escapeHtml(apiObj._draft_api_key || "")}"
                  oninput="onPoolAPIChange(${idx}, '_draft_api_key', this.value)"
                  placeholder="••••••••••••"
                />
              </div>
              <div class="field">
                <label>${escapeHtml(t("ui.prefs.api_label_label", {}, "Label"))}</label>
                <input
                  type="text"
                  value="${escapeHtml(apiObj.label || "")}"
                  oninput="onPoolAPIChange(${idx}, 'label', this.value)"
                  placeholder="${escapeHtml(t("ui.prefs.api_label_placeholder", {}, "Paid / Free"))}"
                />
              </div>
            </div>
            <div class="field ${needsUrl ? "" : "hidden"}" style="margin-top: 8px;">
              <label>${escapeHtml(t("ui.settings.base_url_label", {}, "Base URL (Optional)"))}</label>
              <input
                type="text"
                value="${escapeHtml(apiObj.base_url || "")}"
                oninput="onPoolAPIChange(${idx}, 'base_url', this.value)"
                placeholder="http://localhost:11434"
              />
            </div>
          </div>
        `;
      }).join("");
      updateAPIPoolSummaryDot();
    }

    let apiHealthStatus = {};
    let apiHealthTimers = {};

    function getAPIStatusInfo(apiObj) {
      const id = apiObj && apiObj.id;
      if (id && apiHealthStatus[id]) return apiHealthStatus[id];
      const hasAnyKey = Boolean((apiObj && (apiObj._draft_api_key || "").trim()) || (apiObj && apiObj.has_api_key));
      if (!hasAnyKey && apiObj && apiObj.provider !== "ollama") {
        return { state: "idle", title: currentLang === "tr" ? "API anahtarı girilmedi" : "No API key entered" };
      }
      return { state: "idle", title: currentLang === "tr" ? "Henüz kontrol edilmedi" : "Not checked yet" };
    }

    function updateAPIPoolSummaryDot() {
      const el = document.getElementById("apiPoolSummaryDot");
      if (!el) return;
      const apis = aiSettingsState.apis || [];
      const total = apis.length;
      if (total === 0) {
        const title = currentLang === "tr" ? "Çalışan API yok (0/0)" : "No working APIs (0/0)";
        el.className = "api-status-dot error";
        el.title = title;
        el.setAttribute("aria-label", title);
        return;
      }
      let okCount = 0;
      let checkingCount = 0;
      apis.forEach(apiObj => {
        const st = getAPIStatusInfo(apiObj).state;
        if (st === "ok") okCount += 1;
        else if (st === "checking") checkingCount += 1;
      });
      let state = "error";
      let title = "";
      if (checkingCount > 0 && okCount < total) {
        state = "checking";
        title = currentLang === "tr" ? "API bağlantıları kontrol ediliyor..." : "Checking API connections...";
      } else if (okCount === total) {
        state = "ok";
        title = currentLang === "tr" ? `Tüm API'ler çalışıyor (${okCount}/${total})` : `All APIs working (${okCount}/${total})`;
      } else if (okCount > 0) {
        state = "partial";
        title = currentLang === "tr" ? `Bazı API'ler çalışıyor (${okCount}/${total})` : `Some APIs working (${okCount}/${total})`;
      } else {
        state = "error";
        title = currentLang === "tr" ? `Çalışan API yok (0/${total})` : `No working APIs (0/${total})`;
      }
      el.className = `api-status-dot ${state}`;
      el.title = title;
      el.setAttribute("aria-label", title);
    }

    function updateAPIDotDOM(idx) {
      const apiObj = (aiSettingsState.apis || [])[idx];
      const el = document.getElementById(`apiStatusDot-${idx}`);
      if (!apiObj || !el) return;
      const st = getAPIStatusInfo(apiObj);
      el.className = `api-status-dot ${st.state}`;
      el.title = st.title || "";
      el.setAttribute("aria-label", st.title || "");
      updateAPIPoolSummaryDot();
    }

    async function checkAPIConnectionHealth(idx) {
      const apiObj = (aiSettingsState.apis || [])[idx];
      if (!apiObj) return;
      const apiId = apiObj.id;
      const draft = (apiObj._draft_api_key || "").trim();
      const isOllama = apiObj.provider === "ollama";
      if (!draft && !apiObj.has_api_key && !isOllama) {
        apiHealthStatus[apiId] = {
          state: "idle",
          title: currentLang === "tr" ? "API anahtarı girilmedi" : "No API key entered"
        };
        updateAPIDotDOM(idx);
        return;
      }
      apiHealthStatus[apiId] = {
        state: "checking",
        title: currentLang === "tr" ? "Bağlantı kontrol ediliyor..." : "Checking connection..."
      };
      updateAPIDotDOM(idx);
      try {
        const res = await fetch("/api/settings/llm/models", {
          method: "POST",
          headers: Object.assign({ "Content-Type": "application/json", "X-Lang": currentLang }, authHeaders()),
          body: JSON.stringify({
            api_id: apiId,
            provider: apiObj.provider,
            api_key: draft,
            base_url: (apiObj.base_url || "").trim()
          })
        });
        if (!res.ok) {
          apiHealthStatus[apiId] = {
            state: "error",
            title: `HTTP ${res.status}`
          };
          updateAPIDotDOM(idx);
          return;
        }
        const data = await res.json();
        if (data && data.ok) {
          const count = Number(data.count || (Array.isArray(data.models) ? data.models.length : 0));
          apiHealthStatus[apiId] = {
            state: "ok",
            title: currentLang === "tr"
              ? `Çalışıyor (${count} model bulundu)`
              : `Connected (${count} models found)`
          };
        } else {
          apiHealthStatus[apiId] = {
            state: "error",
            title: (data && data.detail) ? String(data.detail) : (currentLang === "tr" ? "Bağlantı başarısız" : "Connection failed")
          };
        }
      } catch (err) {
        apiHealthStatus[apiId] = {
          state: "error",
          title: (err && err.message) ? err.message : (currentLang === "tr" ? "Bağlantı hatası" : "Connection error")
        };
      }
      updateAPIDotDOM(idx);
    }

    function scheduleAPIConnectionCheck(idx, delayMs = 700) {
      const apiObj = (aiSettingsState.apis || [])[idx];
      if (!apiObj) return;
      const apiId = apiObj.id;
      if (apiHealthTimers[apiId]) {
        clearTimeout(apiHealthTimers[apiId]);
      }
      apiHealthTimers[apiId] = setTimeout(() => {
        delete apiHealthTimers[apiId];
        checkAPIConnectionHealth(idx);
      }, delayMs);
    }

    function checkAllSavedAPIs() {
      const apis = aiSettingsState.apis || [];
      apis.forEach((apiObj, idx) => {
        if (apiObj.has_api_key || apiObj.provider === "ollama") {
          checkAPIConnectionHealth(idx);
        }
      });
    }

    function onPoolAPIChange(idx, field, value) {
      if (!aiSettingsState.apis[idx]) return;
      aiSettingsState.apis[idx][field] = value;
      if (field === "provider") {
        renderAPIPool();
        renderAIFeatures();
        scheduleAPIConnectionCheck(idx, 300);
      } else if (field === "label") {
        renderAIFeatures();
      } else if (field === "_draft_api_key" || field === "base_url") {
        scheduleAPIConnectionCheck(idx, 700);
      }
    }

    function addAPIRow() {
      const apis = aiSettingsState.apis || [];
      if (apis.length >= (aiSettingsState.max_apis || 10)) {
        showToast(t("ui.prefs.api_max_reached", {}, "Maximum 10 API connections reached."), "error");
        return;
      }
      apis.push({
        id: `api_${Date.now()}_${apis.length + 1}`,
        index: apis.length + 1,
        provider: "gemini",
        label: "",
        base_url: "",
        has_api_key: false,
        api_key_masked: "",
        _draft_api_key: ""
      });
      renderAPIPool();
      renderAIFeatures();
    }

    function removeAPIRow(idx) {
      if (aiSettingsState.apis.length <= 1) return;
      aiSettingsState.apis.splice(idx, 1);
      aiSettingsState.apis.forEach((a, i) => { a.index = i + 1; });
      renderAPIPool();
      renderAIFeatures();
    }

    function buildAIPayloadFromState() {
      const apisPayload = (aiSettingsState.apis || []).map((a, idx) => ({
        id: a.id || `api_${idx + 1}`,
        index: idx + 1,
        provider: a.provider || "gemini",
        label: (a.label || "").trim(),
        base_url: (a.base_url || "").trim(),
        api_key: (a._draft_api_key || "").trim()
      }));
      const featuresPayload = {};
      (aiSettingsState.feature_order || []).forEach(feat => {
        const fc = aiSettingsState.features[feat] || {};
        featuresPayload[feat] = {
          api_id: fc.api_id || (apisPayload[0]?.id || ""),
          model: (fc.model || "").trim(),
          fallback_model: (fc.fallback_model || "").trim(),
          thinking_level: fc.thinking_level || "default",
          fallback_thinking_level: fc.fallback_thinking_level || "default",
          web_search: Boolean(fc.web_search),
          settings: fc.settings || {}
        };
      });
      return { apis: apisPayload, features: featuresPayload };
    }

    async function saveAPIConnections() {
      const btn = document.getElementById("saveApisBtn");
      btn.disabled = true;
      btn.innerHTML = `<span class="spinner"></span> ...`;
      try {
        const res = await api("/api/settings/ai", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(buildAIPayloadFromState())
        });
        if (!res.ok) return;
        const data = await res.json();
        aiSettingsState = data;
        renderAPIPool();
        renderAIFeatures();
        checkAllSavedAPIs();
        showToast(t("ui.toast.apis_saved", {}, "API connections saved."), "success");
      } finally {
        btn.disabled = false;
        btn.textContent = t("ui.prefs.save_apis_btn", {}, "Save APIs");
      }
    }

    function renderFeatureSpecificHtml(feat, fc) {
      const s = fc.settings || {};
      if (feat === "company_qualifier") {
        return `
          <div style="border-top: 1px solid var(--border); padding-top: 12px; margin-top: 12px;">
            <div class="row" style="justify-content: space-between; margin-bottom: 10px;">
              <strong style="font-size: 13px;">${escapeHtml(t("ui.settings.company_title", {}, "Company Rules & AI Filtering"))}</strong>
              <button id="savePolicyBtn" type="button" class="secondary sm" onclick="saveCompanyPolicy()">${escapeHtml(t("ui.settings.save_policy_btn", {}, "Save Rules"))}</button>
            </div>
            <div class="grid-3">
              <div class="field">
                <label for="companyGeneralRule">${escapeHtml(t("ui.settings.general_rule_label", {}, "General Rule"))}</label>
                <select id="companyGeneralRule">
                  <option value="blacklist_only" ${currentCompanyPolicy.filter_mode !== "whitelist_only" ? "selected" : ""}>${escapeHtml(t("ui.settings.rule_standard", {}, "Standard: Exclude Blacklist"))}</option>
                  <option value="whitelist_only" ${currentCompanyPolicy.filter_mode === "whitelist_only" ? "selected" : ""}>${escapeHtml(t("ui.settings.rule_strict", {}, "Strict: Whitelist Only"))}</option>
                </select>
              </div>
              <div class="field">
                <label for="companyAiAutoToggle">${escapeHtml(t("ui.settings.ai_auto_classify_label", {}, "AI Auto-Classification"))}</label>
                <label class="control-box">
                  <input id="companyAiAutoToggle" type="checkbox" ${currentCompanyPolicy.filter_mode === "auto_qualify" ? "checked" : ""} />
                  <span>${escapeHtml(t("ui.settings.mode_auto_qualify", {}, "Auto-Filter with AI Criteria"))}</span>
                </label>
              </div>
              <div class="field">
                <label for="policyAutoAdd">&nbsp;</label>
                <label class="control-box">
                  <input id="policyAutoAdd" type="checkbox" ${currentCompanyPolicy.auto_add ? "checked" : ""} />
                  <span>${escapeHtml(t("ui.settings.auto_add_label", {}, "Save AI decisions to lists automatically"))}</span>
                </label>
              </div>
            </div>

            <div class="grid-2" style="margin-top: 12px;">
              <div class="kv-box">
                <div class="field">
                  <label for="policyWhitelistPrompt">${escapeHtml(t("ui.settings.whitelist_prompt_label", {}, "Whitelist AI Criteria"))}</label>
                  <textarea id="policyWhitelistPrompt" rows="2">${escapeHtml(currentCompanyPolicy.whitelist_prompt || "")}</textarea>
                </div>
                <div style="border-top: 1px solid var(--border); padding-top: 10px; margin-top: 10px;">
                  <strong style="font-size: 13px;">${escapeHtml(t("ui.settings.whitelist_title", {}, "Whitelist"))}</strong>
                  <div class="row" style="margin-top: 8px;">
                    <input id="whitelistName" type="text" placeholder="${escapeHtml(t("ui.settings.company_name_placeholder", {}, "Company name..."))}" style="flex: 1 1 120px;" />
                    <input id="whitelistNotes" type="text" placeholder="Notes..." style="flex: 1 1 100px;" />
                    <button type="button" class="success sm" onclick="addWhitelist()">${escapeHtml(t("ui.settings.add_whitelist_btn", {}, "Add to Whitelist"))}</button>
                  </div>
                  <div id="whitelistItems" style="margin-top: 10px;"></div>
                </div>
              </div>

              <div class="kv-box">
                <div class="field">
                  <label for="policyBlacklistPrompt">${escapeHtml(t("ui.settings.blacklist_prompt_label", {}, "Blacklist AI Criteria"))}</label>
                  <textarea id="policyBlacklistPrompt" rows="2">${escapeHtml(currentCompanyPolicy.blacklist_prompt || "")}</textarea>
                </div>
                <div style="border-top: 1px solid var(--border); padding-top: 10px; margin-top: 10px;">
                  <strong style="font-size: 13px;">${escapeHtml(t("ui.settings.blacklist_title", {}, "Blacklist"))}</strong>
                  <div class="row" style="margin-top: 8px;">
                    <input id="blacklistName" type="text" placeholder="${escapeHtml(t("ui.settings.company_name_placeholder", {}, "Company name..."))}" style="flex: 1 1 120px;" />
                    <input id="blacklistNotes" type="text" placeholder="Notes..." style="flex: 1 1 100px;" />
                    <button type="button" class="danger sm" onclick="addBlacklist()">${escapeHtml(t("ui.settings.add_blacklist_btn", {}, "Add to Blacklist"))}</button>
                  </div>
                  <div id="blacklistItems" style="margin-top: 10px;"></div>
                </div>
              </div>
            </div>
            <div style="border-top: 1px solid var(--border); margin-top: 14px; padding-top: 12px;">
              <div class="row" style="justify-content: space-between; align-items: baseline; margin-bottom: 6px;">
                <strong style="font-size: 13px;">${escapeHtml(t("ui.settings.ai_test_title", {}, "Test AI Company Criteria"))}</strong>
                <span id="qualifyConfigHint" class="muted" style="font-size: 12px;"></span>
              </div>
              <div class="row" style="align-items: flex-end; gap: 10px;">
                <div class="field" style="flex: 1 1 240px;">
                  <label for="qualifyCompanyName">${escapeHtml(t("ui.settings.company_name_label", {}, "Company Name"))}</label>
                  <input id="qualifyCompanyName" type="text" style="height: 40px;" onkeydown="if (event.key === 'Enter') testQualifyCompany()" placeholder="${escapeHtml(t("ui.settings.company_name_placeholder", {}, "Company name (e.g., Stripe, Trendyol)..."))}" />
                </div>
                <button id="qualifyBtn" type="button" class="secondary" style="height: 40px; flex-shrink: 0;" onclick="testQualifyCompany()">${escapeHtml(t("ui.settings.ai_test_btn", {}, "Test with AI"))}</button>
              </div>
              <div id="qualifyResultBox" class="audit-box hidden" style="margin-top: 10px;"></div>
            </div>
          </div>
        `;
      }
      if (feat === "job_matcher") {
        const minScore = s.min_score ?? 60;
        const sumLang = s.summary_lang || currentLang || "en";
        return `
          <div class="grid-2" style="border-top: 1px solid var(--border); padding-top: 12px; margin-top: 12px;">
            <div class="field">
              <label>${escapeHtml(t("ui.prefs.min_score_label", {}, "Default Min Match Score"))}</label>
              <input type="number" min="0" max="100" value="${Number(minScore)}" oninput="updateFeatureSetting('${feat}', 'min_score', Number(this.value))" />
            </div>
            <div class="field">
              <label>${escapeHtml(t("ui.prefs.summary_lang_label", {}, "Summary Language"))}</label>
              <select onchange="updateFeatureSetting('${feat}', 'summary_lang', this.value)">
                <option value="en" ${sumLang === "en" ? "selected" : ""}>English (en)</option>
                <option value="tr" ${sumLang === "tr" ? "selected" : ""}>Türkçe (tr)</option>
              </select>
            </div>
          </div>
        `;
      }
      if (feat === "cv_tailor") {
        const rounds = s.max_adjust_rounds ?? 2;
        const strict = s.strict_factual !== false;
        return `
          <div class="grid-2" style="border-top: 1px solid var(--border); padding-top: 12px; margin-top: 12px;">
            <div class="field">
              <label>${escapeHtml(t("ui.prefs.max_adjust_rounds_label", {}, "Max Page-Count Adjust Rounds"))}</label>
              <input type="number" min="0" max="3" value="${Number(rounds)}" oninput="updateFeatureSetting('${feat}', 'max_adjust_rounds', Number(this.value))" />
            </div>
            <div class="field" style="justify-content: flex-end;">
              <label class="row" style="gap: 8px; cursor: pointer; font-size: 13px; color: var(--text);">
                <input type="checkbox" ${strict ? "checked" : ""} onchange="updateFeatureSetting('${feat}', 'strict_factual', this.checked)" />
                <span>${escapeHtml(t("ui.prefs.strict_factual_label", {}, "Strict Factual Mode"))}</span>
              </label>
            </div>
          </div>
        `;
      }
      if (feat === "form_filler") {
        const useQa = s.use_qa_memory !== false;
        return `
          <div style="border-top: 1px solid var(--border); padding-top: 12px; margin-top: 12px;">
            <label class="row" style="gap: 8px; cursor: pointer; font-size: 13px; color: var(--text);">
              <input type="checkbox" ${useQa ? "checked" : ""} onchange="updateFeatureSetting('${feat}', 'use_qa_memory', this.checked)" />
              <span>${escapeHtml(t("ui.prefs.use_qa_memory_label", {}, "Use Learned Q&A Memory"))}</span>
            </label>
          </div>
        `;
      }
      if (feat === "translator") {
        return `<p class="muted" style="margin: 10px 0 0; font-size: 12px;">${escapeHtml(t("ui.prefs.translator_note", {}, "Uses the selected API and model to translate job descriptions when their language differs from the UI language."))}</p>`;
      }
      return `<p class="muted" style="margin: 10px 0 0; font-size: 12px;">${escapeHtml(t("ui.prefs.cv_parser_note", {}, "Uses the selected API and model to parse uploaded resumes into CanonicalResume."))}</p>`;
    }

    function updateFeatureField(feat, key, val) {
      if (!aiSettingsState.features[feat]) aiSettingsState.features[feat] = { settings: {} };
      aiSettingsState.features[feat][key] = val;
      if (key === "api_id") {
        renderAIFeatures();
      }
    }

    function updateFeatureSetting(feat, key, val) {
      if (!aiSettingsState.features[feat]) aiSettingsState.features[feat] = { settings: {} };
      if (!aiSettingsState.features[feat].settings) aiSettingsState.features[feat].settings = {};
      aiSettingsState.features[feat].settings[key] = val;
    }

    const PROVIDER_DEFAULT_MODELS = {
      gemini: ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.5-pro", "gemini-2.0-flash", "gemini-3.5-flash"],
      openai: ["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini", "gpt-4.1", "o3-mini"],
      anthropic: ["claude-3-5-haiku-latest", "claude-3-5-sonnet-latest", "claude-3-7-sonnet-latest"],
      ollama: ["llama3.1", "llama3.2", "qwen2.5", "mistral"],
      other: ["gpt-4o-mini"]
    };
    const MODEL_MANUAL_VALUE = "__manual__";
    const apiScannedModels = {};
    const apiAutoScannedSet = new Set();
    const featureManualModelMode = {};

    function getAvailableModelsForApi(selectedApi, currentVal) {
      const apiId = selectedApi?.id || "";
      const prov = (selectedApi?.provider || "gemini").toLowerCase();
      const base = (apiId && Array.isArray(apiScannedModels[apiId]) && apiScannedModels[apiId].length)
        ? apiScannedModels[apiId]
        : (PROVIDER_DEFAULT_MODELS[prov] || ["gpt-4o-mini"]);
      const out = [];
      const seen = new Set();
      const pushUnique = (m) => {
        const clean = String(m || "").trim();
        if (clean && !seen.has(clean)) {
          seen.add(clean);
          out.push(clean);
        }
      };
      const cur = String(currentVal || "").trim();
      if (cur && !base.includes(cur)) pushUnique(cur);
      base.forEach(pushUnique);
      return out;
    }

    function onFeatureModelSelectChange(feat, fieldKey, val) {
      const modeKey = `${feat}:${fieldKey}`;
      if (!aiSettingsState.features[feat]) aiSettingsState.features[feat] = { settings: {} };
      if (val === MODEL_MANUAL_VALUE) {
        featureManualModelMode[modeKey] = true;
        renderAIFeatures();
        setTimeout(() => {
          const inp = document.getElementById(`manualModel-${feat}-${fieldKey}`);
          if (inp) inp.focus();
        }, 0);
        return;
      }
      featureManualModelMode[modeKey] = false;
      aiSettingsState.features[feat][fieldKey] = val;
      renderAIFeatures();
    }

    function openFeatureFallback(feat) {
      featureFallbackOpen[feat] = true;
      if (!aiSettingsState.features[feat]) aiSettingsState.features[feat] = { settings: {} };
      const fc = aiSettingsState.features[feat];
      if (!(fc.fallback_model || "").trim()) {
        const apis = aiSettingsState.apis || [];
        const selectedApi = apis.find(a => a.id === fc.api_id) || apis[0] || { id: "", provider: "gemini" };
        const models = getAvailableModelsForApi(selectedApi, "");
        const preferred = models.find(m => m !== fc.model) || models[0] || "";
        fc.fallback_model = preferred;
      }
      renderAIFeatures();
    }

    function removeFeatureFallback(feat) {
      featureFallbackOpen[feat] = false;
      featureManualModelMode[`${feat}:fallback_model`] = false;
      if (!aiSettingsState.features[feat]) aiSettingsState.features[feat] = { settings: {} };
      aiSettingsState.features[feat].fallback_model = "";
      aiSettingsState.features[feat].fallback_thinking_level = "default";
      renderAIFeatures();
    }

    function renderAIFeatures() {
      const container = document.getElementById("aiFeaturesContainer");
      if (!container) return;

      const openSet = new Set();
      container.querySelectorAll("details.ai-accordion[open]").forEach(el => {
        openSet.add(el.getAttribute("data-feature"));
      });

      const apis = aiSettingsState.apis || [];
      const order = aiSettingsState.feature_order || ["cv_parser", "company_qualifier", "job_matcher", "translator", "cv_tailor", "form_filler"];
      const wsProviders = aiSettingsState.web_search_providers || { gemini: "google_search", openai: "web_search", anthropic: "web_search" };
      const manualOptLabel = t("ui.prefs.model_manual_option", {}, "Manual (Enter custom model)...");
      const manualPlaceholder = t("ui.prefs.model_manual_placeholder", {}, "Enter model name (e.g. gemini-2.5-pro)");

      container.innerHTML = order.map(feat => {
        if (!aiSettingsState.features[feat]) {
          aiSettingsState.features[feat] = {
            api_id: apis[0]?.id || "",
            model: "",
            fallback_model: "",
            thinking_level: "default",
            fallback_thinking_level: "default",
            web_search: feat === "company_qualifier",
            settings: {}
          };
        }
        const fc = aiSettingsState.features[feat];
        const selectedApi = apis.find(a => a.id === fc.api_id) || apis[0] || { id: "", index: 1, provider: "gemini", label: "" };
        const selectedProvider = selectedApi.provider || "gemini";
        const wsType = wsProviders[selectedProvider] || null;
        const wsLabel = wsType === "google_search"
          ? t("ui.prefs.google_search", {}, "Google Search Grounding")
          : t("ui.prefs.web_search", {}, "Web Search");

        const isPrimaryManual = Boolean(featureManualModelMode[`${feat}:model`]);
        const primaryModels = getAvailableModelsForApi(selectedApi, isPrimaryManual ? "" : fc.model);
        if (!isPrimaryManual && !(fc.model || "").trim() && primaryModels.length) {
          fc.model = primaryModels[0];
        }
        const isFallbackManual = Boolean(featureManualModelMode[`${feat}:fallback_model`]);
        const hasFallback = Boolean((fc.fallback_model || "").trim()) || Boolean(featureFallbackOpen[feat]) || isFallbackManual;
        const fallbackModels = hasFallback ? getAvailableModelsForApi(selectedApi, isFallbackManual ? "" : fc.fallback_model) : [];
        if (hasFallback && !isFallbackManual && !(fc.fallback_model || "").trim() && fallbackModels.length) {
          fc.fallback_model = fallbackModels[0];
        }

        const isOpen = openSet.has(feat);
        const title = t(`ui.prefs.feature_${feat}_title`, {}, feat);
        const desc = t(`ui.prefs.feature_${feat}_desc`, {}, "");
        const summaryPill = `${formatApiDisplayName(selectedApi, Math.max(0, apis.indexOf(selectedApi)))}${fc.model ? ` • ${fc.model}` : ""}`;

        return `
          <details class="ai-accordion" data-feature="${escapeHtml(feat)}" ${isOpen ? "open" : ""}>
            <summary>
              <span>${escapeHtml(title)}</span>
              <span class="badge">${escapeHtml(summaryPill)}</span>
            </summary>
            <div class="ai-accordion-body">
              ${desc ? `<p class="muted" style="margin: 0 0 12px;">${escapeHtml(desc)}</p>` : ""}
              <div class="grid-2">
                <div class="field">
                  <label>${escapeHtml(t("ui.prefs.api_select_label", {}, "API Selection"))}</label>
                  <select onchange="updateFeatureField('${feat}', 'api_id', this.value)">
                    ${apis.map((a, idx) => `
                      <option value="${escapeHtml(a.id)}" ${a.id === selectedApi.id ? "selected" : ""}>
                        ${escapeHtml(formatApiDisplayName(a, idx))}
                      </option>
                    `).join("")}
                  </select>
                </div>
                <div class="field">
                  <label>${escapeHtml(t("ui.settings.model_label", {}, "Model"))}</label>
                  <div style="display: flex; gap: 6px; align-items: center;">
                    <select style="flex: 1; min-width: 0;" onchange="onFeatureModelSelectChange('${feat}', 'model', this.value)">
                      ${primaryModels.map(m => `<option value="${escapeHtml(m)}" ${!isPrimaryManual && fc.model === m ? "selected" : ""}>${escapeHtml(m)}</option>`).join("")}
                      <option value="${MODEL_MANUAL_VALUE}" ${isPrimaryManual ? "selected" : ""}>${escapeHtml(manualOptLabel)}</option>
                    </select>
                    <button
                      type="button"
                      class="secondary sm"
                      onclick="scanFeatureModels('${feat}')"
                      title="${escapeHtml(t("ui.settings.scan_models_btn", {}, "Scan Models"))}"
                      aria-label="${escapeHtml(t("ui.settings.scan_models_btn", {}, "Scan Models"))}"
                      style="height: 40px; padding: 0 10px; flex-shrink: 0;"
                    >↻</button>
                  </div>
                  ${isPrimaryManual ? `
                    <input
                      id="manualModel-${escapeHtml(feat)}-model"
                      type="text"
                      style="margin-top: 6px;"
                      value="${escapeHtml(fc.model || "")}"
                      oninput="updateFeatureField('${feat}', 'model', this.value)"
                      placeholder="${escapeHtml(manualPlaceholder)}"
                    />
                  ` : ""}
                </div>
              </div>

              <details style="margin-top: 10px;">
                <summary class="muted" style="cursor: pointer; font-size: 12px;">${escapeHtml(t("ui.prefs.advanced_ai_settings", {}, "Advanced AI Settings"))}</summary>
                <div class="${wsType ? "grid-2" : ""}" style="margin-top: 8px; gap: 10px;">
                  <div class="field">
                    <label>${escapeHtml(t("ui.prefs.thinking_label", {}, "Thinking Level"))}</label>
                    <select onchange="updateFeatureField('${feat}', 'thinking_level', this.value)">
                      <option value="default" ${fc.thinking_level === "default" ? "selected" : ""}>${escapeHtml(t("ui.prefs.thinking_default", {}, "Default"))}</option>
                      <option value="off" ${fc.thinking_level === "off" ? "selected" : ""}>${escapeHtml(t("ui.prefs.thinking_off", {}, "Off"))}</option>
                      <option value="low" ${fc.thinking_level === "low" ? "selected" : ""}>${escapeHtml(t("ui.prefs.thinking_low", {}, "Low"))}</option>
                      <option value="medium" ${fc.thinking_level === "medium" ? "selected" : ""}>${escapeHtml(t("ui.prefs.thinking_medium", {}, "Medium"))}</option>
                      <option value="high" ${fc.thinking_level === "high" ? "selected" : ""}>${escapeHtml(t("ui.prefs.thinking_high", {}, "High"))}</option>
                    </select>
                  </div>
                  ${wsType ? `
                    <div class="field">
                      <label>${escapeHtml(wsLabel)}</label>
                      <label class="control-box">
                        <input type="checkbox" ${fc.web_search ? "checked" : ""} onchange="updateFeatureField('${feat}', 'web_search', this.checked); const sEl = document.getElementById('wsState-${feat}'); if (sEl) sEl.textContent = this.checked ? t('ui.common.enabled', {}, 'Enabled') : t('ui.common.disabled', {}, 'Disabled');" />
                        <span id="wsState-${escapeHtml(feat)}">${escapeHtml(fc.web_search ? t("ui.common.enabled", {}, "Enabled") : t("ui.common.disabled", {}, "Disabled"))}</span>
                      </label>
                    </div>
                  ` : ""}
                </div>

                ${!hasFallback ? `
                  <div class="row" style="margin-top: 10px; justify-content: flex-end;">
                    <button type="button" class="ghost sm add-fallback-btn" onclick="openFeatureFallback('${feat}')">${escapeHtml(t("ui.prefs.add_fallback_btn", {}, "+ Add Fallback Model"))}</button>
                  </div>
                ` : ""}

                ${hasFallback ? `
                  <div class="kv-box fallback-subrow" style="margin-top: 10px;">
                    <div class="row" style="align-items: flex-end;">
                      <div class="field" style="flex: 2 1 180px;">
                        <label>${escapeHtml(t("ui.settings.fallback_label", {}, "Fallback Model (Optional)"))}</label>
                        <select onchange="onFeatureModelSelectChange('${feat}', 'fallback_model', this.value)">
                          ${fallbackModels.map(m => `<option value="${escapeHtml(m)}" ${!isFallbackManual && fc.fallback_model === m ? "selected" : ""}>${escapeHtml(m)}</option>`).join("")}
                          <option value="${MODEL_MANUAL_VALUE}" ${isFallbackManual ? "selected" : ""}>${escapeHtml(manualOptLabel)}</option>
                        </select>
                        ${isFallbackManual ? `
                          <input
                            id="manualModel-${escapeHtml(feat)}-fallback_model"
                            type="text"
                            style="margin-top: 6px;"
                            value="${escapeHtml(fc.fallback_model || "")}"
                            oninput="updateFeatureField('${feat}', 'fallback_model', this.value)"
                            placeholder="${escapeHtml(manualPlaceholder)}"
                          />
                        ` : ""}
                      </div>
                      <div class="field" style="flex: 1 1 140px;">
                        <label>${escapeHtml(t("ui.prefs.fallback_thinking_label", {}, "Fallback Thinking Level"))}</label>
                        <select onchange="updateFeatureField('${feat}', 'fallback_thinking_level', this.value)">
                          <option value="default" ${(fc.fallback_thinking_level || "default") === "default" ? "selected" : ""}>${escapeHtml(t("ui.prefs.thinking_default", {}, "Default"))}</option>
                          <option value="off" ${fc.fallback_thinking_level === "off" ? "selected" : ""}>${escapeHtml(t("ui.prefs.thinking_off", {}, "Off"))}</option>
                          <option value="low" ${fc.fallback_thinking_level === "low" ? "selected" : ""}>${escapeHtml(t("ui.prefs.thinking_low", {}, "Low"))}</option>
                          <option value="medium" ${fc.fallback_thinking_level === "medium" ? "selected" : ""}>${escapeHtml(t("ui.prefs.thinking_medium", {}, "Medium"))}</option>
                          <option value="high" ${fc.fallback_thinking_level === "high" ? "selected" : ""}>${escapeHtml(t("ui.prefs.thinking_high", {}, "High"))}</option>
                        </select>
                      </div>
                      <div>
                        <button type="button" class="ghost sm remove-fallback-btn" onclick="removeFeatureFallback('${feat}')" title="${escapeHtml(t("ui.prefs.remove_fallback_btn", {}, "Remove Fallback"))}" aria-label="${escapeHtml(t("ui.prefs.remove_fallback_btn", {}, "Remove Fallback"))}">✕</button>
                      </div>
                    </div>
                  </div>
                ` : ""}
              </details>

              ${renderFeatureSpecificHtml(feat, fc)}
              <div class="row" style="margin-top: 12px; justify-content: space-between;">
                <span id="featScanStatus-${escapeHtml(feat)}" class="muted" style="font-size: 12px;"></span>
                <button type="button" class="sm" onclick="saveAIFeature('${feat}')">${escapeHtml(t("ui.prefs.save_feature_btn", {}, "Save AI Feature"))}</button>
              </div>
            </div>
          </details>
        `;
      }).join("");

      renderCompaniesLists();
      updateQualifyConfigHint();
    }

    async function scanModelsForApi(selectedApi, statusFeat = null) {
      if (!selectedApi || !selectedApi.id) return [];
      const statusEl = statusFeat ? document.getElementById(`featScanStatus-${statusFeat}`) : null;
      if (statusEl) statusEl.textContent = "...";
      try {
        const res = await api("/api/settings/llm/models", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            api_id: selectedApi.id || "",
            provider: selectedApi.provider || "gemini",
            api_key: (selectedApi._draft_api_key || "").trim(),
            base_url: (selectedApi.base_url || "").trim()
          })
        });
        if (!res.ok) return [];
        const data = await res.json();
        const models = Array.isArray(data.models) ? data.models : [];
        if (models.length) {
          apiScannedModels[selectedApi.id] = models;
          if (statusFeat) featureScannedModels[statusFeat] = models;
          renderAIFeatures();
        }
        const postStatusEl = statusFeat ? document.getElementById(`featScanStatus-${statusFeat}`) : null;
        if (postStatusEl) {
          postStatusEl.textContent = data.ok && models.length
            ? t("ui.settings.models_found_status", { count: models.length }, `${models.length} models found`)
            : (data.detail || "");
        }
        return models;
      } catch (_err) {
        return [];
      }
    }

    async function scanFeatureModels(feat) {
      const fc = aiSettingsState.features[feat] || {};
      const apis = aiSettingsState.apis || [];
      const selectedApi = apis.find(a => a.id === fc.api_id) || apis[0] || {};
      await scanModelsForApi(selectedApi, feat);
    }

    async function saveAIFeature(_feat) {
      const res = await api("/api/settings/ai", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(buildAIPayloadFromState())
      });
      if (!res.ok) return;
      aiSettingsState = await res.json();
      renderAIFeatures();
      showToast(t("ui.toast.ai_feature_saved", {}, "AI feature settings saved."), "success");
    }

    async function loadAISettings() {
      const res = await api("/api/settings/ai");
      if (!res.ok) return;
      aiSettingsState = await res.json();
      renderPrefCategories();
      renderAPIPool();
      renderAIFeatures();
      loadAIUsage();
      checkAllSavedAPIs();
      // Background auto-scan models once per saved API that has a key
      (aiSettingsState.apis || []).forEach(a => {
        if (a && a.id && (a.has_api_key || a.provider === "ollama") && !apiAutoScannedSet.has(a.id)) {
          apiAutoScannedSet.add(a.id);
          scanModelsForApi(a);
        }
      });
    }

    function syncSystemToggleLabels() {
      const dr = document.getElementById("sysDryRun");
      const drSpan = document.getElementById("sysDryRunState");
      if (dr && drSpan) {
        drSpan.textContent = dr.checked ? t("ui.common.enabled", {}, "Enabled") : t("ui.common.disabled", {}, "Disabled");
      }
      const sc = document.getElementById("sysSchedulerEnabled");
      const scSpan = document.getElementById("sysSchedulerState");
      if (sc && scSpan) {
        scSpan.textContent = sc.checked ? t("ui.common.enabled", {}, "Enabled") : t("ui.common.disabled", {}, "Disabled");
      }
    }

    async function loadSystemSettings() {
      const res = await api("/api/settings/system");
      if (!res.ok) return;
      const s = await res.json();
      currentRuntimeSettings = s;
      const dr = document.getElementById("sysDryRun");
      if (dr) dr.checked = Boolean(s.dry_run);
      const mode = document.getElementById("sysAppMode");
      if (mode) mode.value = s.application_mode || "semi_auto";
      const lim = document.getElementById("sysDailyLimit");
      if (lim) lim.value = Number(s.daily_apply_limit || 15);
      const sc = document.getElementById("sysSchedulerEnabled");
      if (sc) sc.checked = Boolean(s.scheduler_enabled);
      const iv = document.getElementById("sysScanInterval");
      if (iv) iv.value = Number(s.scan_interval_minutes || 120);
      const st = document.getElementById("sysActiveStart");
      if (st) st.value = s.active_hours_start || "08:00";
      const en = document.getElementById("sysActiveEnd");
      if (en) en.value = s.active_hours_end || "22:00";
      syncSystemToggleLabels();
      healthInfo.dry_run = Boolean(s.dry_run);
      renderDryRunBadge();
    }

    async function saveSystemSettings() {
      const btn = document.getElementById("saveSystemSettingsBtn");
      if (btn) {
        btn.disabled = true;
        btn.innerHTML = `<span class="spinner"></span> ...`;
      }
      try {
        const payload = {
          dry_run: Boolean(document.getElementById("sysDryRun")?.checked),
          application_mode: document.getElementById("sysAppMode")?.value || "semi_auto",
          daily_apply_limit: Number(document.getElementById("sysDailyLimit")?.value) || 15,
          scheduler_enabled: Boolean(document.getElementById("sysSchedulerEnabled")?.checked),
          scan_interval_minutes: Number(document.getElementById("sysScanInterval")?.value) || 120,
          active_hours_start: document.getElementById("sysActiveStart")?.value || "08:00",
          active_hours_end: document.getElementById("sysActiveEnd")?.value || "22:00"
        };
        const res = await api("/api/settings/system", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        });
        if (!res.ok) return;
        const saved = await res.json();
        currentRuntimeSettings = saved;
        healthInfo.dry_run = Boolean(saved.dry_run);
        renderDryRunBadge();
        syncSystemToggleLabels();
        showToast(t("ui.system.saved_toast", {}, "System settings saved"), "success");
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = t("ui.system.save_btn", {}, "Save System Settings");
        }
      }
    }

    async function resetAllData() {
      const confirmMsg = t(
        "ui.system.delete_data_confirm",
        {},
        "All scanned jobs, companies, applications, CVs, notifications, and Q&A memory will be permanently deleted. Your settings will be preserved. Are you sure?"
      );
      if (!window.confirm(confirmMsg)) return;
      const btn = document.getElementById("resetDataBtn");
      if (btn) {
        btn.disabled = true;
        btn.innerHTML = `<span class="spinner"></span> ${escapeHtml(t("ui.system.delete_data_running", {}, "Deleting..."))}`;
      }
      try {
        const res = await api("/api/system/reset-data", { method: "POST" });
        if (!res.ok) {
          const errMsg = res._errorMessage || `${t("ui.toast.error_generic", {}, "Operation failed.")} (${res.status})`;
          showToast(errMsg, "error");
          return;
        }
        seenNotifIds.clear();
        notificationsHydrated = false;
        showToast(t("ui.system.delete_data_success", {}, "All scanned data deleted. Your settings were preserved."), "success");
        await Promise.all([
          loadJobs(),
          loadCVStatus(),
          loadCVVersions(),
          loadNotifications(),
          loadQAMemory(),
          loadScanRuns(),
          loadSettingsAndBlacklist(),
          loadHealth()
        ]);
      } catch (err) {
        const errMsg = (err && err.message) ? err.message : t("ui.toast.error_generic", {}, "Operation failed.");
        showToast(errMsg, "error");
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = t("ui.system.delete_data_btn", {}, "Delete All Data");
        }
      }
    }

    function companyRowHtml(c, actionBtnHtml) {
      const hasInfo = Boolean((c.notes && c.notes.trim()) || (c.company_profile_json && Object.keys(c.company_profile_json).length));
      const infoText = c.notes && c.notes.trim() ? escapeHtml(c.notes.trim()) : "";
      const profileHtml = renderCompanyProfileSummary(c.company_profile_json);
      const isEnriching = c.enrichment_status === "enriching";
      const hasScore = c.ai_score !== null && c.ai_score !== undefined;
      const scoreBadge = hasScore
        ? `<span class="badge ${companyScoreBadgeClass(c.ai_score)}">${escapeHtml(t("ui.companies.ai_score_label", {}, "AI Score"))}: ${Number(c.ai_score)}/100</span>`
        : "";
      const confBadge = (hasScore && c.ai_confidence !== null && c.ai_confidence !== undefined)
        ? `<span class="badge ${Number(c.ai_confidence) < 60 ? "badge-amber" : ""}">${escapeHtml(t("ui.companies.confidence_label", {}, "Confidence"))}: ${Number(c.ai_confidence)}%</span>`
        : "";
      return `
        <div class="list-row">
          <div class="row" style="gap: 6px; min-width: 0; flex: 1 1 140px; flex-wrap: wrap; align-items: center;">
            ${companyLogoHtml(c.name, c.logo_url, 24)}
            <strong>${escapeHtml(c.name)}</strong>
            ${scoreBadge}
            ${confBadge}
            ${isEnriching ? `<span class="badge badge-blue" title="${escapeHtml(t("ui.companies.gathering_info", {}, "Gathering company info..."))}"><span class="spinner"></span></span>` : ""}
            ${hasInfo ? `
              <span class="tooltip-wrap">
                <button
                  type="button"
                  class="ghost sm company-info-btn"
                  title="${escapeHtml(t("ui.companies.info_btn_title", {}, "Why added"))}"
                  aria-label="${escapeHtml(t("ui.companies.info_btn_title", {}, "Why added"))}"
                  style="padding: 2px 6px; border: none; font-size: 13px;"
                >ⓘ</button>
                <span class="tooltip-bubble" role="tooltip">
                  ${infoText ? `<div>${infoText}</div>` : ""}
                  ${profileHtml}
                </span>
              </span>
            ` : ""}
          </div>
          <div class="row" style="gap: 6px;">
            ${actionBtnHtml}
          </div>
        </div>
      `;
    }

    function renderCompaniesLists() {
      const wlEl = document.getElementById("whitelistItems");
      const blEl = document.getElementById("blacklistItems");
      if (!wlEl || !blEl) return;
      const whitelisted = currentCompanies.filter(c => c.is_whitelisted);
      const blacklisted = currentCompanies.filter(c => c.is_blacklisted);

      wlEl.innerHTML = whitelisted.length
        ? whitelisted.map(c => companyRowHtml(c, `
            <button class="ghost sm" ${reevaluatingCompanies.has(c.id) ? "disabled" : ""} onclick="reevaluateCompanyById(${c.id})" title="${escapeHtml(t("ui.companies.reevaluate_btn", {}, "Re-evaluate company"))}" aria-label="${escapeHtml(t("ui.companies.reevaluate_btn", {}, "Re-evaluate company"))}">${reevaluatingCompanies.has(c.id) ? '<span class="spinner"></span>' : '↻'}</button>
            <button class="ghost sm" onclick="patchCompany(${c.id}, {is_blacklisted: true, is_whitelisted: false})">${escapeHtml(t("ui.settings.toggle_blacklist_btn", {}, "Move to Blacklist"))}</button>
            <button class="danger sm" onclick="patchCompany(${c.id}, {is_whitelisted: false})" title="${escapeHtml(t("ui.prefs.remove_api_btn", {}, "Remove"))}" aria-label="${escapeHtml(t("ui.prefs.remove_api_btn", {}, "Remove"))}">✕</button>
          `)).join("")
        : `<p class="muted" style="margin:0;">-</p>`;

      blEl.innerHTML = blacklisted.length
        ? blacklisted.map(c => companyRowHtml(c, `
            <button class="ghost sm" ${reevaluatingCompanies.has(c.id) ? "disabled" : ""} onclick="reevaluateCompanyById(${c.id})" title="${escapeHtml(t("ui.companies.reevaluate_btn", {}, "Re-evaluate company"))}" aria-label="${escapeHtml(t("ui.companies.reevaluate_btn", {}, "Re-evaluate company"))}">${reevaluatingCompanies.has(c.id) ? '<span class="spinner"></span>' : '↻'}</button>
            <button class="ghost sm" onclick="patchCompany(${c.id}, {is_whitelisted: true, is_blacklisted: false})">${escapeHtml(t("ui.settings.toggle_whitelist_btn", {}, "Move to Whitelist"))}</button>
            <button class="secondary sm" onclick="patchCompany(${c.id}, {is_blacklisted: false})" title="${escapeHtml(t("ui.prefs.remove_api_btn", {}, "Remove"))}" aria-label="${escapeHtml(t("ui.prefs.remove_api_btn", {}, "Remove"))}">✕</button>
          `)).join("")
        : `<p class="muted" style="margin:0;">-</p>`;
    }

    async function loadSettingsAndBlacklist() {
      const [cRes, pRes] = await Promise.all([
        api("/api/companies"),
        api("/api/companies/policy"),
        loadAISettings(),
        loadSystemSettings()
      ]);
      if (pRes.ok) {
        const p = await pRes.json();
        currentCompanyPolicy = p;
        const genEl = document.getElementById("companyGeneralRule");
        if (genEl && p.filter_mode !== "auto_qualify") genEl.value = p.filter_mode || "blacklist_only";
        const aiToggleEl = document.getElementById("companyAiAutoToggle");
        if (aiToggleEl) aiToggleEl.checked = p.filter_mode === "auto_qualify";
        const wlPromptEl = document.getElementById("policyWhitelistPrompt");
        if (wlPromptEl) wlPromptEl.value = p.whitelist_prompt || "";
        const blPromptEl = document.getElementById("policyBlacklistPrompt");
        if (blPromptEl) blPromptEl.value = p.blacklist_prompt || "";
        const autoAddEl = document.getElementById("policyAutoAdd");
        if (autoAddEl) autoAddEl.checked = Boolean(p.auto_add);
      }
      if (cRes.ok) {
        const cData = await cRes.json();
        currentCompanies = cData.companies || [];
        renderCompaniesLists();
      }
    }

    async function saveCompanyPolicy() {
      const btn = document.getElementById("savePolicyBtn");
      if (btn) btn.disabled = true;
      try {
        const aiAuto = document.getElementById("companyAiAutoToggle")?.checked;
        const generalRule = document.getElementById("companyGeneralRule")?.value || "blacklist_only";
        const payload = {
          filter_mode: aiAuto ? "auto_qualify" : generalRule,
          whitelist_prompt: document.getElementById("policyWhitelistPrompt").value.trim(),
          blacklist_prompt: document.getElementById("policyBlacklistPrompt").value.trim(),
          auto_add: document.getElementById("policyAutoAdd").checked
        };
        const res = await api("/api/companies/policy", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        });
        if (res.ok) {
          currentCompanyPolicy = await res.json();
          showToast(t("ui.toast.policy_saved", {}, "Company rules saved."), "success");
        }
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    async function addWhitelist() {
      const nameEl = document.getElementById("whitelistName");
      const notesEl = document.getElementById("whitelistNotes");
      const name = nameEl.value.trim();
      if (!name) return;
      const res = await api("/api/companies/whitelist", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, notes: notesEl.value.trim() || "whitelisted" })
      });
      if (res.ok) {
        nameEl.value = "";
        notesEl.value = "";
        showToast(t("ui.toast.company_updated", {}, "Company list updated."), "success");
        loadSettingsAndBlacklist();
      }
    }

    async function addBlacklist() {
      const nameEl = document.getElementById("blacklistName");
      const notesEl = document.getElementById("blacklistNotes");
      const name = nameEl.value.trim();
      if (!name) return;
      const res = await api("/api/companies/blacklist", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, notes: notesEl.value.trim() || "blacklisted" })
      });
      if (res.ok) {
        nameEl.value = "";
        notesEl.value = "";
        showToast(t("ui.toast.company_updated", {}, "Company list updated."), "success");
        loadSettingsAndBlacklist();
      }
    }

    async function patchCompany(companyId, payload) {
      const res = await api(`/api/companies/${companyId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      if (res.ok) {
        showToast(t("ui.toast.company_updated", {}, "Company list updated."), "success");
        loadSettingsAndBlacklist();
      }
    }

    function updateQualifyConfigHint() {
      const hintEl = document.getElementById("qualifyConfigHint");
      if (!hintEl) return;
      const baseHint = t("ui.settings.ai_test_hint", {}, "Enter only a company name. Uses your Company Qualification AI settings (API, model, thinking, and web search).");
      const apis = aiSettingsState.apis || [];
      const fc = (aiSettingsState.features || {}).company_qualifier;
      if (!fc && !apis.length) {
        hintEl.textContent = baseHint;
        return;
      }
      const cfg = fc || {};
      const selectedApi = apis.find(a => a.id === cfg.api_id) || apis[0];
      const wsProviders = aiSettingsState.web_search_providers || { gemini: "google_search", openai: "web_search", anthropic: "web_search" };
      const parts = [];
      if (selectedApi) {
        parts.push(formatApiDisplayName(selectedApi, Math.max(0, apis.indexOf(selectedApi))));
      }
      if (cfg.model) parts.push(cfg.model);
      if (cfg.thinking_level && cfg.thinking_level !== "default") parts.push(cfg.thinking_level);
      const provider = selectedApi ? (selectedApi.provider || "gemini") : "gemini";
      const wsType = wsProviders[provider] || null;
      if (wsType) {
        const wsLabel = wsType === "google_search"
          ? t("ui.prefs.google_search", {}, "Google Search Grounding")
          : t("ui.prefs.web_search", {}, "Web Search");
        const wsState = cfg.web_search !== false
          ? t("ui.common.enabled", {}, "Enabled")
          : t("ui.common.disabled", {}, "Disabled");
        parts.push(`${wsLabel}: ${wsState}`);
      }
      hintEl.textContent = parts.length ? `${baseHint} (${parts.join(" · ")})` : baseHint;
    }

    async function testQualifyCompany() {
      const nameInput = document.getElementById("qualifyCompanyName");
      const companyName = nameInput ? nameInput.value.trim() : "";
      if (!companyName) {
        showToast(t("ui.settings.ai_test_enter_company", {}, "Please enter a company name."), "error");
        if (nameInput) nameInput.focus();
        return;
      }
      const btn = document.getElementById("qualifyBtn");
      const box = document.getElementById("qualifyResultBox");
      btn.disabled = true;
      btn.innerHTML = `<span class="spinner"></span> ${escapeHtml(t("ui.settings.ai_test_running", {}, "Checking..."))}`;
      try {
        const res = await api("/api/companies/qualify", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ company_name: companyName })
        });
        if (!res.ok) {
          const errMsg = res._errorMessage || `${t("ui.toast.error_generic", {}, "Operation failed.")} (${res.status})`;
          box.innerHTML = `<div style="color: var(--danger); font-size: 13px;">${escapeHtml(errMsg)}</div>`;
          box.classList.remove("hidden");
          return;
        }
        const data = await res.json();
        const clsMap = { whitelist: "badge-green", blacklist: "badge-red", neutral: "badge-amber" };
        const decisionLabels = {
          whitelist: t("ui.settings.decision_whitelist", {}, "Whitelist"),
          blacklist: t("ui.settings.decision_blacklist", {}, "Blacklist"),
          neutral: t("ui.settings.decision_neutral", {}, "Neutral")
        };
        const decisionLabel = decisionLabels[data.decision] || data.decision || "-";
        const uc = data.used_config || {};
        const cfgParts = [];
        if (uc.provider) cfgParts.push(uc.provider);
        if (uc.model) cfgParts.push(uc.model);
        if (uc.thinking_level && uc.thinking_level !== "default") cfgParts.push(uc.thinking_level);
        if (typeof uc.web_search === "boolean") {
          const wsLabel = uc.provider === "gemini"
            ? t("ui.prefs.google_search", {}, "Google Search Grounding")
            : t("ui.prefs.web_search", {}, "Web Search");
          cfgParts.push(`${wsLabel}: ${uc.web_search ? t("ui.common.enabled", {}, "Enabled") : t("ui.common.disabled", {}, "Disabled")}`);
        }
        const usedCfgHtml = cfgParts.length
          ? `<div class="muted" style="margin-top: 8px; padding-top: 6px; border-top: 1px solid var(--border); font-size: 11px;">${escapeHtml(t("ui.settings.ai_test_used_config", {}, "Checked with"))}: ${escapeHtml(cfgParts.join(" · "))}</div>`
          : "";
        const aiScoreBadge = (data.company_score !== null && data.company_score !== undefined)
          ? `<span class="badge ${companyScoreBadgeClass(data.company_score)}">${escapeHtml(t("ui.companies.ai_score_label", {}, "AI Score"))}: ${Number(data.company_score)}/100</span>`
          : "";
        box.innerHTML = `
          <div class="row" style="gap: 6px; flex-wrap: wrap;">
            <strong>${escapeHtml(companyName)}</strong>
            ${aiScoreBadge}
            <span class="badge ${clsMap[data.decision] || "badge"}">${escapeHtml(decisionLabel)}</span>
            <span class="badge">${escapeHtml(t("ui.companies.confidence_label", {}, "Confidence"))}: ${Number(data.confidence ?? 0)}%</span>
          </div>
          ${renderScoreBreakdownPills(data.score_breakdown)}
          ${data.reasoning ? `<div style="margin-top: 6px; color: var(--text-soft);">${escapeHtml(data.reasoning)}</div>` : ""}
          ${renderCompanyProfileSummary(data.extracted_profile)}
          ${usedCfgHtml}
        `;
        box.classList.remove("hidden");
        loadSettingsAndBlacklist();
      } catch (err) {
        const errMsg = (err && err.message) ? err.message : t("ui.toast.error_generic", {}, "Operation failed.");
        box.innerHTML = `<div style="color: var(--danger); font-size: 13px;">${escapeHtml(errMsg)}</div>`;
        box.classList.remove("hidden");
      } finally {
        btn.disabled = false;
        btn.textContent = t("ui.settings.ai_test_btn", {}, "Test with AI");
      }
    }

    let scanLivePollTimer = null;
    let lastScanLiveData = null;
    let scanLiveWasRunning = false;
    let lastSeenProcessed = -1;
    let lastSeenNewJobs = -1;
    let lastSeenAiCompleted = -1;

    function formatDurationMMSS(secs) {
      const total = Math.max(0, Math.floor(Number(secs) || 0));
      const m = String(Math.floor(total / 60)).padStart(2, "0");
      const s = String(total % 60).padStart(2, "0");
      return `${m}:${s}`;
    }

    function setScanTriggerRunning(isRunning) {
      const btn = document.getElementById("scanTriggerBtn");
      if (!btn) return;
      if (isRunning) {
        btn.disabled = true;
        btn.innerHTML = `<span class="spinner"></span> ${escapeHtml(t("ui.scan.running", {}, "Scanning..."))}`;
      } else {
        btn.disabled = false;
        btn.textContent = t("ui.scan.run_btn", {}, "Run Scan");
      }
    }

    function closeScanLivePanel() {
      document.getElementById("scanLivePanel")?.classList.add("hidden");
    }

    async function cancelLiveScan() {
      const stopBtn = document.getElementById("stopScanBtn");
      if (stopBtn) {
        stopBtn.disabled = true;
        stopBtn.innerHTML = `<span class="spinner"></span> ${escapeHtml(t("ui.scan.live_stopping", {}, "Stopping..."))}`;
      }
      await api("/api/scan/cancel", { method: "POST" });
    }

    async function copyScanLiveReport() {
      const text = JSON.stringify(lastScanLiveData || {}, null, 2);
      try {
        if (navigator.clipboard && window.isSecureContext) {
          await navigator.clipboard.writeText(text);
        } else {
          const ta = document.createElement("textarea");
          ta.value = text;
          ta.style.position = "fixed";
          ta.style.left = "-9999px";
          document.body.appendChild(ta);
          ta.select();
          document.execCommand("copy");
          ta.remove();
        }
        showToast(t("ui.scan.live_report_copied", {}, "Diagnostic report copied."), "success");
      } catch (_) {
        showToast(t("ui.toast.error_generic", {}, "Operation failed."), "error");
      }
    }

    function renderScanLivePanel(data) {
      if (!data) return;
      lastScanLiveData = data;
      const badgeEl = document.getElementById("scanLiveStatusBadge");
      const elapsedEl = document.getElementById("scanLiveElapsed");
      const stallEl = document.getElementById("scanLiveStallBadge");
      const metricsEl = document.getElementById("scanLiveMetrics");
      const stepEl = document.getElementById("scanLiveCurrentStep");
      const eventsEl = document.getElementById("scanLiveEvents");
      if (!badgeEl || !metricsEl || !stepEl || !eventsEl) return;

      const statusMap = {
        running: { cls: "badge-blue", label: t("ui.scan.live_running", {}, "Scanning...") },
        completed: { cls: "badge-green", label: t("ui.scan.live_completed", {}, "Completed") },
        cancelled: { cls: "badge-amber", label: t("ui.scan.live_cancelled", {}, "Cancelled") },
        failed: { cls: "badge-red", label: t("ui.scan.live_failed", {}, "Failed") }
      };
      const st = statusMap[data.status] || { cls: "badge", label: data.status || "idle" };
      badgeEl.className = `badge ${st.cls}`;
      badgeEl.textContent = st.label;

      const stopBtn = document.getElementById("stopScanBtn");
      if (stopBtn) {
        if (data.status === "running") {
          stopBtn.classList.remove("hidden");
          if (data.cancel_requested) {
            stopBtn.disabled = true;
            stopBtn.innerHTML = `<span class="spinner"></span> ${escapeHtml(t("ui.scan.live_stopping", {}, "Stopping..."))}`;
          } else {
            stopBtn.disabled = false;
            stopBtn.textContent = t("ui.scan.live_stop_btn", {}, "Stop Scan");
          }
        } else {
          stopBtn.classList.add("hidden");
        }
      }

      const p = data.progress || {};
      const barEl = document.getElementById("scanLiveProgressBar");
      if (barEl) {
        const foundCnt = Number(p.found ?? 0);
        const procCnt = Number(p.processed ?? 0);
        const pct = foundCnt > 0 ? Math.min(100, Math.round((procCnt / foundCnt) * 100)) : (data.status === "completed" ? 100 : 0);
        barEl.style.width = `${pct}%`;
        barEl.style.background = data.status === "completed"
          ? "var(--success, #22c55e)"
          : data.status === "failed"
            ? "var(--danger)"
            : data.status === "cancelled"
              ? "var(--amber)"
              : "var(--primary)";
      }

      if (elapsedEl) {
        elapsedEl.textContent = `${t("ui.scan.live_elapsed", {}, "Elapsed")}: ${formatDurationMMSS(data.elapsed_seconds)}`;
      }
      if (stallEl) {
        if (data.status === "running" && data.stall_warning) {
          const dwell = Math.floor(Number(data.page_dwell_seconds || 0));
          stallEl.textContent = t("ui.scan.live_stall_warning", { seconds: dwell }, `Waiting on same page (${dwell}s)`);
          stallEl.classList.remove("hidden");
        } else {
          stallEl.classList.add("hidden");
        }
      }

      const issues = Number(p.warnings || 0) + Number(p.errors || 0) + Number(p.stalls || 0);
      const issuesCls = Number(p.errors || 0) > 0 ? "badge-red" : issues > 0 ? "badge-amber" : "badge";
      metricsEl.innerHTML = `
        <span class="badge">${escapeHtml(t("ui.scan.live_found", {}, "Found"))}: ${Number(p.found ?? 0)}</span>
        <span class="badge">${escapeHtml(t("ui.scan.live_processed", {}, "Processed"))}: ${Number(p.processed ?? 0)}</span>
        <span class="badge badge-blue">${escapeHtml(t("ui.scan.live_new", {}, "New"))}: ${Number(p.new_jobs ?? 0)}</span>
        <span class="badge badge-green">${escapeHtml(t("ui.scan.live_recommended", {}, "Recommended"))}: ${Number(p.recommended ?? 0)}</span>
        <span class="badge ${issuesCls}">${escapeHtml(t("ui.scan.live_issues", {}, "Warnings/Errors"))}: ${issues}</span>
      `;

      const stepMsg = data.current_step || t("ui.scan.live_no_events", {}, "Starting scan...");
      const jobInfo = (data.current_job_title || data.current_company)
        ? ` — <strong>${escapeHtml(data.current_job_title || "")}</strong>${data.current_company ? ` (${escapeHtml(data.current_company)})` : ""}`
        : "";
      const urlHtml = data.current_url
        ? ` <a href="${safeUrl(data.current_url)}" target="_blank" rel="noopener noreferrer" style="margin-left:4px;">${escapeHtml(data.current_url.length > 64 ? data.current_url.slice(0, 61) + "..." : data.current_url)} ↗</a>`
        : "";
      stepEl.innerHTML = `${escapeHtml(stepMsg)}${jobInfo}${urlHtml}`;

      const events = Array.isArray(data.events) ? data.events : [];
      if (!events.length) {
        eventsEl.innerHTML = `<span class="muted">${escapeHtml(t("ui.scan.live_no_events", {}, "Starting scan..."))}</span>`;
      } else {
        const levelColor = {
          info: "var(--text-soft)",
          warn: "var(--amber)",
          stall: "var(--amber)",
          error: "var(--danger)"
        };
        eventsEl.innerHTML = events.map(ev => {
          const tsRaw = String(ev.ts || "");
          const hhmmss = tsRaw.includes("T") ? tsRaw.split("T")[1].slice(0, 8) : tsRaw.slice(0, 8);
          const lvl = String(ev.level || "info").toLowerCase();
          const clr = levelColor[lvl] || "var(--text-soft)";
          const jobPart = ev.job_title ? ` (${escapeHtml(ev.job_title)})` : "";
          return `<div style="padding: 3px 0 3px 8px; border-left: 2px solid ${clr}; border-bottom: 1px solid rgba(128,128,128,0.12); word-break: break-word;">
            <span class="muted">[${escapeHtml(hhmmss || "--:--:--")}]</span>
            <span style="color:${clr}; font-weight:700;">[${escapeHtml(lvl.toUpperCase())}]</span>
            <span class="muted">[${escapeHtml(ev.stage || "")}]</span>
            <span>${escapeHtml(ev.message || "")}${jobPart}</span>
          </div>`;
        }).join("");
        eventsEl.scrollTop = eventsEl.scrollHeight;
      }
    }

    async function pollScanLive() {
      if (scanLivePollTimer) {
        clearTimeout(scanLivePollTimer);
        scanLivePollTimer = null;
      }
      const res = await api("/api/scan/live");
      if (!res.ok) {
        setScanTriggerRunning(false);
        return;
      }
      const data = await res.json();
      if (data.status && data.status !== "idle") {
        document.getElementById("scanLivePanel")?.classList.remove("hidden");
        renderScanLivePanel(data);
      }
      if (data.status === "running") {
        scanLiveWasRunning = true;
        setScanTriggerRunning(true);
        const p = data.progress || {};
        const curProc = Number(p.processed ?? 0);
        const curNew = Number(p.new_jobs ?? 0);
        const curAi = Number(p.ai_completed ?? 0);
        if (
          (lastSeenProcessed >= 0 && curProc > lastSeenProcessed) ||
          (lastSeenNewJobs >= 0 && curNew > lastSeenNewJobs) ||
          (lastSeenAiCompleted >= 0 && curAi > lastSeenAiCompleted)
        ) {
          loadJobs();
        }
        lastSeenProcessed = curProc;
        lastSeenNewJobs = curNew;
        lastSeenAiCompleted = curAi;
        scanLivePollTimer = setTimeout(pollScanLive, 1500);
      } else {
        setScanTriggerRunning(false);
        lastSeenProcessed = -1;
        lastSeenNewJobs = -1;
        lastSeenAiCompleted = -1;
        if (scanLiveWasRunning) {
          scanLiveWasRunning = false;
          if (data.status === "completed") {
            showToast(t("ui.toast.scan_done", {}, "Scan completed."), "success");
          } else if (data.status === "cancelled") {
            showToast(t("ui.scan.live_cancelled", {}, "Cancelled"), "info");
          } else if (data.status === "failed") {
            showToast(data.current_step || t("ui.scan.live_failed", {}, "Failed"), "error");
          }
          await Promise.all([loadJobs(), loadNotifications(), loadScanRuns()]);
        }
      }
    }

    async function checkActiveScanLive() {
      const res = await api("/api/scan/live");
      if (!res.ok) return;
      const data = await res.json();
      if (data.status === "running") {
        scanLiveWasRunning = true;
        document.getElementById("scanLivePanel")?.classList.remove("hidden");
        renderScanLivePanel(data);
        setScanTriggerRunning(true);
        if (scanLivePollTimer) clearTimeout(scanLivePollTimer);
        scanLivePollTimer = setTimeout(pollScanLive, 1500);
      }
    }

    async function triggerScan() {
      const keywords = document.getElementById("scanKeywords").value.trim();
      if (!keywords) return;
      setScanTriggerRunning(true);
      try {
        const workTypes = Array.from(document.querySelectorAll('input[name="scanWorkType"]:checked')).map(el => el.value);
        const expLevels = Array.from(document.querySelectorAll('input[name="scanExpLevel"]:checked')).map(el => el.value);
        const jobTypes = Array.from(document.querySelectorAll('input[name="scanJobType"]:checked')).map(el => el.value);
        const res = await api("/api/scan/trigger", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            keywords,
            location: document.getElementById("scanLocation").value.trim(),
            limit: Number(document.getElementById("scanLimit").value) || 10,
            min_score: Number(document.getElementById("scanMinScore").value) || 60,
            easy_apply_only: document.getElementById("scanEasyApply").checked,
            remote_only: workTypes.includes("remote"),
            date_posted: document.getElementById("scanDatePosted")?.value || "",
            sort_by: document.getElementById("scanSortBy")?.value || "",
            work_types: workTypes,
            experience_levels: expLevels,
            job_types: jobTypes,
            async_mode: true
          })
        });
        if (res.ok) {
          scanLiveWasRunning = true;
          lastSeenProcessed = -1;
          lastSeenNewJobs = -1;
          lastSeenAiCompleted = -1;
          document.getElementById("scanLivePanel")?.classList.remove("hidden");
          await pollScanLive();
        } else {
          setScanTriggerRunning(false);
        }
      } catch (_) {
        setScanTriggerRunning(false);
      }
    }

    function renderHealthCardLoading(kind) {
      const card = document.getElementById(`healthCard-${kind}`);
      if (!card) return;
      card.querySelector(".kv-value").innerHTML = `<span class="badge badge-blue"><span class="spinner"></span> ...</span>`;
      card.querySelector(".health-detail").textContent = "";
    }

    function renderHealthCardResult(kind, data) {
      const card = document.getElementById(`healthCard-${kind}`);
      if (!card) return;
      const valEl = card.querySelector(".kv-value");
      const detEl = card.querySelector(".health-detail");
      const okTxt = t("ui.settings.health_ok", {}, "Healthy");
      const errTxt = t("ui.settings.health_error", {}, "Error");
      const loginTxt = t("ui.settings.health_login", {}, "Login Required");
      if (kind === "db") {
        valEl.innerHTML = `<span class="badge ${data.ok ? "badge-green" : "badge-red"}">${escapeHtml(data.ok ? okTxt : errTxt)}</span>`;
        detEl.textContent = data.detail || "";
      } else if (kind === "linkedin") {
        valEl.innerHTML = (data.ok && data.authenticated)
          ? `<span class="badge badge-green">${escapeHtml(okTxt)}</span>`
          : (data.requires_login || data.requires_captcha)
            ? `<span class="badge badge-amber">${escapeHtml(loginTxt)}</span>`
            : `<span class="badge badge-red">${escapeHtml(errTxt)}</span>`;
        detEl.textContent = data.detail || "";
      } else if (kind === "llm") {
        valEl.innerHTML = `
          <span class="badge ${data.ok ? "badge-green" : "badge-red"}">${escapeHtml(data.ok ? okTxt : errTxt)}</span>
          ${data.provider ? `<span class="badge" style="margin-left: 4px;">${escapeHtml(data.provider)}${data.model ? ` / ${escapeHtml(data.model)}` : ""}</span>` : ""}
        `;
        detEl.textContent = data.detail || "";
      }
    }

    async function checkSingleHealth(kind) {
      renderHealthCardLoading(kind);
      const res = await api(`/api/system/health-check/${kind}`, { method: "POST" });
      if (!res.ok) {
        renderHealthCardResult(kind, { ok: false, detail: `HTTP ${res.status}` });
        return { ok: false };
      }
      const data = await res.json();
      renderHealthCardResult(kind, data);
      if (kind === "linkedin" && data.ok) {
        onboardingHealthOk = true;
        updateOnboardingBanner(currentCVStatus);
      }
      return data;
    }

    async function retestHealthCard(kind) {
      await checkSingleHealth(kind);
    }

    async function runSystemHealthCheck() {
      const btn = document.getElementById("healthCheckBtn");
      const prog = document.getElementById("healthCheckProgress");
      btn.disabled = true;
      btn.innerHTML = `<span class="spinner"></span> ...`;
      prog.classList.remove("hidden");
      try {
        prog.textContent = t("ui.settings.health_progress_db", {}, "1/3 Checking database...");
        const db = await checkSingleHealth("db");

        prog.textContent = t("ui.settings.health_progress_linkedin", {}, "2/3 Checking LinkedIn session...");
        const li = await checkSingleHealth("linkedin");

        prog.textContent = t("ui.settings.health_progress_llm", {}, "3/3 Checking LLM connection...");
        const llm = await checkSingleHealth("llm");

        prog.textContent = t("ui.settings.health_progress_done", {}, "All checks completed.");
        showToast(t("ui.settings.health_progress_done", {}, "All checks completed."), db.ok && li.ok && llm.ok ? "success" : "info");
      } finally {
        btn.disabled = false;
        btn.textContent = t("ui.settings.health_run_all_btn", {}, "Test Connections");
      }
    }

    async function refreshAll() {
      await loadSupportedLocales();
      await loadLocale(currentLang);
      await loadHealth();
      await Promise.all([
        loadCVVersions(),
        loadJobs(),
        loadCVStatus(),
        loadNotifications(),
        loadQAMemory(),
        loadScanRuns(),
        loadSettingsAndBlacklist()
      ]);
      await checkActiveScanLive();
      updateOnboardingBanner(currentCVStatus);
      connectEventStream();
      hasInitialized = true;
    }

    function applyTheme(theme) {
      const tVal = theme === "light" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", tVal);
      localStorage.setItem("jobflow_theme", tVal);
      const btn = document.getElementById("themeToggleBtn");
      if (btn) {
        btn.textContent = tVal === "dark" ? t("ui.header.theme_dark", {}, "🌙 Dark") : t("ui.header.theme_light", {}, "☀️ Light");
      }
    }

    function toggleTheme() {
      const current = document.documentElement.getAttribute("data-theme") || "dark";
      applyTheme(current === "dark" ? "light" : "dark");
    }

    document.addEventListener("click", (e) => {
      if (!e.target.closest(".reeval-menu-wrap")) closeAllReevalMenus();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeAllReevalMenus();
    });

    applyTheme(localStorage.getItem("jobflow_theme") || "dark");
    restoreSavedNavigation();
    refreshAll();
    setInterval(() => { if (!document.hidden) loadNotifications(); }, 15000);
  
