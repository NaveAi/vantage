const COLORS = {
  organization: "#e2b15a",
  person: "#e7c9a2",
  domain: "#8ec4d4",
  ip: "#7f93e8",
  place: "#9cba8e",
  coordinate: "#d2d6c5",
  onion: "#c98484",
  url: "#b7ab9d",
  email: "#d7b0c9",
  handle: "#c9b27a",
  telegram: "#8fb8e8",
  lei: "#e2b15a",
  asn: "#7f93e8",
  cve: "#e47a5a",
  topic: "#cfc6ba",
  hash: "#a89888",
};

export function renderGraph(container, graph, options = {}) {
  container.replaceChildren();
  container.style.direction = "ltr";
  const all = (graph.nodes || []).map((node) => ({ ...node }));
  if (!all.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "—";
    container.appendChild(empty);
    return;
  }
  const types = [...new Set(all.map((node) => node.type))];
  const active = new Set(options.types && options.types.size ? options.types : types);
  const filters = document.createElement("div");
  filters.className = "graph-filters";
  for (const type of types) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "tiny";
    button.textContent = type;
    button.classList.toggle("active", active.has(type));
    button.addEventListener("click", () => {
      if (active.has(type) && active.size > 1) active.delete(type);
      else active.add(type);
      renderGraph(container, graph, { ...options, types: active });
    });
    filters.appendChild(button);
  }
  const nodes = all.filter((node) => active.has(node.type));
  const viewport = document.createElement("div");
  viewport.style.cssText = "height:calc(100% - 32px);overflow:hidden;cursor:grab;";
  const columns = new Map();
  for (const node of nodes) {
    if (!columns.has(node.type)) columns.set(node.type, []);
    columns.get(node.type).push(node);
  }
  const colW = 188;
  const rowH = 46;
  let maxRows = 1;
  const shownTypes = [...columns.keys()];
  shownTypes.forEach((type, index) => {
    columns.get(type).forEach((node, row) => {
      node.x = 16 + index * colW;
      node.y = 16 + row * rowH;
      maxRows = Math.max(maxRows, row + 1);
    });
  });
  const width = Math.max(640, shownTypes.length * colW + 24);
  const height = Math.max(280, maxRows * rowH + 24);
  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, role: "img" });
  const world = svgEl("g", {});
  let scale = 1;
  let panX = 0;
  let panY = 0;
  const apply = () => world.setAttribute("transform", `translate(${panX} ${panY}) scale(${scale})`);
  apply();
  const byId = new Map(nodes.map((node) => [node.id, node]));
  for (const edge of graph.edges || []) {
    const a = byId.get(edge.source);
    const b = byId.get(edge.target);
    if (!a || !b) continue;
    world.appendChild(
      svgEl("line", {
        x1: a.x + 86,
        y1: a.y + 18,
        x2: b.x + 86,
        y2: b.y + 18,
        stroke: edge.rel === "claimed_by_leak_site" ? "#e47a5a" : "#3d4c52",
        "stroke-width": 1.2,
        "data-a": edge.source,
        "data-b": edge.target,
      }),
    );
  }
  for (const node of nodes) {
    const group = svgEl("g", { style: "cursor:pointer" });
    group.appendChild(
      svgEl("rect", {
        x: node.x,
        y: node.y,
        rx: 8,
        width: 172,
        height: 36,
        fill: "#1b2529",
        stroke: node.flagged ? "#e47a5a" : COLORS[node.type] || "#8d8274",
      }),
    );
    const label = svgEl("text", { x: node.x + 8, y: node.y + 15, class: "node-label" });
    label.textContent = trim(node.label, 22);
    const kind = svgEl("text", { x: node.x + 8, y: node.y + 28, class: "node-label" });
    kind.textContent = node.type;
    kind.setAttribute("fill", "#84796c");
    group.append(label, kind);
    group.addEventListener("click", (event) => {
      event.stopPropagation();
      for (const line of world.querySelectorAll("line")) {
        const hits = line.getAttribute("data-a") === node.id || line.getAttribute("data-b") === node.id;
        line.setAttribute("stroke", hits ? "#e2b15a" : "#3d4c52");
        line.setAttribute("stroke-width", hits ? "2.4" : "1.2");
      }
      if (options.onSelect) options.onSelect(node);
    });
    world.appendChild(group);
  }
  svg.appendChild(world);
  viewport.appendChild(svg);
  viewport.addEventListener("wheel", (event) => {
    event.preventDefault();
    const next = event.deltaY < 0 ? scale * 1.08 : scale / 1.08;
    scale = Math.min(2.6, Math.max(0.45, next));
    apply();
  }, { passive: false });
  let drag = null;
  viewport.addEventListener("pointerdown", (event) => {
    drag = { x: event.clientX, y: event.clientY, panX, panY };
    viewport.setPointerCapture(event.pointerId);
  });
  viewport.addEventListener("pointermove", (event) => {
    if (!drag) return;
    panX = drag.panX + (event.clientX - drag.x);
    panY = drag.panY + (event.clientY - drag.y);
    apply();
  });
  viewport.addEventListener("pointerup", () => {
    drag = null;
  });
  container.append(filters, viewport);
}

export function renderTimeline(container, items) {
  container.replaceChildren();
  const usable = (items || []).filter((item) => item.t);
  if (!usable.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "—";
    container.appendChild(empty);
    return;
  }
  const sorted = [...usable].sort((a, b) => String(a.t).localeCompare(String(b.t)));
  for (const item of sorted.slice(0, 40)) {
    const card = document.createElement("article");
    card.className = "timeline-card";
    const kind = document.createElement("div");
    kind.className = "kind";
    kind.textContent = item.kind || "";
    const text = document.createElement("div");
    text.textContent = `${String(item.t).replace("T", " ").slice(0, 16)} · ${item.label || ""}`;
    card.append(kind, text);
    if (item.ref && optionsClick) {
      card.dataset.ref = item.ref;
    }
    container.appendChild(card);
  }
}

function optionsClick() {
  return false;
}

function svgEl(name, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  return node;
}

function trim(value, size) {
  const text = String(value || "");
  return text.length > size ? text.slice(0, size - 1) + "…" : text;
}
