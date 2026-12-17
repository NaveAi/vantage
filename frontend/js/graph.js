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

export function renderGraph(container, graph) {
  container.replaceChildren();
  container.style.direction = "ltr";
  const nodes = (graph.nodes || []).map((node) => ({ ...node }));
  if (!nodes.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "—";
    container.appendChild(empty);
    return;
  }
  const types = [...new Set(nodes.map((node) => node.type))];
  const columns = new Map();
  for (const node of nodes) {
    if (!columns.has(node.type)) columns.set(node.type, []);
    columns.get(node.type).push(node);
  }
  const colW = 188;
  const rowH = 46;
  let maxRows = 1;
  types.forEach((type, index) => {
    columns.get(type).forEach((node, row) => {
      node.x = 16 + index * colW;
      node.y = 16 + row * rowH;
      maxRows = Math.max(maxRows, row + 1);
    });
  });
  const width = Math.max(640, types.length * colW + 24);
  const height = Math.max(280, maxRows * rowH + 24);
  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, role: "img" });
  svg.style.direction = "ltr";
  const byId = new Map(nodes.map((node) => [node.id, node]));
  for (const edge of graph.edges || []) {
    const a = byId.get(edge.source);
    const b = byId.get(edge.target);
    if (!a || !b) continue;
    svg.appendChild(
      svgEl("line", {
        x1: a.x + 86,
        y1: a.y + 18,
        x2: b.x + 86,
        y2: b.y + 18,
        stroke: edge.rel === "claimed_by_leak_site" ? "#e47a5a" : "#3d4c52",
        "stroke-width": 1.2,
      }),
    );
  }
  for (const node of nodes) {
    const group = svgEl("g", {});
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
    label.setAttribute("text-anchor", "start");
    label.textContent = trim(node.label, 20);
    const kind = svgEl("text", { x: node.x + 8, y: node.y + 28, class: "node-label" });
    kind.setAttribute("text-anchor", "start");
    kind.textContent = node.type;
    kind.setAttribute("fill", "#84796c");
    group.appendChild(label);
    group.appendChild(kind);
    group.addEventListener("click", () => {
      for (const line of svg.querySelectorAll("line")) {
        const hits = line.getAttribute("x1") == node.x + 86 || line.getAttribute("x2") == node.x + 86;
        line.setAttribute("stroke", hits ? "#e2b15a" : "#3d4c52");
      }
    });
    svg.appendChild(group);
  }
  container.appendChild(svg);
}

export function renderTimeline(container, items) {
  container.replaceChildren();
  const usable = (items || []).filter((item) => item.t).slice(0, 24);
  if (!usable.length) return;
  const times = usable.map((item) => Date.parse(item.t)).filter((value) => !Number.isNaN(value));
  if (!times.length) return;
  const min = Math.min(...times);
  const max = Math.max(...times);
  const span = Math.max(1, max - min);
  const shown = usable.filter((_, index) => index % Math.ceil(usable.length / 8) === 0).slice(0, 8);
  shown.forEach((item, index) => {
    const t = Date.parse(item.t);
    if (Number.isNaN(t)) return;
    const tick = document.createElement("div");
    tick.className = "tick";
    const ratio = shown.length === 1 ? 0 : index / (shown.length - 1);
    tick.style.insetInlineStart = `${Math.min(82, ratio * 82)}%`;
    const dot = document.createElement("i");
    const label = document.createElement("span");
    label.textContent = `${item.t.slice(0, 10)} ${trim(item.label || "", 22)}`;
    tick.append(dot, label);
    if (index % 2) tick.style.top = "38px";
    container.appendChild(tick);
  });
}

function svgEl(name, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
}

function trim(value, size) {
  const text = String(value || "");
  return text.length > size ? text.slice(0, size - 1) + "…" : text;
}
