const SCENARIOS = {
  morning: { kind: "bridge", info: "聚焦跨橋走廊，查詢前方可提前下車的站牌。" },
  parallel: { kind: "arterial", info: "聚焦幹道走廊，依雙北 YouBike 即時借還庫存比較替代路線。" },
  night: { kind: null, info: "顯示全部走廊，填入捷運路線與終點方向以查詢末班車風險。" },
};

const EMPTY = { type: "FeatureCollection", features: [] };
const GRAY = "#858b91";
const POINT_LAYERS = ["bus_vehicles", "bus_stops", "youbike"];
let busRoutesPromise;

function loadBusRoutes() {
  if (!busRoutesPromise) {
    busRoutesPromise = fetch("/bus_routes.geojson").then(response => {
      if (!response.ok) throw Error("公車路線資料暫不可用");
      return response.json();
    }).catch(error => {
      busRoutesPromise = undefined;
      throw error;
    });
  }
  return busRoutesPromise;
}

function selectVehicleRoute(vehicle, routeData) {
  const features = routeData?.features || [];
  const city = vehicle.city;
  const inCity = city && features.some(feature => feature.properties.City === city)
    ? features.filter(feature => feature.properties.City === city) : features;
  const routeName = vehicle.RouteName || vehicle.route_name;
  const routeByName = inCity.filter(feature => String(feature.properties.RouteName) === String(routeName));
  const subrouteUid = vehicle.SubRouteUID || vehicle.subroute_uid;
  const subroute = vehicle.SubRoute || vehicle.subroute;
  let identified = [];
  if (subrouteUid) identified = inCity.filter(feature => feature.properties.SubRouteUID &&
    String(feature.properties.SubRouteUID) === String(subrouteUid));
  if (!identified.length && subroute) identified = inCity.filter(feature => feature.properties.SubRoute &&
    String(feature.properties.SubRoute) === String(subroute));
  if (!identified.length && !subrouteUid && !subroute) identified = routeByName;
  const direction = vehicle.direction ?? vehicle.Direction;
  const directional = candidates => direction == null || direction === ""
    ? [] : candidates.filter(feature => String(feature.properties.Direction) === String(direction));
  const exact = directional(identified);
  if (exact.length) return { features: exact, fallback: false };
  const fallback = directional(routeByName);
  if (fallback.length) return { features: fallback, fallback: true };
  return { features: routeByName, fallback: true };
}

function bikeColor(rent, active, fresh) {
  if (!active || !fresh || !Number.isFinite(rent) || rent < 0) return GRAY;
  if (rent === 0) return "#ff9c52";
  return rent <= 3 ? "#ffd169" : "#6cf3a3";
}

function hexBlend(start, end, ratio) {
  const channel = (color, offset) => parseInt(color.slice(offset, offset + 2), 16);
  return "#" + [1, 3, 5].map(offset => {
    const value = Math.round(channel(start, offset) + (channel(end, offset) - channel(start, offset)) * ratio);
    return value.toString(16).padStart(2, "0");
  }).join("");
}

function corridorColor(speed) {
  if (!Number.isFinite(speed)) return GRAY;
  if (speed <= 5) return "#f06262";
  if (speed >= 30) return "#64dc90";
  return speed <= 15
    ? hexBlend("#f06262", "#ffd169", (speed - 5) / 10)
    : hexBlend("#ffd169", "#64dc90", (speed - 15) / 15);
}

function scenarioFilter(mode) {
  const { kind } = SCENARIOS[mode];
  return kind ? ["==", ["get", "kind"], kind] : null;
}

function replayUrl(timestamp) {
  return "/api/replay?timestamp=" + encodeURIComponent(timestamp);
}

function replayTimestamp(stamps, value) {
  return stamps[Number(value) - 1] ?? null;
}

function visibleFeatures(snapshot, mode, visible = {}) {
  const data = snapshot || {};
  const { kind } = SCENARIOS[mode];
  const corridors = (data.corridors || EMPTY).features.filter(feature => !kind || feature.properties.kind === kind);
  return corridors.concat(POINT_LAYERS.flatMap(id => visible[id] === false ? [] : (data[id] || EMPTY).features));
}

function bindPointLayers(map, controls, onChange) {
  for (const id of POINT_LAYERS) {
    const input = controls[id];
    const update = () => map.setLayoutProperty(id, "visibility", input.checked ? "visible" : "none");
    input.addEventListener("change", () => { update(); onChange(); });
    input.disabled = false;
    update();
  }
}

function directionLabel(direction) {
  return { "0": "去程", "1": "返程" }[direction] ?? "方向未提供";
}

function vehicleDetails(vehicle, formatTime) {
  return [["路線", vehicle.route_name], ["車號", vehicle.vehicle_id],
    ["方向", directionLabel(vehicle.direction)], ["定位時間", formatTime(vehicle.located_at)]];
}

function arrivalDetails(arrivals) {
  const statuses = { "-1": "尚未發車", "-2": "交管不停靠", "-3": "末班車已過", "-4": "今日未營運" };
  return arrivals.map(({ route_name, direction, eta_seconds, status }) => [
    `${route_name} ${directionLabel(direction)}`,
    eta_seconds == null ? statuses[status] ?? "暫無預估" :
      eta_seconds === 0 ? "即將到站" : `約 ${Math.ceil(eta_seconds / 60)} 分鐘`,
  ]);
}

async function getJson(path) {
  const response = await fetch(path, { cache: "no-store" });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw Error(typeof error.detail === "string" ? error.detail : "資料服務暫時不可用");
  }
  return response.json();
}

function loadTag(tag, attribute, url) {
  return new Promise((resolve, reject) => {
    const element = document.createElement(tag);
    if (tag === "link") element.rel = "stylesheet";
    element.onload = () => resolve();
    element.onerror = () => { element.remove(); reject(Error(url)); };
    element[attribute] = url;
    document.head.append(element);
  });
}

function asset(tag, attribute, name, fallback) {
  return loadTag(tag, attribute, "./vendor/" + name).catch(() => loadTag(tag, attribute, fallback));
}

function addBusImages(map) {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 40;
  const ctx = canvas.getContext("2d");
  ctx.scale(2, 2);
  ctx.fillStyle = "#ffd169";
  ctx.strokeStyle = "#13191d";
  ctx.lineWidth = 1.2;
  ctx.lineJoin = "round";
  for (const [id, outline] of [
    ["bus-arrow", [[5, 15], [5, 7], [3, 7], [10, 1], [17, 7], [15, 7], [15, 15]]],
    ["bus-square", [[5, 5], [15, 5], [15, 15], [5, 15]]],
  ]) {
    ctx.clearRect(0, 0, 20, 20);
    ctx.beginPath();
    ctx.moveTo(...outline[0]);
    for (const vertex of outline.slice(1)) ctx.lineTo(...vertex);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
    map.addImage(id, ctx.getImageData(0, 0, canvas.width, canvas.height), { pixelRatio: 2 });
  }
}

function addMapLayers(map) {
  for (const id of ["corridors", "advice-route", "selected-bus-route", ...POINT_LAYERS]) {
    map.addSource(id, { type: "geojson", data: EMPTY });
  }
  map.addLayer({
    id: "corridors", type: "line", source: "corridors",
    layout: { "line-cap": "round", "line-join": "round" },
    paint: { "line-color": ["get", "color"], "line-width": ["case", ["get", "congested"], 8, 5] },
  });
  map.addLayer({
    id: "advice-route", type: "line", source: "advice-route",
    paint: { "line-color": "#8fdcff", "line-width": 5, "line-opacity": 0.9 },
  });
  map.addLayer({
    id: "selected-bus-route", type: "line", source: "selected-bus-route",
    layout: { "line-cap": "round", "line-join": "round" },
    paint: { "line-color": "#ff2bd6", "line-width": 8, "line-opacity": 0.92,
      "line-gap-width": 1 },
  });
  map.addLayer({
    id: "bus_stops", type: "circle", source: "bus_stops",
    paint: { "circle-color": "#82d8ff", "circle-radius": ["interpolate", ["linear"], ["zoom"], 10, 2, 16, 5],
      "circle-stroke-color": "#13191d", "circle-stroke-width": 1 },
  });
  map.addLayer({
    id: "youbike", type: "circle", source: "youbike",
    paint: { "circle-color": ["get", "color"], "circle-radius": 5, "circle-stroke-color": "#13191d",
      "circle-stroke-width": 1.2 },
  });
  map.addLayer({
    id: "bus_vehicles", type: "symbol", source: "bus_vehicles",
    layout: {
      "icon-image": ["case", ["has", "heading"], "bus-arrow", "bus-square"],
      "icon-rotate": ["coalesce", ["get", "heading"], 0],
      "icon-rotation-alignment": "map", "icon-allow-overlap": true, "icon-ignore-placement": true,
      "text-field": ["get", "route_name"], "text-font": ["Noto Sans Regular"], "text-size": 12,
      "text-anchor": "bottom", "text-offset": [0, -0.9], "text-rotation-alignment": "viewport",
      "text-allow-overlap": false, "text-optional": true,
    },
    paint: { "text-color": "#fff", "text-halo-color": "#13191d", "text-halo-width": 1 },
  });
}

function painted(data, color) {
  return { ...data, features: data.features.map(feature => ({
    ...feature, properties: { ...feature.properties, color: color(feature.properties) },
  })) };
}

function pointSourceData(data, { color, vehicle } = {}) {
  return { ...data, features: data.features.map(feature => {
    const { properties } = feature;
    const display = { id: feature.id ?? properties.id };
    if (color) display.color = color(properties);
    if (vehicle) {
      display.route_name = properties.route_name;
      for (const key of ["RouteName", "SubRoute", "SubRouteUID", "direction", "Direction", "city"]) {
        if (properties[key] != null && properties[key] !== "") display[key] = properties[key];
      }
      if (Number.isFinite(properties.heading)) display.heading = properties.heading;
    }
    return { ...feature, properties: display };
  }) };
}

function putDetails(parent, rows) {
  const list = document.createElement("dl");
  for (const [label, value] of rows) {
    const term = document.createElement("dt");
    const description = document.createElement("dd");
    term.textContent = label;
    description.textContent = value;
    list.append(term, description);
  }
  parent.append(list);
}

function startDashboard() {
  const ui = Object.fromEntries([
    "map", "map-status", "basemap", "basemap-theme", "fit-data", "scenario-info", "replay-slider", "replay-caption", "resume-live",
    "snapshot-status", "advice-form", "advice-result", "night-fields", "request-advice", "scenario-buttons",
  ].map(id => [id, document.getElementById(id)]));
  const pointControls = Object.fromEntries(POINT_LAYERS.map(id => [id, document.getElementById("layer-" + id)]));
  const pointVisibility = () => Object.fromEntries(POINT_LAYERS.map(id => [id, pointControls[id].checked]));
  const state = { scenario: "morning", replayStamp: null, stamps: [], snapshot: null, map: null,
    mapReady: false, viewRevision: 0, adviceRevision: 0, adviceRoute: EMPTY };
  let selectedPoints = [];
  let pointPopup;
  let routeNotice = "";
  let routeSelectionRevision = 0;
  const timeFormat = new Intl.DateTimeFormat("zh-TW", {
    timeZone: "Asia/Taipei", dateStyle: "short", timeStyle: "medium", hourCycle: "h23",
  });
  const formatTime = stamp => stamp ? timeFormat.format(new Date(stamp)) : "尚無資料";

  function updatePointPopup() {
    if (!pointPopup?.isOpen()) return;
    const content = document.createElement("div");
    content.className = "point-popup";
    for (const { layer, id } of selectedPoints) {
      if (!pointControls[layer].checked) continue;
      const feature = state.snapshot?.[layer]?.features.find(item => (item.id ?? item.properties.id) === id);
      if (!feature) continue;
      const props = feature.properties;
      const section = document.createElement("section");
      const name = document.createElement("strong");
      name.textContent = layer === "bus_vehicles" ? "即時公車" : props.name;
      section.append(name);
      if (layer === "bus_vehicles") {
        putDetails(section, vehicleDetails(props, formatTime));
      } else if (layer === "bus_stops") {
        putDetails(section, arrivalDetails(props.arrivals));
      } else {
        putDetails(section, [
          ["可借", props.available_rent], ["可還", props.available_return],
          ["狀態", props.fresh ? (props.active ? "營運" : "暫停營運") : "資料待更新"],
        ]);
      }
      content.append(section);
      if (selectedPoints.length === 1) pointPopup.setLngLat(feature.geometry.coordinates);
    }
    if (content.childElementCount) {
      pointPopup.setDOMContent(content);
    } else {
      pointPopup.remove();
    }
  }

  function updateFitControl() {
    ui["fit-data"].disabled = !window.turf ||
      !visibleFeatures(state.snapshot, state.scenario, pointVisibility()).length;
  }

  function paintMap() {
    if (!state.mapReady) return;
    const map = state.map;
    const { corridors = EMPTY, youbike = EMPTY, bus_vehicles = EMPTY, bus_stops = EMPTY } = state.snapshot || {};
    map.getSource("corridors").setData(painted(corridors, p => corridorColor(p.avg_speed)));
    map.getSource("youbike").setData(pointSourceData(youbike,
      { color: p => bikeColor(p.available_rent, p.active, p.fresh !== false) }));
    map.getSource("bus_vehicles").setData(pointSourceData(bus_vehicles, { vehicle: true }));
    map.getSource("bus_stops").setData(pointSourceData(bus_stops));
    map.getSource("advice-route").setData(state.adviceRoute);
    ui["map-status"].textContent = routeNotice;
    map.setFilter("corridors", scenarioFilter(state.scenario));
    updateFitControl();
    updatePointPopup();
  }

  function showSnapshot(snapshot) {
    state.snapshot = snapshot;
    const sources = Object.values(snapshot.source_status || {});
    const displayCount = snapshot.youbike.features.length;
    const corridorCount = snapshot.corridors.features.filter(f => f.properties.avg_speed != null ||
      f.properties.eta_stalled).length;
    if (state.replayStamp) {
      ui["snapshot-status"].textContent = `回放 ${formatTime(snapshot.timestamp)} · ${corridorCount} 條有觀測走廊 · ${displayCount} 站`;
    } else {
      const stale = sources.filter(source => source.stale).length;
      ui["snapshot-status"].textContent = `即時 ${formatTime(snapshot.timestamp)} · ${corridorCount} 條有觀測走廊 · ${displayCount} 站` +
        (stale ? ` · ${stale} 個來源尚無新鮮資料` : "");
    }
    paintMap();
  }

  async function refreshView() {
    const revision = ++state.viewRevision;
    const url = state.replayStamp ? replayUrl(state.replayStamp) : "/api/live";
    try {
      const snapshot = await getJson(url);
      if (revision === state.viewRevision) showSnapshot(snapshot);
    } catch (error) {
      if (revision === state.viewRevision) ui["snapshot-status"].textContent = error.message;
    }
  }

  function invalidateAdvice() {
    state.adviceRevision++;
    ui["request-advice"].disabled = false;
    ui["advice-result"].replaceChildren();
    state.adviceRoute = EMPTY;
    paintMap();
  }

  function setScenario(mode) {
    state.scenario = mode;
    for (const button of ui["scenario-buttons"].querySelectorAll("button")) {
      button.setAttribute("aria-pressed", String(button.id === mode));
    }
    ui["scenario-info"].textContent = SCENARIOS[mode].info;
    ui["night-fields"].hidden = mode !== "night";
    ui["night-fields"].disabled = mode !== "night";
    invalidateAdvice();
  }

  function setReplay(stamp) {
    pointPopup?.remove();
    state.replayStamp = stamp;
    if (!stamp) ui["replay-slider"].value = "0";
    ui["replay-caption"].textContent = stamp ? formatTime(stamp) :
      (state.stamps.length ? "拖動滑桿選擇快照" : "尚無歷史快照");
    ui["resume-live"].disabled = !stamp;
    invalidateAdvice();
    refreshView();
  }

  function showAdvice(advice) {
    const output = ui["advice-result"];
    output.replaceChildren();
    const title = document.createElement("strong");
    title.textContent = advice.recommendation
      ? `建議在「${advice.recommendation.stop_name}」提前下車`
      : advice.status === "continue_bus" ? "目前建議續搭公車" : "尚無可用轉乘估算";
    output.append(title);
    const details = [["判斷", advice.reason]];
    if (advice.continue_seconds != null) details.push(["續搭估算", `${(advice.continue_seconds / 60).toFixed(1)} 分鐘`]);
    if (advice.recommendation) {
      const r = advice.recommendation;
      details.push(
        ["借車", r.origin_station.name], ["還車", r.destination_station.name],
        ["戶外步行", `${r.walk_to_bike_m} m 至借車站，${r.walk_to_mrt_m} m 至捷運出口`],
        ["單車騎乘", `${(r.ride_seconds / 60).toFixed(1)} 分鐘`], ["預計節省", `${r.saved_minutes} 分鐘`],
      );
      const features = r.points.map((point, i) => ({ type: "Feature", geometry: { type: "Point", coordinates: point },
        properties: { id: i } }));
      if (r.ride_geometry) features.push({ type: "Feature", geometry: r.ride_geometry, properties: {} });
      state.adviceRoute = { type: "FeatureCollection", features };
      if (state.mapReady && window.turf && features.length) {
        state.map.fitBounds(window.turf.bbox(state.adviceRoute), { padding: 65, maxZoom: 16, duration: 450 });
      }
    }
    if (advice.mrt_risk) {
      const risk = advice.mrt_risk;
      const badge = document.createElement("p");
      badge.className = "risk risk-" + risk.level;
      badge.textContent = risk.message;
      output.append(badge);
      if (risk.margin_seconds != null) details.push(["末班車餘裕", `${risk.margin_seconds} 秒`]);
      for (const alternative of Object.values(risk.alternatives || {})) {
        details.push(["深夜替代", alternative.action]);
      }
    }
    putDetails(output, details);
    paintMap();
  }

  ui["scenario-buttons"].addEventListener("click", event => {
    if (event.target.id in SCENARIOS) setScenario(event.target.id);
  });
  let replayDebounce;
  ui["replay-slider"].addEventListener("input", event => {
    const stamp = replayTimestamp(state.stamps, event.target.value);
    clearTimeout(replayDebounce);
    if (!stamp) {
      setReplay(null);
      return;
    }
    ui["replay-caption"].textContent = formatTime(stamp);
    replayDebounce = setTimeout(() => setReplay(stamp), 100);
  });
  ui["resume-live"].addEventListener("click", () => { clearTimeout(replayDebounce); setReplay(null); });
  ui["advice-form"].addEventListener("submit", async event => {
    event.preventDefault();
    invalidateAdvice();
    const revision = state.adviceRevision;
    ui["request-advice"].disabled = true;
    ui["advice-result"].textContent = "計算中…";
    const query = new URLSearchParams(new FormData(ui["advice-form"]));
    if (state.replayStamp) query.set("timestamp", state.replayStamp);
    try {
      const advice = await getJson("/api/bailout-advice?" + query);
      if (revision === state.adviceRevision) showAdvice(advice);
    } catch (error) {
      if (revision === state.adviceRevision) ui["advice-result"].textContent = error.message;
    } finally {
      if (revision === state.adviceRevision) ui["request-advice"].disabled = false;
    }
  });
  ui["fit-data"].addEventListener("click", () => {
    const features = visibleFeatures(state.snapshot, state.scenario, pointVisibility());
    if (features.length && window.turf && state.mapReady) {
      state.map.fitBounds(window.turf.bbox({ type: "FeatureCollection", features }),
                          { padding: 45, maxZoom: 15, duration: 450 });
    }
  });

  async function setupMap() {
    try {
      const [{ bindBasemapControls }] = await Promise.all([
        import("./basemap.mjs"),
        asset("script", "src", "maplibre-gl.js", "https://cdn.jsdelivr.net/npm/maplibre-gl@5.6.1/dist/maplibre-gl.js"),
        asset("link", "href", "maplibre-gl.css", "https://cdn.jsdelivr.net/npm/maplibre-gl@5.6.1/dist/maplibre-gl.css"),
        asset("script", "src", "turf.min.js", "https://cdn.jsdelivr.net/npm/@turf/turf@7.3.0/turf.min.js"),
      ]);
      const neutral = { version: 8, sources: {}, layers: [{ id: "background", type: "background",
        paint: { "background-color": "#20282d" } }] };
      const style = document.body.dataset.offline === "true" ? neutral :
        await getJson("/basemap.style.json").catch(() => neutral);
      style.glyphs ??= "https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf";
      const map = new window.maplibregl.Map({ container: ui.map, style, center: [121.52, 25.045],
        zoom: 11.4, dragPan: true, scrollZoom: true });
      state.map = map;
      map.addControl(new window.maplibregl.NavigationControl({ showCompass: false }), "bottom-right");
      map.on("error", () => { ui["map-status"].textContent = "部分底圖資源無法載入"; });
      map.once("style.load", () => {
        addBusImages(map);
        addMapLayers(map);
        bindPointLayers(map, pointControls, () => {
          updateFitControl();
          updatePointPopup();
        });
        if (style !== neutral) bindBasemapControls(map, ui.basemap, ui["basemap-theme"]);
        state.mapReady = true;
        ui["map-status"].textContent = "";
        paintMap();
        map.on("click", event => {
          const hits = map.queryRenderedFeatures(event.point, { layers: [...POINT_LAYERS, "corridors"] });
          const points = hits.filter(feature => POINT_LAYERS.includes(feature.layer.id));
          if (points.length) {
            const seen = new Map();
            for (const feature of points) {
              const layer = feature.layer.id;
              const id = feature.properties.id ?? feature.id;
              if (id != null) seen.set(JSON.stringify([layer, id]), { layer, id });
            }
            selectedPoints = [...seen.values()];
            const vehicle = points.find(feature => feature.layer.id === "bus_vehicles");
            const routeRevision = ++routeSelectionRevision;
            if (vehicle) {
              routeNotice = "載入公車路線中…";
              ui["map-status"].textContent = routeNotice;
              map.getSource("selected-bus-route").setData(EMPTY);
              loadBusRoutes().then(routeData => {
                if (routeRevision !== routeSelectionRevision) return;
                const selected = selectVehicleRoute(vehicle.properties, routeData);
                map.getSource("selected-bus-route").setData({ type: "FeatureCollection", features: selected.features });
                routeNotice = selected.fallback
                  ? selected.features.length ? "找不到相符方向或支線，已改顯示同路線軌跡。" : "公車調度中或離線，找不到可對應的路線軌跡。"
                  : "";
                ui["map-status"].textContent = routeNotice;
              }).catch(error => {
                if (routeRevision !== routeSelectionRevision) return;
                routeNotice = error.message || "公車路線資料暫不可用";
                ui["map-status"].textContent = routeNotice;
              });
            } else {
              map.getSource("selected-bus-route").setData(EMPTY);
              routeNotice = "";
              ui["map-status"].textContent = "";
            }
            pointPopup?.remove();
            pointPopup = new window.maplibregl.Popup({ closeOnClick: false })
              .setLngLat(event.lngLat).addTo(map);
            updatePointPopup();
            return;
          }
          pointPopup?.remove();
          routeSelectionRevision++;
          map.getSource("selected-bus-route").setData(EMPTY);
          routeNotice = "";
          ui["map-status"].textContent = "";
          const corridor = hits.find(feature => feature.layer.id === "corridors")?.properties;
          if (!corridor) return;
          const node = document.createElement("div");
          const name = document.createElement("strong");
          name.textContent = corridor.name;
          node.append(name);
          putDetails(node, [["車速", corridor.avg_speed == null ? "未知" : `${corridor.avg_speed} km/h`],
                           ["交通狀態", corridor.congested ? "塞車卡關" : "目前未偵測到卡關"]]);
          new window.maplibregl.Popup().setLngLat(event.lngLat).setDOMContent(node).addTo(map);
        });
      });
    } catch {
      ui["map-status"].textContent = "無法顯示地圖，請確認 WebGL 與前端套件已載入。";
    }
  }

  if (new URLSearchParams(location.search).get("offline") === "1") document.body.dataset.offline = "true";
  setScenario("morning");
  refreshView();
  setupMap();
  getJson("/api/replay-catalog").then(({ timestamps }) => {
    state.stamps = timestamps;
    ui["replay-slider"].max = String(timestamps.length);
    ui["replay-slider"].disabled = timestamps.length === 0;
    ui["replay-caption"].textContent = timestamps.length ? "拖動滑桿選擇快照" : "尚無歷史快照";
  }).catch(() => { ui["replay-caption"].textContent = "歷史快照清單暫不可用"; });
  setInterval(() => { if (state.replayStamp === null) refreshView(); }, 45_000);
}

if (typeof module !== "undefined") {
  module.exports = { bikeColor, corridorColor, scenarioFilter, replayUrl, replayTimestamp, visibleFeatures,
    bindPointLayers, vehicleDetails, arrivalDetails, pointSourceData, addMapLayers, selectVehicleRoute };
}
if (typeof document !== "undefined") document.addEventListener("DOMContentLoaded", startDashboard);
