import { api } from "./api.js";
import { I18N } from "./i18n.js";
import { renderGraph, renderTimeline } from "./graph.js";
import { createMap } from "./maplab.js";

const state = {
  locale: "he",
  caseId: null,
  cases: [],
  settings: {},
  groups: [],
  presets: [],
  tor: {},
  indications: [],
  evidence: [],
  contradictions: [],
  selected: new Set(),
  workspace: "collection",
  lab: "map",
  mode: "pan",
  measure: [],
  map: null,
  runId: null,
  preset: "",
  suggested: null,
  pin: null,
};

const $ = (id) => document.getElementById(id);

function t(key) {
  return (I18N[state.locale] && I18N[state.locale][key]) || I18N.en[key] || key;
}

function toast(message) {
  const node = $("toast");
  node.textContent = message;
  node.classList.remove("hidden");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => node.classList.add("hidden"), 4200);
}

function applyLocale() {
  document.documentElement.lang = state.locale;
  document.documentElement.dir = state.locale === "he" ? "rtl" : "ltr";
  document.querySelectorAll("[data-i18n]").forEach((node) => {
    node.textContent = t(node.getAttribute("data-i18n"));
  });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((node) => {
    node.setAttribute("placeholder", t(node.getAttribute("data-i18n-placeholder")));
  });
  $("lang-toggle").textContent = t("lang");
}

async function boot() {
  const data = await api("/api/bootstrap");
  state.caseId = localStorage.getItem("vantage.case") || data.case.id;
  if (!data.cases.some((item) => item.id === state.caseId)) state.caseId = data.case.id;
  state.cases = data.cases;
  state.settings = data.settings;
  state.groups = data.groups;
  state.presets = data.presets;
  state.tor = data.tor;
  state.locale = data.settings.locale || "he";
  state.preset = data.settings.llm_preset || "";
  applyLocale();
  renderCases();
  renderGroups();
  renderTechTools();
  renderPresets();
  fillSettings();
  renderTor();
  $("llm-banner").classList.toggle("hidden", Boolean(data.llm_ready));
  if (!$("gibs-date").value) $("gibs-date").value = isoDate(daysAgo(20));
  await loadWorkspace();
}

function renderCases() {
  const select = $("case-select");
  select.replaceChildren();
  for (const item of state.cases) {
    const option = document.createElement("option");
    option.value = item.id;
    option.textContent = item.title;
    if (item.id === state.caseId) option.selected = true;
    select.appendChild(option);
  }
}

function renderGroups() {
  const host = $("source-groups");
  host.replaceChildren();
  for (const group of state.groups) {
    const box = document.createElement("div");
    box.className = "group";
    const header = document.createElement("header");
    const check = document.createElement("input");
    check.type = "checkbox";
    check.checked = true;
    check.dataset.group = group.id;
    const title = document.createElement("strong");
    title.textContent = state.locale === "he" ? group.title_he : group.title_en;
    header.append(check, title);
    const blurb = document.createElement("p");
    blurb.textContent = state.locale === "he" ? group.blurb_he : group.blurb_en;
    const chips = document.createElement("div");
    chips.className = "chips";
    for (const tool of group.tools || []) {
      const chip = document.createElement("span");
      chip.className = "chip";
      chip.textContent = state.locale === "he" ? tool.title_he : tool.title_en;
      chips.appendChild(chip);
    }
    box.append(header, blurb, chips);
    host.appendChild(box);
  }
}

function selectedGroups() {
  return [...document.querySelectorAll("#source-groups input:checked")].map((node) => node.dataset.group);
}

function renderTor() {
  const pill = $("tor-pill");
  const on = state.tor && state.tor.mode === "connected";
  pill.textContent = on ? t("torOn") : t("torOff");
  pill.classList.toggle("ok", on);
  pill.classList.toggle("warn", !on);
  pill.title = (state.tor && state.tor.detail) || "";
}

async function loadWorkspace() {
  const data = await api(`/api/cases/${state.caseId}/workspace`);
  state.indications = data.indications || [];
  state.evidence = data.evidence || [];
  state.contradictions = data.contradictions || [];
  renderInbox();
  renderSelection();
  renderEvidence();
  fillMediaSelects();
  if (state.lab === "evidence") await refreshGraph();
  const latest = (data.runs || [])[0];
  if (latest && !state.runId) {
    state.runId = latest.id;
    renderActivity(await api(`/api/runs/${latest.id}`));
  }
}

function renderInbox() {
  const host = $("inbox-list");
  const query = ($("inbox-filter").value || "").trim().toLowerCase();
  const rows = state.indications.filter((row) => {
    if (!query) return true;
    return `${row.title} ${row.preview} ${row.source_url} ${row.kind}`.toLowerCase().includes(query);
  });
  host.replaceChildren();
  if (!rows.length) {
    host.innerHTML = `<p class="empty">${t("emptyInbox")}</p>`;
    return;
  }
  for (const row of rows) host.appendChild(indicationCard(row, true));
}

function renderSelection() {
  const host = $("selection-list");
  host.replaceChildren();
  if (!state.indications.length) {
    host.innerHTML = `<p class="empty">${t("emptySelection")}</p>`;
    return;
  }
  for (const row of state.indications) host.appendChild(indicationCard(row, false));
}

function indicationCard(row, withActions) {
  const card = document.createElement("article");
  card.className = "card";
  card.dataset.id = row.id;
  const top = document.createElement("div");
  top.className = "card-top";
  const check = document.createElement("input");
  check.type = "checkbox";
  check.checked = state.selected.has(row.id);
  check.addEventListener("change", () => {
    if (check.checked) state.selected.add(row.id);
    else state.selected.delete(row.id);
    renderInbox();
    renderSelection();
  });
  const body = document.createElement("div");
  body.className = "grow";
  const title = document.createElement("h3");
  title.textContent = row.title || row.kind;
  const meta = document.createElement("div");
  meta.className = "meta";
  meta.textContent = `${row.kind} · ${row.collected_at || ""}`;
  const hash = document.createElement("div");
  hash.className = "hash";
  hash.textContent = row.sha256 || "";
  const source = document.createElement("div");
  source.className = "hash";
  source.textContent = row.source_url || "";
  const preview = document.createElement("p");
  preview.className = "muted";
  preview.textContent = row.preview || "";
  body.append(title, meta, hash, source, preview);
  top.append(check, body);
  card.appendChild(top);
  if (withActions) {
    const actions = document.createElement("div");
    actions.className = "row";
    actions.append(
      button(t("investigate"), () => investigate(row.id)),
      button(t("openLab"), () => openInLab(row)),
      button(t("remove"), () => removeIndication(row.id)),
    );
    card.appendChild(actions);
  }
  card.addEventListener("click", async (event) => {
    if (event.target.closest("button, input")) return;
    const full = await api(`/api/indications/${row.id}`);
    let detail = card.querySelector(".detail");
    if (!detail) {
      detail = document.createElement("pre");
      detail.className = "detail";
      card.appendChild(detail);
    }
    detail.textContent = full.text || "";
  });
  return card;
}

function button(label, onClick) {
  const node = document.createElement("button");
  node.className = "tiny";
  node.textContent = label;
  node.addEventListener("click", onClick);
  return node;
}

async function removeIndication(id) {
  await api(`/api/indications/${id}`, { method: "DELETE" });
  state.selected.delete(id);
  await loadWorkspace();
}

async function investigate(id) {
  const run = await api(`/api/indications/${id}/investigate`, {
    method: "POST",
    body: { lead: "follow-up", budget: Number($("budget").value) || 8, groups: selectedGroups(), wait: false },
  });
  showWorkspace("collection");
  state.runId = run.id;
  pollRun(run.id);
}

function openInLab(row) {
  state.selected.add(row.id);
  showWorkspace("processing");
  if (row.has_media && String(row.media_mime || "").startsWith("image/")) showLab("media");
  else if (row.source_url) {
    $("tech-query").value = row.source_url;
    showLab("tech");
  } else showLab("evidence");
  renderSelection();
}

function renderActivity(run) {
  const host = $("activity-list");
  $("run-status").textContent = run ? `${run.status} · ${run.steps_done}/${run.budget}` : "";
  host.replaceChildren();
  const events = (run && run.events) || [];
  if (!events.length) {
    host.innerHTML = `<p class="empty">${t("emptyActivity")}</p>`;
    return;
  }
  for (const event of events) {
    const node = document.createElement("article");
    const ok = event.ok !== false && event.kind !== "error";
    node.className = `event ${ok ? "ok" : "bad"}`;
    const meta = document.createElement("div");
    meta.className = "meta";
    meta.textContent = `#${event.seq} ${event.kind}${event.tool ? " · " + event.tool : ""}`;
    const reasoning = document.createElement("p");
    reasoning.textContent = event.reasoning || event.summary || "";
    const preview = document.createElement("p");
    preview.className = "muted";
    preview.textContent = event.preview || event.error || "";
    node.append(meta, reasoning, preview);
    host.appendChild(node);
  }
  host.scrollTop = host.scrollHeight;
}

async function pollRun(id) {
  const run = await api(`/api/runs/${id}`);
  renderActivity(run);
  if (run.status === "queued" || run.status === "running") {
    setTimeout(() => pollRun(id).catch((error) => toast(error.message)), 750);
    return;
  }
  await loadWorkspace();
}

async function startCollect() {
  const lead = $("lead").value.trim();
  if (lead.length < 2) return;
  const groups = selectedGroups();
  if (!groups.length) {
    toast(state.locale === "he" ? "בחרו לפחות קבוצת מקורות אחת." : "Select at least one source group.");
    return;
  }
  $("start-collect").disabled = true;
  try {
    const run = await api(`/api/cases/${state.caseId}/collect`, {
      method: "POST",
      body: { lead, budget: Number($("budget").value) || 8, groups, wait: false },
    });
    state.runId = run.id;
    renderActivity(run);
    pollRun(run.id);
  } catch (error) {
    toast(error.message);
  } finally {
    $("start-collect").disabled = false;
  }
}

function showWorkspace(name) {
  state.workspace = name;
  $("ws-collection").classList.toggle("hidden", name !== "collection");
  $("ws-processing").classList.toggle("hidden", name !== "processing");
  $("tab-collection").classList.toggle("active", name === "collection");
  $("tab-processing").classList.toggle("active", name === "processing");
  if (name === "processing") {
    ensureMap();
    setTimeout(() => state.map && state.map.invalidate(), 50);
    if (state.lab === "evidence") refreshGraph();
  }
}

function showLab(name) {
  state.lab = name;
  document.querySelectorAll("[data-lab]").forEach((node) => node.classList.toggle("active", node.dataset.lab === name));
  document.querySelectorAll(".lab").forEach((node) => node.classList.toggle("active", node.id === `lab-${name}`));
  if (name === "map") {
    ensureMap();
    setTimeout(() => state.map && state.map.invalidate(), 50);
  }
  if (name === "evidence") refreshGraph();
  if (name === "media") fillMediaSelects();
}

function ensureMap() {
  if (state.map) return;
  state.map = createMap("map");
  state.map.onClick(onMapClick);
  plotStoredGeo();
}

function plotStoredGeo() {
  if (!state.map) return;
  const over = state.indications.find((row) => row.kind === "overpass_search" && ((row.meta || {}).rows || []).some((item) => item.lat));
  const solar = state.indications.find((row) => row.kind === "solar_position" && (row.meta || {}).facts && (row.meta || {}).facts.sun_endpoint);
  const points = [];
  if (over) {
    state.map.clearPins();
    for (const row of over.meta.rows) {
      const lat = Number(row.lat);
      const lon = Number(row.lon);
      if (!Number.isFinite(lat) || !Number.isFinite(lon)) continue;
      state.map.addPin(lat, lon, row.name || row.layer || "", state.map.colorFor(row.layer || row.name));
      points.push([lat, lon]);
    }
    $("overpass-readout").textContent = over.title || "";
  }
  if (solar) {
    const facts = solar.meta.facts;
    if (facts.origin) {
      $("pin-lat").value = Number(facts.origin[0]).toFixed(6);
      $("pin-lon").value = Number(facts.origin[1]).toFixed(6);
      state.pin = facts.origin;
    }
    state.map.drawSolar(facts);
    $("solar-readout").textContent = [
      solar.title,
      `azimuth ${facts.azimuth_deg}`,
      `elevation ${facts.elevation_deg}`,
      facts.model || "",
    ].join("\n");
    for (const point of [facts.origin, facts.sun_endpoint, facts.shadow_endpoint]) {
      if (point) points.push(point);
    }
  }
  if (points.length) state.map.fit(points);
}

async function onMapClick(lat, lon) {
  $("pin-lat").value = lat.toFixed(6);
  $("pin-lon").value = lon.toFixed(6);
  state.pin = [lat, lon];
  if (state.mode === "reverse") {
    const result = await runTool("reverse_geocode", { lat, lon });
    if (result.ok) {
      state.map.clearPins();
      state.map.addPin(lat, lon, result.summary);
      $("measure-readout").textContent = result.summary;
    }
  } else if (state.mode === "measure") {
    state.measure.push([lat, lon]);
    state.map.addPin(lat, lon, `${lat.toFixed(5)}, ${lon.toFixed(5)}`, "#8ec4d4");
    if (state.measure.length === 2) {
      const [a, b] = state.measure;
      const result = await runTool("measure", { lat1: a[0], lon1: a[1], lat2: b[0], lon2: b[1] }, false);
      state.measure = [];
      if (result.ok) {
        $("measure-readout").textContent = result.summary;
        state.map.fit([a, b]);
      }
    }
  } else if (state.mode === "solar") {
    state.map.clearPins();
    state.map.addPin(lat, lon, "pin");
  }
}

function pin() {
  const rawLat = $("pin-lat").value.trim();
  const rawLon = $("pin-lon").value.trim();
  const lat = Number(rawLat);
  const lon = Number(rawLon);
  if (rawLat && rawLon && Number.isFinite(lat) && Number.isFinite(lon)) return { lat, lon };
  if (state.pin) return { lat: state.pin[0], lon: state.pin[1] };
  return null;
}

async function runTool(name, args, store = true) {
  const result = await api(`/api/cases/${state.caseId}/tools/${name}`, { method: "POST", body: { args, store } });
  if (!result.ok) toast(result.error || result.summary || name);
  await loadWorkspace();
  return result;
}

async function doGeocode() {
  const query = $("place-query").value.trim();
  if (!query) return;
  const result = await runTool("geocode", { query });
  if (!result.ok) return;
  const row = (result.rows || [])[0] || {};
  const lat = Number(row.lat ?? result.facts?.lat);
  const lon = Number(row.lon ?? result.facts?.lon);
  if (Number.isFinite(lat) && Number.isFinite(lon)) {
    $("pin-lat").value = lat;
    $("pin-lon").value = lon;
    state.map.clearPins();
    state.map.addPin(lat, lon, row.display_name || result.summary);
    state.map.fly(lat, lon, 14);
  }
}

async function doOverpass() {
  const here = pin();
  if (!here) {
    toast(state.locale === "he" ? "נעצו נקודה או אתרו מקום." : "Pin a point or locate a place.");
    return;
  }
  const button = $("overpass-run");
  button.disabled = true;
  button.dataset.label = button.dataset.label || button.textContent;
  button.textContent = state.locale === "he" ? "מחפש…" : "Searching…";
  try {
    const result = await runTool("overpass_search", {
      query: $("overpass-query").value.trim(),
      lat: here.lat,
      lon: here.lon,
      radius: Number($("overpass-radius").value) || 800,
    });
    state.map.clearPins();
    state.map.addPin(here.lat, here.lon, "pin");
    const points = [[here.lat, here.lon]];
    for (const row of result.rows || []) {
      const lat = Number(row.lat);
      const lon = Number(row.lon);
      if (!Number.isFinite(lat) || !Number.isFinite(lon)) continue;
      state.map.addPin(lat, lon, `${row.name || row.layer || ""}`, state.map.colorFor(row.layer || row.name));
      points.push([lat, lon]);
    }
    state.map.fit(points);
    $("overpass-readout").textContent = `${result.summary || result.error || ""}\n${(result.facts && result.facts.pairs) ? JSON.stringify(result.facts.pairs).slice(0, 400) : ""}`;
  } finally {
    button.disabled = false;
    button.textContent = button.dataset.label;
  }
}

async function doSolar() {
  const here = pin();
  if (!here) return;
  const result = await runTool("solar_position", {
    lat: here.lat,
    lon: here.lon,
    date: $("solar-date").value,
    time: $("solar-time").value,
    timezone: $("solar-tz").value.trim() || "UTC",
    height_m: Number($("solar-height").value) || 10,
  });
  if (!result.ok) return;
  const facts = result.facts || {};
  state.map.drawSolar(facts);
  $("solar-readout").textContent = [
    result.summary,
    `azimuth ${facts.azimuth_deg}`,
    `elevation ${facts.elevation_deg}`,
    `shadow ${facts.shadow_bearing_deg}`,
    `ratio ${facts.shadow_length_ratio}`,
    facts.model || "",
  ].join("\n");
}

async function doGibs() {
  if (!$("gibs-toggle").checked) {
    state.map.setGibs(null);
    return;
  }
  const result = await runTool("gibs_layer", { date: $("gibs-date").value }, false);
  if (result.ok) {
    state.map.setGibs(result.facts.template, Number($("gibs-opacity").value));
    if (state.map.map.getZoom() > 9) state.map.map.setZoom(9);
  }
}

async function doEarth() {
  const here = pin();
  if (!here) {
    toast(state.locale === "he" ? "נעצו נקודה או אתרו מקום." : "Pin a point or locate a place.");
    return;
  }
  const result = await runTool("earth_search", { lat: here.lat, lon: here.lon });
  if (result.ok && result.media_url) {
    const img = $("earth-preview");
    img.src = result.media_url;
    img.classList.remove("hidden");
  }
}

function fillMediaSelects() {
  const images = state.indications.filter((row) => row.has_media && String(row.media_mime || "").startsWith("image/"));
  const docs = state.indications.filter((row) => !row.has_media || !String(row.media_mime || "").startsWith("image/"));
  fillSelect($("image-select"), images);
  fillSelect($("doc-select"), docs);
  if (images.length) loadForensics(images[0].id);
  if (docs.length) loadDocument(docs[0].id);
}

function fillSelect(select, rows) {
  const current = select.value;
  select.replaceChildren();
  for (const row of rows) {
    const option = document.createElement("option");
    option.value = row.id;
    option.textContent = row.title || row.kind;
    select.appendChild(option);
  }
  if (rows.some((row) => row.id === current)) select.value = current;
}

async function loadForensics(id) {
  if (!id) return;
  $("forensics-original").src = `/api/indications/${id}/file?t=${Date.now()}`;
  $("forensics-ela").src = `/api/indications/${id}/ela.png?t=${Date.now()}`;
  const exif = await api(`/api/indications/${id}/exif`).catch(() => null);
  const table = $("exif-table");
  table.replaceChildren();
  if (!exif) return;
  const tags = exif.tags || {};
  const rows = [
    ["camera", [tags.Make, tags.Model].filter(Boolean).join(" ")],
    ["taken", tags.DateTimeOriginal || tags.DateTime || ""],
    ["size", exif.width && exif.height ? `${exif.width}×${exif.height}` : ""],
    ["gps", exif.coordinate ? `${exif.coordinate[0]}, ${exif.coordinate[1]}` : ""],
  ];
  for (const [key, value] of rows) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<th></th><td></td>`;
    tr.children[0].textContent = key;
    tr.children[1].textContent = value || "—";
    table.appendChild(tr);
  }
  table.dataset.gps = exif.coordinate ? JSON.stringify({ lat: exif.coordinate[0], lon: exif.coordinate[1] }) : "";
}

function applyFilters() {
  const filter = `contrast(${$("contrast").value}) brightness(${$("brightness").value})`;
  const zoom = $("zoom").value;
  for (const id of ["forensics-original", "forensics-ela"]) {
    $(id).style.filter = filter;
    $(id).style.transform = `scale(${zoom})`;
  }
}

async function loadDocument(id) {
  if (!id) return;
  const doc = await api(`/api/indications/${id}/document`).catch(() => null);
  const meta = $("doc-meta");
  meta.replaceChildren();
  if (!doc) return;
  for (const [key, value] of Object.entries(doc.metadata || {})) {
    const tr = document.createElement("tr");
    const th = document.createElement("th");
    const td = document.createElement("td");
    th.textContent = key;
    td.textContent = String(value);
    tr.append(th, td);
    meta.appendChild(tr);
  }
  $("doc-text").innerHTML = highlight(doc.text || "", doc.entities || [], doc.dates || []);
}

function highlight(text, entities, dates) {
  const needles = [];
  for (const entity of entities || []) needles.push(entity.value || entity.label || "");
  for (const date of dates || []) needles.push(typeof date === "string" ? date : date.value || "");
  let html = escapeHtml(text.slice(0, 20000));
  for (const needle of needles.filter(Boolean).slice(0, 40)) {
    const safe = escapeHtml(needle);
    if (safe.length < 3) continue;
    html = html.split(safe).join(`<mark>${safe}</mark>`);
  }
  return html;
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function renderTechTools() {
  const host = $("tech-tools");
  host.replaceChildren();
  for (const group of state.groups) {
    const box = document.createElement("div");
    const title = document.createElement("div");
    title.className = "kicker";
    title.textContent = state.locale === "he" ? group.title_he : group.title_en;
    const row = document.createElement("div");
    row.className = "chips";
    for (const tool of group.tools || []) {
      const chip = document.createElement("button");
      chip.className = "tiny";
      chip.textContent = state.locale === "he" ? tool.title_he : tool.title_en;
      chip.addEventListener("click", () => runInspector(tool));
      row.appendChild(chip);
    }
    box.append(title, row);
    host.appendChild(box);
  }
}

async function runInspector(tool) {
  const raw = $("tech-query").value.trim();
  if (!raw) return;
  const args = { [tool.param || "query"]: raw };
  if (tool.name === "onion_fetch") args.url = raw;
  if (tool.name === "page_fetch") args.url = raw;
  if (tool.name === "shodan_internetdb") args.ip = raw;
  if (tool.name === "telegram_public_channel") args.channel = raw;
  const result = await runTool(tool.name, args);
  renderToolResult($("tech-result"), result);
}

function renderToolResult(host, result) {
  host.replaceChildren();
  const title = document.createElement("strong");
  title.textContent = result.title || result.tool || "";
  const summary = document.createElement("p");
  summary.textContent = result.summary || result.error || "";
  const source = document.createElement("div");
  source.className = "hash";
  source.textContent = result.source_url || "";
  const text = document.createElement("pre");
  text.className = "result-text";
  text.textContent = result.text || "";
  host.append(title, summary, source, text);
  const table = document.createElement("table");
  for (const row of (result.rows || []).slice(0, 12)) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.textContent = Object.entries(row)
      .filter(([key]) => !String(key).includes("not_fetched"))
      .map(([key, value]) => `${key}: ${value}`)
      .join(" · ");
    tr.appendChild(td);
    if (row.url && !String(row.url).includes(".onion")) {
      const action = document.createElement("td");
      action.appendChild(button(t("fetchIn"), () => runTool("page_fetch", { url: row.url }).then((fetched) => renderToolResult(host, fetched))));
      tr.appendChild(action);
    }
    if (row.claim_url_not_fetched) {
      const note = document.createElement("td");
      note.textContent = row.claim_url_not_fetched;
      tr.appendChild(note);
    }
    table.appendChild(tr);
  }
  host.appendChild(table);
}

function renderEvidence() {
  const host = $("evidence-list");
  host.replaceChildren();
  for (const item of state.evidence) {
    const card = document.createElement("article");
    card.className = "ev-card";
    const status = document.createElement("span");
    status.className = `status ${item.status}`;
    status.textContent = t(item.status) || item.status;
    const text = document.createElement("p");
    text.textContent = item.statement;
    const meta = document.createElement("div");
    meta.className = "meta";
    meta.textContent = `${Math.round((item.confidence || 0) * 100)}% · ${item.notes || ""}`;
    card.append(status, text, meta);
    host.appendChild(card);
  }
  const contradictions = $("contradiction-list");
  contradictions.replaceChildren();
  for (const item of state.contradictions) {
    const card = document.createElement("article");
    card.className = "card";
    card.textContent = item.reason || item.kind;
    contradictions.appendChild(card);
  }
}

async function saveEvidence() {
  const ids = [...state.selected];
  if (!ids.length) {
    toast(t("emptySelection"));
    return;
  }
  try {
    const data = await api(`/api/cases/${state.caseId}/evidence`, {
      method: "POST",
      body: {
        statement: $("evidence-statement").value.trim(),
        status: $("evidence-status").value,
        confidence: Number($("evidence-confidence").value) / 100,
        notes: $("evidence-notes").value,
        indication_ids: ids,
      },
    });
    state.evidence = [data.evidence, ...state.evidence];
    state.contradictions = data.contradictions || [];
    renderEvidence();
    await refreshGraph();
  } catch (error) {
    toast(error.message);
  }
}

async function refreshGraph() {
  const graph = await api(`/api/cases/${state.caseId}/graph`);
  renderGraph($("graph"), graph);
  renderTimeline($("timeline"), graph.timeline || []);
}

async function askAnalyst() {
  const question = $("analyst-question").value.trim();
  const data = await api(`/api/cases/${state.caseId}/analyst`, {
    method: "POST",
    body: { question, indication_ids: [...state.selected], evidence_ids: state.evidence.map((item) => item.id) },
  });
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.textContent = (data.mode === "fallback" ? t("noLlm") + "\n" : "") + (data.answer || "");
  $("analyst-log").appendChild(bubble);
  state.suggested = data.suggested_tool || null;
  $("analyst-tool").classList.toggle("hidden", !state.suggested);
}

async function runSuggested() {
  if (!state.suggested) return;
  const result = await runTool(state.suggested.name, state.suggested.arguments || {});
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.textContent = result.summary || result.error || "";
  $("analyst-log").appendChild(bubble);
}

function renderPresets() {
  const host = $("preset-list");
  host.replaceChildren();
  for (const preset of state.presets) {
    const card = document.createElement("button");
    card.type = "button";
    card.className = "preset";
    card.id = `preset-${preset.id}`;
    card.dataset.preset = preset.id;
    const name = document.createElement("strong");
    name.textContent = preset.label || preset.title;
    const model = document.createElement("span");
    model.textContent = preset.model || preset.base_url;
    card.append(name, model);
    card.addEventListener("click", () => {
      state.preset = preset.id;
      $("set-base").value = preset.base_url || "";
      $("set-model").value = preset.model || "";
      document.querySelectorAll(".preset").forEach((node) => node.classList.toggle("selected", node.dataset.preset === preset.id));
    });
    host.appendChild(card);
  }
}

function fillSettings() {
  $("set-base").value = state.settings.llm_base_url || "";
  $("set-model").value = state.settings.llm_model || "";
  $("set-tor").value = state.settings.tor_socks_proxy || "";
  $("set-searx").value = state.settings.searxng_url || "";
  $("set-key").placeholder = state.settings.has_api_key ? `••••${state.settings.api_key_last4 || ""}` : "";
  document.querySelectorAll(".preset").forEach((node) => node.classList.toggle("selected", node.dataset.preset === state.preset));
}

async function saveSettings() {
  const body = {
    llm_preset: state.preset,
    llm_base_url: $("set-base").value.trim(),
    llm_model: $("set-model").value.trim(),
    tor_socks_proxy: $("set-tor").value.trim(),
    searxng_url: $("set-searx").value.trim(),
    locale: state.locale,
  };
  if ($("set-key").value) body.llm_api_key = $("set-key").value;
  if ($("set-abuse").value) body.abusech_key = $("set-abuse").value;
  if ($("set-sanctions").value) body.opensanctions_key = $("set-sanctions").value;
  state.settings = await api("/api/settings", { method: "PUT", body });
  state.tor = await api("/api/tor");
  renderTor();
  $("llm-banner").classList.toggle("hidden", Boolean(state.settings.llm_ready));
  $("settings-status").textContent = t("saved");
}

async function testLlm() {
  const body = {
    llm_preset: state.preset,
    llm_base_url: $("set-base").value.trim(),
    llm_model: $("set-model").value.trim(),
  };
  if ($("set-key").value) body.llm_api_key = $("set-key").value;
  const result = await api("/api/settings/test", { method: "POST", body });
  $("settings-status").textContent = result.ok ? result.preview || "ok" : result.error || "failed";
}

function bind() {
  $("tab-collection").addEventListener("click", () => showWorkspace("collection"));
  $("tab-processing").addEventListener("click", () => showWorkspace("processing"));
  $("lang-toggle").addEventListener("click", async () => {
    state.locale = state.locale === "he" ? "en" : "he";
    applyLocale();
    renderGroups();
    renderTechTools();
    renderTor();
    await api("/api/settings", { method: "PUT", body: { locale: state.locale } });
  });
  $("open-settings").addEventListener("click", () => $("settings-modal").showModal());
  $("close-settings").addEventListener("click", () => $("settings-modal").close());
  $("save-settings").addEventListener("click", () => saveSettings().catch((error) => toast(error.message)));
  $("test-llm").addEventListener("click", () => testLlm().catch((error) => toast(error.message)));
  $("ollama-models").addEventListener("click", async () => {
    const data = await api("/api/settings/ollama-models");
    $("settings-status").textContent = (data.models || []).join(", ") || "—";
    if (data.models && data.models[0] && !$("set-model").value) $("set-model").value = data.models[0];
  });
  $("start-collect").addEventListener("click", () => startCollect());
  $("inbox-filter").addEventListener("input", renderInbox);
  $("case-select").addEventListener("change", async () => {
    state.caseId = $("case-select").value;
    localStorage.setItem("vantage.case", state.caseId);
    state.runId = null;
    await loadWorkspace();
  });
  $("new-case").addEventListener("click", async () => {
    const title = state.locale === "he" ? "תיק חדש" : "New case";
    const created = await api("/api/cases", { method: "POST", body: { title } });
    state.cases.push(created);
    state.caseId = created.id;
    localStorage.setItem("vantage.case", state.caseId);
    renderCases();
    await loadWorkspace();
  });
  document.querySelectorAll("[data-manual]").forEach((node) => {
    node.addEventListener("click", () => {
      document.querySelectorAll("[data-manual]").forEach((item) => item.classList.toggle("active", item === node));
      $("manual-file-panel").classList.toggle("hidden", node.dataset.manual !== "file");
      $("manual-url-panel").classList.toggle("hidden", node.dataset.manual !== "url");
      $("manual-note-panel").classList.toggle("hidden", node.dataset.manual !== "note");
    });
  });
  $("drop").addEventListener("click", () => $("manual-file").click());
  $("manual-file").addEventListener("change", () => {
    if ($("manual-file").files[0]) uploadFile($("manual-file").files[0]);
  });
  $("drop").addEventListener("dragover", (event) => {
    event.preventDefault();
    $("drop").classList.add("hot");
  });
  $("drop").addEventListener("dragleave", () => $("drop").classList.remove("hot"));
  $("drop").addEventListener("drop", (event) => {
    event.preventDefault();
    $("drop").classList.remove("hot");
    const file = event.dataTransfer.files[0];
    if (file) uploadFile(file);
  });
  $("fetch-url").addEventListener("click", async () => {
    try {
      await api(`/api/cases/${state.caseId}/indications/url`, { method: "POST", body: { url: $("manual-url").value.trim() } });
      await loadWorkspace();
    } catch (error) {
      toast(error.message);
    }
  });
  $("save-note").addEventListener("click", async () => {
    try {
      await api(`/api/cases/${state.caseId}/indications/text`, {
        method: "POST",
        body: { title: $("note-title").value, text: $("manual-text").value },
      });
      $("manual-text").value = "";
      await loadWorkspace();
    } catch (error) {
      toast(error.message);
    }
  });
  document.querySelectorAll("[data-lab]").forEach((node) => node.addEventListener("click", () => showLab(node.dataset.lab)));
  document.querySelectorAll("[data-mode]").forEach((node) => {
    node.addEventListener("click", () => {
      state.mode = node.dataset.mode;
      state.measure = [];
      document.querySelectorAll("[data-mode]").forEach((item) => item.classList.toggle("active", item === node));
    });
  });
  $("geocode-run").addEventListener("click", () => doGeocode().catch((error) => toast(error.message)));
  $("overpass-run").addEventListener("click", () => doOverpass().catch((error) => toast(error.message)));
  $("solar-run").addEventListener("click", () => doSolar().catch((error) => toast(error.message)));
  $("gibs-toggle").addEventListener("change", () => doGibs().catch((error) => toast(error.message)));
  $("gibs-date").addEventListener("change", () => {
    if ($("gibs-toggle").checked) doGibs().catch((error) => toast(error.message));
  });
  $("gibs-opacity").addEventListener("input", () => state.map && state.map.setOpacity(Number($("gibs-opacity").value)));
  $("earth-run").addEventListener("click", () => doEarth().catch((error) => toast(error.message)));
  $("base-osm").addEventListener("click", () => {
    state.map.setBase("osm");
    $("base-osm").classList.add("active");
    $("base-sat").classList.remove("active");
  });
  $("base-sat").addEventListener("click", () => {
    state.map.setBase("sat");
    $("base-sat").classList.add("active");
    $("base-osm").classList.remove("active");
  });
  document.querySelectorAll("[data-media]").forEach((node) => {
    node.addEventListener("click", () => {
      document.querySelectorAll("[data-media]").forEach((item) => item.classList.toggle("active", item === node));
      $("media-images").classList.toggle("hidden", node.dataset.media !== "images");
      $("media-docs").classList.toggle("hidden", node.dataset.media !== "docs");
    });
  });
  $("image-select").addEventListener("change", () => loadForensics($("image-select").value));
  $("doc-select").addEventListener("change", () => loadDocument($("doc-select").value));
  ["zoom", "contrast", "brightness"].forEach((id) => $(id).addEventListener("input", applyFilters));
  $("ocr-run").addEventListener("click", async () => {
    const id = $("image-select").value;
    if (!id) return;
    const result = await api(`/api/indications/${id}/ocr`, { method: "POST" });
    if (!result.available) $("ocr-text").textContent = result.error || result.detail || "OCR unavailable";
    else $("ocr-text").textContent = result.text || (state.locale === "he" ? "לא זוהה טקסט." : "No text recognized.");
  });
  $("dup-run").addEventListener("click", async () => {
    const data = await api(`/api/cases/${state.caseId}/duplicates`);
    $("dup-text").textContent = `${t("pairs")}: ${(data.pairs || []).map((pair) => `${pair.a_title} ↔ ${pair.b_title} (${pair.distance})`).join("; ") || "0"}`;
  });
  $("gps-map").addEventListener("click", () => {
    const raw = $("exif-table").dataset.gps;
    if (!raw) return;
    const gps = JSON.parse(raw);
    showLab("map");
    $("pin-lat").value = gps.lat;
    $("pin-lon").value = gps.lon;
    state.map.clearPins();
    state.map.addPin(gps.lat, gps.lon, "EXIF");
    state.map.fly(gps.lat, gps.lon, 15);
  });
  $("evidence-save").addEventListener("click", () => saveEvidence());
  $("analyst-send").addEventListener("click", () => askAnalyst().catch((error) => toast(error.message)));
  $("analyst-tool").addEventListener("click", () => runSuggested().catch((error) => toast(error.message)));
}

async function uploadFile(file) {
  const body = new FormData();
  body.append("file", file);
  try {
    await api(`/api/cases/${state.caseId}/indications/file`, { method: "POST", body });
    await loadWorkspace();
  } catch (error) {
    toast(error.message);
  }
}

function isoDate(date) {
  return date.toISOString().slice(0, 10);
}

function daysAgo(days) {
  const date = new Date();
  date.setUTCDate(date.getUTCDate() - days);
  return date;
}

bind();
boot().catch((error) => toast(error.message));
