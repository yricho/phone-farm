(() => {
  "use strict";

  const FIELD_LABELS = {
    username: { label: "Username", placeholder: "contoh: akun.uji" },
    url: { label: "Link postingan", placeholder: "https://www.facebook.com/…" },
    text: { label: "Teks", placeholder: "Tulis teks…", multiline: true },
    reason: { label: "Alasan laporan", placeholder: "contoh: spam" },
    account: { label: "Nama akun (kosong = akun berikutnya)", placeholder: "" },
  };
  const OPTIONAL_FIELDS = new Set(["account"]);
  // One line per item in bulk mode; the server parses these formats.
  const BULK_HINTS = {
    follow: "username",
    post: "teks postingan",
    comment: "link postingan | teks komentar",
    reply: "link postingan | teks balasan",
    like: "link postingan",
    save: "link postingan",
    report: "link postingan | alasan",
    switch: "nama akun",
  };
  const ACTION_LABELS = {
    follow: "Follow",
    post: "Posting teks",
    comment: "Komentar",
    reply: "Balas",
    like: "Like",
    save: "Simpan",
    report: "Laporkan",
    switch: "Ganti akun",
  };
  const ACTION_ICONS = {
    follow: "user-plus",
    post: "edit",
    comment: "message",
    reply: "reply",
    like: "thumbs",
    save: "bookmark",
    report: "flag",
    switch: "users",
  };
  const JOB_ICONS = {
    succeeded: "check-circle",
    failed: "x-circle",
    cancelled: "x-circle",
    running: "loader",
    queued: "clock",
    scheduled: "clock",
  };
  const ADB_LABELS = {
    missing: "tidak terlihat di ADB",
    unauthorized: "ADB belum diizinkan",
    offline: "ADB offline",
  };
  const THEMES = ["auto", "light", "dark"];
  const THEME_LABELS = { auto: "otomatis", light: "terang", dark: "gelap" };
  const THEME_ICONS = { auto: "monitor", light: "sun", dark: "moon" };

  const POLL_MS = 2000;
  const THUMB_MS = 1200;
  const LIMIT_MS = 15000;
  const TOAST_MS = 4500;
  // Total actions (items x phones) from which a bulk job asks first.
  const BULK_CONFIRM_AT = 10;

  const state = {
    status: null,
    platforms: [],
    selected: new Set(), // udids chosen in the grid
    filter: "",
    tiles: new Map(), // udid -> tile element
    logId: 0,
    logLines: [],
    busy: false,
    knownJobs: new Map(), // id -> last status, for toasts on completion
    expanded: new Set(), // job ids whose details are open
    details: new Map(), // job id -> { status, node }
    dismissed: new Set(JSON.parse(localStorage.getItem("pf-dismissed-serials") || "[]")),
    rackBusy: false,
  };

  const $ = (id) => document.getElementById(id);
  const els = {
    summary: $("summary"),
    banner: $("banner"),
    deviceBanner: $("device-banner"),
    search: $("search"),
    selectedCount: $("selected-count"),
    selectOnline: $("select-online"),
    clearSelection: $("clear-selection"),
    tileSize: $("tile-size"),
    openAction: $("open-action"),
    grid: $("grid"),
    gridEmpty: $("grid-empty"),
    connectAll: $("connect-all"),
    disconnectAll: $("disconnect-all"),
    themeToggle: $("theme-toggle"),
    onlineCount: $("online-count"),
    onlineMeter: $("online-meter"),
    healthLine: $("health-line"),
    appiumTools: $("appium-tools"),
    appiumStart: $("appium-start"),
    appiumRestart: $("appium-restart"),
    autoDevices: $("auto-devices"),
    appiumMode: $("appium-mode"),
    appiumCount: $("appium-count"),
    liveAppium: $("live-appium"),
    muteAll: $("mute-all"),
    appsButton: $("apps-button"),
    appsMenu: $("apps-menu"),
    appsTarget: $("apps-target"),
    appsOpen: $("apps-open"),
    appsCloseSocial: $("apps-close-social"),
    appsCloseAll: $("apps-close-all"),
    navActivityCount: $("nav-activity-count"),
    jobs: $("jobs"),
    log: $("log"),
    humanMinutes: $("human-minutes"),
    humanPlatform: $("human-platform"),
    humanNote: $("human-note"),
    humanStart: $("human-start"),
    limits: $("limits"),
    limitsReset: $("limits-reset"),
    accountList: $("account-list"),
    accountCheck: $("account-check"),
    drawer: $("drawer"),
    closeDrawer: $("close-drawer"),
    targetNote: $("target-note"),
    form: $("action-form"),
    platform: $("platform"),
    action: $("action"),
    actionChips: $("action-chips"),
    fields: $("fields"),
    bulkToggle: $("bulk-toggle"),
    bulkWrap: $("bulk-wrap"),
    bulkItems: $("bulk-items"),
    bulkPreview: $("bulk-preview"),
    dryRunWrap: $("dry-run-wrap"),
    randomTextWrap: $("random-text-wrap"),
    randomText: $("random-text-toggle"),
    varyTextWrap: $("vary-text-wrap"),
    varyText: $("vary-text-toggle"),
    randomTopicWrap: $("random-topic-wrap"),
    randomTopic: $("random-topic"),
    dryRun: $("dry-run-toggle"),
    hint: $("hint"),
    submit: $("submit"),
    toasts: $("toasts"),
    confirmModal: $("confirm-modal"),
    confirmIcon: $("confirm-icon"),
    confirmTitle: $("confirm-title"),
    confirmBody: $("confirm-body"),
    confirmOk: $("confirm-ok"),
    confirmCancel: $("confirm-cancel"),
    liveModal: $("live-modal"),
    liveTitle: $("live-title"),
    liveSub: $("live-sub"),
    liveImg: $("live-img"),
    liveClose: $("live-close"),
  };

  // ---------------------------------------------------------------- helpers

  async function api(path, options = {}) {
    const response = await fetch(path, options);
    let data = {};
    try {
      data = await response.json();
    } catch (error) {
      data = {};
    }
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    return data;
  }

  function post(path, body = {}) {
    return api(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  }

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  const SVG_NS = "http://www.w3.org/2000/svg";

  function icon(name, extraClass) {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("class", extraClass ? `ico ${extraClass}` : "ico");
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(SVG_NS, "use");
    use.setAttribute("href", `#i-${name}`);
    svg.append(use);
    return svg;
  }

  function button(label, iconName, className = "btn small") {
    const node = el("button", className);
    node.type = "button";
    if (iconName) node.append(icon(iconName));
    node.append(el("span", null, label));
    return node;
  }

  function chip(text, iconName, kind) {
    const node = el("span", `flag ${kind || ""}`);
    if (iconName) node.append(icon(iconName));
    node.append(el("span", null, text));
    return node;
  }

  function toast(message, kind = "info") {
    const node = el("div", `toast ${kind}`);
    const name = kind === "ok" ? "check-circle" : kind === "bad" ? "x-circle" : "info";
    node.append(icon(name), el("span", null, message));
    els.toasts.append(node);
    setTimeout(() => {
      node.classList.add("leaving");
      setTimeout(() => node.remove(), 220);
    }, TOAST_MS);
  }

  function showError(message) {
    els.banner.replaceChildren(icon("x-circle"), el("span", null, message));
    els.banner.hidden = false;
  }

  function setHint(message, isError = false) {
    els.hint.textContent = message;
    els.hint.classList.toggle("hint-error", isError);
  }

  function slotName(device) {
    return device.slot || device.udid;
  }

  function devices() {
    return state.status ? state.status.devices || [] : [];
  }

  function deviceByUdid(udid) {
    return devices().find((d) => d.udid === udid);
  }

  function onlineDevices() {
    return devices().filter((d) => d.connected);
  }

  function selectedUdids() {
    const online = new Set(onlineDevices().map((d) => d.udid));
    return [...state.selected].filter((udid) => online.has(udid));
  }

  function timeLabel(stamp) {
    if (!stamp) return "";
    return new Date(stamp * 1000).toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit" });
  }

  function shortModel(model) {
    const name = String(model || "").replace(/:free$/, "");
    // "openrouter/free" means nothing without its prefix; other ids drop the vendor.
    return name.startsWith("openrouter/") ? name : name.replace(/^.*\//, "");
  }

  // Facebook failure messages end with "(... UI dump: /long/path.xml, ...)".
  function cleanError(message) {
    return String(message || "").replace(/\s*\(?[^()]*UI dump:[^)]*\)?/g, "").trim();
  }

  // ---------------------------------------------------------------- dialogs

  let confirmResolve = null;

  function confirmDialog({ title, body, confirmLabel = "Lanjutkan", danger = false, iconName = "alert" }) {
    if (confirmResolve) confirmResolve(false);
    els.confirmTitle.textContent = title;
    els.confirmBody.replaceChildren();
    for (const part of [].concat(body)) {
      els.confirmBody.append(typeof part === "string" ? el("p", null, part) : part);
    }
    els.confirmOk.textContent = confirmLabel;
    els.confirmOk.classList.toggle("danger-fill", danger);
    els.confirmIcon.classList.toggle("danger", danger);
    els.confirmIcon.replaceChildren(icon(iconName));
    els.confirmModal.hidden = false;
    els.confirmOk.focus();
    return new Promise((resolve) => {
      confirmResolve = resolve;
    });
  }

  function closeConfirm(answer) {
    els.confirmModal.hidden = true;
    const resolve = confirmResolve;
    confirmResolve = null;
    if (resolve) resolve(answer);
  }

  // ------------------------------------------------------------------ theme

  function applyTheme(theme) {
    if (theme === "auto") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = theme;
    els.themeToggle.replaceChildren(icon(THEME_ICONS[theme]), el("span", null, `Tema: ${THEME_LABELS[theme]}`));
  }

  function cycleTheme() {
    const current = localStorage.getItem("pf-theme") || "auto";
    const next = THEMES[(THEMES.indexOf(current) + 1) % THEMES.length];
    localStorage.setItem("pf-theme", next);
    applyTheme(next);
  }

  // ------------------------------------------------------------------ grid

  function visibleDevices() {
    const query = state.filter.trim().toLowerCase();
    return devices().filter((d) => {
      if (!query) return true;
      const account = (d.account && d.account.name) || "";
      const apps = appAccounts(d).map((app) => app.name);
      return [slotName(d), d.udid, account, ...apps].some((value) => value.toLowerCase().includes(query));
    });
  }

  function createTile(device) {
    const tile = el("article", "tile");
    tile.dataset.udid = device.udid;

    const head = el("div", "tile-head");
    const badge = el("span", "badge");
    const name = el("span", "tile-name");
    const status = el("span", "status");
    status.append(el("span", "dot"), el("span", "status-text"));
    const check = el("span", "check-mark");
    check.append(icon("check"));
    head.append(badge, name, status, check);

    const shot = el("div", "shot");
    const img = el("img");
    img.alt = "";
    // One request in flight per tile: the next frame is asked for only after
    // the previous one finished, so slow phones never pile up on the server.
    const done = () => {
      tile.dataset.loading = "0";
    };
    img.addEventListener("load", done);
    img.addEventListener("error", () => {
      img.removeAttribute("src");
      done();
    });
    const off = el("div", "off");
    const connect = button("Connect", "plug", "btn small primary");
    connect.addEventListener("click", (event) => {
      event.stopPropagation();
      connectDevices([device.udid], connect);
    });
    off.append(icon("phone-off"), el("span", "off-text", "Offline"), connect);
    const flags = el("div", "flags");
    const live = el("button", "live-btn");
    live.type = "button";
    live.title = "Layar penuh";
    live.setAttribute("aria-label", "Buka layar penuh");
    live.append(icon("maximize"));
    live.addEventListener("click", (event) => {
      event.stopPropagation();
      openLive(device.udid);
    });
    const mute = el("button", "mute-btn");
    mute.type = "button";
    mute.addEventListener("click", (event) => {
      event.stopPropagation();
      const current = deviceByUdid(device.udid);
      setMuted([device.udid], !(current && current.muted));
    });
    const fps = el("span", "fps-pill");
    shot.append(img, off, flags, live, mute, fps);

    const foot = el("div", "tile-foot");
    const account = el("button", "account");
    account.type = "button";
    account.addEventListener("click", (event) => {
      event.stopPropagation();
      checkAccounts([device.udid]);
    });
    foot.append(account, el("span", "udid", device.udid));

    tile.append(head, shot, foot);
    tile.addEventListener("click", () => toggleSelect(device.udid));
    tile.addEventListener("dblclick", (event) => {
      event.preventDefault();
      if (device.connected || deviceByUdid(device.udid)?.connected) openLive(device.udid);
    });
    return tile;
  }

  function renderFlags(container, device, online) {
    const flags = [];
    if (device.reconnected_at) {
      flags.push(chip(`Sesi dipulihkan ${timeLabel(device.reconnected_at)}`, "refresh", "info"));
    }
    if (device.adb && device.adb !== "device") {
      flags.push(chip(ADB_LABELS[device.adb] || `ADB: ${device.adb}`, "alert", "warn"));
    }
    if (device.appium === false) {
      const managed = state.status && state.status.appium_manager && state.status.appium_manager.managed;
      const flag = chip(`Appium :${device.appium_port} mati${managed ? " · nyalakan" : ""}`, "x-circle", "bad");
      if (device.appium_error) flag.title = device.appium_error;
      if (managed) {
        flag.classList.add("clickable");
        flag.addEventListener("click", (event) => {
          event.stopPropagation();
          appium("start", device.udid);
        });
      }
      flags.push(flag);
    } else if (device.appium_error) {
      const flag = chip("Appium sempat gagal", "alert", "warn");
      flag.title = device.appium_error;
      flags.push(flag);
    }
    container.replaceChildren(...flags);
    container.hidden = flags.length === 0;
    return online;
  }

  // Short tags for the active account of the other apps (switch results).
  const APP_TAGS = { instagram: "IG", threads: "Threads", tiktok: "TikTok", x: "X" };

  function appAccounts(device) {
    return Object.entries(device.app_accounts || {})
      .filter(([, entry]) => entry && entry.name)
      .map(([key, entry]) => ({
        key,
        tag: APP_TAGS[key] || entry.label || key,
        label: entry.label || key,
        name: entry.name,
        checked_at: entry.checked_at,
      }));
  }

  function renderAccount(node, device, online) {
    const account = device.account;
    const apps = appAccounts(device);
    node.replaceChildren();
    node.classList.toggle("unknown", !account && !apps.length);
    node.disabled = !online;
    const lines = [];
    // Line 1: Facebook profile (or the "check" prompt); line 2: other apps
    const main = el("span", "acc-main");
    main.append(icon("user"));
    if (account && account.name) {
      main.append(el("span", "acc-fb", account.name));
      const others = (account.accounts || []).filter((n) => n !== account.name);
      lines.push(`Facebook: ${account.name} (dicek ${timeLabel(account.checked_at)})`);
      if (others.length) lines.push(`Akun Facebook lain: ${others.join(", ")}`);
    } else {
      main.append(el("span", "acc-fb", online ? "Cek akun" : "Akun belum dicek"));
    }
    node.append(main);
    if (apps.length) {
      const row = el("span", "acc-apps");
      for (const app of apps) {
        const chip = el("span", "app-acc");
        chip.append(el("b", null, app.tag), document.createTextNode(` ${app.name}`));
        row.append(chip);
        lines.push(`${app.label}: ${app.name} (ganti akun ${timeLabel(app.checked_at)})`);
      }
      node.append(row);
    }
    node.title = lines.length
      ? `${lines.join("\n")}\nKlik untuk cek ulang akun Facebook`
      : "Lihat akun Facebook yang sedang login (hanya membaca)";
  }

  function updateTile(tile, device, index) {
    const online = Boolean(device.connected);
    const selected = online && state.selected.has(device.udid);
    tile.classList.toggle("selected", selected);
    tile.classList.toggle("offline", !online);
    tile.setAttribute("aria-pressed", String(selected));

    tile.querySelector(".badge").textContent = String(index + 1).padStart(2, "0");
    tile.querySelector(".tile-name").textContent = slotName(device);
    const status = tile.querySelector(".status");
    status.classList.toggle("on", online);
    status.querySelector(".status-text").textContent = online ? "Online" : "Offline";

    tile.querySelector(".off").hidden = online;
    const offText = tile.querySelector(".off-text");
    offText.textContent = device.adb === "missing" ? "Offline · HP tidak terlihat di USB" : "Offline";
    renderFlags(tile.querySelector(".flags"), device, online);
    tile.querySelector(".live-btn").hidden = !online;
    renderMuteButton(tile.querySelector(".mute-btn"), device, online);
    renderAccount(tile.querySelector(".account"), device, online);
    const fps = device.stream && device.stream.fps;
    const pill = tile.querySelector(".fps-pill");
    pill.hidden = !(online && fps);
    pill.textContent = fps ? `${fps} fps` : "";
    if (!online) tile.querySelector(".shot img").removeAttribute("src");
  }

  function renderGrid() {
    const visible = visibleDevices();
    const wanted = new Set(visible.map((d) => d.udid));

    for (const [udid, tile] of state.tiles) {
      if (!wanted.has(udid)) {
        tile.remove();
        state.tiles.delete(udid);
      }
    }

    visible.forEach((device, index) => {
      let tile = state.tiles.get(device.udid);
      if (!tile) {
        tile = createTile(device);
        state.tiles.set(device.udid, tile);
      }
      const current = els.grid.children[index];
      if (current !== tile) els.grid.insertBefore(tile, current || null);
      const position = devices().findIndex((d) => d.udid === device.udid);
      updateTile(tile, device, position);
    });

    els.gridEmpty.hidden = visible.length > 0 || devices().length === 0;
  }

  function toggleSelect(udid) {
    const device = deviceByUdid(udid);
    if (!device || !device.connected) return;
    if (state.selected.has(udid)) state.selected.delete(udid);
    else state.selected.add(udid);
    renderSelection();
  }

  function renderSelection() {
    const online = new Set(onlineDevices().map((d) => d.udid));
    for (const udid of [...state.selected]) {
      if (!online.has(udid)) state.selected.delete(udid);
    }
    els.selectedCount.textContent = `${state.selected.size} dipilih`;
    renderGrid();
    renderTargetNote();
    if (state.status) renderMuteAll();
  }

  function refreshThumbnails() {
    for (const device of onlineDevices()) {
      const tile = state.tiles.get(device.udid);
      if (!tile || tile.dataset.loading === "1") continue;
      tile.dataset.loading = "1";
      tile.querySelector(".shot img").src =
        `/api/devices/${encodeURIComponent(device.udid)}/thumbnail?t=${Date.now()}`;
    }
  }

  // ------------------------------------------------------------- live view

  function openLive(udid) {
    const device = deviceByUdid(udid);
    if (!device || !device.connected) return;
    els.liveTitle.textContent = slotName(device);
    const names = [];
    if (device.account && device.account.name) names.push(device.account.name);
    for (const app of appAccounts(device)) names.push(`${app.tag} ${app.name}`);
    els.liveSub.textContent = [device.udid, ...names].join(" · ");
    els.liveImg.src = `/api/devices/${encodeURIComponent(udid)}/stream`;
    els.liveModal.hidden = false;
    els.liveModal.dataset.udid = udid;
  }

  function closeLive() {
    // Dropping the src closes the MJPEG connection, so the phone stops streaming.
    els.liveImg.removeAttribute("src");
    els.liveModal.hidden = true;
    delete els.liveModal.dataset.udid;
  }

  // ---------------------------------------------------------------- status

  function renderSummary(status) {
    const summary = status.summary || {};
    const connected = summary.connected || 0;
    const total = summary.total || 0;
    const running = summary.running_jobs || 0;
    const queued = summary.queued_jobs || 0;
    const parts = [`${connected}/${total} online`];
    if (running || queued) parts.push(`${running} berjalan`);
    els.summary.textContent = parts.join(" · ");
    els.onlineCount.textContent = `${connected}/${total}`;
    els.onlineMeter.style.width = total ? `${Math.round((connected / total) * 100)}%` : "0%";
    const busy = running + queued;
    els.navActivityCount.hidden = busy === 0;
    els.navActivityCount.textContent = String(busy);
    renderHealth(status);
  }

  function renderHealth(status) {
    const list = status.devices || [];
    const ports = new Map();
    for (const d of list) if (d.appium !== null && d.appium !== undefined) ports.set(d.appium_port, d.appium);
    const up = [...ports.values()].filter(Boolean).length;
    const visible = list.filter((d) => d.adb === "device").length;
    const adb = el("span", status.adb_ok ? "ok" : "warn");
    adb.append(icon(status.adb_ok ? "check-circle" : "alert"), el("span", null, status.adb_ok ? `ADB ${visible}/${list.length}` : "ADB ?"));
    const appium = el("span", ports.size && up === ports.size ? "ok" : ports.size ? "bad" : "warn");
    appium.append(icon(up === ports.size && ports.size ? "check-circle" : "alert"), el("span", null, ports.size ? `Appium ${up}/${ports.size}` : "Appium ?"));
    els.healthLine.replaceChildren(adb, appium);
    els.healthLine.title = "ADB: HP yang terlihat lewat USB. Appium: port server yang menjawab.";
  }

  // ------------------------------------------------------------- appium

  function renderAppiumTools(status) {
    const info = status.appium_manager || {};
    els.appiumTools.hidden = !info.managed;
    if (!info.managed) return;
    const missing = !info.available;
    for (const btn of [els.appiumStart, els.appiumRestart]) {
      btn.disabled = missing || devices().length === 0;
    }
    els.appiumStart.title = missing
      ? "appium tidak ditemukan di PATH. Install: npm install -g appium"
      : "Nyalakan server Appium yang mati (yang sudah jalan dibiarkan)";
    if (document.activeElement !== els.autoDevices) els.autoDevices.checked = Boolean(info.auto_devices);
    // While a switch is queued/running the rack still reports the old mode:
    // keep showing the chosen one until the job is done.
    const pending = info.mode_pending === true || info.mode_pending === false;
    const shown = pending ? info.mode_pending : info.shared;
    if (!state.modeBusy) els.appiumMode.value = shown ? "shared" : "per-device";
    els.appiumMode.disabled = missing || devices().length === 0 || state.modeBusy || pending;
    els.appiumMode.title = pending ? "Sedang beralih mode Appium…" : "";
    watchModeJob(status.jobs || []);
    const count = info.servers || 0;
    els.appiumCount.textContent = count ? `· ${count} server · ${devices().length} HP` : "";
  }

  async function changeAppiumMode() {
    const shared = els.appiumMode.value === "shared";
    const connected = onlineDevices().length;
    const ok = await confirmDialog({
      title: shared ? "Pakai satu server Appium untuk semua HP?" : "Pakai satu server Appium per HP?",
      body: [
        shared
          ? "Semua HP memakai satu server (port 4723). Jauh lebih hemat RAM, cocok untuk laptop dengan RAM kecil. Server lain yang tidak terpakai dimatikan."
          : "Setiap HP mendapat server sendiri (4723, 4724, …). Lebih terpisah: kalau satu server macet, HP lain tidak ikut, tetapi butuh RAM lebih banyak.",
        connected
          ? `${connected} HP yang tersambung diputus sebentar lalu disambungkan lagi. Job yang sedang berjalan bisa gagal.`
          : "Manifest rack diperbarui.",
      ],
      confirmLabel: "Ganti mode",
      iconName: "refresh",
    });
    if (!ok) {
      els.appiumMode.value = shared ? "per-device" : "shared";
      return;
    }
    state.modeBusy = true;
    try {
      const job = await post("/api/appium/mode", { shared });
      state.modeJob = job && job.id;
      toast(shared ? "Beralih ke satu server Appium…" : "Beralih ke satu server per HP…", "info");
    } catch (error) {
      els.appiumMode.value = shared ? "per-device" : "shared";
      toast(error.message, "bad");
    } finally {
      state.modeBusy = false;
      setTimeout(refreshStatus, 400);
    }
  }

  // Say how the mode switch ended (a failure would otherwise look like the
  // select silently jumping back).
  function watchModeJob(jobs) {
    if (!state.modeJob) return;
    const job = jobs.find((entry) => entry.id === state.modeJob);
    if (!job || job.status === "queued" || job.status === "running") return;
    state.modeJob = null;
    if (job.status === "succeeded") toast(job.message || "Mode Appium diganti", "ok");
    else toast(`Mode Appium gagal diganti: ${job.message || job.status}`, "bad");
  }

  async function appium(op, target = "all") {
    const where = target === "all" ? "semua HP" : slotName(deviceByUdid(target) || { udid: target });
    try {
      await post("/api/appium", { op, target });
      const verb = { start: "Menyalakan", restart: "Me-restart", stop: "Mematikan" }[op];
      toast(`${verb} Appium · ${where}`, "info");
      setTimeout(refreshStatus, 400);
    } catch (error) {
      toast(error.message, "bad");
    }
  }

  async function restartAppium(target = "all") {
    const connected = target === "all"
      ? onlineDevices().length
      : (deviceByUdid(target) || {}).connected ? 1 : 0;
    const ok = await confirmDialog({
      title: target === "all" ? "Restart semua server Appium?" : "Restart Appium HP ini?",
      body: [
        target === "all"
          ? `${new Set(devices().map((d) => d.appium_port)).size} server dimatikan lalu dinyalakan lagi (4 sekaligus).`
          : "Server Appium HP ini dimatikan lalu dinyalakan lagi.",
        connected
          ? `${connected} HP yang tersambung diputus sebentar dan disambungkan lagi. Job yang sedang berjalan di HP itu bisa gagal.`
          : "Tidak ada HP tersambung yang terpengaruh.",
      ],
      confirmLabel: "Restart",
      iconName: "refresh",
    });
    if (ok) appium("restart", target);
  }

  async function toggleAutoDevices() {
    const enabled = els.autoDevices.checked;
    try {
      await post("/api/devices/auto", { enabled });
      toast(enabled ? "Deteksi HP otomatis aktif" : "Deteksi HP otomatis dimatikan", "info");
      refreshStatus();
    } catch (error) {
      els.autoDevices.checked = !enabled;
      toast(error.message, "bad");
    }
  }

  // ------------------------------------------------------------------ audio

  function renderMuteButton(node, device, online) {
    node.hidden = !online;
    const muted = Boolean(device.muted);
    node.classList.toggle("on", muted);
    node.replaceChildren(icon(muted ? "volume-x" : "volume"));
    node.title = muted ? "Suara HP ini di-mute · klik untuk bunyikan" : "Mute suara HP ini";
    node.setAttribute("aria-label", node.title);
    node.setAttribute("aria-pressed", String(muted));
  }

  // Mute when any phone in the target still has sound, else unmute them all.
  function renderMuteAll() {
    const { target } = appTarget();
    const phones = target === "all" ? onlineDevices() : target.map(deviceByUdid).filter(Boolean);
    const muteNext = phones.some((d) => !d.muted);
    els.muteAll.disabled = phones.length === 0 || state.muting;
    els.muteAll.dataset.mute = String(muteNext);
    els.muteAll.replaceChildren(
      icon(muteNext ? "volume-x" : "volume"),
      el("span", null, muteNext ? "Mute semua" : "Bunyikan semua"),
    );
    const where = target === "all" ? `semua HP online (${phones.length})` : `${phones.length} HP dipilih`;
    els.muteAll.title = `${muteNext ? "Mute" : "Bunyikan"} suara media di ${where}`;
  }

  async function setMuted(target, muted) {
    state.muting = true;
    renderMuteAll();
    try {
      const result = await post("/api/audio", { muted, target });
      const verb = muted ? "di-mute" : "dibunyikan";
      if (result.failed) {
        const first = Object.entries(result.devices).find(([, d]) => !d.ok);
        toast(`${result.ok} HP ${verb}, ${result.failed} gagal${first ? ` · ${first[0]}: ${first[1].error}` : ""}`, "bad");
      } else {
        toast(`${result.ok} HP ${verb}`, "ok");
      }
    } catch (error) {
      toast(error.message, "bad");
    } finally {
      state.muting = false;
      await refreshStatus();
    }
  }

  function muteAll() {
    const { target } = appTarget();
    setMuted(target, els.muteAll.dataset.mute !== "false");
  }

  // --------------------------------------------------------------- apps menu

  // Selected tiles if any, else every connected phone.
  function appTarget() {
    const chosen = selectedUdids();
    if (chosen.length) return { target: chosen, count: chosen.length, label: `${chosen.length} HP dipilih` };
    const count = onlineDevices().length;
    return { target: "all", count, label: `semua HP online (${count})` };
  }

  function renderAppsMenu() {
    const { count, label } = appTarget();
    els.appsTarget.textContent = count ? `Untuk ${label}` : "Belum ada HP tersambung";
    els.appsOpen.replaceChildren();
    for (const platform of state.platforms) {
      const item = button(platform.label, null, "menu-chip");
      item.setAttribute("role", "menuitem");
      item.disabled = !count;
      item.addEventListener("click", () => {
        closeAppsMenu();
        appsJob("/api/apps/open", { platform: platform.key }, `Membuka ${platform.label}`);
      });
      els.appsOpen.append(item);
    }
    els.appsCloseSocial.disabled = !count;
    els.appsCloseAll.disabled = !count;
  }

  function toggleAppsMenu(event) {
    event.stopPropagation();
    if (els.appsMenu.hidden) {
      renderAppsMenu();
      els.appsMenu.hidden = false;
      els.appsButton.setAttribute("aria-expanded", "true");
    } else {
      closeAppsMenu();
    }
  }

  function closeAppsMenu() {
    els.appsMenu.hidden = true;
    els.appsButton.setAttribute("aria-expanded", "false");
  }

  async function appsJob(path, body, message) {
    const { target, label } = appTarget();
    try {
      await post(path, { ...body, target });
      toast(`${message} · ${label}`, "info");
      setTimeout(refreshStatus, 400);
    } catch (error) {
      toast(error.message, "bad");
    }
  }

  async function closeAllApps(scope) {
    closeAppsMenu();
    const { count, label } = appTarget();
    if (scope === "all") {
      const ok = await confirmDialog({
        title: "Tutup semua aplikasi?",
        body: [
          `Semua aplikasi yang sedang berjalan di ${label} dihentikan paksa, lalu HP kembali ke layar utama.`,
          "Keyboard, launcher, dan layanan Appium tidak ikut ditutup. Job yang sedang berjalan di HP itu bisa gagal.",
        ],
        confirmLabel: `Tutup di ${count} HP`,
        danger: true,
        iconName: "power",
      });
      if (!ok) return;
    }
    appsJob("/api/apps/close-all", { scope }, scope === "all" ? "Menutup semua aplikasi" : "Menutup aplikasi sosmed");
  }

  async function refreshStatus() {
    try {
      const status = await api("/api/status");
      els.banner.hidden = true;
      state.status = status;
      if (!state.platforms.length && status.platforms) {
        renderPlatforms(status.platforms, status.default_platform);
      }
      renderSummary(status);
      renderSelection();
      renderJobs(status.jobs || []);
      renderNewDevices(status);
      renderAppiumTools(status);
      renderMuteAll();
      renderAccountList();
      els.connectAll.disabled = devices().length > 0 && devices().every((d) => d.connected);
    } catch (error) {
      showError("Dashboard tidak terhubung ke server. Mencoba ulang…");
    }
  }

  // ------------------------------------------------------------ connection

  async function connectDevices(udids, btn) {
    if (btn) btn.disabled = true;
    try {
      const job = await post("/api/connect", udids ? { udids } : {});
      toast(`${job.label} dimulai`, "info");
      await refreshStatus();
    } catch (error) {
      toast(`Connect gagal: ${error.message}`, "bad");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function disconnectAll() {
    const ok = await confirmDialog({
      title: "Putus semua koneksi?",
      body: "Sesi Appium di semua HP ditutup. Job yang sedang berjalan bisa gagal.",
      confirmLabel: "Putus semua",
      danger: true,
      iconName: "power",
    });
    if (!ok) return;
    try {
      await post("/api/disconnect", {});
      state.selected.clear();
      toast("Memutus semua perangkat", "info");
      await refreshStatus();
    } catch (error) {
      toast(`Putus gagal: ${error.message}`, "bad");
    }
  }

  // ----------------------------------------------------- new ADB devices

  // What to do about a phone adb sees but cannot use yet.
  const ADB_PROBLEM_HELP = {
    unauthorized: "Buka layar HP dan ketuk Izinkan pada \"Izinkan USB debugging?\" (centang Selalu izinkan dari komputer ini).",
    offline: "Cabut lalu colok lagi kabelnya; kalau tetap offline, jalankan adb kill-server.",
    "no permissions": "Izin USB di komputer ini kurang (Linux: aturan udev).",
  };

  function renderNewDevices(status) {
    const info = status.appium_manager || {};
    const auto = Boolean(info.auto_devices);
    const adding = new Set(info.adding || []);
    const serials = (status.new_devices || []).filter((s) => auto || !state.dismissed.has(s));
    const problems = (status.adb_problems || []).filter((p) => !state.dismissed.has(`${p.udid}|${p.state}`));
    const key = JSON.stringify([auto, serials, [...adding], problems]);
    if (els.deviceBanner.dataset.key === key && !state.rackBusy) return;
    els.deviceBanner.dataset.key = key;
    els.deviceBanner.replaceChildren();
    els.deviceBanner.hidden = serials.length === 0 && problems.length === 0;
    for (const problem of problems) {
      const row = el("div", "notice-row");
      const text = el("div", "notice-text");
      text.append(
        el("strong", null, `HP ${ADB_LABELS[problem.state] || `ADB: ${problem.state}`}`),
        el("span", "mono", problem.udid),
        el("small", null, ADB_PROBLEM_HELP[problem.state] || "HP terlihat di USB tetapi belum bisa dipakai."),
      );
      const ignore = button("Abaikan", "x", "btn small ghost");
      ignore.addEventListener("click", () => {
        state.dismissed.add(`${problem.udid}|${problem.state}`);
        localStorage.setItem("pf-dismissed-serials", JSON.stringify([...state.dismissed]));
        els.deviceBanner.dataset.key = "";
        renderNewDevices(state.status);
      });
      const icn = el("span", "panel-icon warn");
      icn.append(icon("alert"));
      row.append(icn, text, ignore);
      els.deviceBanner.append(row);
    }
    if (auto) {
      if (serials.length) {
        const row = el("div", "notice-row");
        const text = el("div", "notice-text");
        text.append(
          el("strong", null, `${serials.length} HP baru · ditambahkan otomatis`),
          el("span", "mono", serials.join("  ")),
          el("small", null, "Slot dan port berikutnya dipakai, Appium dinyalakan, lalu HP disambungkan."),
        );
        const icn = el("span", "panel-icon spin");
        icn.append(icon("loader"));
        row.append(icn, text);
        els.deviceBanner.append(row);
      }
      return;
    }
    for (const serial of serials) {
      const row = el("div", "notice-row");
      const text = el("div", "notice-text");
      text.append(el("strong", null, "HP baru terdeteksi lewat USB"), el("span", "mono", serial));
      const replace = button("Ganti slot", "swap", "btn small primary");
      replace.addEventListener("click", () => replaceSlot(serial));
      const add = button("Tambah slot", "plus");
      add.addEventListener("click", () => addSlot(serial));
      const ignore = button("Abaikan", "x", "btn small ghost");
      ignore.addEventListener("click", () => {
        state.dismissed.add(serial);
        localStorage.setItem("pf-dismissed-serials", JSON.stringify([...state.dismissed]));
        els.deviceBanner.dataset.key = "";
        renderNewDevices(state.status);
      });
      for (const node of [replace, add, ignore]) node.disabled = state.rackBusy;
      const icn = el("span", "panel-icon");
      icn.append(icon("phone"));
      row.append(icn, text, replace, add, ignore);
      els.deviceBanner.append(row);
    }
  }

  function rackNote() {
    return onlineDevices().length
      ? "Semua HP diputus sebentar, manifest disimpan, lalu semua HP disambungkan lagi."
      : "Manifest disimpan, lalu HP disambungkan.";
  }

  async function replaceSlot(serial) {
    const list = devices();
    if (!list.length) return addSlot(serial);
    const select = el("select");
    // Prefer a slot whose phone is gone from USB: that is usually the one swapped out.
    const preferred = list.find((d) => d.adb === "missing") || list.find((d) => !d.connected) || list[0];
    for (const device of list) {
      const option = el("option", null, `${slotName(device)} · ${device.udid}${device.adb === "missing" ? " (tidak terlihat)" : ""}`);
      option.value = device.udid;
      select.append(option);
    }
    select.value = preferred.udid;
    const label = el("label", null, "Slot yang diganti");
    label.append(select);
    const ok = await confirmDialog({
      title: `Pasang ${serial} di slot lama?`,
      body: [label, rackNote()],
      confirmLabel: "Ganti slot",
      iconName: "swap",
    });
    if (!ok) return;
    const old = select.value;
    await changeRack((rack) => {
      const entry = rack.find((d) => d.udid === old);
      if (entry) entry.udid = serial;
      return `${entry ? entry.slot : "slot"} sekarang memakai ${serial}`;
    });
  }

  async function addSlot(serial) {
    const config = await api("/api/config").catch(() => null);
    const list = (config && config.devices) || [];
    const port = list.length ? list[list.length - 1].appium_port : 4723;
    const used = new Set(list.map((d) => d.slot));
    let number = list.length + 1;
    while (used.has(`slot-${String(number).padStart(2, "0")}`)) number += 1;
    const slot = `slot-${String(number).padStart(2, "0")}`;
    const ok = await confirmDialog({
      title: `Tambah ${serial} sebagai ${slot}?`,
      body: [`Memakai server Appium port ${port}.`, rackNote()],
      confirmLabel: "Tambah slot",
      iconName: "plus",
    });
    if (!ok) return;
    await changeRack((rack) => {
      rack.push({ udid: serial, appium_port: port, slot });
      return `${slot} ditambahkan (${serial})`;
    });
  }

  async function waitForIdle(timeoutMs = 45000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const status = await api("/api/status");
      const s = status.summary || {};
      if (!s.connected && !s.running_jobs && !s.queued_jobs) return;
      await sleep(700);
    }
    throw new Error("HP belum terputus; coba lagi sebentar");
  }

  async function changeRack(mutate) {
    state.rackBusy = true;
    renderNewDevices(state.status);
    try {
      if (onlineDevices().length) {
        toast("Memutus semua HP…", "info");
        await post("/api/disconnect", {});
      }
      await waitForIdle();
      const config = await api("/api/config");
      const rack = (config.devices || []).map((d) => ({ udid: d.udid, appium_port: d.appium_port, slot: d.slot }));
      const message = mutate(rack);
      await post("/api/config", { rack: config.rack.name, host: config.rack.host, devices: rack });
      toast(message, "ok");
      state.selected.clear();
      await post("/api/connect", {});
      toast("Menyambungkan semua HP…", "info");
    } catch (error) {
      toast(`Gagal mengubah slot: ${error.message}`, "bad");
    } finally {
      state.rackBusy = false;
      els.deviceBanner.dataset.key = "";
      await refreshStatus();
    }
  }

  // --------------------------------------------------------------- accounts

  async function checkAccounts(udids) {
    const targets = udids || targetPlan().udids;
    if (!targets.length) {
      toast("Tidak ada perangkat online.", "bad");
      return;
    }
    try {
      for (const target of targets) await post("/api/accounts/check", { target });
      toast("Cek akun dimulai. HP membuka menu akun lalu kembali.", "info");
      await refreshStatus();
    } catch (error) {
      toast(`Cek akun gagal: ${error.message}`, "bad");
    }
  }

  function renderAccountList() {
    const rows = devices().map((device) => {
      const row = el("li");
      const name = el("span", "acc-slot", slotName(device));
      const account = device.account;
      const value = el("span", account ? "acc-name" : "acc-name muted", account ? account.name : "belum dicek");
      if (account && account.accounts && account.accounts.length > 1) {
        value.title = `Semua akun: ${account.accounts.join(", ")}`;
        value.append(el("small", null, ` +${account.accounts.length - 1} akun`));
      }
      for (const app of appAccounts(device)) {
        const chip = el("span", "app-acc");
        chip.title = `${app.label} · ganti akun ${timeLabel(app.checked_at)}`;
        chip.append(el("b", null, app.tag), document.createTextNode(` ${app.name}`));
        value.append(chip);
      }
      row.append(name, value, el("span", "muted", account ? timeLabel(account.checked_at) : ""));
      return row;
    });
    els.accountList.replaceChildren(...rows);
  }

  // ----------------------------------------------------------------- views

  function setView(view) {
    for (const btn of document.querySelectorAll(".nav-item")) {
      btn.classList.toggle("active", btn.dataset.view === view);
    }
    for (const section of document.querySelectorAll(".view")) {
      section.hidden = section.id !== `view-${view}`;
    }
  }

  // ---------------------------------------------------------------- drawer

  function targetPlan() {
    const online = onlineDevices();
    if (!online.length) return { label: "Tidak ada perangkat online", udids: [], count: 0 };
    const chosen = selectedUdids();
    if (!chosen.length || chosen.length === online.length) {
      return { label: `Semua perangkat online (${online.length})`, udids: ["all"], count: online.length };
    }
    return { label: `${chosen.length} perangkat dipilih`, udids: chosen, count: chosen.length };
  }

  function renderTargetNote() {
    if (els.drawer.hidden) return;
    els.targetNote.replaceChildren(icon("target"), el("span", null, `Dijalankan di: ${targetPlan().label}`));
    renderBulkPreview();
  }

  function openDrawer() {
    els.drawer.hidden = false;
    renderTargetNote();
  }

  const HUMAN_NOTES = {
    mix: "Pindah-pindah acak antar aplikasi yang terpasang, 1–3 menit per aplikasi.",
    tiktok: "Geser ke video berikutnya dan tonton lebih lama, seperti di For You.",
  };

  function renderHumanPlatforms(platforms) {
    const previous = els.humanPlatform.value || localStorage.getItem("pf-human-platform") || "mix";
    const mix = els.humanPlatform.querySelector('option[value="mix"]');
    els.humanPlatform.replaceChildren(mix);
    for (const platform of platforms) {
      const option = el("option", null, platform.label);
      option.value = platform.key;
      els.humanPlatform.append(option);
    }
    els.humanPlatform.value = [...els.humanPlatform.options].some((o) => o.value === previous) ? previous : "mix";
    renderHumanNote();
  }

  function renderHumanNote() {
    const key = els.humanPlatform.value;
    els.humanNote.textContent = HUMAN_NOTES[key] || "Scroll beranda, berhenti membaca sebentar, kadang tekan Back.";
  }

  function renderPlatforms(platforms, defaultKey) {
    renderHumanPlatforms(platforms);
    state.platforms = platforms;
    const previous = els.platform.value;
    els.platform.replaceChildren();
    for (const platform of platforms) {
      const option = el("option", null, platform.label);
      option.value = platform.key;
      els.platform.append(option);
    }
    els.platform.value = previous || defaultKey || (platforms[0] && platforms[0].key) || "";
    renderActions();
  }

  function currentPlatform() {
    return state.platforms.find((p) => p.key === els.platform.value) || state.platforms[0];
  }

  function renderActions() {
    const platform = currentPlatform();
    const previous = els.action.value;
    els.action.replaceChildren();
    els.actionChips.replaceChildren();
    if (!platform) return;
    for (const action of Object.keys(platform.actions)) {
      const option = el("option", null, ACTION_LABELS[action] || action);
      option.value = action;
      els.action.append(option);

      // Visible chooser; the hidden <select> stays the single source of truth.
      const chipNode = el("button", "action-chip");
      chipNode.type = "button";
      chipNode.dataset.action = action;
      chipNode.setAttribute("role", "radio");
      chipNode.append(icon(ACTION_ICONS[action] || "zap"), el("span", null, ACTION_LABELS[action] || action));
      chipNode.addEventListener("click", () => {
        els.action.value = action;
        els.action.dispatchEvent(new Event("change"));
      });
      els.actionChips.append(chipNode);
    }
    if (platform.actions[previous]) els.action.value = previous;
    renderFields();
  }

  function syncActionChips() {
    for (const node of els.actionChips.querySelectorAll(".action-chip")) {
      const active = node.dataset.action === els.action.value;
      node.classList.toggle("active", active);
      node.setAttribute("aria-checked", String(active));
    }
  }

  function canDryRun() {
    const platform = currentPlatform();
    return Boolean(platform && (platform.dry_run || []).includes(els.action.value) && !els.bulkToggle.checked);
  }

  // "Teks acak per HP": post only, single (non-bulk) mode.
  function randomTextOn() {
    return !els.randomTextWrap.hidden && els.randomText.checked;
  }

  // "Variasi teks per HP": the operator's text, reworded for every phone.
  function varyTextOn() {
    return !els.varyTextWrap.hidden && els.varyText.checked;
  }

  // The per-phone text mode sent with a post job ("same" = identical text).
  function textMode() {
    if (randomTextOn()) return "random";
    if (varyTextOn()) return "vary";
    return "same";
  }

  function syncRandomText() {
    const allowed = els.action.value === "post" && !els.bulkToggle.checked;
    els.randomTextWrap.hidden = !allowed;
    els.varyTextWrap.hidden = !allowed;
    if (!allowed) {
      els.randomText.checked = false;
      els.varyText.checked = false;
    }
    const on = randomTextOn();
    els.randomTopicWrap.hidden = !on;
    const field = textField();
    if (field) field.closest("label").hidden = on;
    const ai = els.fields.querySelector(".ai-row");
    if (ai) ai.hidden = on;
    const status = state.status && state.status.ai_text;
    els.randomTextWrap.querySelector("small").textContent = status && status.enabled
      ? "AI menulis teks berbeda untuk setiap HP. Kalau AI gagal atau kurang, sisanya diisi teks cadangan acak."
      : "AI tidak aktif: setiap HP mendapat teks cadangan acak yang berbeda.";
    els.varyTextWrap.querySelector("small").textContent = status && status.enabled
      ? "Teks Anda diparafrase AI untuk setiap HP agar tidak identik. Link, @mention, tagar, dan angka tidak diubah. Kalau AI gagal, dipakai variasi offline."
      : "Setiap HP mendapat variasi teks Anda (pembuka, penutup, emoji, sinonim). Link, @mention, tagar, dan angka tidak diubah.";
  }

  function syncModeControls() {
    syncRandomText();
    const dry = canDryRun();
    els.dryRunWrap.hidden = !dry;
    if (!dry) els.dryRun.checked = false;
    const testing = dry && els.dryRun.checked;
    els.submit.classList.toggle("test", testing);
    els.submit.replaceChildren(icon(testing ? "flask" : "play"), el("span", null, testing ? "Jalankan uji" : "Jalankan"));
    els.bulkWrap.hidden = !els.bulkToggle.checked;
    els.fields.hidden = els.bulkToggle.checked;
    renderBulkPreview();
  }

  function renderFields() {
    const platform = currentPlatform();
    els.fields.replaceChildren();
    syncActionChips();
    if (!platform) return;
    const action = els.action.value;
    const names = platform.actions[action] || [];
    els.bulkItems.placeholder = `Satu item per baris: ${BULK_HINTS[action] || "satu item per baris"}`;
    for (const name of names) {
      const meta = FIELD_LABELS[name] || { label: name, placeholder: "" };
      const wrap = el("label", null, meta.label);
      const input = meta.multiline ? el("textarea") : el("input");
      if (meta.multiline) input.rows = 4;
      else input.type = "text";
      input.placeholder = meta.placeholder;
      input.dataset.field = name;
      wrap.append(input);
      if (name === "text") {
        const counter = el("span", "char-count", "0 karakter");
        input.addEventListener("input", () => updateCounter(input, counter));
        wrap.append(counter);
      }
      els.fields.append(wrap);
    }
    if (action === "post") els.fields.append(aiRow());
    els.bulkToggle.disabled = names.length === 0;
    syncModeControls();
  }

  function updateCounter(input, counter) {
    const count = [...input.value].length;
    counter.textContent = `${count} karakter`;
    counter.classList.toggle("warn", count > 500);
  }

  function textField() {
    return els.fields.querySelector('[data-field="text"]');
  }

  function setText(value) {
    const field = textField();
    if (!field) return;
    field.value = value;
    field.dispatchEvent(new Event("input"));
  }

  // AI post text (OpenRouter). Shown only for "post"; fills the Teks field.
  function aiRow() {
    const ai = state.status && state.status.ai_text;
    const wrap = el("div", "ai-row");
    if (!ai || !ai.enabled) {
      wrap.classList.add("off");
      const note = el("p", "muted");
      note.append(icon("info"), el("span", null, "AI teks nonaktif. Isi OPENROUTER_API_KEY atau file openrouter.key, lalu restart dashboard."));
      wrap.append(note);
      return wrap;
    }
    const title = el("div", "ai-title");
    const badge = el("span", "model-badge", shortModel(ai.model));
    badge.title = ai.model;
    title.append(icon("sparkles"), el("span", null, "Tulis dengan AI"), badge);
    const topic = el("input");
    topic.type = "text";
    topic.id = "ai-topic";
    topic.placeholder = "Topik (opsional), mis. kopi pagi";
    const generate = button("Buat teks dengan AI", "sparkles", "btn small primary");
    generate.id = "ai-generate";
    const options = el("div", "ai-options");
    options.hidden = true;
    generate.addEventListener("click", () => generateAiText(generate, topic, options, badge));
    wrap.append(title, topic, generate, options);
    return wrap;
  }

  async function generateAiText(btn, topic, options, badge) {
    btn.disabled = true;
    const label = btn.querySelector("span");
    const original = label.textContent;
    label.textContent = "Membuat 3 versi…";
    setHint("Membuat teks dengan AI…");
    try {
      const result = await post("/api/ai/post-text", { topic: topic.value, count: 3 });
      const texts = result.texts && result.texts.length ? result.texts : [result.text];
      badge.textContent = shortModel(result.model) + (result.fallback ? " · cadangan" : "");
      badge.title = result.fallback
        ? `Model utama sibuk; teks ditulis oleh ${result.model}`
        : result.model;
      badge.classList.toggle("warn", Boolean(result.fallback));
      options.replaceChildren();
      texts.forEach((text, index) => {
        const option = el("button", "ai-option");
        option.type = "button";
        option.append(el("span", "ai-num", String(index + 1)), el("span", "ai-text", text), el("small", null, `${[...text].length}`));
        option.addEventListener("click", () => {
          setText(text);
          for (const node of options.children) node.classList.toggle("active", node === option);
        });
        options.append(option);
      });
      options.hidden = false;
      options.firstChild.click();
      setHint(`${texts.length} versi dibuat. Pilih salah satu dan periksa sebelum menjalankan.`);
      toast("Teks AI siap. Pilih versi yang paling cocok.", "ok");
    } catch (error) {
      setHint(`AI gagal: ${error.message}`, true);
      toast(`AI gagal: ${error.message}`, "bad");
    } finally {
      label.textContent = original;
      btn.disabled = false;
    }
  }

  // ------------------------------------------------------------ bulk preview

  const LINK_RE = /^(https?:\/\/|fb:\/\/)\S+$/i;

  function checkBulkLine(action, line) {
    const [left, ...rest] = line.split("|");
    const right = rest.join("|").trim();
    const url = left.trim();
    switch (action) {
      case "comment":
      case "reply":
        if (!rest.length || !right) return "format harus 'link | teks'";
        if (!LINK_RE.test(url)) return "link tidak valid";
        return "";
      case "report":
        if (!LINK_RE.test(url)) return "link tidak valid";
        return "";
      case "like":
      case "save":
        if (!LINK_RE.test(line.trim())) return "harus berupa link";
        return "";
      case "follow":
        if (LINK_RE.test(line.trim())) return "isi username, bukan link";
        return "";
      default:
        return "";
    }
  }

  function bulkLines() {
    return els.bulkItems.value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
  }

  function bulkProblems() {
    const action = els.action.value;
    const problems = [];
    els.bulkItems.value.split(/\r?\n/).forEach((raw, index) => {
      const line = raw.trim();
      if (!line) return;
      const problem = checkBulkLine(action, line);
      if (problem) problems.push({ line: index + 1, problem });
    });
    return problems;
  }

  function renderBulkPreview() {
    if (!els.bulkToggle.checked) {
      els.bulkPreview.hidden = true;
      return;
    }
    const lines = bulkLines();
    const problems = bulkProblems();
    const phones = targetPlan().count;
    els.bulkPreview.hidden = false;
    els.bulkPreview.replaceChildren();
    els.bulkPreview.classList.toggle("has-errors", problems.length > 0);
    if (!lines.length) {
      els.bulkPreview.append(el("span", "muted", "Belum ada item."));
      return;
    }
    const head = el("div", "bp-head");
    const good = lines.length - problems.length;
    head.append(chip(`${good} siap`, "check-circle", "ok"));
    if (problems.length) head.append(chip(`${problems.length} salah`, "x-circle", "bad"));
    head.append(el("span", "muted", `× ${phones || 0} HP = ${lines.length * (phones || 0)} aksi`));
    els.bulkPreview.append(head);
    const list = el("ul", "bp-errors");
    for (const item of problems.slice(0, 5)) {
      list.append(el("li", null, `Baris ${item.line}: ${item.problem}`));
    }
    if (problems.length > 5) list.append(el("li", "muted", `…dan ${problems.length - 5} lagi`));
    if (problems.length) els.bulkPreview.append(list);
  }

  // ------------------------------------------------------------------ submit

  function collectParams(names) {
    const params = {};
    for (const input of els.fields.querySelectorAll("[data-field]")) {
      const name = input.dataset.field;
      if (!names.includes(name)) continue; // e.g. Teks while "Teks acak" is on
      const value = input.value.trim();
      if (!value && !OPTIONAL_FIELDS.has(name)) {
        const meta = FIELD_LABELS[name];
        throw new Error(`${meta ? meta.label : name} wajib diisi`);
      }
      params[name] = name === "text" ? input.value : value;
    }
    if (names.includes("account") && !params.account) params.account = "next";
    return params;
  }

  // Ask before anything public, irreversible or large.
  function confirmationFor(action, plan, items, dryRun) {
    if (dryRun) return null;
    const phones = plan.count;
    const label = ACTION_LABELS[action] || action;
    if (action === "report") {
      return {
        title: "Kirim laporan?",
        body: [`Laporan dikirim dari ${phones} HP dan tidak bisa dibatalkan.`],
        confirmLabel: "Kirim laporan",
        danger: true,
        iconName: "flag",
      };
    }
    if (items) {
      const total = items.length * phones;
      if (total < BULK_CONFIRM_AT) return null;
      return {
        title: `Jalankan ${total} aksi?`,
        body: [`${label}: ${items.length} item × ${phones} HP = ${total} aksi.`, "Batas harian tetap berlaku."],
        confirmLabel: `Jalankan ${total} aksi`,
      };
    }
    if ((action === "post" || action === "comment" || action === "reply") && phones > 1) {
      const mode = action === "post" ? textMode() : "same";
      const what = {
        random: `Setiap HP memposting teks acak yang berbeda, terlihat publik dari ${phones} akun.`,
        vary: `Teks Anda diparafrase per HP (tidak identik), terlihat publik dari ${phones} akun.`,
        same: `Teks yang sama akan terlihat publik dari ${phones} akun.`
          + (action === "post" ? " Nyalakan “Variasi teks per HP” agar tidak identik." : ""),
      }[mode];
      return {
        title: `${label} di ${phones} HP?`,
        body: [what, "Tip: nyalakan “Uji tanpa kirim” dulu untuk mengecek."],
        confirmLabel: `Kirim dari ${phones} HP`,
      };
    }
    return null;
  }

  async function submitAction(event) {
    event.preventDefault();
    if (state.busy) return;
    const platform = currentPlatform();
    if (!platform) return;
    const action = els.action.value;
    const names = platform.actions[action] || [];
    const plan = targetPlan();
    if (!plan.udids.length) {
      setHint("Tidak ada perangkat online.", true);
      toast("Tidak ada perangkat online.", "bad");
      return;
    }

    let items = null;
    let params = null;
    const dryRun = canDryRun() && els.dryRun.checked;
    try {
      if (els.bulkToggle.checked) {
        items = bulkLines();
        if (!items.length) throw new Error("isi minimal satu item");
        const problems = bulkProblems();
        if (problems.length) throw new Error(`Perbaiki ${problems.length} baris yang salah dulu`);
      } else if (randomTextOn()) {
        params = collectParams(names.filter((name) => name !== "text"));
        delete params.text;
        const topic = els.randomTopic.value.trim();
        if (topic) params.topic = topic;
      } else {
        params = collectParams(names);
      }
    } catch (error) {
      setHint(error.message, true);
      toast(error.message, "bad");
      return;
    }

    const question = confirmationFor(action, plan, items, dryRun);
    if (question && !(await confirmDialog(question))) {
      setHint("Dibatalkan.");
      return;
    }

    state.busy = true;
    els.submit.disabled = true;
    try {
      // One request per chosen device keeps each target explicit; "all" is one request.
      const ids = [];
      for (const udid of plan.udids) {
        const body = items
          ? { platform: platform.key, action, target: udid, items }
          : { platform: platform.key, action, target: udid, params };
        if (dryRun) body.dry_run = true;
        if (!items && textMode() !== "same") body.text_mode = textMode();
        const job = await post(items ? "/api/bulk" : "/api/action", body);
        ids.push(job.id);
      }
      setHint(`Job ${ids.join(", ")} masuk antrean.`);
      toast(`${dryRun ? "Uji " : ""}${ACTION_LABELS[action] || action} masuk antrean`, "ok");
      await refreshStatus();
    } catch (error) {
      setHint(error.message, true);
      toast(error.message, "bad");
    } finally {
      state.busy = false;
      els.submit.disabled = false;
    }
  }

  // ------------------------------------------------------------- activity

  function notifyFinishedJobs(jobs) {
    // Toast once when a job this page saw running reaches a final state.
    for (const job of jobs) {
      const before = state.knownJobs.get(job.id);
      if (before && before !== job.status && (job.status === "succeeded" || job.status === "failed")) {
        toast(`${job.label}: ${job.status === "succeeded" ? "berhasil" : "gagal"}`, job.status === "succeeded" ? "ok" : "bad");
      }
      state.knownJobs.set(job.id, job.status);
    }
  }

  function resultSummary(result) {
    if (!result || typeof result !== "object") return "ok";
    if (result.account) return `Akun: ${result.account}`;
    if (result.status === "dry_run") return "Uji OK · teks diketik, dicek, lalu dihapus";
    if (result.to_account) return `Akun aktif: ${result.to_account}`;
    return result.status || "ok";
  }

  function detailNode(detail) {
    const box = el("div", "job-detail");
    const params = (detail.payload && detail.payload.params) || {};
    const meta = el("dl", "detail-meta");
    for (const [key, value] of Object.entries(params)) {
      meta.append(el("dt", null, (FIELD_LABELS[key] && FIELD_LABELS[key].label) || key), el("dd", null, String(value)));
    }
    if (detail.started_at) {
      const seconds = Math.round(((detail.finished_at || Date.now() / 1000) - detail.started_at) || 0);
      meta.append(el("dt", null, "Durasi"), el("dd", null, `${seconds} detik`));
    }
    if (meta.children.length) box.append(meta);

    const result = detail.result || {};
    const rows = el("ul", "detail-rows");
    for (const [udid, entry] of Object.entries(result.devices || {})) {
      const device = deviceByUdid(udid);
      const row = el("li", entry.ok ? "ok" : "bad");
      row.append(icon(entry.ok ? "check-circle" : "x-circle"), el("strong", null, device ? slotName(device) : udid),
        el("span", null, entry.ok ? resultSummary(entry.result) : cleanError(entry.error)));
      rows.append(row);
    }
    for (const item of result.items || []) {
      const row = el("li", item.failed && !item.ok ? "bad" : "ok");
      const params = Object.values(item.params || {}).join(" | ");
      row.append(icon(item.failed && !item.ok ? "x-circle" : "check-circle"), el("strong", null, `#${item.index}`),
        el("span", null, `${params} · ${item.ok} ok, ${item.failed} gagal${item.error ? ` · ${cleanError(item.error)}` : ""}`));
      rows.append(row);
    }
    if (rows.children.length) box.append(rows);
    else if (detail.error) box.append(el("p", "detail-error", cleanError(detail.error)));

    if ((detail.artifacts || []).length) {
      const shots = el("div", "detail-shots");
      for (const name of detail.artifacts) {
        const link = el("a");
        link.href = `/api/artifacts/${encodeURIComponent(name)}`;
        link.target = "_blank";
        link.rel = "noopener";
        link.title = `Screenshot saat gagal: ${name}`;
        const img = el("img");
        img.src = link.href;
        img.alt = "Screenshot saat gagal";
        img.loading = "lazy";
        link.append(img);
        shots.append(link);
      }
      const label = el("div", "detail-label");
      label.append(icon("image"), el("span", null, "Layar saat gagal"));
      box.append(label, shots);
    }
    if (!box.children.length) box.append(el("p", "muted", detail.message || "Tidak ada detail."));
    return box;
  }

  async function loadDetail(job) {
    const cached = state.details.get(job.id);
    if (cached && cached.status === job.status && cached.node) return;
    state.details.set(job.id, { status: job.status, node: null, loading: true });
    try {
      const detail = await api(`/api/jobs/${encodeURIComponent(job.id)}`);
      state.details.set(job.id, { status: job.status, node: detailNode(detail) });
    } catch (error) {
      state.details.set(job.id, { status: job.status, node: el("p", "detail-error", `Detail gagal dimuat: ${error.message}`) });
    }
    renderJobs(state.status ? state.status.jobs || [] : []);
  }

  function toggleJob(job) {
    if (state.expanded.has(job.id)) state.expanded.delete(job.id);
    else state.expanded.add(job.id);
    renderJobs(state.status ? state.status.jobs || [] : []);
  }

  function renderJobs(jobs) {
    notifyFinishedJobs(jobs);
    els.jobs.replaceChildren();
    const visible = jobs.slice(0, 10);
    if (!visible.length) {
      const empty = el("li", "empty-line");
      empty.append(icon("inbox"), el("span", null, "Belum ada aktivitas."));
      els.jobs.append(empty);
      return;
    }
    for (const job of visible) {
      const open = state.expanded.has(job.id);
      const item = el("li", `job ${job.status || ""}${open ? " open" : ""}`);
      const row = el("div", "job-row");
      const badge = el("span", "job-icon");
      badge.append(icon(JOB_ICONS[job.status] || "clock"));
      const body = el("div", "job-body");
      const isTest = (job.label || "").startsWith("[Uji] ");
      const title = el("div", "label", isTest ? job.label.slice(6) : job.label || job.id);
      if (isTest) title.classList.add("is-test");
      body.append(title, el("div", "status-line", cleanError(job.message || job.status || "")));
      const toggle = el("button", "icon-btn job-toggle");
      toggle.type = "button";
      toggle.setAttribute("aria-label", open ? "Tutup detail" : "Lihat detail");
      toggle.setAttribute("aria-expanded", String(open));
      toggle.append(icon("chevron"));
      row.append(badge, body, el("span", "job-meta", timeLabel(job.finished_at || job.created_at)));
      const actions = el("div", "job-actions");
      if (job.cancellable) {
        const cancel = button("Batalkan", "stop", "btn small danger");
        cancel.addEventListener("click", (event) => {
          event.stopPropagation();
          jobAction(`/api/jobs/${job.id}/cancel`, "Batal");
        });
        actions.append(cancel);
      }
      if (job.retryable) {
        const retry = button("Ulangi", "refresh");
        retry.addEventListener("click", (event) => {
          event.stopPropagation();
          jobAction(`/api/jobs/${job.id}/retry`, "Ulangi");
        });
        actions.append(retry);
      }
      actions.append(toggle);
      row.append(actions);
      row.addEventListener("click", () => toggleJob(job));
      item.append(row);
      if (open) {
        const cached = state.details.get(job.id);
        if (!cached || cached.status !== job.status) loadDetail(job);
        // The same node is moved back in, so screenshots are not reloaded every poll.
        item.append(cached && cached.node ? cached.node : el("p", "muted job-loading", "Memuat detail…"));
      }
      els.jobs.append(item);
    }
  }

  async function jobAction(path, label) {
    try {
      await post(path);
      toast(`${label}: dikirim`, "info");
      await refreshStatus();
    } catch (error) {
      toast(`${label} gagal: ${error.message}`, "bad");
    }
  }

  async function refreshLog() {
    try {
      const data = await api(`/api/logs?since=${state.logId}`);
      if (data.logs && data.logs.length) {
        for (const entry of data.logs) {
          const time = new Date(entry.ts * 1000).toLocaleTimeString("id-ID");
          state.logLines.push(`${time}  ${entry.message}`);
        }
        state.logLines = state.logLines.slice(-200);
        els.log.textContent = state.logLines.join("\n");
        els.log.scrollTop = els.log.scrollHeight;
      }
      state.logId = data.last_id ?? state.logId;
    } catch (error) {
      // Best effort; the banner covers outages.
    }
  }

  // ------------------------------------------------------------- advanced

  async function startHuman() {
    const plan = targetPlan();
    // "all", or exactly the phones chosen in the grid
    const target = plan.udids[0] === "all" ? "all" : plan.udids;
    const platform = els.humanPlatform.value;
    localStorage.setItem("pf-human-platform", platform);
    try {
      const job = await post("/api/human", { target, platform, minutes: Number(els.humanMinutes.value) });
      toast(`${job.label} dimulai`, "ok");
      await refreshStatus();
    } catch (error) {
      toast(`Aktivitas manusia gagal: ${error.message}`, "bad");
    }
  }

  async function refreshLimits() {
    try {
      renderLimits(await api("/api/automation"));
    } catch (error) {
      // Informational; retried on the next tick.
    }
  }

  function renderLimits(data) {
    const limits = data.limits || {};
    const usage = data.usage || {};
    const totals = {};
    for (const [key, count] of Object.entries(usage)) {
      const action = key.split("|")[1];
      totals[action] = (totals[action] || 0) + Number(count || 0);
    }
    els.limits.replaceChildren();
    for (const action of Object.keys(limits)) {
      const used = totals[action] || 0;
      const limit = Number(limits[action]) || 0;
      const row = el("li");
      const line = el("div", "limit-row");
      const name = el("span");
      name.append(icon(ACTION_ICONS[action] || "zap"), el("span", null, ACTION_LABELS[action] || action));
      line.append(name, el("span", "muted", `${used} / ${limit}`));
      const meter = el("div", "meter small");
      if (limit && used >= limit) meter.classList.add("full");
      const bar = el("span");
      bar.style.width = limit ? `${Math.min(100, Math.round((used / limit) * 100))}%` : "0%";
      meter.append(bar);
      row.append(line, meter);
      els.limits.append(row);
    }
  }

  async function resetLimits() {
    const ok = await confirmDialog({
      title: "Reset pemakaian hari ini?",
      body: "Hitungan batas harian semua perangkat kembali ke 0.",
      confirmLabel: "Reset",
      iconName: "refresh",
    });
    if (!ok) return;
    try {
      await post("/api/automation/reset", {});
      toast("Pemakaian hari ini direset", "ok");
      await refreshLimits();
    } catch (error) {
      toast(`Reset gagal: ${error.message}`, "bad");
    }
  }

  // --------------------------------------------------------------- wiring

  els.search.addEventListener("input", () => {
    state.filter = els.search.value;
    renderGrid();
  });
  els.selectOnline.addEventListener("click", () => {
    state.selected = new Set(onlineDevices().map((d) => d.udid));
    renderSelection();
  });
  els.clearSelection.addEventListener("click", () => {
    state.selected.clear();
    renderSelection();
  });
  els.tileSize.addEventListener("input", () => {
    document.documentElement.style.setProperty("--tile", `${els.tileSize.value}px`);
  });
  els.openAction.addEventListener("click", openDrawer);
  els.closeDrawer.addEventListener("click", () => {
    els.drawer.hidden = true;
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!els.appsMenu.hidden) closeAppsMenu();
    else if (!els.confirmModal.hidden) closeConfirm(false);
    else if (!els.liveModal.hidden) closeLive();
    else if (!els.drawer.hidden) els.drawer.hidden = true;
  });
  els.confirmOk.addEventListener("click", () => closeConfirm(true));
  els.confirmCancel.addEventListener("click", () => closeConfirm(false));
  els.confirmModal.addEventListener("click", (event) => {
    if (event.target === els.confirmModal) closeConfirm(false);
  });
  els.liveClose.addEventListener("click", closeLive);
  els.liveModal.addEventListener("click", (event) => {
    if (event.target === els.liveModal) closeLive();
  });
  els.platform.addEventListener("change", renderActions);
  els.action.addEventListener("change", renderFields);
  els.bulkToggle.addEventListener("change", syncModeControls);
  els.dryRun.addEventListener("change", syncModeControls);
  els.randomText.addEventListener("change", () => {
    if (els.randomText.checked) els.varyText.checked = false;
    syncModeControls();
  });
  els.varyText.addEventListener("change", () => {
    if (els.varyText.checked) els.randomText.checked = false;
    syncModeControls();
  });
  els.bulkItems.addEventListener("input", renderBulkPreview);
  els.form.addEventListener("submit", submitAction);
  els.connectAll.addEventListener("click", () => connectDevices(null, els.connectAll));
  els.disconnectAll.addEventListener("click", disconnectAll);
  els.appiumStart.addEventListener("click", () => appium("start"));
  els.appiumRestart.addEventListener("click", () => restartAppium("all"));
  els.autoDevices.addEventListener("change", toggleAutoDevices);
  els.appiumMode.addEventListener("change", changeAppiumMode);
  els.muteAll.addEventListener("click", muteAll);
  els.appsButton.addEventListener("click", toggleAppsMenu);
  els.appsMenu.addEventListener("click", (event) => event.stopPropagation());
  document.addEventListener("click", () => { if (!els.appsMenu.hidden) closeAppsMenu(); });
  els.appsCloseSocial.addEventListener("click", () => closeAllApps("social"));
  els.appsCloseAll.addEventListener("click", () => closeAllApps("all"));
  els.liveAppium.addEventListener("click", () => {
    const udid = els.liveModal.dataset.udid;
    if (!udid) return;
    closeLive();
    restartAppium(udid);
  });
  els.themeToggle.addEventListener("click", cycleTheme);
  els.humanStart.addEventListener("click", startHuman);
  els.humanPlatform.addEventListener("change", renderHumanNote);
  els.limitsReset.addEventListener("click", resetLimits);
  els.accountCheck.addEventListener("click", () => checkAccounts(null));
  for (const btn of document.querySelectorAll(".nav-item")) {
    btn.addEventListener("click", () => setView(btn.dataset.view));
  }

  applyTheme(localStorage.getItem("pf-theme") || "auto");
  refreshStatus();
  refreshLog();
  refreshLimits();
  setInterval(refreshStatus, POLL_MS);
  setInterval(refreshLog, POLL_MS);
  setInterval(refreshThumbnails, THUMB_MS);
  setInterval(refreshLimits, LIMIT_MS);
})();
