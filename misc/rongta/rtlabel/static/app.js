"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const STORE = "tm95.label.v1";
const MM_PX = 8; 
const CUT_TEXT = {
  end: (c, t) => (t.margin === "chain" ? 'When the printer shows "Feed OK?", press Enter, then push the cutter lever.'
    : `After the printer feeds the tape, push the cutter lever${t.copies > 1 ? ` (copy ${c.copy})` : ""}.`),
  pause: () => "The printer stops and asks you to cut: push the cutter lever, then press Enter on the printer.",
  mark: (c, t) => `Trim the feed tape off at the printed dots with scissors${t.copies > 1 ? ` (copy ${c.copy})` : ""}.`,
  trim: () => "Trim the feed tape off the start of the strip with scissors (no mark is printed).",
  guide: () => "Optional: cut between labels with scissors to separate them.",
};
           // on-screen scale of the tape preview (CSS px per mm)
let fonts = [];
let connected = false;
let previewTimer = null;
let logSince = 0;
let lastText = null;        // textarea that symbol buttons insert into

async function api(path, data) {
  const opt = data === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
  };
  const res = await fetch(path, opt);
  const json = await res.json().catch(() => ({ ok: false, error: `HTTP ${res.status}` }));
  if (!json.ok) throw new Error(json.error || "Request failed");
  return json;
}

/* ---------- label model ---------- */

function readElement(li) {
  const el = { type: li.dataset.type };
  $$("[data-k]", li).forEach((inp) => {
    const k = inp.dataset.k;
    if (inp.type === "checkbox") el[k] = inp.checked;
    else if (inp.type === "number" || inp.type === "range") { if (inp.value !== "") el[k] = Number(inp.value); }
    else el[k] = inp.value;
  });
  if (li.dataset.src) el.src = li.dataset.src;
  return el;
}

function labelSpec() {
  const num = (id) => ($("#" + id).value === "" ? 0 : Number($("#" + id).value));
  return {
    tape_mm: Number($("#tape_mm").value),
    length_mm: num("length_mm"),
    halign: $("#halign").value,
    gap_mm: num("gap_mm"),
    padding_mm: num("padding_mm"),
    border: $("#border").checked,
    invert: $("#invert").checked,
    dither: $("#dither").value,
    threshold: Number($("#threshold").value),
    rotate: Number($("#rotate").value),
    mirror: $("#mirror").checked,
    elements: $$("#elements > li").map(readElement),
  };
}

function fillFonts(select, value) {
  select.innerHTML = "";
  fonts.forEach((f) => {
    if (!f.available) return;
    const o = document.createElement("option");
    o.value = f.id; o.textContent = f.label;
    select.appendChild(o);
  });
  select.value = value || "labelmaker";
}

function addElement(type, values = {}) {
  const li = $("#tpl-" + type).content.firstElementChild.cloneNode(true);
  $$(".font-select", li).forEach((s) => fillFonts(s, values.font));
  $$("[data-k]", li).forEach((inp) => {
    const v = values[inp.dataset.k];
    if (v === undefined) return;
    if (inp.type === "checkbox") inp.checked = !!v; else inp.value = v;
  });
  if (values.src) li.dataset.src = values.src;
  const tools = $(".el-tools", li);
  const name = $(".el-name", li).textContent;
  [["Up", -1], ["Down", 1]].forEach(([label, dir]) => {
    const b = document.createElement("button");
    b.type = "button"; b.textContent = label; b.setAttribute("aria-label", `Move ${name} ${label.toLowerCase()}`);
    b.onclick = () => {
      const sib = dir < 0 ? li.previousElementSibling : li.nextElementSibling;
      if (sib) dir < 0 ? sib.before(li) : sib.after(li);
      schedulePreview();
    };
    tools.appendChild(b);
  });
  const rm = document.createElement("button");
  rm.type = "button"; rm.textContent = "Remove"; rm.setAttribute("aria-label", `Remove ${name}`);
  rm.onclick = () => { li.remove(); schedulePreview(); };
  tools.appendChild(rm);
  const file = $(".file", li);
  if (file) file.onchange = () => {
    const f = file.files[0];
    if (!f) return;
    const r = new FileReader();
    r.onload = () => { li.dataset.src = r.result; schedulePreview(); };
    r.readAsDataURL(f);
  };
  $("#elements").appendChild(li);
  return li;
}

/* ---------- symbols ---------- */

function insertAtCursor(text) {
  let ta = lastText && document.body.contains(lastText) ? lastText : $("#elements textarea");
  if (!ta) { addElement("text", { text: "" }); ta = $("#elements textarea"); }
  const start = ta.selectionStart ?? ta.value.length;
  const end = ta.selectionEnd ?? ta.value.length;
  ta.value = ta.value.slice(0, start) + text + ta.value.slice(end);
  ta.focus();
  ta.selectionStart = ta.selectionEnd = start + text.length;
  lastText = ta;
  schedulePreview();
}

async function loadSymbols() {
  let cat;
  try { cat = await api("/api/symbols"); } catch (_) { $("#symbols").hidden = true; return; }
  const host = $("#symbol-groups");
  host.innerHTML = "";
  const groups = {};
  cat.symbols.forEach((s) => (groups[s.group] = groups[s.group] || []).push(s));
  groups.Characters = cat.characters.map((c) => ({ char: c.char, label: c.label }));
  Object.entries(groups).forEach(([name, items]) => {
    const g = document.createElement("div");
    g.className = "sym-group";
    const h = document.createElement("h3"); h.textContent = name;
    const row = document.createElement("div"); row.className = "sym-row";
    items.forEach((it) => {
      const b = document.createElement("button");
      b.type = "button";
      b.title = it.label + (it.token ? ` ${it.token}` : "");
      b.setAttribute("aria-label", `Insert ${it.label}`);
      if (it.svg) b.innerHTML = it.svg; else { b.textContent = it.char; b.classList.add("char"); }
      // keep focus (and the cursor position) in the textarea
      b.addEventListener("mousedown", (ev) => ev.preventDefault());
      b.onclick = () => insertAtCursor(it.token || it.char);
      row.appendChild(b);
    });
    g.append(h, row);
    host.appendChild(g);
  });
}

/* ---------- preview ---------- */

function schedulePreview() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(preview, 180);
}

async function preview() {
  const spec = labelSpec();
  try { localStorage.setItem(STORE, JSON.stringify(spec)); } catch (_) { /* storage may be unavailable */ }
  try {
    const cutting = $("#cutting").checked;
    const r = await api("/api/preview", {
      label: spec, copies: Number($("#copies").value) || 1, margin: $("#margin").value,
      cutting, cut_chain: $("#cut_chain").checked,
    });
    const tape = $("#tape");
    tape.style.width = `${r.length_mm * MM_PX}px`;
    tape.style.height = `${spec.tape_mm * MM_PX}px`;
    $("#design").src = "data:image/png;base64," + r.design;
    const band = $("#band");
    const scale = (spec.tape_mm * MM_PX) / r.tape_px;
    band.style.top = `${r.band[0] * scale}px`;
    band.style.height = `${(r.band[1] - r.band[0]) * scale}px`;
    $("#raster").src = "data:image/png;base64," + r.raster;
    $("#raster-cap").textContent = `Bitmap sent to the printer: ${r.raster_size[0]} × ${r.raster_size[1]} dots`;
    $("#tape-meta").textContent =
      `${spec.tape_mm} mm tape, ${r.length_mm.toFixed(1)} mm long, printable band ${r.printable_mm} mm`;
    $("#warnings").textContent = r.warnings.join(" ");
    renderStrip(r.tape, "data:image/png;base64," + r.design, spec.tape_mm);
    if (r.model) $("#len-hint").textContent = `${r.model.min_length_mm}–${r.model.max_length_mm} mm`;
  } catch (e) {
    $("#warnings").textContent = e.message;
  }
}

function renderStrip(t, designSrc, tapeMm) {
  const strip = $("#strip");
  const avail = Math.max(320, strip.parentElement.clientWidth - 8);
  const px = Math.max(2.5, Math.min(6, avail / t.total_mm));
  strip.innerHTML = "";
  const h = `${tapeMm * px}px`;
  t.segments.forEach((seg) => {
    const d = document.createElement("div");
    d.className = `seg seg-${seg.kind}`;
    d.style.width = `${seg.mm * px}px`;
    d.style.height = h;
    if (seg.kind === "label") {
      const img = document.createElement("img");
      img.src = designSrc; img.alt = "";
      d.appendChild(img);
      const n = document.createElement("span");
      n.className = "seg-copy"; n.textContent = t.copies > 1 ? `Copy ${seg.copy}` : `${seg.mm.toFixed(0)} mm`;
      d.appendChild(n);
    } else {
      const cap = document.createElement("span");
      cap.className = "seg-cap";
      cap.textContent = seg.kind === "waste" ? `${seg.mm} mm feed` : `${seg.mm} mm margin`;
      d.appendChild(cap);
    }
    if (seg.mark) { const m = document.createElement("span"); m.className = "mark"; d.appendChild(m); }
    strip.appendChild(d);
  });
  const steps = $("#strip-steps");
  steps.innerHTML = "";
  t.cuts.forEach((c, i) => {
    const line = document.createElement("div");
    line.className = `cut ${c.how}`;
    line.style.left = `${c.at_mm * px - (c.at_mm >= t.total_mm ? 2 : 1)}px`;
    line.title = c.note;
    const n = document.createElement("span"); n.className = "cut-n"; n.textContent = i + 1;
    line.appendChild(n);
    strip.appendChild(line);
    const li = document.createElement("li");
    li.textContent = CUT_TEXT[c.how](c, t);
    steps.appendChild(li);
  });
  const labels = t.copies === 1 ? "1 label" : `${t.copies} labels`;
  const pieces = t.margin === "chain" && !t.cut_chain ? ", joined as one strip" : "";
  $("#strip-summary").textContent =
    `${labels}${pieces}: ${t.total_mm.toFixed(0)} mm of tape, ${t.waste_mm.toFixed(0)} mm of it thrown away, ` +
    `${t.cut_count} ${t.cut_count === 1 ? "cut" : "cuts"}. ` +
    (t.confirmed ? "Matches a test print on a TH110." : "Predicted from the TH110 manual.");
  $("#strip-warn").textContent = t.warnings.join(" ");
  $("#cut-chain-row").hidden = t.margin !== "chain";
}

/* ---------- printer ---------- */

function setConnected(state) {
  connected = !!(state && state.connected);
  $("#btn-print").disabled = !connected;
  $("#btn-feed").disabled = !connected;
  $("#btn-refresh").disabled = !connected;
  const cut = $("#cutting");
  const known = connected && state.info?.cutting != null;
  if (known && cut.checked !== !!state.info.cutting) { cut.checked = !!state.info.cutting; schedulePreview(); }
  $("#cut-hint").hidden = known;
  $("#btn-disconnect").hidden = !connected;
  $("#btn-connect").textContent = connected ? "Reconnect" : "Connect";
  const sum = $("#conn-summary");
  sum.classList.toggle("on", connected);
  if (!connected) {
    sum.textContent = "Not connected";
    $("#facts").hidden = true;
    $("#flags").innerHTML = "";
    return;
  }
  const info = state.info || {};
  const dev = info.device || {};
  const model = info.model || {};
  const bat = info.battery || {};
  const profile = state.model || {};
  sum.textContent = `Connected to ${dev.DevName || model.devProdType || profile.name || "printer"}`;
  const facts = [
    ["Model", typeof model.devProdType === "string" ? model.devProdType : profile.id],
    ["Name", dev.DevName], ["Serial", info.sn || dev.SN],
    ["Firmware", dev.Firmware], ["Head", `${state.head_dots} dots`],
    ["Battery", bat.batteryPercent !== undefined ? `${bat.batteryPercent}%`
      : (Object.keys(bat).length ? `raw ${Object.values(bat).join(" / ")}` : undefined)],
    ["Max frame", `${state.max_frame} bytes`],
    ["Auth", state.authenticated === null ? "no reply" : state.authenticated ? "accepted" : "rejected"],
  ].filter(([, v]) => v !== undefined && v !== "");
  const dl = $("#facts");
  dl.innerHTML = "";
  facts.forEach(([k, v]) => {
    const dt = document.createElement("dt"); dt.textContent = k;
    const dd = document.createElement("dd"); dd.textContent = v;
    dl.append(dt, dd);
  });
  dl.hidden = false;
  const flags = $("#flags");
  flags.innerHTML = "";
  const list = state.status && state.status.length ? state.status : ["ready"];
  list.forEach((s) => {
    const li = document.createElement("li");
    li.textContent = s.replace(/_/g, " ");
    li.className = s === "ready" || s === "printing" ? "fine" : "";
    flags.appendChild(li);
  });
}

async function refreshState() {
  try {
    const { state } = await api("/api/state");
    setConnected(state);
    const t = state.last_target;
    if (t && t.address && !$("#address").value) {
      $("#transport").value = t.transport; $("#address").value = t.address; $("#channel").value = t.channel;
      if (t.model) $("#model").value = t.model;
      syncTransport();
    }
  } catch (_) { /* server restarting */ }
}

function syncTransport() {
  const t = $("#transport").value;
  $("#channel-row").hidden = t !== "rfcomm";
  $("#address").placeholder = { rfcomm: "AA:BB:CC:DD:EE:FF", ble: "AA:BB:CC:DD:EE:FF or UUID",
    serial: "/dev/rfcomm0, COM5…", tcp: "127.0.0.1:9100" }[t];
}

function message(text, isError = false) {
  const m = $("#print-msg");
  m.textContent = text;
  m.classList.toggle("err", isError);
}

async function busy(button, label, fn) {
  const old = button.textContent;
  button.disabled = true; button.textContent = label;
  try { return await fn(); }
  finally {
    if (button.textContent === label) button.textContent = old;   // fn may have relabelled it
    button.disabled = false;
    if (button.id === "btn-connect") button.textContent = connected ? "Reconnect" : "Connect";
  }
}

/* ---------- log ---------- */

async function pollLog() {
  if (!$("#log-details").open) return;
  try {
    const { log } = await api("/api/log?since=" + logSince);
    const body = $("#log-body");
    log.forEach((e) => {
      logSince = Math.max(logSince, e.t);
      const tr = document.createElement("tr");
      tr.className = e.dir;
      const data = e.json ? JSON.stringify(e.json) : (e.hex || "");
      [new Date(e.t * 1000).toLocaleTimeString(), e.dir, e.cmd, e.status + (e.crc_ok ? "" : " bad CRC"),
        e.len > 256 && !e.json ? `${e.len} bytes: ${data}…` : data].forEach((v) => {
        const td = document.createElement("td"); td.textContent = v; tr.appendChild(td);
      });
      body.prepend(tr);
    });
    while (body.children.length > 400) body.lastChild.remove();
  } catch (_) { /* ignore */ }
}

/* ---------- wiring ---------- */

async function init() {
  try { fonts = (await api("/api/fonts")).fonts; } catch (_) { fonts = [{ id: "sans", label: "Sans", available: true }]; }
  let saved = null;
  try { saved = JSON.parse(localStorage.getItem(STORE) || "null"); } catch (_) { saved = null; }
  if (saved) {
    ["tape_mm", "halign", "dither", "rotate"].forEach((k) => { if (saved[k] !== undefined) $("#" + k).value = saved[k]; });
    ["length_mm", "gap_mm", "padding_mm", "threshold"].forEach((k) => { if (saved[k]) $("#" + k).value = saved[k]; });
    ["border", "invert", "mirror"].forEach((k) => { $("#" + k).checked = !!saved[k]; });
    (saved.elements || []).forEach((e) => addElement(e.type, e));
  }
  if (!$("#elements").children.length) addElement("text", { text: "LVG/KIT/DCK LTS\nLVG RM RCT" });

  document.addEventListener("input", (e) => { if (e.target.closest(".editor")) schedulePreview(); });
  document.addEventListener("focusin", (e) => { if (e.target.matches("#elements textarea")) lastText = e.target; });
  loadSymbols();
  document.addEventListener("change", (e) => { if (e.target.closest(".editor")) schedulePreview(); });
  $$("[data-add]").forEach((b) => b.onclick = () => {
    const li = addElement(b.dataset.add);
    const first = $("textarea, input:not([type=checkbox])", li);
    if (first) first.focus();
    schedulePreview();
  });

  $("#transport").onchange = syncTransport;
  syncTransport();

  $("#connect-form").onsubmit = (ev) => {
    ev.preventDefault();
    busy($("#btn-connect"), "Connecting…", async () => {
      try {
        const { state } = await api("/api/connect", {
          transport: $("#transport").value, address: $("#address").value, channel: Number($("#channel").value),
          model: $("#model").value,
        });
        setConnected(state);
        message("");
        schedulePreview();
      } catch (e) { message(`Could not connect: ${e.message}`, true); setConnected(null); }
    });
  };
  $("#btn-disconnect").onclick = async () => { await api("/api/disconnect", {}); setConnected(null); };
  $("#btn-scan").onclick = () => busy($("#btn-scan"), "Searching…", async () => {
    const ul = $("#devices");
    ul.innerHTML = "";
    try {
      const { devices } = await api("/api/scan", { timeout: 6 });
      if (!devices.length) {
        ul.innerHTML = "<li><small>No devices found. Turn the printer on, pair it in your system Bluetooth settings, then search again.</small></li>";
      }
      devices.forEach((d) => {
        const li = document.createElement("li");
        const b = document.createElement("button");
        b.type = "button";
        if (d.likely_printer) b.classList.add("likely");
        b.innerHTML = `<span></span><small></small>`;
        b.firstChild.textContent = d.name || "Unnamed device";
        b.lastChild.textContent = `${d.transport === "ble" ? "LE" : "classic"} ${d.address}`;
        b.onclick = () => {
          $("#transport").value = d.transport; $("#address").value = d.address; syncTransport();
        };
        li.appendChild(b); ul.appendChild(li);
      });
    } catch (e) { message(e.message, true); }
  });

  $("#btn-print").onclick = () => busy($("#btn-print"), "Printing…", async () => {
    message("");
    try {
      const copies = Number($("#copies").value) || 1;
      const { result, warnings } = await api("/api/print", {
        label: labelSpec(), copies, density: $("#density").value || null,
      });
      message(`Printed ${copies} ${copies === 1 ? "label" : "labels"} (${result.bytes} bytes sent).` +
        (warnings.length ? " " + warnings.join(" ") : ""));
      refreshState();
    } catch (e) { message(`Print failed: ${e.message}`, true); }
  });
  $("#cutting").onchange = async (ev) => {
    const box = ev.target;
    schedulePreview();
    if (!connected) return;            // preview only
    box.disabled = true;
    try {
      const r = await api("/api/cutting", { enabled: box.checked });
      box.checked = r.cutting ?? box.checked;
      message(box.checked ? "Cutting turned on." : "Cutting turned off.");
    } catch (e) { box.checked = !box.checked; message(e.message, true); }
    finally { box.disabled = false; schedulePreview(); }
  };
  ["#copies", "#margin", "#cut_chain"].forEach((id) => {
    $(id).addEventListener("input", schedulePreview);
    $(id).addEventListener("change", () => {
      if (id === "#margin") { try { localStorage.setItem("rtlabel.margin", $("#margin").value); } catch (_) { /* */ } }
      schedulePreview();
    });
  });
  try { const m = localStorage.getItem("rtlabel.margin"); if (m) $("#margin").value = m; } catch (_) { /* */ }
  window.addEventListener("resize", schedulePreview);
  $("#btn-feed").onclick = () => api("/api/feed", { mm: 10 }).catch((e) => message(e.message, true));
  $("#btn-refresh").onclick = () => busy($("#btn-refresh"), "Refreshing…", async () => {
    try { setConnected((await api("/api/refresh", {})).state); } catch (e) { message(e.message, true); }
  });

  $("#raw-form").onsubmit = async (ev) => {
    ev.preventDefault();
    try {
      await api("/api/raw", { group: $("#raw-group").value, sub: $("#raw-sub").value, hex: $("#raw-hex").value });
    } catch (e) { message(e.message, true); }
    pollLog();
  };
  $("#log-details").addEventListener("toggle", pollLog);

  await refreshState();
  preview();
  setInterval(refreshState, 5000);
  setInterval(pollLog, 1500);
}

init();
