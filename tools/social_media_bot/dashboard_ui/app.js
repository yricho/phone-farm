(() => {
  "use strict";

  // Durasi aktivitas manusia yang ditawarkan tombol cepat (menit).
  const HUMAN_MINUTES = [5, 10, 15, 30, 60];
  const HUMAN_MINUTES_KEY = "gads.human.minutes";

  const ACTION_FIELDS = {
    follow: ["username"],
    post: ["text"],
    comment: ["url", "text"],
    report: ["url", "reason"],
    switch: ["account"],
  };

  // Mirror of platforms/platform_catalog(); keeps the selector usable while
  // /api/status is still loading (or when an older server is running).
  const FALLBACK_PLATFORMS = [
    {
      key: "facebook",
      label: "Facebook",
      package: "com.facebook.katana",
      actions: {
        follow: ["username"],
        post: ["text"],
        comment: ["url", "text"],
        report: ["url", "reason"],
        switch: ["account"],
      },
      notes:
        "Teks post dan report postingan didukung. Switch akun memakai menu profil Facebook di HP.",
    },
    {
      key: "instagram",
      label: "Instagram",
      package: "com.instagram.android",
      actions: { follow: ["username"], comment: ["url", "text"] },
      notes: "Instagram hanya mendukung follow & comment; posting butuh media.",
    },
    {
      key: "threads",
      label: "Threads",
      package: "com.instagram.barcelona",
      actions: {
        follow: ["username"],
        post: ["text"],
        comment: ["url", "text"],
      },
      notes: "Threads mendukung posting teks, follow dan balasan.",
    },
    {
      key: "x",
      label: "X",
      package: "com.twitter.android",
      actions: {
        follow: ["username"],
        post: ["text"],
        comment: ["url", "text"],
      },
      notes: "Post teks maksimal 280 karakter (akun gratis).",
    },
    {
      key: "tiktok",
      label: "TikTok",
      package: "com.zhiliaoapp.musically",
      actions: { follow: ["username"], comment: ["url", "text"] },
      notes: "TikTok hanya mendukung follow & comment; posting butuh video.",
    },
  ];

  const state = {
    status: null,
    logs: [],
    lastLogId: 0,
    paused: false,
    busy: false,
    target: "all",
    online: true,
    liveStrip: new Map(),
    liveUdid: null,
    liveMuted: false,
    liveMuteBusy: false,
    platform: null,
    platformsSignature: null,
    mode: "single",
    screenSize: "fit",
    setupLoaded: false,
    setupDirty: false,
    notifiedJobs: new Set(),
    toastedJobs: new Set(),
    jobsInitialized: false,
    latency: null,
    // Console V3 (grid view). V2 stays the default; both share /api/status.
    view:
      document.documentElement.dataset.view === "v3" ? "v3" : "v2",
    consoleSelected: new Set(),
    consoleFilter: "all",
    consoleFocusUdid: null,
    consoleSearch: "",
    consoleTileSize: 120,
    consolePreview: true,
    consoleLowband: false,
    consoleTiles: new Map(),
    consoleSlotsSignature: "",
    consoleObserver: null,
    consolePreviewActive: new Set(),
    consolePreviewQueue: [],
    consoleFocus: null,
    consoleTextTargets: [],
  };

  const $ = (id) => document.getElementById(id);

  const els = {
    offline: $("offline-banner"),
    rackName: $("rack-name"),
    rackHost: $("rack-host"),
    rackSize: $("rack-size"),
    connPill: $("conn-pill"),
    themeButton: $("btn-theme"),
    statConnected: $("stat-connected"),
    statTotal: $("stat-total"),
    statRunning: $("stat-running"),
    statQueued: $("stat-queued"),
    statLast: $("stat-last"),
    jobs: $("jobs-list"),
    logs: $("logs-list"),
    actionForm: $("action-form"),
    platformSelect: $("platform-select"),
    platformNote: $("platform-note"),
    actionSelect: $("action-select"),
    actionSchedule: $("action-schedule"),
    campaignText: $("campaign-text"),
    campaignTarget: $("campaign-target"),
    campaignPlatforms: $("campaign-platforms"),
    campaignInterval: $("campaign-interval"),
    campaignSchedule: $("campaign-schedule"),
    campaignSubmit: $("campaign-submit"),
    campaignHint: $("campaign-hint"),
    targetSelect: $("target-select"),
    usernameWrap: $("field-username-wrap"),
    username: $("field-username"),
    accountWrap: $("field-account-wrap"),
    account: $("field-account"),
    urlWrap: $("field-url-wrap"),
    url: $("field-url"),
    reasonWrap: $("field-reason-wrap"),
    reason: $("field-reason"),
    textWrap: $("field-text-wrap"),
    textActions: $("field-text-actions"),
    textRandom: $("field-text-random"),
    textRandomWrap: $("field-text-random-wrap"),
    generatePostText: $("generate-post-text"),
    generateCampaignText: $("generate-campaign-text"),
    textLabel: $("field-text-label"),
    text: $("field-text"),
    submit: $("action-submit"),
    hint: $("action-hint"),
    pause: $("log-pause"),
    clear: $("log-clear"),
    clock: $("server-clock"),
    toasts: $("toasts"),
    livePanel: $("screen-panel"),
    liveTitle: $("screen-panel-title"),
    liveSubtitle: $("screen-panel-subtitle"),
    liveImg: $("screen-panel-img"),
    liveEmpty: $("screen-panel-empty"),
    liveStatus: $("screen-panel-status"),
    liveClose: $("screen-panel-close"),
    liveRetry: $("screen-panel-retry"),
    panelSlot: $("screen-panel-slot"),
    panelDevice: $("screen-panel-device"),
    panelSession: $("screen-panel-session"),
    panelPort: $("screen-panel-port"),
    panelStream: $("screen-panel-stream"),
    screenSize: $("screen-size"),
    screenResolution: $("screen-resolution"),
    liveDeviceList: $("live-device-list"),
    liveStripCount: $("live-strip-count"),
    liveStripPrev: $("live-strip-prev"),
    liveStripNext: $("live-strip-next"),
    setupSummary: $("setup-summary"),
    setupRackName: $("setup-rack-name"),
    setupHost: $("setup-host"),
    setupDevices: $("setup-devices"),
    setupAdd: $("setup-add"),
    setupScan: $("setup-scan"),
    setupSave: $("setup-save"),
    setupHint: $("setup-hint"),
    limitFollow: $("limit-follow"),
    limitPost: $("limit-post"),
    limitComment: $("limit-comment"),
    limitLike: $("limit-like"),
    limitSave: $("limit-save"),
    limitReport: $("limit-report"),
    limitsSave: $("limits-save"),
    limitsReset: $("limits-reset"),
    healthCheck: $("health-check"),
    notifyEnable: $("notify-enable"),
    analyticsOk: $("analytics-ok"),
    analyticsFailed: $("analytics-failed"),
    analyticsDetail: $("analytics-detail"),
    automationHint: $("automation-hint"),
    screenBack: $("screen-back"),
    screenMute: $("screen-mute"),
    screenCloseApps: $("screen-close-apps"),
    screenHome: $("screen-home"),
    screenEnter: $("screen-enter"),
    screenText: $("screen-text"),
    screenSendText: $("screen-send-text"),
    screenInputStatus: $("screen-input-status"),
    modeSingle: $("mode-single"),
    modeBulk: $("mode-bulk"),
    bulkFields: $("bulk-fields"),
    bulkItems: $("bulk-items"),
    bulkInterval: $("bulk-interval"),
    bulkRetries: $("bulk-retries"),
    bulkFile: $("bulk-file"),
    bulkHint: $("bulk-hint"),
    rackOnline: $("rack-online"),
    footerAdb: $("footer-adb"),
    footerDot: $("footer-dot"),
    footerLatency: $("footer-latency"),
    footerCpu: $("footer-cpu"),
    footerDevice: $("footer-device"),
    footerScreen: $("footer-screen"),
    screenSnapshot: $("screen-snapshot"),
    deviceAddCard: $("device-add-card"),
    btnConsole: $("btn-console"),
    consoleRoot: $("console"),
    consoleSummary: $("console-summary"),
    consoleOnlineDot: $("console-online-dot"),
    consoleCountAll: $("console-count-all"),
    consoleCountOnline: $("console-count-online"),
    consoleCountOffline: $("console-count-offline"),
    consoleCountMuted: $("console-count-muted"),
    consoleSlots: $("console-slots"),
    consoleGrid: $("console-grid"),
    consoleGridWrap: document.querySelector(".console-grid-wrap"),
    consoleEmpty: $("console-empty"),
    consoleSelected: $("console-selected"),
    consoleSelectionHint: $("console-selection-hint"),
    consoleSelectOnline: $("console-select-online"),
    consoleInvert: $("console-invert"),
    consoleClear: $("console-clear"),
    consoleSearchInput: $("console-search"),
    consoleTileSizeInput: $("console-tile-size"),
    consolePreview: $("console-preview"),
    consoleLowband: $("console-lowband"),
    consoleMenu: $("console-menu"),
    consoleSideBackdrop: $("console-side-backdrop"),
    consoleSetup: $("console-setup"),
    consoleTheme: $("console-theme"),
    consoleThemeLabel: $("console-theme-label"),
    consoleHelp: $("console-help"),
    consoleV2: $("console-v2"),
    consoleLive: $("console-live"),
    consoleLiveTitle: $("console-live-title"),
    consoleLiveSub: $("console-live-sub"),
    consoleLiveStatus: $("console-live-status"),
    consoleLiveImg: $("console-live-img"),
    consoleLiveEmpty: $("console-live-empty"),
    consoleLiveFrame: $("console-live-frame"),
    consoleLiveBack: $("console-live-back"),
    consoleLiveHome: $("console-live-home"),
    consoleLiveEnter: $("console-live-enter"),
    consoleLiveText: $("console-live-text"),
    consoleLiveSend: $("console-live-send"),
    consoleLiveMute: $("console-live-mute"),
    consoleLiveCloseApps: $("console-live-closeapps"),
    consoleLiveSnapshot: $("console-live-snapshot"),
    consoleTextModal: $("console-text-modal"),
    consoleTextInput: $("console-text-input"),
    consoleTextHint: $("console-text-hint"),
    consoleTextSend: $("console-text-send"),
    consoleHelpModal: $("console-help-modal"),
  };

  const THEME_KEY = "gads.theme";
  const THEME_MEDIA = window.matchMedia("(prefers-color-scheme: light)");
  const THEME_COLORS = { dark: "#070a0d", light: "#eef2f7" };

  const VIEW_KEY = "gads.view";
  const CONSOLE_PREVIEW_KEY = "gads.console.preview";
  const CONSOLE_LOWBAND_KEY = "gads.console.lowband";
  const CONSOLE_TILE_KEY = "gads.console.tileSize";
  const CONSOLE_TILE_MIN = 110;
  const CONSOLE_TILE_MAX = 300;
  //: One capture loop per device is shared by the tiles and the live modal.
  //: Streaming every tile at once would hammer 40 Appium sessions, so only the
  //: visible ones (up to this limit) get a preview.
  const CONSOLE_PREVIEW_LIMIT = 24;
  const CONSOLE_PREVIEW_INTERVAL = 4;
  const CONSOLE_LOWBAND_INTERVAL = 10;

  function savedTheme() {
    try {
      const value = localStorage.getItem(THEME_KEY);
      return value === "light" || value === "dark" ? value : null;
    } catch (error) {
      /* localStorage can be unavailable in private mode */
      return null;
    }
  }

  function applyTheme(theme, persist) {
    const normalized = theme === "light" ? "light" : "dark";
    document.documentElement.dataset.theme = normalized;
    if (persist) {
      try {
        localStorage.setItem(THEME_KEY, normalized);
      } catch (error) {
        /* localStorage can be unavailable in private mode */
      }
    }
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = THEME_COLORS[normalized];
    if (els.themeButton) {
      const light = normalized === "light";
      els.themeButton.setAttribute("aria-pressed", String(light));
      els.themeButton.title = light
        ? "Aktifkan mode gelap"
        : "Aktifkan mode terang";
    }
  }

  function restoreTheme() {
    applyTheme(savedTheme() || "dark", false);
  }

  function toggleTheme() {
    const current =
      document.documentElement.dataset.theme === "light" ? "light" : "dark";
    applyTheme(current === "light" ? "dark" : "light", true);
  }

  async function api(path, options) {
    const response = await fetch(path, options || {});
    let data = {};
    try {
      data = await response.json();
    } catch (error) {
      data = {};
    }
    if (!response.ok) {
      throw new Error(data.error || `HTTP ${response.status}`);
    }
    return data;
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  const SVG_NS = "http://www.w3.org/2000/svg";

  function icon(name) {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("class", "btn-icon");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    const use = document.createElementNS(SVG_NS, "use");
    use.setAttribute("href", `#icon-${name}`);
    svg.append(use);
    return svg;
  }

  function setButtonLabel(button, text) {
    const label = button.querySelector("span");
    if (label) label.textContent = text;
  }

  function fmtTime(epoch) {
    if (!epoch) return "—";
    return new Date(epoch * 1000).toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  }

  function toneFor(status) {
    return (
      {
        succeeded: "ok",
        failed: "bad",
        running: "warn",
        queued: "muted",
        scheduled: "warn",
        cancelled: "muted",
      }[status] || "muted"
    );
  }

  // Toasts stack: several jobs can fail between two status polls, so each
  // message gets its own card instead of overwriting the previous one.
  const MAX_TOASTS = 4;
  const TOAST_MS = { bad: 12000, warn: 8000, ok: 4500 };

  function removeToast(node) {
    if (!node || !node.isConnected) return;
    node.remove();
  }

  function toast(message, tone, options) {
    if (!els.toasts) return null;
    const opts = options || {};
    const node = element("div", "toast" + (tone ? ` toast-${tone}` : ""));
    node.setAttribute("role", tone === "bad" ? "alert" : "status");
    if (opts.title) node.append(element("strong", "toast-title", opts.title));
    node.append(element("span", "toast-text", String(message)));
    const close = element("button", "toast-close", "×");
    close.type = "button";
    close.setAttribute("aria-label", "Tutup notifikasi");
    node.append(close);

    let timer = null;
    const dismiss = () => {
      clearTimeout(timer);
      removeToast(node);
    };
    close.addEventListener("click", dismiss);
    if (opts.onClick) {
      node.addEventListener("click", (event) => {
        if (event.target === close) return;
        opts.onClick();
      });
      node.classList.add("toast-clickable");
      node.title = opts.hint || "";
    }

    els.toasts.append(node);
    while (els.toasts.childElementCount > MAX_TOASTS) {
      els.toasts.firstElementChild.remove();
    }
    const duration = opts.duration ?? TOAST_MS[tone] ?? 4500;
    if (duration > 0) timer = setTimeout(dismiss, duration);
    return node;
  }

  function setOnline(online) {
    if (state.online === online) return;
    state.online = online;
    els.offline.hidden = online;
  }

  // ----------------------------------------------------------------------
  // Console view V3: compact grid of all phones, kept next to the classic V2
  // view. Both views share /api/status and the same action endpoints.
  // ----------------------------------------------------------------------
  function storedFlag(key, fallback) {
    try {
      const value = localStorage.getItem(key);
      if (value === "true") return true;
      if (value === "false") return false;
    } catch (error) {
      /* localStorage can be unavailable in private mode */
    }
    return fallback;
  }

  function storedNumber(key, fallback) {
    try {
      const value = Number(localStorage.getItem(key));
      if (Number.isFinite(value) && value > 0) return value;
    } catch (error) {
      /* use the default */
    }
    return fallback;
  }

  function clampConsoleTile(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return 120;
    return Math.min(
      CONSOLE_TILE_MAX,
      Math.max(CONSOLE_TILE_MIN, Math.round(number)),
    );
  }

  function setView(view, persist = true) {
    const normalized = view === "v3" ? "v3" : "v2";
    state.view = normalized;
    document.documentElement.dataset.view = normalized;
    if (persist) {
      try {
        localStorage.setItem(VIEW_KEY, normalized);
      } catch (error) {
        /* localStorage can be unavailable in private mode */
      }
    }
    if (els.consoleRoot) els.consoleRoot.hidden = normalized !== "v3";
    if (normalized === "v3") {
      syncConsoleThemeLabel();
      renderConsole();
      if (!state.status) refreshStatus();
    } else {
      stopAllConsolePreviews();
      closeConsoleLive();
      closeConsoleText();
      closeConsoleHelp();
      setConsoleSide(false);
    }
  }

  function syncConsoleThemeLabel() {
    if (!els.consoleThemeLabel) return;
    els.consoleThemeLabel.textContent =
      document.documentElement.dataset.theme === "light"
        ? "Dark mode"
        : "Light mode";
  }

  function setConsoleSide(open) {
    if (!els.consoleRoot) return;
    els.consoleRoot.classList.toggle("is-side-open", Boolean(open));
    if (els.consoleSideBackdrop) els.consoleSideBackdrop.hidden = !open;
  }

  function consoleDevices() {
    return state.status && Array.isArray(state.status.devices)
      ? state.status.devices
      : [];
  }

  function consoleSelectedDevices() {
    const selected = [];
    for (const device of consoleDevices()) {
      if (state.consoleSelected.has(device.udid)) selected.push(device);
    }
    return selected;
  }

  function consoleVisibleDevices() {
    const query = state.consoleSearch.trim().toLowerCase();
    return consoleDevices().filter((device) => {
      if (state.consoleFilter === "online" && !device.connected) return false;
      if (state.consoleFilter === "offline" && device.connected) return false;
      if (state.consoleFilter === "muted" && !device.muted) return false;
      if (
        state.consoleFilter === "slot" &&
        device.udid !== state.consoleFocusUdid
      ) {
        return false;
      }
      if (!query) return true;
      return `${device.slot} ${device.udid} ${device.appium_port}`
        .toLowerCase()
        .includes(query);
    });
  }

  /** Devices a toolbar action applies to: selection, else every online phone. */
  function consoleActionDevices({ onlineOnly = true } = {}) {
    const selected = consoleSelectedDevices();
    const pool = selected.length ? selected : consoleDevices();
    return onlineOnly ? pool.filter((device) => device.connected) : pool;
  }

  function setConsoleFilter(filter, udid) {
    if (filter === "slot" && state.consoleFilter === "slot" &&
        state.consoleFocusUdid === udid) {
      filter = "all";
      udid = null;
    }
    state.consoleFilter = filter;
    state.consoleFocusUdid = filter === "slot" ? udid : null;
    setConsoleSide(false);
    renderConsole();
  }

  function syncConsoleFilterButtons() {
    for (const button of document.querySelectorAll("[data-console-filter]")) {
      const filter = button.dataset.consoleFilter;
      button.classList.toggle(
        "is-active",
        filter === state.consoleFilter && filter !== "slot",
      );
    }
    for (const chip of els.consoleSlots.querySelectorAll(".console-slot")) {
      const active =
        state.consoleFilter === "slot" &&
        chip.dataset.udid === state.consoleFocusUdid;
      chip.classList.toggle("is-active", active);
      chip.setAttribute("aria-pressed", String(active));
    }
  }

  function buildConsoleSlots(devices) {
    const signature = devices
      .map((device) => `${device.udid}:${device.slot}`)
      .join("|");
    if (signature === state.consoleSlotsSignature) return;
    state.consoleSlotsSignature = signature;
    const fragment = document.createDocumentFragment();
    devices.forEach((device, index) => {
      const chip = element(
        "button",
        "console-slot",
        String(index + 1).padStart(2, "0"),
      );
      chip.type = "button";
      chip.dataset.udid = device.udid;
      chip.title = `${device.slot} · ${device.udid}`;
      chip.addEventListener("click", () =>
        setConsoleFilter("slot", device.udid),
      );
      fragment.append(chip);
    });
    els.consoleSlots.replaceChildren(fragment);
  }

  function updateConsoleSelectionUI() {
    const count = state.consoleSelected.size;
    if (els.consoleSelected) {
      els.consoleSelected.textContent = `${count} selected`;
    }
    if (els.consoleSelectionHint) {
      els.consoleSelectionHint.textContent = count
        ? "Aksi toolbar berlaku ke HP terpilih."
        : "Tanpa pilihan, aksi berlaku ke semua HP online.";
    }
    for (const [udid, tile] of state.consoleTiles) {
      const selected = state.consoleSelected.has(udid);
      tile.root.classList.toggle("is-selected", selected);
      tile.check.setAttribute("aria-pressed", String(selected));
    }
  }

  function toggleConsoleSelected(udid) {
    if (state.consoleSelected.has(udid)) {
      state.consoleSelected.delete(udid);
    } else {
      state.consoleSelected.add(udid);
    }
    updateConsoleSelectionUI();
  }

  function selectAllOnline() {
    for (const device of consoleDevices()) {
      if (device.connected) state.consoleSelected.add(device.udid);
    }
    updateConsoleSelectionUI();
  }

  function invertConsoleSelection() {
    for (const device of consoleDevices()) {
      if (state.consoleSelected.has(device.udid)) {
        state.consoleSelected.delete(device.udid);
      } else {
        state.consoleSelected.add(device.udid);
      }
    }
    updateConsoleSelectionUI();
  }

  function clearConsoleSelection() {
    state.consoleSelected.clear();
    updateConsoleSelectionUI();
  }

  function createConsoleTile(device, index) {
    const root = element("article", "console-tile");
    root.dataset.udid = device.udid;
    root.setAttribute("role", "listitem");

    const head = element("div", "console-tile-head");
    const badge = element("span", "console-index");
    const name = element("span", "console-name");
    const signal = icon("wifi");
    signal.classList.add("console-signal");
    const check = element("button", "console-check");
    check.type = "button";
    check.append(icon("check"));
    head.append(badge, name, signal, check);

    const screen = element("div", "console-screen");
    const img = element("img");
    img.alt = "";
    img.decoding = "async";
    img.hidden = true;
    const placeholder = element("div", "console-placeholder");
    const big = element("span", "console-slot-big");
    const label = element("span", "console-placeholder-label", "STANDBY");
    placeholder.append(big, label);
    const bar = element("span", "console-screen-bar");
    const dot = element("span", "console-screen-dot");
    const barText = element("span", "", "STANDBY");
    bar.append(dot, barText);
    screen.append(img, placeholder, bar);
    root.append(head, screen);
    els.consoleGrid.append(root);

    const tile = {
      root,
      screen,
      badge,
      name,
      check,
      img,
      placeholder,
      big,
      label,
      barText,
      device,
      index,
      inView: false,
      previewing: false,
      queued: false,
      previewFailedAt: 0,
      previewTimer: null,
      previewAbort: null,
      previewObjectUrl: null,
    };

    check.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      toggleConsoleSelected(tile.device.udid);
    });
    screen.addEventListener("click", () => openConsoleLive(tile.device.udid));
    img.addEventListener("load", () => {
      if (!state.consoleTiles.has(tile.device.udid)) return;
      if (!tile.previewing || !tile.device || !tile.device.connected) return;
      img.hidden = false;
      placeholder.hidden = true;
      tile.previewFailedAt = 0;
      tile.barText.textContent = "LIVE";
    });
    img.addEventListener("error", () => {
      if (!tile.previewing || !img.getAttribute("src")) return;
      tile.previewFailedAt = Date.now();
      releaseConsolePreview(tile);
      tile.placeholder.hidden = false;
      tile.label.textContent = "PREVIEW GAGAL";
      tile.barText.textContent = "ERROR";
    });

    if (state.consoleObserver) state.consoleObserver.observe(root);
    return tile;
  }

  function updateConsoleTile(tile, device, index) {
    tile.device = device;
    tile.index = index;
    const number = String(index + 1).padStart(2, "0");
    tile.root.style.order = String(index);
    tile.root.dataset.udid = device.udid;
    tile.badge.textContent = number;
    tile.big.textContent = number;
    tile.name.textContent = device.slot;
    tile.root.title =
      `${device.slot} · ${device.udid} · port ${device.appium_port}`;
    tile.root.classList.toggle("is-online", Boolean(device.connected));
    tile.root.classList.toggle("is-offline", !device.connected);
    tile.root.classList.toggle(
      "is-selected",
      state.consoleSelected.has(device.udid),
    );
    tile.check.setAttribute(
      "aria-pressed",
      String(state.consoleSelected.has(device.udid)),
    );
    tile.check.setAttribute("aria-label", `Pilih ${device.slot}`);
    tile.check.title = `Pilih ${device.slot}`;

    if (!device.connected) {
      if (tile.previewing) releaseConsolePreview(tile);
      tile.img.hidden = true;
      tile.placeholder.hidden = false;
      tile.label.textContent = "OFFLINE";
      tile.barText.textContent = "OFFLINE";
      return;
    }

    if (!tile.previewing) {
      tile.img.hidden = true;
      tile.placeholder.hidden = false;
      if (!state.consolePreview) {
        tile.label.textContent = "PREVIEW OFF";
      } else if (tile.queued) {
        tile.label.textContent = "MENUNGGU PREVIEW";
      } else {
        tile.label.textContent = "STANDBY";
      }
      tile.barText.textContent = tile.queued ? "QUEUED" : "STANDBY";
    }
  }

  function ensureConsoleTiles(devices, visible) {
    const udids = new Set(devices.map((device) => device.udid));
    for (const [udid, tile] of state.consoleTiles) {
      if (udids.has(udid)) continue;
      releaseConsolePreview(tile);
      state.consoleTiles.delete(udid);
      state.consolePreviewQueue = state.consolePreviewQueue.filter(
        (queued) => queued !== tile,
      );
      tile.root.remove();
    }
    devices.forEach((device, index) => {
      let tile = state.consoleTiles.get(device.udid);
      if (!tile) {
        tile = createConsoleTile(device, index);
        state.consoleTiles.set(device.udid, tile);
      }
      const show = visible.has(device.udid);
      tile.root.hidden = !show;
      if (!show) releaseConsolePreview(tile);
      updateConsoleTile(tile, device, index);
    });
  }

  function renderConsole() {
    if (!els.consoleRoot) return;
    const status = state.status;
    if (!status) return;
    const devices = consoleDevices();
    const online = devices.filter((device) => device.connected).length;
    const muted = devices.filter((device) => device.muted).length;

    els.consoleSummary.textContent =
      `${online}/${devices.length} online · ${status.rack.name}`;
    els.consoleOnlineDot.className =
      "dot " + (online ? "dot-on" : "dot-off");
    els.consoleCountAll.textContent = String(devices.length);
    els.consoleCountOnline.textContent = String(online);
    els.consoleCountOffline.textContent = String(devices.length - online);
    els.consoleCountMuted.textContent = String(muted);

    const present = new Set(devices.map((device) => device.udid));
    for (const udid of [...state.consoleSelected]) {
      if (!present.has(udid)) state.consoleSelected.delete(udid);
    }

    buildConsoleSlots(devices);
    syncConsoleFilterButtons();

    const visibleDevices = consoleVisibleDevices();
    const visible = new Set(visibleDevices.map((device) => device.udid));
    ensureConsoleTiles(devices, visible);
    els.consoleEmpty.hidden = visibleDevices.length > 0;
    els.consoleEmpty.textContent = devices.length
      ? "Tidak ada HP yang cocok dengan filter/pencarian."
      : "Belum ada HP di rack. Buka Setup rack di V2 untuk menambah.";
    updateConsoleSelectionUI();
    syncConsoleThemeLabel();
    // Tiles that became visible again may not get a new observer callback.
    for (const udid of visible) {
      const tile = state.consoleTiles.get(udid);
      if (!tile || tile.previewing) continue;
      if (tile.inView || !state.consoleObserver) requestConsolePreview(tile);
    }
  }

  // --- Live previews ------------------------------------------------------
  function consolePreviewInterval() {
    return state.consoleLowband
      ? CONSOLE_LOWBAND_INTERVAL
      : CONSOLE_PREVIEW_INTERVAL;
  }

  function startConsolePreview(tile) {
    if (!tile.device || !tile.device.connected) return;
    tile.previewing = true;
    tile.queued = false;
    tile.previewFailedAt = 0;
    state.consolePreviewActive.add(tile.device.udid);
    tile.img.hidden = true;
    tile.placeholder.hidden = false;
    tile.label.textContent = "MENYIAPKAN…";
    tile.barText.textContent = "STANDBY";
    pollConsolePreview(tile);
  }

  async function pollConsolePreview(tile) {
    if (!tile.previewing) return;
    if (!tile.device || !tile.device.connected || tile.root.hidden) {
      releaseConsolePreview(tile);
      return;
    }
    // Thumbnails are fetched as one-shot JPEGs instead of one long-lived
    // MJPEG stream per tile: browsers cap HTTP/1.1 connections per host, so
    // dozens of parallel streams would queue forever.
    const controller =
      typeof AbortController === "function" ? new AbortController() : null;
    tile.previewAbort = controller;
    const started = Date.now();
    let nextDelay = consolePreviewInterval() * 1000;
    try {
      const response = await fetch(
        `/api/devices/${encodeURIComponent(tile.device.udid)}/thumbnail`,
        {
          cache: "no-store",
          signal: controller ? controller.signal : undefined,
        },
      );
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const blob = await response.blob();
      if (!tile.previewing) return;
      if (tile.previewObjectUrl) URL.revokeObjectURL(tile.previewObjectUrl);
      tile.previewObjectUrl = URL.createObjectURL(blob);
      tile.img.src = tile.previewObjectUrl;
      tile.previewFailedAt = 0;
    } catch (error) {
      if (error && error.name === "AbortError") return;
      tile.previewAbort = null;
      tile.previewFailedAt = Date.now();
      releaseConsolePreview(tile);
      tile.placeholder.hidden = false;
      tile.label.textContent = "PREVIEW GAGAL";
      tile.barText.textContent = "ERROR";
      return;
    }
    tile.previewAbort = null;
    if (!tile.previewing) return;
    const elapsed = Date.now() - started;
    nextDelay = Math.max(1000, nextDelay - elapsed);
    tile.previewTimer = setTimeout(() => pollConsolePreview(tile), nextDelay);
  }

  function releaseConsolePreview(tile) {
    const wasActive = state.consolePreviewActive.delete(tile.device.udid);
    tile.previewing = false;
    tile.queued = false;
    if (tile.previewTimer) {
      clearTimeout(tile.previewTimer);
      tile.previewTimer = null;
    }
    if (tile.previewAbort) {
      try {
        tile.previewAbort.abort();
      } catch (error) {
        /* ignore */
      }
      tile.previewAbort = null;
    }
    if (tile.previewObjectUrl) {
      URL.revokeObjectURL(tile.previewObjectUrl);
      tile.previewObjectUrl = null;
    }
    if (tile.img.getAttribute("src")) tile.img.removeAttribute("src");
    tile.img.hidden = true;
    tile.placeholder.hidden = false;
    if (wasActive) pumpConsolePreviewQueue();
  }

  function requestConsolePreview(tile) {
    if (!state.consolePreview) return;
    if (!tile.device || !tile.device.connected) return;
    if (tile.previewing || tile.root.hidden) return;
    if (tile.previewFailedAt && Date.now() - tile.previewFailedAt < 30000) {
      return;
    }
    if (state.consolePreviewActive.size >= CONSOLE_PREVIEW_LIMIT) {
      if (!tile.queued) {
        tile.queued = true;
        state.consolePreviewQueue.push(tile);
        tile.label.textContent = "MENUNGGU PREVIEW";
        tile.barText.textContent = "QUEUED";
      }
      return;
    }
    startConsolePreview(tile);
  }

  function pumpConsolePreviewQueue() {
    while (
      state.consolePreviewActive.size < CONSOLE_PREVIEW_LIMIT &&
      state.consolePreviewQueue.length
    ) {
      const tile = state.consolePreviewQueue.shift();
      if (!tile || (tile.inView === false && state.consoleObserver)) continue;
      if (tile.previewing) continue;
      if (!state.consoleTiles.has(tile.device.udid)) continue;
      if (!state.consolePreview || !tile.device || !tile.device.connected) {
        continue;
      }
      if (tile.previewFailedAt && Date.now() - tile.previewFailedAt < 30000) {
        continue;
      }
      startConsolePreview(tile);
    }
  }

  function stopAllConsolePreviews() {
    state.consolePreviewQueue = [];
    for (const tile of state.consoleTiles.values()) {
      releaseConsolePreview(tile);
    }
  }

  function restartConsolePreviews() {
    const active = [];
    for (const tile of state.consoleTiles.values()) {
      if (tile.previewing) active.push(tile);
      else releaseConsolePreview(tile);
    }
    for (const tile of active) {
      releaseConsolePreview(tile);
      if (tile.inView || !state.consoleObserver) requestConsolePreview(tile);
    }
  }

  function setupConsoleObserver() {
    if (!window.IntersectionObserver || !els.consoleGridWrap) return;
    state.consoleObserver = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const tile = state.consoleTiles.get(entry.target.dataset.udid);
          if (!tile) continue;
          tile.inView = entry.isIntersecting;
          if (entry.isIntersecting) requestConsolePreview(tile);
          else releaseConsolePreview(tile);
        }
      },
      { root: els.consoleGridWrap, rootMargin: "200px 0px" },
    );
    for (const tile of state.consoleTiles.values()) {
      state.consoleObserver.observe(tile.root);
    }
  }

  function applyConsoleTileSize(value, persist) {
    const size = clampConsoleTile(value);
    state.consoleTileSize = size;
    if (els.consoleGrid) {
      els.consoleGrid.style.setProperty("--console-tile-size", `${size}px`);
    }
    if (els.consoleTileSizeInput) {
      els.consoleTileSizeInput.value = String(size);
    }
    if (persist) {
      try {
        localStorage.setItem(CONSOLE_TILE_KEY, String(size));
      } catch (error) {
        /* localStorage can be unavailable in private mode */
      }
    }
  }

  // --- Toolbar actions ----------------------------------------------------
  async function runForDevices(devices, worker, concurrency = 4) {
    if (!devices.length) return { ok: 0, failed: 0 };
    let cursor = 0;
    let ok = 0;
    let failed = 0;
    const runner = async () => {
      while (cursor < devices.length) {
        const device = devices[cursor];
        cursor += 1;
        try {
          await worker(device);
          ok += 1;
        } catch (error) {
          failed += 1;
          console.warn(`Console action failed for ${device.udid}:`, error);
        }
      }
    };
    await Promise.all(
      Array.from({ length: Math.min(concurrency, devices.length) }, runner),
    );
    return { ok, failed };
  }

  async function withConsoleBusy(button, worker) {
    if (!button || button.disabled) return;
    button.disabled = true;
    button.classList.add("is-busy");
    try {
      await worker();
    } finally {
      button.disabled = false;
      button.classList.remove("is-busy");
    }
  }

  function consoleResultToast(label, result) {
    const suffix = result.failed ? `, ${result.failed} gagal` : "";
    toast(
      `${label}: ${result.ok} HP${suffix}`,
      result.failed ? "bad" : "ok",
    );
  }

  async function consoleSendKey(key, button) {
    const targets = consoleActionDevices();
    if (!targets.length) {
      toast("Tidak ada HP online.", "bad");
      return;
    }
    await withConsoleBusy(button, async () => {
      const result = await runForDevices(targets, (device) =>
        postDeviceInput(device.udid, { type: "key", key }),
      );
      consoleResultToast(`Tombol ${key}`, result);
    });
  }

  async function consoleSnapshot(button) {
    const targets = consoleActionDevices();
    if (!targets.length) {
      toast("Tidak ada HP online.", "bad");
      return;
    }
    const limited = targets.slice(0, 10);
    if (limited.length < targets.length) {
      toast(`Snapshot ${limited.length} HP pertama dari ${targets.length}.`, "warn");
    }
    await withConsoleBusy(button, async () => {
      let ok = 0;
      for (const device of limited) {
        try {
          await downloadSnapshot(device.udid, device.slot);
          ok += 1;
        } catch (error) {
          console.warn("Snapshot failed:", device.udid, error);
        }
        await new Promise((resolve) => setTimeout(resolve, 250));
      }
      toast(`Snapshot: ${ok}/${limited.length} tersimpan.`, ok ? "ok" : "bad");
    });
  }

  async function consoleMute(button) {
    const targets = consoleActionDevices();
    if (!targets.length) {
      toast("Tidak ada HP online.", "bad");
      return;
    }
    const next = !targets.every((device) => device.muted);
    await withConsoleBusy(button, async () => {
      const result = await runForDevices(targets, async (device) => {
        const response = await api(
          `/api/devices/${encodeURIComponent(device.udid)}/audio`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ muted: next }),
          },
        );
        device.muted = Boolean(response.muted);
      });
      consoleResultToast(next ? "Mute" : "Unmute", result);
      renderConsole();
    });
  }

  async function consoleCloseApps(button) {
    const selected = consoleSelectedDevices().filter(
      (device) => device.connected,
    );
    if (!selected.length) {
      await closeApps("all");
      return;
    }
    await withConsoleBusy(button, async () => {
      const result = await runForDevices(selected, async (device) => {
        await api("/api/apps/close", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target: device.udid }),
        });
      });
      consoleResultToast("Close apps", result);
      await refreshStatus();
    });
  }

  async function consoleConnect(button) {
    const udids = state.consoleSelected.size
      ? [...state.consoleSelected]
      : null;
    await withConsoleBusy(button, async () => {
      try {
        const job = await api("/api/connect", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ udids }),
        });
        toast(`Job ${job.id}: ${job.label}`, "ok");
        await refreshStatus();
      } catch (error) {
        toast(`Connect gagal: ${error.message}`, "bad");
      }
    });
  }

  async function consoleDisconnect(button) {
    if (!window.confirm("Disconnect semua HP dari Appium?")) return;
    await withConsoleBusy(button, async () => {
      try {
        const job = await api("/api/disconnect", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: "{}",
        });
        toast(`Job ${job.id}: ${job.label}`, "ok");
        await refreshStatus();
      } catch (error) {
        toast(`Disconnect gagal: ${error.message}`, "bad");
      }
    });
  }

  async function consoleRunAction(action, button) {
    if (action === "text") {
      openConsoleText();
      return;
    }
    if (action === "snapshot") await consoleSnapshot(button);
    else if (action === "mute") await consoleMute(button);
    else if (action === "close-apps") await consoleCloseApps(button);
    else if (action === "connect") await consoleConnect(button);
    else if (action === "disconnect") await consoleDisconnect(button);
  }

  function openConsoleSetup() {
    setView("v2");
    const toggle = $("accordion-setup");
    if (toggle && toggle.getAttribute("aria-expanded") !== "true") {
      toggle.click();
    }
    scanSetup();
  }

  // --- Text and help modals ----------------------------------------------
  function openConsoleText() {
    const targets = consoleActionDevices().filter(
      (device) => device.connected,
    );
    if (!targets.length) {
      toast("Tidak ada HP online.", "bad");
      return;
    }
    state.consoleTextTargets = targets;
    els.consoleTextInput.value = "";
    els.consoleTextHint.textContent =
      `Akan dikirim ke ${targets.length} HP` +
      (state.consoleSelected.size ? " terpilih." : " online.");
    els.consoleTextModal.hidden = false;
    setTimeout(() => els.consoleTextInput.focus(), 20);
  }

  function closeConsoleText() {
    if (!els.consoleTextModal) return;
    els.consoleTextModal.hidden = true;
    state.consoleTextTargets = [];
  }

  async function sendConsoleText() {
    const text = els.consoleTextInput.value;
    if (!text) {
      els.consoleTextHint.textContent = "Teks masih kosong.";
      return;
    }
    const targets = state.consoleTextTargets.length
      ? state.consoleTextTargets
      : consoleActionDevices();
    if (!targets.length) {
      toast("Tidak ada HP online.", "bad");
      return;
    }
    els.consoleTextSend.disabled = true;
    try {
      const result = await runForDevices(targets, (device) =>
        postDeviceInput(device.udid, { type: "text", text }),
      );
      consoleResultToast("Teks", result);
      closeConsoleText();
    } finally {
      els.consoleTextSend.disabled = false;
    }
  }

  function openConsoleHelp() {
    els.consoleHelpModal.hidden = false;
  }

  function closeConsoleHelp() {
    if (els.consoleHelpModal) els.consoleHelpModal.hidden = true;
  }

  // --- Live screen modal --------------------------------------------------
  function setConsoleLiveStatus(text, tone) {
    els.consoleLiveStatus.textContent = text;
    els.consoleLiveStatus.className = `pill pill-${tone || "muted"}`;
  }

  function renderConsoleLiveMute(device) {
    const muted = Boolean(device && device.muted);
    els.consoleLiveMute.classList.toggle("is-active", muted);
    setButtonLabel(els.consoleLiveMute, muted ? "Unmute" : "Mute");
    const use = els.consoleLiveMute.querySelector("use");
    if (use) {
      use.setAttribute(
        "href",
        muted ? "#icon-volume-off" : "#icon-volume",
      );
    }
  }

  function openConsoleLive(udid) {
    const device = currentDevice(udid);
    if (!device || !els.consoleLive) return;
    state.consoleFocus = udid;
    els.consoleLiveTitle.textContent = device.slot;
    els.consoleLiveSub.textContent =
      `${device.udid} · port ${device.appium_port}`;
    els.consoleLive.hidden = false;
    els.consoleLiveImg.hidden = true;
    els.consoleLiveEmpty.hidden = false;
    els.consoleLiveEmpty.textContent = device.connected
      ? "Menghubungkan…"
      : "Device offline.";
    setConsoleLiveStatus(
      device.connected ? "Menunggu" : "Offline",
      device.connected ? "muted" : "bad",
    );
    els.consoleLiveText.value = "";
    renderConsoleLiveMute(device);
    els.consoleLiveCloseApps.disabled = !device.connected;
    els.consoleLiveSnapshot.disabled = !device.connected;
    els.consoleLiveMute.disabled = !device.connected;
    els.consoleLiveText.disabled = !device.connected;
    els.consoleLiveSend.disabled = !device.connected;
    if (device.connected) {
      els.consoleLiveImg.src =
        `/api/devices/${encodeURIComponent(udid)}/stream?interval=1`;
    } else {
      els.consoleLiveImg.removeAttribute("src");
    }
  }

  function closeConsoleLive() {
    if (!els.consoleLive || els.consoleLive.hidden) return;
    els.consoleLive.hidden = true;
    els.consoleLiveImg.removeAttribute("src");
    els.consoleLiveImg.hidden = true;
    state.consoleFocus = null;
  }

  function sendConsoleLiveText() {
    const text = els.consoleLiveText.value;
    if (!text || !state.consoleFocus) return;
    els.consoleLiveText.value = "";
    consoleLiveInput({ type: "text", text });
  }

  async function consoleLiveInput(payload) {
    const udid = state.consoleFocus;
    if (!udid) return;
    try {
      await postDeviceInput(udid, payload);
    } catch (error) {
      setConsoleLiveStatus("Gagal", "bad");
      toast(`Input gagal: ${error.message}`, "bad");
    }
  }

  async function toggleConsoleLiveMute() {
    const udid = state.consoleFocus;
    const device = currentDevice(udid);
    if (!device || !device.connected) return;
    const next = !device.muted;
    try {
      const response = await api(
        `/api/devices/${encodeURIComponent(udid)}/audio`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ muted: next }),
        },
      );
      device.muted = Boolean(response.muted);
      renderConsoleLiveMute(device);
    } catch (error) {
      toast(`Gagal ubah suara: ${error.message}`, "bad");
    }
  }

  let consolePointerStart = null;

  function bindConsoleLivePointer() {
    els.consoleLiveImg.addEventListener("pointerdown", (event) => {
      if (!state.consoleFocus) return;
      const point = screenPointFromEvent(event, els.consoleLiveImg);
      if (!point) return;
      event.preventDefault();
      if (els.consoleLiveImg.setPointerCapture) {
        try {
          els.consoleLiveImg.setPointerCapture(event.pointerId);
        } catch (error) {
          /* ignore */
        }
      }
      consolePointerStart = { point, time: performance.now() };
    });
    els.consoleLiveImg.addEventListener("pointerup", (event) => {
      if (!consolePointerStart || !state.consoleFocus) return;
      const start = consolePointerStart;
      consolePointerStart = null;
      const end = screenPointFromEvent(event, els.consoleLiveImg);
      if (!end) return;
      event.preventDefault();
      showRipple(event.clientX, event.clientY, els.consoleLiveImg);
      const distance = Math.hypot(
        end.x - start.point.x,
        end.y - start.point.y,
      );
      if (distance < 0.02) {
        consoleLiveInput({ type: "tap", x: end.x, y: end.y });
      } else {
        const duration = Math.min(
          1500,
          Math.max(120, Math.round(performance.now() - start.time)),
        );
        consoleLiveInput({
          type: "swipe",
          from: start.point,
          to: end,
          duration,
        });
      }
    });
    els.consoleLiveImg.addEventListener("pointercancel", () => {
      consolePointerStart = null;
    });
  }

  function restoreConsolePreferences() {
    state.consolePreview = storedFlag(CONSOLE_PREVIEW_KEY, true);
    state.consoleLowband = storedFlag(CONSOLE_LOWBAND_KEY, false);
    state.consoleTileSize = clampConsoleTile(
      storedNumber(CONSOLE_TILE_KEY, 120),
    );
    if (els.consolePreview) els.consolePreview.checked = state.consolePreview;
    if (els.consoleLowband) els.consoleLowband.checked = state.consoleLowband;
    applyConsoleTileSize(state.consoleTileSize, false);
    setupConsoleObserver();
    setView(state.view, false);
  }

  function render() {
    const status = state.status;
    if (!status) return;

    const connected = status.summary.connected;
    const total = status.summary.total;

    els.rackName.textContent = status.rack.name;
    els.rackHost.textContent = status.rack.host || "—";
    els.rackSize.textContent = status.rack.size;
    if (els.rackOnline) {
      els.rackOnline.textContent = `${connected} terhubung`;
    }

    const allOnline = total > 0 && connected === total;
    els.connPill.textContent =
      `${connected}/${total} Terhubung` + (allOnline ? " (Online)" : "");
    els.connPill.className =
      "pill " +
      (allOnline ? "pill-ok" : connected ? "pill-warn" : "pill-muted");

    els.statConnected.textContent = connected;
    els.statTotal.textContent = `dari ${total}`;
    els.statRunning.textContent = status.summary.running_jobs;
    els.statQueued.textContent = status.summary.queued_jobs;

    const last = status.jobs[0];
    els.statLast.textContent = last ? last.label : "Belum ada";
    els.statLast.className =
      "stat-value stat-value-small " + (last ? `job-${last.status}` : "");

    els.clock.textContent = new Date(status.server_time * 1000).toLocaleString();

    if (els.footerAdb) {
      els.footerAdb.textContent = connected ? "Running" : "Idle";
      els.footerAdb.dataset.state = connected ? "ok" : "idle";
    }
    if (els.footerDot) {
      els.footerDot.className = "dot " + (connected ? "dot-on" : "dot-off");
    }
    if (els.footerLatency) {
      els.footerLatency.textContent =
        state.latency == null ? "—" : `${state.latency} ms`;
    }
    if (els.footerDevice) {
      els.footerDevice.textContent = state.liveUdid || "—";
    }
    const screenSource = status.tuning && status.tuning.screen_source;
    if (els.footerScreen) els.footerScreen.textContent = screenSource || "—";

    renderLiveStrip(status.devices);
    renderSetup(status);
    renderPlatforms(status.platforms || [], status.default_platform);
    renderTargets(status.devices);
    renderCampaignPlatforms(status.platforms || []);
    renderJobs(status.jobs);
    updateLivePanel();
    if (state.view === "v3") renderConsole();
  }

  function createLiveChip(device) {
    const button = element("button", "live-device");
    button.type = "button";
    const top = element("span", "live-device-top");
    const dot = element("span", "dot");
    const slot = element("span", "live-device-slot");
    const badge = element("span", "live-device-badge");
    top.append(dot, slot, badge);
    const udid = element("span", "live-device-udid");
    const meta = element("span", "live-device-meta");
    const port = element("span", "live-device-port");
    const session = element("span", "live-device-session");
    meta.append(port, session);
    button.append(top, udid, meta);

    const entry = { button, dot, slot, badge, udid, port, session, device };
    button.addEventListener("click", () => openScreen(entry.device.udid));
    return entry;
  }

  function updateLiveChip(entry, device) {
    entry.device = device;
    entry.button.dataset.udid = device.udid;
    entry.button.title =
      `${device.slot} · ${device.udid} · port ${device.appium_port}`;
    entry.dot.className =
      "dot " + (device.connected ? "dot-on" : "dot-off");
    entry.slot.textContent = device.slot;
    const active = state.liveUdid === device.udid;
    entry.badge.textContent = active
      ? "AKTIF"
      : device.connected
        ? "Online"
        : "Offline";
    entry.badge.className =
      "live-device-badge " +
      (active ? "is-active" : device.connected ? "is-online" : "is-offline");
    entry.udid.textContent = device.udid;
    entry.port.textContent = `Port ${device.appium_port}`;
    entry.session.textContent = device.session_id
      ? `Sess ${device.session_id.slice(0, 8)}`
      : "No session";
    entry.button.className = [
      "live-device",
      device.connected ? "is-connected" : "is-offline",
      active ? "is-active" : "",
    ].filter(Boolean).join(" ");
    entry.button.setAttribute("aria-pressed", String(active));
  }

  function renderLiveStrip(devices) {
    const seen = new Set();
    for (const device of devices) {
      seen.add(device.udid);
      let entry = state.liveStrip.get(device.udid);
      if (!entry) {
        entry = createLiveChip(device);
        state.liveStrip.set(device.udid, entry);
      }
      updateLiveChip(entry, device);
      if (!entry.button.parentNode) els.liveDeviceList.append(entry.button);
    }

    for (const [udid, entry] of state.liveStrip) {
      if (!seen.has(udid)) {
        entry.button.remove();
        state.liveStrip.delete(udid);
      }
    }
    const online = devices.filter((device) => device.connected).length;
    els.liveStripCount.textContent =
      `${devices.length} slot · ${online} online`;
  }

  function scrollLiveStrip(direction) {
    const list = els.liveDeviceList;
    const amount = Math.max(180, Math.round(list.clientWidth * 0.7));
    list.scrollBy({ left: direction * amount, behavior: "smooth" });
  }

  function centerLiveChip(entry) {
    const list = els.liveDeviceList;
    const listRect = list.getBoundingClientRect();
    const chipRect = entry.button.getBoundingClientRect();
    const target =
      list.scrollLeft +
      (chipRect.left - listRect.left) -
      (listRect.width - chipRect.width) / 2;
    list.scrollTo({ left: Math.max(0, target), behavior: "smooth" });
  }

  function setSetupHint(text, error = false) {
    els.setupHint.textContent = text;
    els.setupHint.classList.toggle("hint-error", error);
  }

  function setupRows() {
    return [...els.setupDevices.querySelectorAll(".setup-device")];
  }

  function setupValues(row) {
    return {
      slot: row.querySelector(".setup-slot").value.trim(),
      udid: row.querySelector(".setup-udid").value.trim(),
      port: row.querySelector(".setup-port").value,
    };
  }

  function nextSetupSlot() {
    let maximum = 0;
    for (const row of setupRows()) {
      const match = setupValues(row).slot.match(/^slot-(\d+)$/i);
      if (match) maximum = Math.max(maximum, Number(match[1]));
    }
    return `slot-${String(maximum + 1).padStart(2, "0")}`;
  }

  function nextSetupPort() {
    const ports = setupRows()
      .map((row) => Number(setupValues(row).port))
      .filter((value) => Number.isInteger(value) && value > 0);
    return ports.length ? Math.max(...ports) + 1 : 4723;
  }

  function markSetupDirty() {
    state.setupDirty = true;
  }

  function updateSetupSummary() {
    const count = setupRows().filter(
      (row) => setupValues(row).udid,
    ).length;
    els.setupSummary.textContent = `${count} device`;
  }

  function createSetupRow(device = {}) {
    const row = element("div", "setup-device");
    const slot = element("input", "setup-slot");
    slot.type = "text";
    slot.placeholder = "slot-01";
    slot.value = device.slot || "";
    slot.setAttribute("aria-label", "Nama slot device");

    const udid = element("input", "setup-udid");
    udid.type = "text";
    udid.placeholder = "UDID / serial ADB";
    udid.value = device.udid || "";
    udid.autocomplete = "off";
    udid.spellcheck = false;
    udid.setAttribute("aria-label", "UDID atau serial ADB");

    const port = element("input", "setup-port");
    port.type = "number";
    port.min = "1";
    port.max = "65535";
    port.value = device.appium_port || nextSetupPort();
    port.setAttribute("aria-label", "Port Appium");

    const remove = element("button", "btn btn-ghost btn-small setup-remove", "");
    remove.type = "button";
    remove.title = "Hapus device";
    remove.setAttribute("aria-label", "Hapus device");
    remove.append(icon("x"));

    row.append(slot, udid, port, remove);
    row.addEventListener("input", () => {
      markSetupDirty();
      updateSetupSummary();
    });
    remove.addEventListener("click", () => {
      row.remove();
      markSetupDirty();
      if (!setupRows().length) createSetupRow();
      updateSetupSummary();
    });
    els.setupDevices.append(row);
    return row;
  }

  function renderSetup(status) {
    if (state.setupLoaded) return;
    els.setupRackName.value = status.rack.name || "rack-01";
    els.setupHost.value = status.rack.host || "127.0.0.1";
    els.setupDevices.replaceChildren();
    for (const device of status.devices) {
      createSetupRow({
        slot: device.slot,
        udid: device.udid,
        appium_port: device.appium_port,
      });
    }
    if (!status.devices.length) createSetupRow();
    updateSetupSummary();
    state.setupLoaded = true;
    state.setupDirty = false;
  }


  function collectSetupConfig() {
    const devices = [];
    for (const row of setupRows()) {
      const values = setupValues(row);
      if (!values.slot && !values.udid && !values.port) continue;
      if (!values.udid) {
        throw new Error("UDID / serial ADB tidak boleh kosong");
      }
      if (!values.slot) {
        throw new Error("Nama slot tidak boleh kosong");
      }
      const port = Number(values.port);
      if (!Number.isInteger(port) || port < 1 || port > 65535) {
        throw new Error(`Port untuk ${values.slot} harus 1–65535`);
      }
      devices.push({
        udid: values.udid,
        device_name: values.slot,
        appium_port: port,
      });
    }
    if (!devices.length) {
      throw new Error("Tambahkan minimal satu device");
    }
    const rack = els.setupRackName.value.trim();
    const host = els.setupHost.value.trim();
    if (!rack) throw new Error("Nama rack tidak boleh kosong");
    if (!host) throw new Error("Appium host tidak boleh kosong");
    return { rack, host, devices };
  }

  async function scanSetup() {
    const label = els.setupScan.querySelector("span").textContent;
    els.setupScan.disabled = true;
    setButtonLabel(els.setupScan, "Scanning…");
    setSetupHint("Mencari HP lewat adb devices…");
    try {
      const data = await api("/api/config/scan");
      for (const row of setupRows()) {
        const values = setupValues(row);
        if (!values.slot && !values.udid && !values.port) row.remove();
      }
      const existing = new Set(
        setupRows()
          .map((row) => setupValues(row).udid)
          .filter(Boolean),
      );
      let added = 0;
      for (const device of data.devices || []) {
        if (existing.has(device.udid)) continue;
        createSetupRow({
          slot: nextSetupSlot(),
          udid: device.udid,
          appium_port: nextSetupPort(),
        });
        existing.add(device.udid);
        added += 1;
      }
      if (!setupRows().length) createSetupRow();
      updateSetupSummary();
      if (added) markSetupDirty();
      let message = `${data.count || 0} HP siap${added ? `, ${added} baru ditambahkan` : ""}.`;
      if (data.skipped && data.skipped.length) {
        message +=
          " Dilewati: " +
          data.skipped
            .map((item) => `${item.udid} (${item.status})`)
            .join(", ");
      }
      setSetupHint(message);
    } catch (error) {
      setSetupHint(`Scan gagal: ${error.message}`, true);
    } finally {
      els.setupScan.disabled = false;
      setButtonLabel(els.setupScan, label);
    }
  }

  async function saveSetup() {
    let config;
    try {
      config = collectSetupConfig();
    } catch (error) {
      setSetupHint(error.message, true);
      return;
    }

    const label = els.setupSave.querySelector("span").textContent;
    els.setupSave.disabled = true;
    setButtonLabel(els.setupSave, "Menyimpan…");
    setSetupHint("Menyimpan manifest dan menerapkan konfigurasi…");
    try {
      await api("/api/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(config),
      });
      state.setupLoaded = false;
      state.setupDirty = false;
      setSetupHint("Konfigurasi tersimpan. Rack siap di-connect.");
      toast("Konfigurasi rack berhasil disimpan", "ok");
      await refreshStatus();
    } catch (error) {
      setSetupHint(`Gagal menyimpan: ${error.message}`, true);
    } finally {
      els.setupSave.disabled = false;
      setButtonLabel(els.setupSave, label);
    }
  }


  function renderTargets(devices) {
    const known = new Set(devices.map((device) => device.udid));
    if (state.target !== "all" && !known.has(state.target)) {
      state.target = "all";
    }

    els.targetSelect.replaceChildren();
    els.targetSelect.append(new Option("All connected devices", "all"));
    for (const device of devices) {
      els.targetSelect.append(
        new Option(`${device.slot} · ${device.udid}`, device.udid),
      );
    }
    els.targetSelect.value = state.target;

    const campaignValue = els.campaignTarget.value || "all";
    els.campaignTarget.replaceChildren();
    els.campaignTarget.append(new Option("All connected devices", "all"));
    for (const device of devices) {
      els.campaignTarget.append(
        new Option(`${device.slot} · ${device.udid}`, device.udid),
      );
    }
    els.campaignTarget.value = known.has(campaignValue) ? campaignValue : "all";
  }

  function renderCampaignPlatforms(platforms) {
    const catalog = Array.isArray(platforms) ? platforms : [];
    const checked = new Set(
      [...els.campaignPlatforms.querySelectorAll("input:checked")].map(
        (input) => input.value,
      ),
    );
    const supported = catalog.filter(
      (platform) => platform.actions && platform.actions.post,
    );
    els.campaignPlatforms.replaceChildren();
    if (!supported.length) {
      els.campaignPlatforms.append(
        element("p", "hint", "Belum ada platform dengan text post."),
      );
      return;
    }
    for (const platform of supported) {
      const label = element("label", "campaign-option");
      const input = element("input");
      input.type = "checkbox";
      input.value = platform.key;
      input.checked = checked.has(platform.key);
      label.append(input, element("span", "", platform.label));
      els.campaignPlatforms.append(label);
    }
  }

  function scheduleValue(input) {
    if (!input.value) return null;
    const date = new Date(input.value);
    return Number.isNaN(date.getTime()) ? null : date.toISOString();
  }

  function renderAutomation(data) {
    const limits = data.limits || {};
    els.limitFollow.value = limits.follow ?? 0;
    els.limitPost.value = limits.post ?? 0;
    els.limitComment.value = limits.comment ?? 0;
    els.limitLike.value = limits.like ?? 0;
    els.limitSave.value = limits.save ?? 0;
    els.limitReport.value = limits.report ?? 0;

    const totals = data.totals || {};
    els.analyticsOk.textContent = String(totals.ok || 0);
    els.analyticsFailed.textContent = String(totals.failed || 0);
    els.analyticsDetail.replaceChildren();
    const analytics = data.analytics || {};
    for (const [platform, actions] of Object.entries(analytics)) {
      for (const [action, counters] of Object.entries(actions)) {
        const row = element("div", "analytics-row");
        row.append(
          element("span", "", `${platform} · ${action}`),
          element(
            "span",
            "",
            `${counters.ok || 0} ok / ${counters.failed || 0} gagal`,
          ),
        );
        els.analyticsDetail.append(row);
      }
    }
    if (!els.analyticsDetail.childNodes.length) {
      els.analyticsDetail.append(
        element("span", "hint", "Belum ada aktivitas hari ini."),
      );
    }
  }

  async function refreshAutomation() {
    try {
      renderAutomation(await api("/api/automation"));
    } catch (error) {
      els.automationHint.textContent =
        `Gagal memuat automation: ${error.message}`;
      els.automationHint.classList.add("hint-error");
    }
  }

  /** Number of failed items reported by a finished job (0 when unknown). */
  function jobFailureCount(job) {
    const progress = job && job.progress;
    if (progress && Number(progress.failed) > 0) return Number(progress.failed);
    return 0;
  }

  /**
   * Surface a finished job's error message as a toast.
   *
   * A job counts as failed when the worker marks it `failed` (nothing worked,
   * or the job itself raised) or when it finished with failed items/devices
   * (`1 ok, 1 failed`). Cancellations by the operator are not errors.
   */
  function jobResultToast(job) {
    if (!job || !job.id || state.toastedJobs.has(job.id)) return;
    if (!["succeeded", "failed", "cancelled"].includes(job.status)) return;
    state.toastedJobs.add(job.id);
    if (job.status === "cancelled") return;

    const failures = jobFailureCount(job);
    const failed = job.status === "failed" || failures > 0;
    if (!failed) return;

    const summary = job.message || job.label || "Job gagal";
    toast(summary, "bad", {
      title: `${job.id} · ${job.label || job.type || "job"}`,
      // Failures stay a bit longer than confirmations, then fade on their own;
      // the close button and the 4-card cap keep the corner readable.
      duration: 30000,
      onClick: () => {
        const item = document.getElementById(`job-${job.id}`);
        if (item && typeof item.scrollIntoView === "function") {
          item.scrollIntoView({ block: "nearest", behavior: "smooth" });
        }
      },
      hint: "Klik untuk melihat job di daftar.",
    });
  }

  function maybeNotify(job) {
    if (!job || !["succeeded", "failed", "cancelled"].includes(job.status)) {
      return;
    }
    if (state.notifiedJobs.has(job.id)) return;
    state.notifiedJobs.add(job.id);
    if (!("Notification" in window) || Notification.permission !== "granted") {
      return;
    }
    try {
      new Notification(`Job ${job.status}`, {
        body: job.label || job.message || job.id,
      });
    } catch (error) {
      /* notification can fail in restricted browsers */
    }
  }

  function renderJobs(jobs) {
    els.jobs.replaceChildren();
    // Jobs already present on the first render are history: never toast them,
    // otherwise reloading the dashboard would replay every old failure.
    if (!state.jobsInitialized) {
      for (const current of jobs) {
        state.notifiedJobs.add(current.id);
        state.toastedJobs.add(current.id);
      }
      state.jobsInitialized = true;
    }
    if (!jobs.length) {
      els.jobs.append(element("li", "empty", "Belum ada job."));
      return;
    }
    // Notify for every finished job, not just the ones in the visible slice.
    for (const job of jobs) {
      maybeNotify(job);
      jobResultToast(job);
    }
    for (const job of jobs.slice(0, 8)) {
      const item = element("li", "job");
      item.id = `job-${job.id}`;
      const top = element("div", "job-top");
      top.append(element("span", "job-label", job.label));
      top.append(
        element("span", `badge badge-${toneFor(job.status)}`, job.status),
      );
      item.append(top);
      item.append(element("p", "job-message", job.message || ""));

      if (job.progress && job.progress.total) {
        const progress = element("div", "job-progress");
        const track = element("div", "progress-track");
        const bar = element("div", "progress-bar");
        const percent = Math.round(
          (job.progress.done / job.progress.total) * 100,
        );
        bar.style.width = `${Math.min(100, Math.max(0, percent))}%`;
        track.append(bar);
        progress.append(track);
        progress.append(
          element(
            "small",
            "muted",
            `${job.progress.done}/${job.progress.total} item · ` +
              `${job.progress.ok} ok · ${job.progress.failed} gagal`,
          ),
        );
        if (job.progress.current) {
          progress.append(
            element("small", "muted", `→ ${job.progress.current}`),
          );
        }
        item.append(progress);
      }

      item.append(element("small", "muted", fmtTime(job.created_at)));

      const actions = element("div", "job-actions");
      if (job.cancellable) {
        const cancel = element("button", "btn btn-danger btn-small", "");
        cancel.type = "button";
        cancel.append(icon("x"), element("span", null, "Cancel"));
        cancel.addEventListener("click", () =>
          jobCommand(`/api/jobs/${job.id}/cancel`, "Cancel"),
        );
        actions.append(cancel);
      }
      if (job.retryable) {
        const retry = element("button", "btn btn-ghost btn-small", "");
        retry.type = "button";
        retry.append(icon("refresh"), element("span", null, "Retry"));
        retry.addEventListener("click", () =>
          jobCommand(`/api/jobs/${job.id}/retry`, "Retry"),
        );
        actions.append(retry);
      }
      if (actions.childNodes.length) item.append(actions);

      els.jobs.append(item);
    }
  }

  function renderLogs() {
    els.logs.replaceChildren();
    if (!state.logs.length) {
      els.logs.append(element("li", "empty", "Menunggu aktivitas…"));
      return;
    }
    for (const entry of state.logs.slice(-300)) {
      const item = element("li", "log log-" + String(entry.level).toLowerCase());
      item.append(element("span", "log-time", fmtTime(entry.ts)));
      item.append(element("span", "log-level", entry.level));
      item.append(element("span", "log-message", entry.message));
      els.logs.append(item);
    }
    els.logs.scrollTop = els.logs.scrollHeight;
  }

  const ACTION_LABELS = {
    follow: "Follow user",
    post: "Create post",
    comment: "Comment on post",
    like: "Like post",
    save: "Save / bookmark post",
    report: "Report post",
    switch: "Switch account",
  };

  function allPlatforms() {
    const catalog = state.status && state.status.platforms;
    return Array.isArray(catalog) && catalog.length
      ? catalog
      : FALLBACK_PLATFORMS;
  }

  function currentPlatform() {
    return (
      allPlatforms().find((platform) => platform.key === state.platform) ||
      null
    );
  }

  function renderPlatforms(platforms, defaultKey) {
    const catalog =
      Array.isArray(platforms) && platforms.length
        ? platforms
        : FALLBACK_PLATFORMS;
    const keys = catalog.map((platform) => platform.key);
    if (!state.platform || !keys.includes(state.platform)) {
      state.platform = keys.includes(defaultKey) ? defaultKey : keys[0];
    }

    const signature = catalog
      .map(
        (platform) =>
          `${platform.key}:${platform.label}:${Object.keys(
            platform.actions,
          ).join(",")}:${platform.notes || ""}`,
      )
      .join("|");

    if (state.platformsSignature !== signature) {
      state.platformsSignature = signature;
      els.platformSelect.replaceChildren();
      for (const platform of catalog) {
        els.platformSelect.append(new Option(platform.label, platform.key));
      }
      renderActionOptions();
    }

    els.platformSelect.value = state.platform;
  }

  // Actions that run once per phone and therefore make no sense as bulk items.
  const SINGLE_ONLY_ACTIONS = new Set(["switch"]);

  function renderActionOptions() {
    const platform = currentPlatform();
    const actions = platform ? platform.actions : ACTION_FIELDS;
    const previous = els.actionSelect.value;

    els.actionSelect.replaceChildren();
    for (const action of Object.keys(actions)) {
      if (state.mode === "bulk" && SINGLE_ONLY_ACTIONS.has(action)) continue;
      els.actionSelect.append(
        new Option(ACTION_LABELS[action] || action, action),
      );
    }
    if (actions[previous]) els.actionSelect.value = previous;

    els.platformNote.textContent = platform ? platform.notes || "" : "";
    renderActionFields();
  }

  function setMode(mode) {
    state.mode = mode;
    const bulk = mode === "bulk";
    els.modeSingle.classList.toggle("is-active", !bulk);
    els.modeBulk.classList.toggle("is-active", bulk);
    renderActionOptions();
  }

  function bulkHintFor(action) {
    if (action === "comment") {
      return "Format: https://post-url | teks (satu per baris, maks 200).";
    }
    if (action === "like" || action === "save") {
      return "Satu URL postingan per baris (maks 200 item).";
    }
    if (action === "report") {
      return "Format: https://post-url | alasan (default: Saya tidak ingin melihat ini; maks 200).";
    }
    if (action === "post") {
      return "Satu teks post per baris (maks 200 item).";
    }
    return "Satu username per baris (maks 200 item).";
  }

  function renderActionFields() {
    const action = els.actionSelect.value;
    const platform = currentPlatform();
    const fields =
      (platform && platform.actions && platform.actions[action]) ||
      ACTION_FIELDS[action] ||
      [];
    const bulk = state.mode === "bulk";
    const singleField = (field) => !bulk && fields.includes(field);

    els.usernameWrap.hidden = !singleField("username");
    els.accountWrap.hidden = !singleField("account");
    els.urlWrap.hidden = !singleField("url");
    els.reasonWrap.hidden = !singleField("reason");
    els.textWrap.hidden = !singleField("text");
    // Generate fills a post text; comments/replies need context of the post
    els.textActions.hidden = action !== "post";
    els.textRandomWrap.hidden = action !== "post";
    els.bulkFields.hidden = !bulk;
    els.bulkHint.textContent = bulkHintFor(action);

    els.textLabel.textContent =
      action === "comment" ? "Comment text" : "Post text";
    els.text.placeholder =
      action === "comment" ? "Tulis komentar…" : "Tulis teks postingan…";
    syncRandomText();
  }

  function randomTextActive() {
    return els.actionSelect.value === "post" && els.textRandom.checked;
  }

  function syncRandomText() {
    const random = randomTextActive();
    els.text.disabled = random;
    els.generatePostText.disabled = random;
    if (random) {
      els.text.placeholder =
        "Teks dibuat otomatis dan berbeda untuk tiap HP saat dijalankan.";
    }
  }

  function currentDevice(udid) {
    if (!state.status) return null;
    return state.status.devices.find((device) => device.udid === udid) || null;
  }

  function screenPointFromEvent(event, img = els.liveImg) {
    const rect = img.getBoundingClientRect();
    const naturalWidth = img.naturalWidth || rect.width;
    const naturalHeight = img.naturalHeight || rect.height;
    if (!rect.width || !rect.height || !naturalWidth || !naturalHeight) {
      return null;
    }
    const scale = Math.min(
      rect.width / naturalWidth,
      rect.height / naturalHeight,
    );
    const width = naturalWidth * scale;
    const height = naturalHeight * scale;
    const left = rect.left + (rect.width - width) / 2;
    const top = rect.top + (rect.height - height) / 2;
    const x = (event.clientX - left) / width;
    const y = (event.clientY - top) / height;
    if (![x, y].every(Number.isFinite) || x < 0 || x > 1 || y < 0 || y > 1) {
      return null;
    }
    return { x, y };
  }

  function showRipple(clientX, clientY, img = els.liveImg) {
    const frame = img.parentElement;
    if (!frame) return;
    const rect = frame.getBoundingClientRect();
    const ripple = element("span", "tap-ripple");
    ripple.style.left = `${clientX - rect.left}px`;
    ripple.style.top = `${clientY - rect.top}px`;
    frame.append(ripple);
    setTimeout(() => ripple.remove(), 500);
  }

  async function postDeviceInput(udid, payload) {
    return api(`/api/devices/${encodeURIComponent(udid)}/input`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  }

  async function sendScreenInput(payload, label) {
    if (!state.liveUdid) return;
    els.screenInputStatus.textContent = `Mengirim ${label}…`;
    try {
      const result = await postDeviceInput(state.liveUdid, payload);
      const coords =
        result.x !== undefined ? ` (${result.x}, ${result.y})` : "";
      els.screenInputStatus.textContent = `${label} terkirim${coords}`;
      return true;
    } catch (error) {
      els.screenInputStatus.textContent = `Gagal ${label}: ${error.message}`;
      return false;
    }
  }

  function sendScreenKey(key) {
    sendScreenInput({ type: "key", key }, `tombol ${key}`);
  }

  function sendScreenText() {
    const text = els.screenText.value;
    if (!text || !state.liveUdid) return;
    sendScreenInput({ type: "text", text }, "teks").then((sent) => {
      if (sent) els.screenText.value = "";
    });
  }

  function setLiveStatus(text, tone) {
    els.liveStatus.textContent = text;
    els.liveStatus.className = `pill pill-${tone}`;
  }

  const SCREEN_SIZE_KEY = "gads.liveScreenSize";
  const SCREEN_SIZES = new Set(["fit", "compact", "medium", "large", "actual"]);

  function applyScreenSize(value) {
    const size = SCREEN_SIZES.has(value) ? value : "fit";
    state.screenSize = size;
    els.livePanel.dataset.screenSize = size;
    els.screenSize.value = size;
    try {
      localStorage.setItem(SCREEN_SIZE_KEY, size);
    } catch (error) {
      /* localStorage can be unavailable in private mode */
    }
  }

  function restoreScreenSize() {
    let saved = "fit";
    try {
      saved = localStorage.getItem(SCREEN_SIZE_KEY) || "fit";
    } catch (error) {
      /* use default */
    }
    applyScreenSize(saved);
  }

  function markLiveCard(udid) {
    for (const [chipUdid, entry] of state.liveStrip) {
      const active = chipUdid === udid;
      const connected = Boolean(entry.device && entry.device.connected);
      entry.button.classList.toggle("is-active", active);
      entry.button.setAttribute("aria-pressed", String(active));
      entry.badge.textContent = active
        ? "AKTIF"
        : connected
          ? "Online"
          : "Offline";
      entry.badge.className =
        "live-device-badge " +
        (active ? "is-active" : connected ? "is-online" : "is-offline");
    }
    if (els.footerDevice) els.footerDevice.textContent = udid || "—";
    if (udid) {
      const entry = state.liveStrip.get(udid);
      if (entry) centerLiveChip(entry);
    }
  }

  function renderMuteButton(device) {
    const muted = Boolean(device && device.muted);
    state.liveMuted = muted;
    els.screenMute.classList.toggle("is-active", muted);
    els.screenMute.setAttribute("aria-pressed", String(muted));
    setButtonLabel(els.screenMute, muted ? "Unmute" : "Mute");
    els.screenMute.title = muted ? "Aktifkan suara HP" : "Mute suara HP";
    const use = els.screenMute.querySelector("use");
    if (use) use.setAttribute("href", muted ? "#icon-volume-off" : "#icon-volume");
    els.screenMute.disabled =
      !device || !device.connected || state.liveMuteBusy;
  }

  async function toggleLiveMute() {
    const device = currentDevice(state.liveUdid);
    if (!device || !device.connected || state.liveMuteBusy) return;
    const next = !state.liveMuted;
    state.liveMuteBusy = true;
    els.screenMute.disabled = true;
    els.screenInputStatus.textContent = next
      ? "Mute suara HP…"
      : "Mengaktifkan suara HP…";
    try {
      const result = await api(
        `/api/devices/${encodeURIComponent(device.udid)}/audio`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ muted: next }),
        },
      );
      device.muted = Boolean(result.muted);
      els.screenInputStatus.textContent = result.muted
        ? "Suara HP di-mute."
        : "Suara HP aktif.";
    } catch (error) {
      els.screenInputStatus.textContent = `Gagal ubah suara: ${error.message}`;
    } finally {
      state.liveMuteBusy = false;
      renderMuteButton(device);
    }
  }

  function renderCloseAppsButton(device) {
    els.screenCloseApps.disabled = !device || !device.connected;
  }

  async function closeApps(target) {
    const label = target === "all" ? "semua HP" : target;
    try {
      const job = await api("/api/apps/close", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target }),
      });
      toast(`Job ${job.id}: ${job.label}`, "ok");
      if (target === state.liveUdid) {
        els.screenInputStatus.textContent = `Menutup aplikasi di ${label}…`;
      }
      await refreshStatus();
    } catch (error) {
      toast(`Gagal menutup aplikasi: ${error.message}`, "bad");
    }
  }

  function fillLiveMeta(device) {
    if (!device) {
      els.panelSlot.textContent = "—";
      els.panelDevice.textContent = "—";
      els.panelSession.textContent = "—";
      els.panelSession.removeAttribute("title");
      els.panelPort.textContent = "—";
      renderStreamInfo(null);
      if (els.footerDevice) els.footerDevice.textContent = "—";
      return;
    }
    const session = device.session_id || "";
    els.panelSlot.textContent = device.slot;
    els.panelDevice.textContent = device.udid;
    els.panelSession.textContent = session
      ? `${session.slice(0, 13)}…`
      : "—";
    els.panelSession.title = session;
    els.panelPort.textContent = device.appium_port;
    renderStreamInfo(device.stream);
    if (els.footerDevice) els.footerDevice.textContent = device.udid;
  }

  const STREAM_SOURCE_LABELS = {
    adb: "adb",
    mjpeg: "MJPEG",
    appium: "Appium (lambat)",
  };

  function renderStreamInfo(stream) {
    if (!els.panelStream) return;
    if (!stream || !stream.source) {
      els.panelStream.textContent = "—";
      els.panelStream.removeAttribute("title");
      return;
    }
    const label = STREAM_SOURCE_LABELS[stream.source] || stream.source;
    const kb = stream.frame_bytes ? ` · ${Math.round(stream.frame_bytes / 1024)} KB` : "";
    els.panelStream.textContent = `${label} · ${stream.fps} fps`;
    els.panelStream.title =
      `Sumber frame: ${label}${kb} · interval ${stream.interval}s` +
      (stream.source === "appium"
        ? " — device tidak terdeteksi adb lokal; frame lewat UiAutomator2"
        : "");
  }

  function openScreen(udid) {
    const device = currentDevice(udid);
    if (!device) return;
    state.liveUdid = udid;
    els.liveRetry.disabled = !device.connected;
    els.liveTitle.textContent = device.slot;
    els.liveSubtitle.textContent = `${device.udid} · port ${device.appium_port}`;
    fillLiveMeta(device);
    renderMuteButton(device);
    renderCloseAppsButton(device);
    markLiveCard(udid);
    els.screenText.value = "";
    els.screenInputStatus.textContent = device.connected
      ? "Klik = tap · drag = swipe"
      : "Device offline.";
    startLiveStream(device);
    requestAnimationFrame(() => {
      els.livePanel.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }

  function updateLivePanel() {
    if (!state.liveUdid) return;
    const device = currentDevice(state.liveUdid);
    if (!device) {
      stopLiveScreen();
      return;
    }
    els.liveTitle.textContent = device.slot;
    els.liveSubtitle.textContent = `${device.udid} · port ${device.appium_port}`;
    fillLiveMeta(device);
    renderMuteButton(device);
    renderCloseAppsButton(device);
    if (!device.connected) {
      stopLiveStream();
      els.liveEmpty.hidden = false;
      els.liveEmpty.textContent = "Device offline.";
      setLiveStatus("Offline", "muted");
      els.screenInputStatus.textContent = "Device offline.";
      els.liveRetry.disabled = true;
    } else if (!els.liveImg.getAttribute("src")) {
      els.liveRetry.disabled = false;
      startLiveStream(device);
    }
  }

  function startLiveStream(device) {
    els.liveImg.hidden = true;
    els.liveImg.removeAttribute("src");
    els.liveEmpty.hidden = false;
    els.screenResolution.textContent = "—";
    if (!device.connected) {
      els.liveEmpty.textContent = "Device offline. Connect dulu.";
      setLiveStatus("Offline", "muted");
      return;
    }
    els.liveEmpty.textContent = "Menghubungkan live screen…";
    setLiveStatus("Connecting", "warn");
    // No ?interval: the server picks it (--stream-interval, or 0.3 s for
    // adb/MJPEG frames and 1 s for Appium screenshots).
    els.liveImg.src =
      `/api/devices/${encodeURIComponent(device.udid)}/stream` +
      `?t=${Date.now()}`;
  }

  function stopLiveStream() {
    els.liveImg.removeAttribute("src");
    els.liveImg.hidden = true;
  }

  function stopLiveScreen() {
    stopLiveStream();
    state.liveUdid = null;
    markLiveCard(null);
    els.liveTitle.textContent = "Live screen";
    els.liveSubtitle.textContent = "Pilih device untuk mulai";
    fillLiveMeta(null);
    renderMuteButton(null);
    renderCloseAppsButton(null);
    setLiveStatus("Standby", "muted");
    els.liveRetry.disabled = true;
    els.liveEmpty.hidden = false;
    els.liveEmpty.textContent = "Pilih device dari daftar di bawah.";
    els.screenResolution.textContent = "—";
    els.screenText.value = "";
    els.screenInputStatus.textContent = "Klik = tap · drag = swipe";
  }

  async function downloadSnapshot(udid, label) {
    // The live stream is a downscaled JPEG; fetch a full-resolution PNG
    // (adb for local devices, Appium otherwise).
    const response = await fetch(
      `/api/devices/${encodeURIComponent(udid)}/screenshot`,
    );
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.download = `${label || udid}-${Date.now()}.png`;
    link.href = url;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function saveScreenSnapshot() {
    const udid = state.liveUdid;
    if (!udid || els.liveImg.hidden) {
      toast("Live screen belum aktif.", "bad");
      return;
    }
    try {
      await downloadSnapshot(udid, udid);
      toast("Snapshot layar disimpan.", "ok");
    } catch (error) {
      toast(`Snapshot gagal: ${error.message}`, "bad");
    }
  }

  function openSetupForNewSlot() {
    const toggle = $("accordion-setup");
    const body = $("accordion-setup-body");
    if (toggle && toggle.getAttribute("aria-expanded") !== "true") {
      toggle.click();
    }
    if (els.setupAdd) els.setupAdd.click();
    if (body) body.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function humanMinutesValue() {
    const select = document.getElementById("human-minutes");
    const value = Number(select && select.value);
    return HUMAN_MINUTES.includes(value) ? value : 5;
  }

  function restoreHumanMinutes() {
    const select = document.getElementById("human-minutes");
    if (!select) return;
    const stored = Number(localStorage.getItem(HUMAN_MINUTES_KEY));
    if (HUMAN_MINUTES.includes(stored)) select.value = String(stored);
    select.addEventListener("change", () => {
      localStorage.setItem(HUMAN_MINUTES_KEY, select.value);
    });
  }

  async function startHumanActivity() {
    const target = (els.targetSelect && els.targetSelect.value) || "all";
    const minutes = humanMinutesValue();
    const button = document.getElementById("quick-human");
    if (button) button.disabled = true;
    try {
      const job = await api("/api/human", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target, minutes }),
      });
      els.hint.classList.remove("hint-error");
      els.hint.textContent = `Job ${job.id}: ${job.label}`;
      toast(
        `Job ${job.id} masuk antrean: aktivitas manusia ${minutes} menit.`,
        "ok",
      );
      await refreshStatus();
    } catch (error) {
      toast(`Aktivitas manusia gagal: ${error.message}`, "bad");
    } finally {
      if (button) button.disabled = false;
    }
  }

  function applyQuickAction(action) {
    if (action === "human") {
      startHumanActivity();
      return;
    }
    if (action === "live") {
      const device =
        currentDevice(state.liveUdid) ||
        (state.status &&
          state.status.devices.find((entry) => entry.connected));
      if (device) {
        openScreen(device.udid);
      } else {
        toast("Belum ada device online.", "bad");
      }
      return;
    }
    const option = [...els.actionSelect.options].find(
      (entry) => entry.value === action,
    );
    if (!option) {
      toast(`Aksi ${action} belum didukung platform ini.`, "bad");
      return;
    }
    els.actionSelect.value = action;
    renderActionFields();
    const target = !els.usernameWrap.hidden
      ? els.username
      : !els.urlWrap.hidden
        ? els.url
        : !els.textWrap.hidden
          ? els.text
          : null;
    if (target) {
      target.focus();
      if (typeof target.select === "function") target.select();
    }
    els.actionSelect.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  async function refreshStatus() {
    try {
      const started = performance.now();
      state.status = await api("/api/status");
      state.latency = Math.max(1, Math.round(performance.now() - started));
      setOnline(true);
      render();
    } catch (error) {
      console.error("Dashboard status poll failed:", error);
      setOnline(false);
    }
  }

  async function refreshLogs() {
    if (state.paused) return;
    try {
      const data = await api(`/api/logs?since=${state.lastLogId}`);
      if (Array.isArray(data.logs) && data.logs.length) {
        state.logs = state.logs.concat(data.logs).slice(-300);
        state.lastLogId = data.last_id || state.lastLogId;
        renderLogs();
      }
    } catch (error) {
      /* the status poll drives the offline banner */
    }
  }

  async function tick() {
    await refreshStatus();
    await refreshLogs();
  }

  async function submitJob(path, payload, button) {
    button.disabled = true;
    try {
      const job = await api(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload || {}),
      });
      els.hint.classList.remove("hint-error");
      els.hint.textContent = `Job ${job.id} masuk antrean.`;
      toast(`Job ${job.id}: ${job.label}`, "ok");
      await refreshStatus();
    } catch (error) {
      toast(`Gagal: ${error.message}`, "bad");
    } finally {
      button.disabled = false;
    }
  }

  async function jobCommand(path, label) {
    try {
      const result = await api(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const targetLabel =
        result.label || (result.job && result.job.label) || "ok";
      toast(`${label}: ${targetLabel}`, "ok");
      await refreshStatus();
    } catch (error) {
      toast(`${label} gagal: ${error.message}`, "bad");
    }
  }

  els.actionSelect.addEventListener("change", renderActionFields);
  els.platformSelect.addEventListener("change", () => {
    state.platform = els.platformSelect.value;
    renderActionOptions();
  });
  els.targetSelect.addEventListener("change", () => {
    state.target = els.targetSelect.value;
  });

  els.modeSingle.addEventListener("click", () => setMode("single"));
  els.modeBulk.addEventListener("click", () => setMode("bulk"));

  async function generatePostText(target, button) {
    if (button.disabled) return;
    if (
      target.value.trim() &&
      !window.confirm("Ganti teks yang sudah ada dengan teks acak?")
    ) {
      return;
    }
    button.disabled = true;
    try {
      const data = await api("/api/generate/post-text");
      target.value = data.text || "";
      target.dispatchEvent(new Event("input", { bubbles: true }));
      target.focus();
    } catch (error) {
      toast(`Generate gagal: ${error.message}`, "bad");
    } finally {
      button.disabled = false;
    }
  }

  els.textRandom.addEventListener("change", renderActionFields);

  els.generatePostText.addEventListener("click", () =>
    generatePostText(els.text, els.generatePostText),
  );
  els.generateCampaignText.addEventListener("click", () =>
    generatePostText(els.campaignText, els.generateCampaignText),
  );

  els.bulkFile.addEventListener("change", async () => {
    const file = els.bulkFile.files && els.bulkFile.files[0];
    if (!file) return;
    try {
      const text = (await file.text()).replace(/^\uFEFF/, "");
      const lines = text
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean);
      els.bulkItems.value = lines.join("\n");
      els.bulkHint.textContent = `${lines.length} item dimuat dari ${file.name}.`;
    } catch (error) {
      toast(`Gagal membaca file: ${error.message}`, "bad");
    } finally {
      els.bulkFile.value = "";
    }
  });

  els.actionForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (state.busy) return;

    const action = els.actionSelect.value;
    let endpoint = "/api/action";
    let payload;

    if (state.mode === "bulk") {
      const items = els.bulkItems.value
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean);
      if (!items.length) {
        els.hint.textContent =
          "Bulk: isi minimal satu item (satu per baris).";
        els.hint.classList.add("hint-error");
        return;
      }
      endpoint = "/api/bulk";
      payload = {
        platform: state.platform,
        action,
        target: els.targetSelect.value,
        items,
        interval: Number(els.bulkInterval.value || 0),
        retries: Number(els.bulkRetries.value || 0),
      };
    } else {
      const params = {};
      if (action === "follow") params.username = els.username.value.trim();
      const randomText = randomTextActive();
      if (action === "post" && !randomText) params.text = els.text.value;
      if (action === "comment") {
        params.url = els.url.value.trim();
        params.text = els.text.value;
      }
      if (action === "report") {
        params.url = els.url.value.trim();
        params.reason = els.reason.value;
      }
      if (action === "like" || action === "save") {
        params.url = els.url.value.trim();
      }
      if (action === "switch") {
        params.account = els.account.value.trim() || "next";
      }
      payload = {
        platform: state.platform,
        action,
        target: els.targetSelect.value,
        params,
      };
      if (randomText) payload.text_mode = "random";
    }

    const scheduledAt = scheduleValue(els.actionSchedule);
    if (scheduledAt) payload.schedule_at = scheduledAt;

    state.busy = true;
    els.submit.disabled = true;
    els.hint.classList.remove("hint-error");
    els.hint.textContent = "Mengirim job…";
    try {
      const job = await api(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      els.hint.textContent =
        job.status === "scheduled"
          ? `Job ${job.id} dijadwalkan (${job.message}).`
          : `Job ${job.id} masuk antrean (${job.label}).`;
      toast(
        job.status === "scheduled"
          ? `Job ${job.id} dijadwalkan`
          : `Job ${job.id}: ${job.label}`,
        "ok",
      );
      await refreshStatus();
    } catch (error) {
      els.hint.textContent = `Gagal: ${error.message}`;
      els.hint.classList.add("hint-error");
    } finally {
      state.busy = false;
      els.submit.disabled = false;
    }
  });

  els.campaignSubmit.addEventListener("click", async () => {
    const text = els.campaignText.value;
    const platforms = [
      ...els.campaignPlatforms.querySelectorAll("input:checked"),
    ].map((input) => input.value);
    if (!text.trim()) {
      els.campaignHint.textContent = "Teks campaign tidak boleh kosong.";
      els.campaignHint.classList.add("hint-error");
      return;
    }
    if (!platforms.length) {
      els.campaignHint.textContent = "Pilih minimal satu platform.";
      els.campaignHint.classList.add("hint-error");
      return;
    }
    const payload = {
      text,
      platforms,
      target: els.campaignTarget.value,
      interval: Number(els.campaignInterval.value || 0),
    };
    const scheduledAt = scheduleValue(els.campaignSchedule);
    if (scheduledAt) payload.schedule_at = scheduledAt;

    els.campaignSubmit.disabled = true;
    els.campaignHint.classList.remove("hint-error");
    els.campaignHint.textContent = "Mengirim campaign…";
    try {
      const job = await api("/api/campaign", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      els.campaignHint.textContent =
        job.status === "scheduled"
          ? `Campaign ${job.id} dijadwalkan.`
          : `Campaign ${job.id} masuk antrean.`;
      toast(
        job.status === "scheduled"
          ? `Campaign ${job.id} dijadwalkan`
          : `Campaign ${job.id}: ${job.label}`,
        "ok",
      );
      els.campaignText.value = "";
      await refreshStatus();
    } catch (error) {
      els.campaignHint.textContent = `Gagal: ${error.message}`;
      els.campaignHint.classList.add("hint-error");
    } finally {
      els.campaignSubmit.disabled = false;
    }
  });

  els.liveImg.addEventListener("load", () => {
    if (!state.liveUdid) return;
    els.liveImg.hidden = false;
    els.liveEmpty.hidden = true;
    els.screenResolution.textContent =
      `${els.liveImg.naturalWidth} × ${els.liveImg.naturalHeight}`;
    setLiveStatus("Live", "ok");
  });
  els.liveImg.addEventListener("error", () => {
    if (!state.liveUdid) return;
    els.liveImg.hidden = true;
    els.liveEmpty.hidden = false;
    els.liveEmpty.textContent = "Stream berhenti. Coba lagi.";
    setLiveStatus("Terputus", "warn");
  });

  let screenPointerStart = null;

  els.liveImg.addEventListener("pointerdown", (event) => {
    if (!state.liveUdid) return;
    const point = screenPointFromEvent(event);
    if (!point) return;
    event.preventDefault();
    if (els.liveImg.setPointerCapture) {
      try {
        els.liveImg.setPointerCapture(event.pointerId);
      } catch (error) {
        /* ignore */
      }
    }
    screenPointerStart = { point, time: performance.now() };
  });

  els.liveImg.addEventListener("pointerup", (event) => {
    if (!screenPointerStart) return;
    const start = screenPointerStart;
    screenPointerStart = null;
    const end = screenPointFromEvent(event);
    if (!end) return;
    event.preventDefault();
    showRipple(event.clientX, event.clientY);

    const distance = Math.hypot(
      end.x - start.point.x,
      end.y - start.point.y,
    );
    if (distance < 0.02) {
      sendScreenInput({ type: "tap", x: end.x, y: end.y }, "tap");
    } else {
      const duration = Math.min(
        1500,
        Math.max(120, Math.round(performance.now() - start.time)),
      );
      sendScreenInput(
        { type: "swipe", from: start.point, to: end, duration },
        "swipe",
      );
    }
  });

  els.liveImg.addEventListener("pointercancel", () => {
    screenPointerStart = null;
  });

  els.screenBack.addEventListener("click", () => sendScreenKey("back"));
  els.screenHome.addEventListener("click", () => sendScreenKey("home"));
  els.screenEnter.addEventListener("click", () => sendScreenKey("enter"));
  els.screenMute.addEventListener("click", toggleLiveMute);
  els.screenCloseApps.addEventListener("click", () => {
    if (state.liveUdid) closeApps(state.liveUdid);
  });
  $("btn-close-apps").addEventListener("click", () => closeApps("all"));
  els.screenSendText.addEventListener("click", sendScreenText);
  els.screenText.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      sendScreenText();
    }
  });

  els.liveClose.addEventListener("click", stopLiveScreen);
  els.liveRetry.addEventListener("click", () => {
    const device = currentDevice(state.liveUdid);
    if (device) startLiveStream(device);
  });
  if (els.screenSnapshot) {
    els.screenSnapshot.addEventListener("click", saveScreenSnapshot);
  }
  if (els.deviceAddCard) {
    els.deviceAddCard.addEventListener("click", openSetupForNewSlot);
  }
  for (const quickButton of document.querySelectorAll("[data-quick-action]")) {
    quickButton.addEventListener("click", () =>
      applyQuickAction(quickButton.dataset.quickAction),
    );
  }
  els.liveStripPrev.addEventListener("click", () => scrollLiveStrip(-1));
  els.liveStripNext.addEventListener("click", () => scrollLiveStrip(1));
  els.liveDeviceList.addEventListener(
    "wheel",
    (event) => {
      const list = els.liveDeviceList;
      if (list.scrollWidth <= list.clientWidth) return;
      if (Math.abs(event.deltaY) <= Math.abs(event.deltaX)) return;
      event.preventDefault();
      list.scrollLeft += event.deltaY;
    },
    { passive: false },
  );
  els.screenSize.addEventListener("change", () =>
    applyScreenSize(els.screenSize.value),
  );

  els.setupAdd.addEventListener("click", () => {
    createSetupRow({
      slot: nextSetupSlot(),
      appium_port: nextSetupPort(),
    });
    markSetupDirty();
    updateSetupSummary();
    setSetupHint("Isi UDID / serial ADB, lalu simpan.");
  });
  els.setupScan.addEventListener("click", scanSetup);
  els.setupSave.addEventListener("click", saveSetup);
  els.setupRackName.addEventListener("input", markSetupDirty);
  els.setupHost.addEventListener("input", markSetupDirty);

  els.limitsSave.addEventListener("click", async () => {
    const limits = {
      follow: Number(els.limitFollow.value || 0),
      post: Number(els.limitPost.value || 0),
      comment: Number(els.limitComment.value || 0),
      like: Number(els.limitLike.value || 0),
      save: Number(els.limitSave.value || 0),
      report: Number(els.limitReport.value || 0),
    };
    els.limitsSave.disabled = true;
    els.automationHint.classList.remove("hint-error");
    try {
      renderAutomation(await api("/api/automation", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ limits }),
      }));
      els.automationHint.textContent = "Batas harian disimpan.";
      toast("Batas harian disimpan", "ok");
    } catch (error) {
      els.automationHint.textContent = `Gagal: ${error.message}`;
      els.automationHint.classList.add("hint-error");
    } finally {
      els.limitsSave.disabled = false;
    }
  });

  els.limitsReset.addEventListener("click", async () => {
    if (
      !window.confirm(
        "Reset pemakaian limit hari ini untuk semua device? Batas yang dikonfigurasi tidak berubah.",
      )
    ) {
      return;
    }
    els.limitsReset.disabled = true;
    els.automationHint.classList.remove("hint-error");
    try {
      const snapshot = await api("/api/automation/reset", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ device: "all" }),
      });
      renderAutomation(snapshot);
      const cleared = (snapshot.reset && snapshot.reset.counters) || 0;
      els.automationHint.textContent = `Limit hari ini direset (${cleared} counter).`;
      toast("Limit harian direset", "ok");
    } catch (error) {
      els.automationHint.textContent = `Gagal: ${error.message}`;
      els.automationHint.classList.add("hint-error");
    } finally {
      els.limitsReset.disabled = false;
    }
  });

  els.healthCheck.addEventListener("click", async () => {
    els.healthCheck.disabled = true;
    try {
      const job = await api("/api/health", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target: "all" }),
      });
      els.automationHint.textContent = `Health check ${job.id} masuk antrean.`;
      toast(`Health check ${job.id}`, "ok");
      await refreshStatus();
    } catch (error) {
      els.automationHint.textContent = `Gagal: ${error.message}`;
      els.automationHint.classList.add("hint-error");
    } finally {
      els.healthCheck.disabled = false;
    }
  });

  els.notifyEnable.addEventListener("click", async () => {
    if (!("Notification" in window)) {
      els.automationHint.textContent =
        "Browser ini tidak mendukung notifikasi.";
      return;
    }
    try {
      const permission = await Notification.requestPermission();
      setButtonLabel(
        els.notifyEnable,
        permission === "granted" ? "Notifikasi aktif" : "Notifikasi diblokir",
      );
    } catch (error) {
      els.automationHint.textContent =
        `Notifikasi tidak tersedia: ${error.message}`;
    }
  });

  const controlAccordion = document.getElementById("control-accordion");
  const accordionButtons = controlAccordion
    ? [...controlAccordion.querySelectorAll(".accordion-toggle")]
    : [...document.querySelectorAll(".accordion-toggle")];

  function closeAccordion(button) {
    const body = document.getElementById(button.getAttribute("aria-controls"));
    button.setAttribute("aria-expanded", "false");
    if (body) body.hidden = true;
    const item = button.closest(".accordion-item");
    if (item) item.classList.remove("is-open");
  }

  accordionButtons.forEach((button) => {
    button.addEventListener("click", () => {
      const body = document.getElementById(button.getAttribute("aria-controls"));
      if (!body) return;
      const expanded = button.getAttribute("aria-expanded") === "true";

      if (expanded) {
        closeAccordion(button);
        return;
      }

      for (const other of accordionButtons) {
        if (other !== button) closeAccordion(other);
      }
      button.setAttribute("aria-expanded", "true");
      body.hidden = false;
      const item = button.closest(".accordion-item");
      if (item) item.classList.add("is-open");
      button.scrollIntoView({ block: "nearest" });
      if (button.id === "accordion-automation") {
        refreshAutomation();
      }
    });
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (els.consoleLive && !els.consoleLive.hidden) {
      closeConsoleLive();
      return;
    }
    if (els.consoleTextModal && !els.consoleTextModal.hidden) {
      closeConsoleText();
      return;
    }
    if (els.consoleHelpModal && !els.consoleHelpModal.hidden) {
      closeConsoleHelp();
      return;
    }
    if (
      els.consoleRoot &&
      !els.consoleRoot.hidden &&
      els.consoleRoot.classList.contains("is-side-open")
    ) {
      setConsoleSide(false);
      return;
    }
    stopLiveScreen();
  });

  $("btn-connect").addEventListener("click", () =>
    submitJob("/api/connect", { udids: null }, $("btn-connect")),
  );
  $("btn-disconnect").addEventListener("click", () =>
    submitJob("/api/disconnect", {}, $("btn-disconnect")),
  );
  $("btn-refresh").addEventListener("click", tick);

  // View switch + console wiring
  if (els.btnConsole) {
    els.btnConsole.addEventListener("click", () => setView("v3"));
  }
  if (els.consoleV2) {
    els.consoleV2.addEventListener("click", () => setView("v2"));
  }
  if (els.consoleMenu) {
    els.consoleMenu.addEventListener("click", () => setConsoleSide(true));
  }
  if (els.consoleSideBackdrop) {
    els.consoleSideBackdrop.addEventListener("click", () =>
      setConsoleSide(false),
    );
  }
  if (els.consoleTheme) {
    els.consoleTheme.addEventListener("click", () => {
      toggleTheme();
      syncConsoleThemeLabel();
    });
  }
  if (els.consoleSetup) {
    els.consoleSetup.addEventListener("click", openConsoleSetup);
  }
  if (els.consoleHelp) {
    els.consoleHelp.addEventListener("click", openConsoleHelp);
  }
  for (const button of document.querySelectorAll("[data-console-filter]")) {
    button.addEventListener("click", () =>
      setConsoleFilter(button.dataset.consoleFilter),
    );
  }
  for (const button of document.querySelectorAll("[data-console-key]")) {
    button.addEventListener("click", () =>
      consoleSendKey(button.dataset.consoleKey, button),
    );
  }
  for (const button of document.querySelectorAll("[data-console-action]")) {
    button.addEventListener("click", () =>
      consoleRunAction(button.dataset.consoleAction, button),
    );
  }
  for (const button of document.querySelectorAll("[data-console-cmd]")) {
    button.addEventListener("click", () => {
      if (button.dataset.consoleCmd === "connect") consoleConnect(button);
      else if (button.dataset.consoleCmd === "disconnect") {
        consoleDisconnect(button);
      }
    });
  }
  if (els.consoleSearchInput) {
    els.consoleSearchInput.addEventListener("input", () => {
      state.consoleSearch = els.consoleSearchInput.value;
      renderConsole();
    });
    els.consoleSearchInput.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        els.consoleSearchInput.value = "";
        state.consoleSearch = "";
        renderConsole();
      }
    });
  }
  if (els.consoleSelectOnline) {
    els.consoleSelectOnline.addEventListener("click", selectAllOnline);
  }
  if (els.consoleInvert) {
    els.consoleInvert.addEventListener("click", invertConsoleSelection);
  }
  if (els.consoleClear) {
    els.consoleClear.addEventListener("click", clearConsoleSelection);
  }
  if (els.consoleTileSizeInput) {
    els.consoleTileSizeInput.addEventListener("input", () =>
      applyConsoleTileSize(els.consoleTileSizeInput.value, true),
    );
  }
  if (els.consolePreview) {
    els.consolePreview.addEventListener("change", () => {
      state.consolePreview = els.consolePreview.checked;
      try {
        localStorage.setItem(
          CONSOLE_PREVIEW_KEY,
          String(state.consolePreview),
        );
      } catch (error) {
        /* localStorage can be unavailable in private mode */
      }
      if (state.consolePreview) {
        for (const tile of state.consoleTiles.values()) {
          if (tile.inView || !state.consoleObserver) requestConsolePreview(tile);
        }
      } else {
        stopAllConsolePreviews();
      }
      renderConsole();
    });
  }
  if (els.consoleLowband) {
    els.consoleLowband.addEventListener("change", () => {
      state.consoleLowband = els.consoleLowband.checked;
      try {
        localStorage.setItem(
          CONSOLE_LOWBAND_KEY,
          String(state.consoleLowband),
        );
      } catch (error) {
        /* localStorage can be unavailable in private mode */
      }
      restartConsolePreviews();
    });
  }

  // Live modal wiring
  for (const button of document.querySelectorAll("[data-console-live-close]")) {
    button.addEventListener("click", closeConsoleLive);
  }
  for (const button of document.querySelectorAll("[data-console-text-close]")) {
    button.addEventListener("click", closeConsoleText);
  }
  for (const button of document.querySelectorAll("[data-console-help-close]")) {
    button.addEventListener("click", closeConsoleHelp);
  }
  if (els.consoleLiveImg) {
    els.consoleLiveImg.addEventListener("load", () => {
      if (!state.consoleFocus) return;
      els.consoleLiveImg.hidden = false;
      els.consoleLiveEmpty.hidden = true;
      setConsoleLiveStatus("Live", "ok");
    });
    els.consoleLiveImg.addEventListener("error", () => {
      if (!state.consoleFocus) return;
      els.consoleLiveImg.hidden = true;
      els.consoleLiveEmpty.hidden = false;
      els.consoleLiveEmpty.textContent = "Stream berhenti. Klik tile lagi.";
      setConsoleLiveStatus("Terputus", "warn");
    });
    bindConsoleLivePointer();
  }
  if (els.consoleLiveBack) {
    els.consoleLiveBack.addEventListener("click", () =>
      consoleLiveInput({ type: "key", key: "back" }),
    );
  }
  if (els.consoleLiveHome) {
    els.consoleLiveHome.addEventListener("click", () =>
      consoleLiveInput({ type: "key", key: "home" }),
    );
  }
  if (els.consoleLiveEnter) {
    els.consoleLiveEnter.addEventListener("click", () =>
      consoleLiveInput({ type: "key", key: "enter" }),
    );
  }
  if (els.consoleLiveSend) {
    els.consoleLiveSend.addEventListener("click", sendConsoleLiveText);
  }
  if (els.consoleLiveText) {
    els.consoleLiveText.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        sendConsoleLiveText();
      }
    });
  }
  if (els.consoleLiveMute) {
    els.consoleLiveMute.addEventListener("click", toggleConsoleLiveMute);
  }
  if (els.consoleLiveCloseApps) {
    els.consoleLiveCloseApps.addEventListener("click", () => {
      if (state.consoleFocus) closeApps(state.consoleFocus);
    });
  }
  if (els.consoleLiveSnapshot) {
    els.consoleLiveSnapshot.addEventListener("click", async () => {
      const device = currentDevice(state.consoleFocus);
      if (!device) return;
      try {
        await downloadSnapshot(device.udid, device.slot);
        toast("Snapshot layar disimpan.", "ok");
      } catch (error) {
        toast(`Snapshot gagal: ${error.message}`, "bad");
      }
    });
  }
  if (els.consoleTextSend) {
    els.consoleTextSend.addEventListener("click", sendConsoleText);
  }
  if (els.consoleTextInput) {
    els.consoleTextInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
        event.preventDefault();
        sendConsoleText();
      }
    });
  }

  if (els.themeButton) {
    els.themeButton.addEventListener("click", toggleTheme);
  }
  if (typeof THEME_MEDIA.addEventListener === "function") {
    THEME_MEDIA.addEventListener("change", () => {
      if (!savedTheme()) applyTheme("dark", false);
    });
  }
  window.addEventListener("storage", (event) => {
    if (event.key === THEME_KEY) {
      applyTheme(savedTheme() || "dark", false);
    }
  });

  els.pause.addEventListener("click", () => {
    state.paused = !state.paused;
    els.pause.dataset.paused = String(state.paused);
    setButtonLabel(els.pause, state.paused ? "Resume" : "Pause");
    if (!state.paused) refreshLogs();
  });

  els.clear.addEventListener("click", () => {
    state.logs = [];
    renderLogs();
  });

  renderPlatforms(FALLBACK_PLATFORMS, "facebook");
  renderActionFields();
  restoreTheme();
  restoreScreenSize();
  restoreHumanMinutes();
  restoreConsolePreferences();
  refreshAutomation();
  tick();
  setInterval(tick, 2000);
})();
