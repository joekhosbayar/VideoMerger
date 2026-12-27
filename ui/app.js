"use strict";

(() => {
  const TOKEN = document.querySelector('meta[name="vm-token"]').content;
  const ALL_EXTENSIONS = [".mp4", ".mov", ".avi", ".mkv", ".wmv", ".flv", ".webm", ".mts", ".m2ts",
    ".ts", ".mxf", ".vob", ".mpg", ".mpeg", ".3gp", ".3g2", ".m4v", ".f4v"];

  const $ = (id) => document.getElementById(id);
  const els = {
    status: $("status"), source: $("source"), output: $("output"), recents: $("recents"),
    recentList: $("recent-sources"), pickSource: $("pick-source"), pickOutput: $("pick-output"),
    diskHint: $("disk-hint"), gap: $("gap"), combine: $("combine"), chips: $("ext-chips"), crf: $("crf"), crfOut: $("crf-out"),
    bitrate: $("bitrate"), qualityCrf: $("quality-crf"), qualityBitrate: $("quality-bitrate"),
    scan: $("scan"), banner: $("banner"), content: $("content"), actionbar: $("actionbar"),
    summary: $("action-summary"), progress: $("action-progress"), overallFill: $("overall-fill"),
    overallMeta: $("overall-meta"), merge: $("merge"), cancel: $("cancel"), toggleLog: $("toggle-log"),
    logDrawer: $("log-drawer"), log: $("log"), closeLog: $("close-log"), toasts: $("toasts"),
  };

  let state = null;
  let formReady = false;
  let encoder = "libx264";
  let extensions = new Set(ALL_EXTENSIONS);
  let renderedSig = "";
  let expanded = new Set();
  let scanKey = "";
  let pollTimer = null;
  let failures = 0;
  let pending = 0;
  const loadedThumbs = new Set();

  // ---------------------------------------------------------------- utils
  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const icon = (name) => `<svg aria-hidden="true"><use href="#i-${name}"/></svg>`;

  function fmtBytes(n) {
    if (!n && n !== 0) return "—";
    const units = ["B", "KB", "MB", "GB", "TB"];
    let i = 0;
    while (n >= 1000 && i < units.length - 1) { n /= 1000; i++; }
    return `${n >= 100 || i === 0 ? n.toFixed(0) : n.toFixed(1)} ${units[i]}`;
  }
  function fmtDuration(sec) {
    sec = Math.max(0, Math.round(sec || 0));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    if (h) return `${h}h ${String(m).padStart(2, "0")}m`;
    if (m) return `${m}m ${String(s).padStart(2, "0")}s`;
    return `${s}s`;
  }
  function fmtClock(sec) {
    sec = Math.max(0, Math.round(sec || 0));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
  }
  function fmtDate(iso) {
    const [y, m, d] = iso.split("-").map(Number);
    return new Date(y, m - 1, d).toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric", year: "numeric" });
  }
  const fmtTime = (ts) => new Date(ts * 1000).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  const fmtFps = (f) => (f == null ? "" : `${Math.round(f * 100) / 100}`);
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const short = (p) => (p || "").replace(/^\/Users\/[^/]+/, "~");

  function toast(message, kind = "info") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = message;
    els.toasts.appendChild(el);
    setTimeout(() => el.remove(), kind === "error" ? 6000 : 3500);
  }

  // ------------------------------------------------------------------ api
  async function api(path, body) {
    pending++;
    try {
      const res = await fetch(path, {
        method: body === undefined ? "GET" : "POST",
        headers: { "Content-Type": "application/json", "X-VideoMerger-Token": TOKEN },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
      return data;
    } finally {
      pending--;
    }
  }

  async function act(path, body, { quiet = false } = {}) {
    try {
      const data = await api(path, body);
      if (data && data.phase) apply(data);
      return data;
    } catch (err) {
      if (!quiet) toast(err.message, "error");
      return null;
    }
  }

  async function poll() {
    clearTimeout(pollTimer);
    try {
      apply(await api("/api/state"));
      failures = 0;
    } catch (err) {
      failures++;
      setStatus("off", "Disconnected — is app.py still running?");
    }
    const busy = state && (state.phase === "scanning" || state.phase === "running");
    const delay = failures ? Math.min(5000, 1000 * failures) : busy ? 400 : 2500;
    pollTimer = setTimeout(poll, delay);
  }

  // ------------------------------------------------------------ the form
  function initForm(s) {
    if (formReady) return;
    formReady = true;
    els.source.value = s.source || "";
    els.output.value = s.output || "";
    els.gap.value = Math.round((s.proximity ?? 3600) / 60);
    els.combine.checked = Boolean(s.combine_mixed);
    extensions = new Set((s.extensions && s.extensions.length ? s.extensions : ALL_EXTENSIONS));
    setEncoder(s.encoder || "libx264");
    els.crf.value = s.crf ?? 18;
    els.crfOut.textContent = `CRF ${els.crf.value}`;
    const br = s.bitrate || "12M";
    if (![...els.bitrate.options].some((o) => o.value === br)) {
      els.bitrate.add(new Option(`${br} (custom)`, br));
    }
    els.bitrate.value = br;
    renderChips();
  }

  function renderRecents(list) {
    const items = (list || []).filter((p) => p !== els.source.value).slice(0, 4);
    els.recents.innerHTML = items.map((p) =>
      `<button type="button" data-path="${esc(p)}" title="${esc(p)}">${esc(p.split("/").filter(Boolean).pop() || p)}</button>`).join("");
    els.recentList.innerHTML = (list || []).map((p) => `<option value="${esc(p)}">`).join("");
  }

  function renderChips() {
    els.chips.innerHTML = ALL_EXTENSIONS.map((e) =>
      `<button type="button" class="chip" data-ext="${e}" aria-pressed="${extensions.has(e)}">${e.slice(1)}</button>`).join("");
  }

  function setEncoder(value) {
    encoder = value;
    document.querySelectorAll("[data-encoder]").forEach((b) =>
      b.setAttribute("aria-checked", String(b.dataset.encoder === value)));
    els.qualityCrf.hidden = value !== "libx264";
    els.qualityBitrate.hidden = value === "libx264";
  }

  function mergeOptions() {
    return { output: els.output.value.trim(), encoder, crf: Number(els.crf.value), bitrate: els.bitrate.value };
  }

  // -------------------------------------------------------------- render
  function setStatus(kind, text) {
    els.status.innerHTML = `<span class="dot ${kind}"></span><span>${esc(text)}</span>`;
  }

  function apply(next) {
    state = next;
    initForm(state.settings);
    renderRecents(state.settings.recent_sources);

    const busy = state.phase === "scanning" || state.phase === "running";
    [els.source, els.output, els.gap, els.combine, els.pickSource, els.pickOutput, els.crf, els.bitrate]
      .forEach((el) => { el.disabled = busy; });
    document.querySelectorAll("[data-encoder], .chip, .recents button").forEach((el) => { el.disabled = busy; });
    els.scan.disabled = busy;
    els.scan.textContent = state.groups.length || state.singles.length ? "Rescan folder" : "Scan folder";

    const disk = state.disk;
    els.diskHint.textContent = disk ? `${fmtBytes(disk.free)} free on this drive` : "";

    const statusText = {
      idle: "Ready",
      scanning: "Scanning…",
      ready: "Review the plan",
      running: "Merging…",
      finished: state.job && state.job.cancelled ? "Cancelled" : "Finished",
    }[state.phase];
    setStatus(busy ? "busy" : state.phase === "finished" ? "ok" : "", statusText);

    const key = `${state.source}|${state.groups.map((g) => g.date).join(",")}`;
    if (key !== scanKey) {
      scanKey = key;
      expanded = new Set();
      if (state.groups.length === 1) expanded.add(state.groups[0].id);
    }

    renderBanner();
    renderContent();
    renderActionBar();
    renderLog();
  }

  function renderBanner() {
    let html = "";
    const job = state.job;
    if (state.error) {
      html = banner("error", "alert", "Something went wrong", state.error);
    } else if (state.phase === "finished" && job) {
      const st = Object.values(job.status);
      const done = st.filter((s) => s.state === "done").length;
      const failed = st.filter((s) => s.state === "failed").length;
      const took = fmtDuration((job.finished || state.now) - job.started);
      if (failed) {
        html = banner("error", "alert", `${plural(failed, "session")} failed`,
          `${done} merged in ${took}. Open Activity for ffmpeg's error details.`, true);
      } else if (job.cancelled) {
        html = banner("warn", "alert", "Merge cancelled", `${plural(done, "session")} finished before cancelling. Partial files were removed.`, done > 0);
      } else {
        html = banner("success", "check", `${plural(done, "video")} merged in ${took}`, `Saved to ${short(job.output_dir)}`, true);
      }
    }
    els.banner.innerHTML = html;
  }

  function banner(kind, ic, title, body, finder) {
    const actions = finder
      ? `<div class="banner-actions"><button class="btn btn-ghost btn-sm" data-action="reveal-dir">${icon("finder")}Show in Finder</button></div>` : "";
    return `<div class="banner ${kind}">${icon(ic)}<div class="banner-body"><strong>${esc(title)}</strong>${esc(body)}</div>${actions}</div>`;
  }

  function renderContent() {
    if (state.phase === "idle" && !state.groups.length) {
      if (renderedSig !== "idle") {
        renderedSig = "idle";
        els.content.innerHTML = `
          <div class="empty">
            <div class="empty-art" aria-hidden="true"><i></i><i></i><i></i></div>
            <h1>Turn a day of clips into one video</h1>
            <p>VideoMerger groups your footage by recording session and joins each session into a single file.</p>
            <ol class="steps">
              <li><b>1</b><span>Choose the folder with your clips — an SD card, a camera, or anything on disk.</span></li>
              <li><b>2</b><span>Scan it. Review each session, drop clips you don't want, and pick a size if they don't match.</span></li>
              <li><b>3</b><span>Merge. Matching clips are joined losslessly in seconds; each format gets its own file unless you choose to combine them.</span></li>
            </ol>
          </div>`;
      }
      return;
    }

    if (state.phase === "scanning") {
      const sc = state.scan || {};
      if (renderedSig !== "scanning") {
        renderedSig = "scanning";
        els.content.innerHTML = `
          <div class="scanning">
            <h1 id="scan-stage"></h1>
            <p id="scan-current"></p>
            <div class="bar" id="scan-bar"><div class="bar-fill" id="scan-fill"></div></div>
            <div class="progress-row"><span id="scan-count"></span><button class="btn-link" data-action="cancel">Cancel</button></div>
          </div>`;
      }
      $("scan-stage").textContent = sc.stage || "Scanning";
      $("scan-current").textContent = sc.current || short(state.source);
      const pct = sc.total ? sc.done / sc.total : 0;
      $("scan-bar").classList.toggle("indeterminate", !sc.total);
      $("scan-fill").style.width = sc.total ? `${pct * 100}%` : "";
      $("scan-count").textContent = sc.total ? `${sc.done} of ${sc.total} clips` : "Looking for video files…";
      return;
    }

    const sig = JSON.stringify([state.phase, state.groups, state.singles.length, state.unreadable.length,
      state.job && Object.entries(state.job.status).map(([k, v]) => [k, v.state, v.error, v.output]),
      [...expanded]]);
    if (sig !== renderedSig) {
      renderedSig = sig;
      const scroll = els.content.parentElement.scrollTop;
      els.content.innerHTML = planHtml();
      els.content.parentElement.scrollTop = scroll;
    }
    updateLiveProgress();
  }

  function planHtml() {
    const groups = state.groups;
    if (!groups.length) {
      const why = state.singles.length
        ? `Every session in this folder has just one clip, so there's nothing to join.`
        : `No video files were found. Check the folder, or the file types under Grouping.`;
      return `<div class="empty"><div class="empty-art" aria-hidden="true"><i></i></div><h1>Nothing to merge</h1><p>${esc(why)}</p></div>${extrasHtml()}`;
    }
    const clips = groups.reduce((n, g) => n + g.clips.length, 0) + state.singles.length;
    const duration = groups.reduce((n, g) => n + g.duration, 0);
    const bytes = groups.reduce((n, g) => n + g.bytes, 0);
    const reencode = groups.filter((g) => g.mode === "normalize").length;

    return `
      <div class="plan-head">
        <div><h1>${plural(groups.length, "session")} to merge</h1><div class="source">${esc(short(state.source))}</div></div>
        <div class="plan-tools">
          <button class="btn btn-ghost btn-sm" data-action="expand-all">${expanded.size ? "Collapse all" : "Show all clips"}</button>
        </div>
      </div>
      <div class="stats">
        ${stat("Clips found", clips)}
        ${stat("Footage", fmtDuration(duration))}
        ${stat("Size", fmtBytes(bytes))}
        ${stat("Lossless joins", groups.filter((g) => g.mode === "passthrough").length)}
        ${stat("Need re-encoding", reencode)}
      </div>
      <div class="sessions">${groups.map(cardHtml).join("")}</div>
      ${extrasHtml()}`;
  }

  const stat = (label, value) => `<div class="stat"><div class="stat-label">${esc(label)}</div><div class="stat-value">${esc(value)}</div></div>`;

  function cardHtml(g) {
    const job = state.job;
    const st = job && job.status[g.id];
    const running = state.phase === "running";
    const locked = running;
    const cls = ["card", expanded.has(g.id) ? "open" : "", (!g.enabled || g.mode === "skip") && !st ? "off" : "", st ? st.state : ""].join(" ");

    const badge = g.mode === "normalize"
      ? `<span class="badge encode">${icon("encode")}Re-encode</span>`
      : g.mode === "skip"
        ? `<span class="badge skip">${g.separate ? "No clips" : "Needs 2+ clips"}</span>`
        : `<span class="badge copy">${icon("copy")}${g.clip_count === 1 ? "Exact copy" : "Lossless join"}</span>`;

    const timeRange = `${fmtTime(g.start)} – ${fmtTime(g.end)}`;
    const meta = [
      `<span>${plural(g.clip_count, "clip")}${g.clip_count !== g.clips.length ? ` of ${g.clips.length}` : ""}</span>`,
      `<span>${fmtDuration(g.duration)}</span>`,
      `<span>${fmtBytes(g.bytes)}</span>`,
      `<span>→ <span class="out">${esc(g.output_name)}</span></span>`,
      g.separate ? `<span>one of several formats that day</span>` : "",
      g.output_exists && !(st && st.state === "done") ? `<span class="overwrite">Replaces existing file</span>` : "",
    ].join("");

    let plan = "";
    if (g.mode === "normalize") {
      const others = state.groups.filter((o) => o.mode === "normalize" && o.id !== g.id).length;
      const options = g.menu.map((m) => {
        const val = `${m.w}x${m.h}`;
        const sel = g.target && m.w === g.target[0] && m.h === g.target[1] ? "selected" : "";
        const note = m.count != null ? ` · ${plural(m.count, "clip")}` : "";
        return `<option value="${val}" ${sel}>${esc(m.label)}${note}</option>`;
      }).join("") + `<option value="custom">Custom size…</option>`;
      plan = `
        <div class="card-plan">
          <span class="why">Clips differ in <b>${esc(g.differences.join(", "))}</b></span>
          <span class="spacer"></span>
          <label>Output size <select data-action="target" data-group="${g.id}" ${locked ? "disabled" : ""}>${options}</select></label>
          <span>${fmtFps(g.fps)} fps</span>
          ${others && !locked ? `<button class="btn-link" data-action="target-all" data-group="${g.id}">Use for all re-encodes</button>` : ""}
        </div>`;
    }

    let progress = "";
    if (st && (st.state === "running" || st.state === "queued")) {
      progress = `
        <div class="card-progress">
          <div class="bar"><div class="bar-fill" id="fill-${g.id}"></div></div>
          <div class="progress-row"><span class="detail" id="detail-${g.id}">${st.state === "queued" ? "Waiting…" : ""}</span><span id="pct-${g.id}"></span></div>
        </div>`;
    } else if (st && st.state === "done") {
      progress = `
        <div class="card-result ok">${icon("check")}<span class="msg">Saved ${esc(g.output_name)}</span>
          <button class="btn btn-ghost btn-sm" data-action="open" data-path="${esc(st.output)}">${icon("play")}Play</button>
          <button class="btn btn-ghost btn-sm" data-action="reveal" data-path="${esc(st.output)}">${icon("finder")}Show in Finder</button>
        </div>`;
    } else if (st && st.state === "failed") {
      progress = `<div class="card-result bad">${icon("alert")}<span class="msg">${esc(st.error || "ffmpeg failed")}</span></div>`;
    } else if (st && st.state === "cancelled") {
      progress = `<div class="card-result">${icon("x")}<span class="msg">Cancelled</span></div>`;
    }

    return `
      <article class="${cls}" data-card="${g.id}">
        <div class="card-main">
          <input type="checkbox" class="check" data-action="toggle-group" data-group="${g.id}" ${g.enabled ? "checked" : ""} ${locked ? "disabled" : ""} aria-label="Include ${esc(fmtDate(g.date))}">
          <div>
            <div class="card-title"><h3>${esc(fmtDate(g.date))}</h3><time>${esc(timeRange)}</time></div>
            <div class="card-meta">${meta}</div>
          </div>
          <div class="card-side">${badge}
            <button class="expand" data-action="expand" data-group="${g.id}" aria-expanded="${expanded.has(g.id)}" aria-label="Show clips">${icon("chevron")}</button>
          </div>
        </div>
        ${plan}
        ${progress}
        ${expanded.has(g.id) ? clipsHtml(g, locked) : ""}
      </article>`;
  }

  function clipsHtml(g, locked) {
    const common = (key) => {
      const counts = {};
      g.clips.filter((c) => c.included).forEach((c) => { const k = key(c); counts[k] = (counts[k] || 0) + 1; });
      return Object.entries(counts).sort((a, b) => b[1] - a[1])[0]?.[0];
    };
    const dimKey = (c) => `${c.width}x${c.height}`;
    const fpsKey = (c) => fmtFps(c.fps);
    const codecKey = (c) => `${c.video_codec}/${c.audio_codec || "none"}`;
    const commonDim = common(dimKey), commonFps = common(fpsKey), commonCodec = common(codecKey);

    const tiles = g.clips.map((c) => {
      const odd = (k, v) => (g.mode === "normalize" && c.included && k(c) !== v ? "odd" : "");
      const thumb = `/api/thumb?g=${g.id}&c=${c.id}&token=${encodeURIComponent(TOKEN)}&p=${encodeURIComponent(c.path)}`;
      return `
        <button type="button" class="clip ${c.included ? "" : "excluded"}" data-action="toggle-clip" data-group="${g.id}" data-clip="${c.id}"
          ${locked ? "disabled" : ""} title="${esc(c.path)}\n${c.included ? "Click to leave out of this merge" : "Click to include"}">
          <div class="thumb">
            <span class="ph">${icon("film")}</span>
            <img loading="lazy" decoding="async" alt="" src="${thumb}" class="${loadedThumbs.has(thumb) ? "loaded" : ""}">
            <span class="tick">${icon(c.included ? "check" : "x")}</span>
            <span class="dur">${fmtClock(c.duration)}</span>
          </div>
          <div class="clip-info">
            <div class="clip-name">${esc(c.name)}</div>
            <div class="clip-spec">
              <span class="${odd(dimKey, commonDim)}">${c.width}×${c.height}${c.letterboxed && c.included ? " · fit" : ""}</span>
              <span class="${odd(fpsKey, commonFps)}">${fmtFps(c.fps)}fps</span>
              <span class="${odd(codecKey, commonCodec)}">${esc(c.video_codec)}${c.audio_codec ? "" : " · silent"}</span>
              <span>${fmtTime(c.time)}</span>
            </div>
          </div>
        </button>`;
    }).join("");
    const hint = g.mode === "normalize"
      ? "Highlighted values differ from the rest. Leaving out the odd clips can turn this into a lossless join."
      : "Click a clip to leave it out of this merge.";
    return `<div class="clips"><div class="clips-head"><span>${esc(hint)}</span></div><div class="strip">${tiles}</div></div>`;
  }

  function extrasHtml() {
    let html = "";
    if (state.singles.length) {
      html += `<details><summary>${icon("chevron")}${plural(state.singles.length, "session")} with a single clip — nothing to join</summary><ul>${
        state.singles.map((s) => `<li><span>${esc(s.name)}</span><span>${esc(fmtDate(s.date))} · ${fmtBytes(s.bytes)}</span></li>`).join("")}</ul></details>`;
    }
    if (state.unreadable.length) {
      html += `<details><summary>${icon("chevron")}${plural(state.unreadable.length, "clip")} couldn't be read and will be skipped</summary><ul>${
        state.unreadable.map((s) => `<li><span>${esc(s.name)}</span><span>${esc(s.reason)}</span></li>`).join("")}</ul></details>`;
    }
    return html ? `<div class="extras">${html}</div>` : "";
  }

  function updateLiveProgress() {
    const job = state.job;
    if (!job) return;
    for (const [gid, st] of Object.entries(job.status)) {
      const fill = $(`fill-${gid}`);
      if (!fill) continue;
      fill.style.width = `${(st.progress || 0) * 100}%`;
      const detail = $(`detail-${gid}`);
      if (detail && st.state === "running") detail.textContent = st.detail || "Working…";
      const pct = $(`pct-${gid}`);
      if (pct) pct.textContent = st.state === "running" ? `${Math.floor((st.progress || 0) * 100)}%` : "";
    }
  }

  function selection() {
    const chosen = state.groups.filter((g) => g.enabled && g.mode !== "skip");
    const bytes = chosen.reduce((n, g) => n + g.bytes * (g.mode === "normalize" ? 2 : 1), 0);
    return {
      chosen,
      clips: chosen.reduce((n, g) => n + g.clip_count, 0),
      duration: chosen.reduce((n, g) => n + g.duration, 0),
      needs: bytes,
      overwrite: chosen.filter((g) => g.output_exists).length,
      reencode: chosen.filter((g) => g.mode === "normalize").length,
    };
  }

  function renderActionBar() {
    const show = state.groups.length > 0 && state.phase !== "scanning";
    els.actionbar.hidden = !show;
    if (!show) return;
    const running = state.phase === "running";
    els.cancel.hidden = !running;
    els.merge.hidden = running;
    els.progress.hidden = !(running || state.phase === "finished");

    if (running || state.phase === "finished") {
      const job = state.job;
      const p = job ? job.progress : 0;
      const elapsed = ((job && job.finished) || state.now) - (job ? job.started : state.now);
      els.overallFill.style.width = `${p * 100}%`;
      els.overallFill.classList.toggle("done", state.phase === "finished" && !(job && job.cancelled));
      const done = job ? Object.values(job.status).filter((s) => s.state === "done").length : 0;
      const total = job ? job.order.length : 0;
      let eta = "";
      if (running && p > 0.02 && elapsed > 5) eta = ` · about ${fmtDuration(elapsed * (1 - p) / p)} left`;
      els.overallMeta.innerHTML = `<span><b>${Math.floor(p * 100)}%</b> · ${done} of ${total} sessions</span><span>${fmtClock(elapsed)} elapsed${eta}</span>`;
    }

    const sel = selection();
    if (running) {
      els.summary.innerHTML = `<strong>Merging</strong><br>Keep this window open. Your Mac won't sleep until it's done.`;
    } else {
      const parts = [`<strong>${plural(sel.chosen.length, "session")}</strong> · ${plural(sel.clips, "clip")} · ${fmtDuration(sel.duration)}`];
      const notes = [];
      if (sel.overwrite) notes.push(`<span class="warn">${plural(sel.overwrite, "file")} will be replaced</span>`);
      if (state.disk && sel.needs > state.disk.free) notes.push(`<span class="warn">May need ~${fmtBytes(sel.needs)}, ${fmtBytes(state.disk.free)} free</span>`);
      if (!notes.length) notes.push(`to ${esc(short(els.output.value.trim() || state.settings.output))}`);
      els.summary.innerHTML = `${parts.join("")}<br>${notes.join(" · ")}`;
    }
    els.merge.disabled = !sel.chosen.length;
    els.merge.textContent = state.phase === "finished"
      ? "Merge again"
      : sel.chosen.length ? `Merge ${plural(sel.chosen.length, "session")}` : "Nothing selected";
  }

  function renderLog() {
    if (els.logDrawer.hidden) return;
    const atBottom = els.log.scrollHeight - els.log.scrollTop - els.log.clientHeight < 30;
    els.log.innerHTML = state.log.length
      ? state.log.map((e) => `<li class="${e.level}"><time>${new Date(e.t * 1000).toLocaleTimeString([], { hour12: false })}</time><span>${esc(e.msg)}</span></li>`).join("")
      : `<li><span>No activity yet.</span></li>`;
    if (atBottom) els.log.scrollTop = els.log.scrollHeight;
  }

  // -------------------------------------------------------------- events
  async function pick(input, prompt) {
    const res = await act("/api/pick-folder", { prompt, start: input.value.trim() });
    if (res && res.path) {
      input.value = res.path;
      input.dispatchEvent(new Event("change"));
      return true;
    }
    return false;
  }

  els.pickSource.addEventListener("click", async () => {
    if (await pick(els.source, "Choose the folder with your video clips")) startScan();
  });
  els.pickOutput.addEventListener("click", () => pick(els.output, "Choose where to save merged videos"));
  els.output.addEventListener("input", () => state && renderActionBar());
  els.source.addEventListener("keydown", (e) => { if (e.key === "Enter") startScan(); });
  els.recents.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-path]");
    if (b) { els.source.value = b.dataset.path; startScan(); }
  });
  els.chips.addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (!chip) return;
    const ext = chip.dataset.ext;
    if (extensions.has(ext)) { if (extensions.size > 1) extensions.delete(ext); } else extensions.add(ext);
    renderChips();
  });
  document.querySelectorAll("[data-encoder]").forEach((b) => b.addEventListener("click", () => setEncoder(b.dataset.encoder)));
  els.crf.addEventListener("input", () => { els.crfOut.textContent = `CRF ${els.crf.value}`; });
  els.scan.addEventListener("click", startScan);
  els.combine.addEventListener("change", () => { if (state && state.groups.length) startScan(); });

  function startScan() {
    const directory = els.source.value.trim();
    if (!directory) { toast("Choose a source folder first."); els.source.focus(); return; }
    const minutes = Number(els.gap.value);
    act("/api/scan", {
      directory,
      output: els.output.value.trim(),
      extensions: [...extensions],
      proximity: Number.isFinite(minutes) ? Math.round(minutes * 60) : 3600,
      combine_mixed: els.combine.checked,
    }).then(() => poll());
  }

  els.merge.addEventListener("click", async () => {
    const sel = selection();
    if (sel.overwrite && !confirm(`${plural(sel.overwrite, "existing file")} in the output folder will be replaced. Continue?`)) return;
    if (state.disk && sel.needs > state.disk.free &&
        !confirm(`This may need about ${fmtBytes(sel.needs)} but only ${fmtBytes(state.disk.free)} is free. Continue anyway?`)) return;
    await act("/api/merge", mergeOptions());
    poll();
  });
  els.cancel.addEventListener("click", () => act("/api/cancel", {}));

  els.toggleLog.addEventListener("click", () => {
    els.logDrawer.hidden = !els.logDrawer.hidden;
    if (!els.logDrawer.hidden && state) { renderLog(); els.log.scrollTop = els.log.scrollHeight; }
  });
  els.closeLog.addEventListener("click", () => { els.logDrawer.hidden = true; });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") els.logDrawer.hidden = true; });

  // Thumbnails fade in once decoded (load doesn't bubble, so capture it).
  document.addEventListener("load", (e) => {
    if (e.target.tagName !== "IMG") return;
    e.target.classList.add("loaded");
    loadedThumbs.add(e.target.getAttribute("src"));
  }, true);

  els.content.addEventListener("change", async (e) => {
    const t = e.target;
    const gid = Number(t.dataset.group);
    if (t.dataset.action === "toggle-group") {
      await act("/api/group", { id: gid, enabled: t.checked });
    } else if (t.dataset.action === "target") {
      let value = t.value;
      if (value === "custom") {
        const g = state.groups.find((x) => x.id === gid);
        value = (prompt("Output size as WIDTHxHEIGHT (even numbers), e.g. 2560x1440", g.target ? `${g.target[0]}x${g.target[1]}` : "") || "").trim();
        if (!value) { renderedSig = ""; renderContent(); return; }
      }
      const res = await act("/api/group", { id: gid, target: value });
      if (!res) { renderedSig = ""; renderContent(); }
    }
  });

  document.addEventListener("click", async (e) => {
    const t = e.target.closest("[data-action]");
    if (!t || t.tagName === "SELECT" || t.tagName === "INPUT") return;
    const gid = Number(t.dataset.group);
    switch (t.dataset.action) {
      case "expand":
        expanded.has(gid) ? expanded.delete(gid) : expanded.add(gid);
        renderContent();
        break;
      case "expand-all":
        expanded = expanded.size ? new Set() : new Set(state.groups.map((g) => g.id));
        renderContent();
        break;
      case "toggle-clip": {
        const g = state.groups.find((x) => x.id === gid);
        const c = g && g.clips.find((x) => x.id === Number(t.dataset.clip));
        if (c) await act("/api/group", { id: gid, clip: c.id, included: !c.included });
        break;
      }
      case "target-all": {
        const g = state.groups.find((x) => x.id === gid);
        if (g && g.target) {
          await act("/api/group", { id: gid, target: `${g.target[0]}x${g.target[1]}`, all: true });
          toast(`All re-encoded sessions will be ${g.target[0]}×${g.target[1]}.`);
        }
        break;
      }
      case "cancel": await act("/api/cancel", {}); break;
      case "reveal": await act("/api/reveal", { path: t.dataset.path }); break;
      case "open": await act("/api/reveal", { path: t.dataset.path, open: true }); break;
      case "reveal-dir": if (state.job) await act("/api/reveal", { path: state.job.output_dir }); break;
    }
  });

  window.addEventListener("beforeunload", (e) => {
    if (state && state.phase === "running") { e.preventDefault(); e.returnValue = ""; }
  });

  poll();
})();
