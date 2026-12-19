"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const STORE = "tm95.label.v1";
const MM_PX = 8;            // on-screen scale of the tape preview (CSS px per mm = 1 px per dot)
const LIST_STORE = "rtlabel.list.v1";
const which = (c, t) => (t.labels > 1 && c.n != null
  ? ` (after ${t.designs > 1 ? "label" : "copy"} ${t.designs > 1 ? c.n : c.copy})` : "");
const CUT_TEXT = {
  end: (c, t) => (t.margin === "chain" ? 'When the printer shows "Feed OK?", press Enter, then push the cutter lever.'
    : `After the printer feeds the tape, push the cutter lever${which(c, t).replace("after ", "")}.`),
  pause: (c, t) => `After the feed, the printer stops and asks you to cut: push the cutter lever, then press Enter on the printer${which(c, t).replace("after ", "before ")}.`,
  mark: (c, t) => `Trim the feed tape off at the printed dots with scissors${which(c, t).replace("after ", "")}.`,
  trim: (c) => (c.n != null ? `Cut between labels ${c.n} and ${c.n + 1} with scissors.`
    : "Trim the feed tape off the start of the strip with scissors (no mark is printed)."),
  guide: () => "Optional: cut between labels with scissors to separate them.",
};
let fonts = [];
let connected = false;
let previewTimer = null;
let logSince = 0;
let lastText = null;        // textarea that symbol buttons insert into
let items = [];             // rendered labels from the last preview (one, or one per list entry)
const DEFAULT_LIST = "LVG/KIT/DCK {light}\nLVG {duplex}\nKIT WEST {duplex}\nKIT NORTH {duplex}";
const CUT_STORE = "rtlabel.cutting";
const STORES = [STORE, LIST_STORE, CUT_STORE, "rtlabel.margin"];
let jobTimer = null;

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
  let ta = lastText && document.body.contains(lastText) && !lastText.disabled ? lastText
    : (isList() ? $("#list_text") : $("#elements textarea"));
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

function isList() { return $("input[name=mode]:checked").value === "list"; }

function listRequest() {
  if (!isList()) return null;
  return { text: $("#list_text").value, lines: Number($("#list_lines").value), split: $("#list_split").value,
    same_length: $("#list_same").checked, join: $("#list_join").checked };
}

function saveList() {
  try {
    localStorage.setItem(LIST_STORE, JSON.stringify({ mode: isList() ? "list" : "single", ...listRequest() ?? {
      text: $("#list_text").value, lines: Number($("#list_lines").value), split: $("#list_split").value,
      same_length: $("#list_same").checked, join: $("#list_join").checked } }));
  } catch (_) { /* storage may be unavailable */ }
}

function loadList() {
  let v = null;
  try { v = JSON.parse(localStorage.getItem(LIST_STORE) || "null"); } catch (_) { v = null; }
  if (!v) return;
  if (v.text !== undefined) $("#list_text").value = v.text;
  if (v.lines) $("#list_lines").value = v.lines;
  if (v.split) $("#list_split").value = v.split;
  $("#list_same").checked = v.same_length !== false;
  $("#list_join").checked = !!v.join;
  $(`input[name=mode][value=${v.mode === "list" ? "list" : "single"}]`).checked = true;
}

/* In list mode the first text box is the template: its text is replaced by each entry. */
function syncMode() {
  const list = isList();
  $("#list-panel").hidden = !list;
  $("#list-lines-row").hidden = $("#list_split").value !== "lines";
  $("#copies-label").textContent = list ? "Copies of each" : "Copies";
  $$("#elements > li").forEach((li) => {
    li.classList.remove("templated");
    $(".tpl-note", li)?.remove();
    const ta = $("textarea", li);
    if (ta) ta.disabled = false;
  });
  const first = $("#elements > li[data-type=text]");
  if (list && first) {
    first.classList.add("templated");
    $("textarea", first).disabled = true;
    const note = document.createElement("p");
    note.className = "tpl-note hint";
    note.textContent = "Style for every label in the list. The text comes from the list above.";
    $(".el-head", first).after(note);
  }
}

async function preview() {
  syncMode();
  const spec = labelSpec();
  try { localStorage.setItem(STORE, JSON.stringify(spec)); } catch (_) { /* storage may be unavailable */ }
  saveList();
  try {
    const cutting = $("#cutting").checked;
    const r = await api("/api/preview", {
      label: spec, list: listRequest(), copies: Number($("#copies").value) || 1, margin: $("#margin").value,
      cutting, cut_chain: $("#cut_chain").checked,
    });
    items = r.items;
    renderStrip(r.tape, spec.tape_mm);
    showRaster(r);
    $("#warnings").textContent = r.warnings.join(" ");
    const n = r.tape.labels;
    if (!jobTimer) $("#btn-print").textContent = n === 1 ? "Print label" : `Print ${n} labels`;
    if (r.is_list) {
      const d = r.tape.designs;
      $("#list-count").textContent = `${d} ${d === 1 ? "label" : "labels"}` +
        (r.tape.copies > 1 ? `, ${r.tape.copies} copies of each (${n} in all)` : "") +
        `, ${items[0].length_mm.toFixed(0)} mm long${$("#list_same").checked || d === 1 ? "" : " (first)"}.`;
    }
    if (r.model) $("#len-hint").textContent = `${r.model.min_length_mm}–${r.model.max_length_mm} mm`;
  } catch (e) {
    $("#warnings").textContent = e.message;
    if (isList()) $("#list-count").textContent = "";
  }
}

function printableMm(tapeMm) { return { 12: 10, 9: 7.5, 6: 5, 3.5: 2 }[tapeMm] ?? tapeMm; }

/* The bitmap at a whole-number zoom, so every printer dot is the same size on screen. */
function showRaster(r) {
  const img = $("#raster");
  img.src = "data:image/png;base64," + r.raster;
  const [w, h] = r.raster_size;
  const zoom = Math.max(1, Math.floor(256 / h));
  img.style.width = h * zoom > 256 ? "" : `${w * zoom}px`;
  img.style.height = h * zoom > 256 ? "" : `${h * zoom}px`;
  $("#raster-cap").textContent = `Bitmap sent to the printer${items.length > 1 ? " (label 1)" : ""}: ${w} × ${h} dots`;
}

function renderStrip(t, tapeMm) {
  const strip = $("#strip");
  const avail = Math.max(320, strip.parentElement.clientWidth - 8);
  const px = Math.max(2.5, Math.min(8, avail / t.total_mm));
  strip.innerHTML = "";
  const h = `${tapeMm * px}px`;
  t.segments.forEach((seg) => {
    const d = document.createElement("div");
    d.className = `seg seg-${seg.kind}`;
    d.style.width = `${seg.mm * px}px`;
    d.style.height = h;
    if (seg.kind === "label") {
      const it = items[seg.item ?? 0] || items[0];
      const img = document.createElement("img");
      img.src = "data:image/png;base64," + it.printed; img.alt = "";
      d.appendChild(img);
      const n = document.createElement("span");
      n.className = "seg-copy";
      n.textContent = t.designs > 1 ? `${seg.n}` : t.copies > 1 ? `Copy ${seg.copy}` : `${seg.mm.toFixed(0)} mm`;
      d.appendChild(n);
      if (t.designs > 1) {
        d.dataset.item = seg.item;
        d.title = `Label ${seg.n}: ${(it.text || "").replace(/\n/g, " / ")}`;
      }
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
  const labels = t.labels === 1 ? "1 label" : `${t.labels} labels`;
  const pieces = (t.margin === "chain" && !t.cut_chain) ? ", joined as one strip"
    : t.joined ? ", printed as one strip" : "";
  $("#strip-summary").textContent =
    `${labels}${pieces}: ${t.total_mm.toFixed(0)} mm of tape, ${t.waste_mm.toFixed(0)} mm of it thrown away, ` +
    `${t.cut_count} ${t.cut_count === 1 ? "cut" : "cuts"}. ` +
    (t.confirmed ? "Matches a test print on a TH110." : "Predicted from the TH110 manual.");
  $("#strip-warn").textContent = t.warnings.join(" ");
  $("#strip-tip").hidden = !(t.designs > 1 && !t.joined && (t.margin === "medium" || t.margin === "narrow"));
  $("#cut-chain-row").hidden = t.margin !== "chain";
}

/* ---------- printer ---------- */

function setConnected(state) {
  connected = !!(state && state.connected);
  $("#btn-print").disabled = !connected || !!jobTimer;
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

/* ---------- printing ---------- */

/* The "Cut after each label" box is a preference (on by default, so the printer stops for the
   lever instead of printing its dotted cut mark). On connect, set the printer to match. */
async function applyCuttingPreference(state) {
  const want = $("#cutting").checked;
  const have = state?.info?.cutting;
  if (have == null || !!have === want) { setConnected(state); return; }
  try {
    const r = await api("/api/cutting", { enabled: want });
    setConnected({ ...state, info: { ...state.info, cutting: r.cutting ?? want } });
    message(want ? "Turned on cutting on the printer, so it stops for the cutter lever instead of printing a cut mark."
      : "Turned off cutting on the printer.");
  } catch (e) {
    setConnected(state);
    message(`Could not change the printer's cutting setting: ${e.message}`, true);
  }
}

async function startPrint() {
  const btn = $("#btn-print");
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Printing…";
  $("#btn-stop").hidden = false;
  $("#btn-stop").disabled = false;
  message("");
  jobTimer = setInterval(pollJob, 700);
  try {
    const { result, warnings } = await api("/api/print", {
      label: labelSpec(), list: listRequest(), copies: Number($("#copies").value) || 1,
      density: $("#density").value || null,
    });
    const word = (n) => `${n} ${n === 1 ? "label" : "labels"}`;
    message((result.stopped ? `Stopped after ${result.labels} of ${word(result.total)}.`
      : `Printed ${word(result.labels)} (${result.bytes} bytes sent).`) +
      (warnings.length ? " " + warnings.join(" ") : ""));
    refreshState();
  } catch (e) { message(`Print failed: ${e.message}`, true); }
  finally {
    clearInterval(jobTimer); jobTimer = null;
    $("#btn-stop").hidden = true;
    btn.textContent = label;
    btn.disabled = !connected;
  }
}

async function pollJob() {
  try {
    const { job } = await api("/api/job");
    if (!job.running || $("#btn-stop").disabled) return;
    if (job.waiting) {
      message(job.current
        ? `Label ${job.current} of ${job.total} is done. Push the cutter lever, then press Enter on the printer.`
        : "The printer is busy. If it is asking you to cut, push the cutter lever, then press Enter on it.");
    } else if (job.current) {
      const text = job.text ? `: ${job.text.replace(/\n/g, " / ")}` : "";
      message(`Printing label ${job.current} of ${job.total}${text}.`);
    }
  } catch (_) { /* ignore */ }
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
  if (!$("#elements").children.length) {
    addElement("text", { text: "LVG/KIT/DCK {light}\nLVG {duplex}", font: "labelmaker", size: 32 });
  }
  loadList();
  if (!$("#list_text").value) $("#list_text").value = DEFAULT_LIST;
  try { const c = localStorage.getItem(CUT_STORE); if (c !== null) $("#cutting").checked = c === "1"; } catch (_) { /* */ }
  syncMode();

  document.addEventListener("input", (e) => { if (e.target.closest(".editor")) schedulePreview(); });
  document.addEventListener("focusin", (e) => { if (e.target.matches("#elements textarea, #list_text")) lastText = e.target; });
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
        message("");
        await applyCuttingPreference(state);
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
      const printers = devices.filter((d) => d.likely_printer);
      const others = devices.filter((d) => !d.likely_printer);
      const item = (d) => {
        const li = document.createElement("li");
        const b = document.createElement("button");
        b.type = "button";
        if (d.likely_printer) b.classList.add("likely");
        b.innerHTML = `<span></span><small></small>`;
        b.firstChild.textContent = d.name || "Unnamed device";
        b.lastChild.textContent = `${d.transport === "ble" ? "LE" : "classic"}${d.paired ? ", paired" : ""} ${d.address}`;
        b.onclick = () => {
          $("#transport").value = d.transport; $("#address").value = d.address; syncTransport();
        };
        li.appendChild(b);
        return li;
      };
      if (devices.length && !printers.length) {
        ul.innerHTML = "<li><small>No label printers found. Turn the printer on, then search again.</small></li>";
      }
      printers.forEach((d) => ul.appendChild(item(d)));
      if (others.length) {
        const li = document.createElement("li");
        const det = document.createElement("details");
        det.className = "more-devices";
        const sum = document.createElement("summary");
        sum.textContent = `${others.length} other ${others.length === 1 ? "device" : "devices"}`;
        const inner = document.createElement("ul");
        inner.className = "devices";
        others.forEach((d) => inner.appendChild(item(d)));
        det.append(sum, inner);
        li.appendChild(det);
        ul.appendChild(li);
      }
    } catch (e) { message(e.message, true); }
  });

  $("#btn-print").onclick = startPrint;
  $("#btn-stop").onclick = async () => {
    $("#btn-stop").disabled = true;
    try { await api("/api/print/stop", {}); message("Stopping after the label that is printing now…"); }
    catch (e) { message(e.message, true); }
  };
  $$("input[name=mode]").forEach((r) => r.addEventListener("change", syncMode));
  $("#list_split").addEventListener("change", syncMode);
  $("#btn-reset").onclick = () => {
    if (!confirm("Clear everything this page has saved (label, list, settings) and start over with the defaults?")) return;
    STORES.forEach((k) => { try { localStorage.removeItem(k); } catch (_) { /* */ } });
    location.reload();
  };
  $("#cutting").onchange = async (ev) => {
    const box = ev.target;
    try { localStorage.setItem(CUT_STORE, box.checked ? "1" : "0"); } catch (_) { /* */ }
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
