const PIN_COLORS = ["#e2b15a", "#8ec4d4", "#9cba8e", "#e47a5a", "#7f93e8", "#d7b0c9"];

export function createMap(container) {
  const L = window.L;
  L.Icon.Default.mergeOptions({
    iconUrl: "/static/vendor/leaflet/images/marker-icon.png",
    iconRetinaUrl: "/static/vendor/leaflet/images/marker-icon-2x.png",
    shadowUrl: "/static/vendor/leaflet/images/marker-shadow.png",
  });
  const map = L.map(container, { zoomControl: true, attributionControl: true }).setView([20, 10], 2);
  const osm = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: "&copy; OpenStreetMap",
  });
  const sat = L.tileLayer(
    "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    { maxZoom: 19, attribution: "Tiles &copy; Esri" },
  );
  osm.addTo(map);
  const pins = L.layerGroup().addTo(map);
  const rays = L.layerGroup().addTo(map);
  let gibs = null;
  let clickHandler = null;
  map.on("click", (event) => {
    if (clickHandler) clickHandler(event.latlng.lat, event.latlng.lng);
  });
  return {
    map,
    invalidate() {
      map.invalidateSize();
    },
    setBase(mode) {
      if (mode === "sat") {
        if (map.hasLayer(osm)) map.removeLayer(osm);
        sat.addTo(map);
      } else {
        if (map.hasLayer(sat)) map.removeLayer(sat);
        osm.addTo(map);
      }
    },
    setGibs(template, opacity) {
      if (gibs) {
        map.removeLayer(gibs);
        gibs = null;
      }
      if (!template) return;
      gibs = L.tileLayer(template, { maxZoom: 18, maxNativeZoom: 9, opacity, attribution: "NASA GIBS" });
      gibs.addTo(map);
    },
    setOpacity(value) {
      if (gibs) gibs.setOpacity(value);
    },
    onClick(handler) {
      clickHandler = handler;
    },
    clearPins() {
      pins.clearLayers();
    },
    addPin(lat, lon, label, color = "#e2b15a") {
      const marker = L.circleMarker([lat, lon], {
        radius: 7,
        color,
        fillColor: color,
        fillOpacity: 0.88,
        weight: 2,
      });
      marker.bindPopup(escapePopup(label));
      marker.addTo(pins);
      return marker;
    },
    clearRays() {
      rays.clearLayers();
    },
    drawSolar(facts) {
      rays.clearLayers();
      const origin = facts.origin;
      if (!origin) return;
      L.circleMarker(origin, { radius: 6, color: "#f4efe6", fillColor: "#e2b15a", fillOpacity: 1 }).addTo(rays);
      const bounds = [origin];
      if (facts.sun_endpoint) {
        L.polyline([origin, facts.sun_endpoint], { color: "#e2b15a", weight: 4 }).addTo(rays);
        L.circleMarker(facts.sun_endpoint, { radius: 4, color: "#e2b15a" }).addTo(rays);
        bounds.push(facts.sun_endpoint);
      }
      const shadowEnd = facts.shadow_display_endpoint || facts.shadow_endpoint;
      if (shadowEnd) {
        const shadow = L.polyline([origin, shadowEnd], { color: "#7f93e8", weight: 4, dashArray: "7 6" });
        shadow.bindTooltip(String(facts.shadow_label || ""), { permanent: true, direction: "center", className: "shadow-tip" });
        shadow.addTo(rays);
        bounds.push(shadowEnd);
      }
      map.fitBounds(bounds, { padding: [40, 40], maxZoom: 17 });
    },
    fit(points) {
      if (points && points.length) map.fitBounds(points, { padding: [30, 30], maxZoom: 16 });
    },
    fly(lat, lon, zoom = 14) {
      map.flyTo([lat, lon], zoom);
    },
    colorFor(layer) {
      let hash = 0;
      const text = String(layer || "");
      for (let i = 0; i < text.length; i += 1) hash = (hash + text.charCodeAt(i) * (i + 1)) % PIN_COLORS.length;
      return PIN_COLORS[hash];
    },
  };
}

function escapePopup(value) {
  return String(value || "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}
