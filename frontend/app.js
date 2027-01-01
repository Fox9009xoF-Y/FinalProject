const SCENARIOS = {
  morning: { kind: "bridge", info: "聚焦跨橋走廊，查詢前方可提前下車的站牌。" },
  parallel: { kind: "arterial", info: "聚焦幹道走廊，依雙北 YouBike 即時借還庫存比較替代路線。" },
  night: { kind: null, info: "顯示全部走廊，填入捷運路線與終點方向以查詢末班車風險。" },
};

const EMPTY = { type: "FeatureCollection", features: [] };
const GRAY = "#858b91";
const POINT_LAYERS = ["bus_vehicles", "bus_stops", "youbike"];
const MRT_LAYERS = ["mrt_routes", "mrt_stations", "mrt_exits"];
const CLICK_POINT_LAYERS = [...POINT_LAYERS, "mrt_stations", "mrt_exits"];
const MRT_LABEL_FIELDS = { mrt_exits: "label", mrt_stations: "name" };
const TRAIN_LAYER = "mrt_schedule_trains";
const MRT_LINE_NAMES = { BR: "文湖線", R: "淡水信義線", G: "松山新店線", O: "中和新蘆線", BL: "板南線", Y: "環狀線" };
const MRT_STATION_WHITE = "#f8fbff";
const LABEL_PAINT = { "text-color": "#fff", "text-halo-color": "#13191d", "text-halo-width": 1 };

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
  if (!identified.length && subrouteUid) {
    identified = inCity.filter(feature => feature.properties.SubRoute === String(subrouteUid));
  }
  if (!identified.length && subroute) identified = inCity.filter(feature => feature.properties.SubRoute &&
    String(feature.properties.SubRoute) === String(subroute));
  if (!identified.length && !subrouteUid && !subroute) {
    const prefix = { "台北市": "TPE", "新北市": "NWT" }[city];
    const routeId = String(vehicle.route_id ?? "");
    if (prefix && /^[1-9][0-9]*$/.test(routeId)) {
      identified = inCity.filter(feature => feature.properties.SubRoute === prefix + routeId);
    }
    if (!identified.length) identified = routeByName;
  }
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

function scheduleView({ status, trains, day_type, lines = {}, arrival = {} }) {
  const openfun = arrival.BL;
  const withOpenFun = openfun?.status === "fresh" && openfun.map_active !== false;
  const sourceTime = withOpenFun && openfun.updated_at;
  const timeLabel = sourceTime && new Intl.DateTimeFormat("zh-TW", {
    timeZone: "Asia/Taipei", month: "numeric", day: "numeric",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  }).format(new Date(sourceTime));
  const blLabel = withOpenFun ? `板南線 歐噴即時到站｜位置推估${timeLabel ? `，更新 ${timeLabel}` : ""}` : "";
  const openfunStatus = { disabled: "歐噴到站未設定", waiting: "等待歐噴到站", missing: "歐噴未回報板南線",
    stale: "歐噴到站已過期", error: "歐噴到站未取得", fresh: "歐噴倒數可用，位置資料不足" };
  const openfunErrors = { unauthorized: "歐噴 token 驗證失敗（401）",
    forbidden: "歐噴 token 無捷運資料權限（403）", rate_limited: "歐噴暫時限制請求（429）",
    timeout: "歐噴連線逾時", network: "歐噴連線失敗", response_format: "歐噴未回傳可用的到站資料",
    upstream: "歐噴服務暫時無法提供到站資料" };
  const otherLines = Object.entries(arrival).filter(([line, data]) => line !== "BL" && data.status === "fresh")
    .map(([line, data]) => `${MRT_LINE_NAMES[line]} ${data.map_active ? "歐噴位置推估" : "歐噴倒數／班表位置"}`);
  const sourceStatus = openfunErrors[openfun?.reason] ?? openfunStatus[openfun?.status];
  const header = [!withOpenFun && sourceStatus, blLabel, ...otherLines].filter(Boolean).join("；");
  const prefix = header ? `${header}；` : "";
  if (status !== "ok") return { status: `${prefix}班表估算｜資料不足，暫無法估算`, rows: [] };
  const rows = trains.map(train => `${train.label}（${train.line ? train.line + "，" : ""}往${train.terminal}）`);
  const estimatedCount = trains.filter(train => !train.position_kind).length;
  const summary = estimatedCount ? `${day_type === "holiday" ? "假日" : "平日"}班表，${estimatedCount} 班` : "目前無可估算列車";
  const missing = Object.keys(lines).filter(line => lines[line] === "unavailable" &&
    !arrival[line]?.map_active).map(line => MRT_LINE_NAMES[line] || line);
  return { status: `${prefix}班表估算｜${summary}${missing.length ? `；${missing.join("、")}資料不足` : ""}`, rows };
}

function keepMissingTrains(previous, result, secondsSinceReceived) {
  const previousTime = Date.parse(previous.server_time);
  if (!Number.isFinite(previousTime)) return result;
  const nextTime = Date.parse(result.server_time);
  const seconds = Number.isFinite(nextTime) ? (nextTime - previousTime) / 1000 : secondsSinceReceived;
  const elapsed = result.elapsed ?? previous.elapsed + seconds;
  const serverTime = previousTime + seconds * 1000;
  const shift = elapsed - (previous.elapsed + seconds);
  const present = new Set(result.trains.map(train => train.id));
  const observedNumbers = new Set(result.trains.filter(train => train.source === "openfun" && train.train_number)
    .map(train => `${train.line_id}/${train.train_number}`));
  const retained = [];
  for (const train of previous.trains) {
    if (train.source !== "openfun" || present.has(train.id) ||
        observedNumbers.has(`${train.line_id}/${train.train_number}`)) continue;
    const expires = elapsed + (Date.parse(train.updated_at) + 90_000 - serverTime) / 1000;
    if (!Number.isFinite(expires) || expires <= elapsed) continue;
    const waiting = "｜位置待更新";
    const label = train.pending_until == null ? train.label + waiting : train.label;
    const motion = train.motion?.map(window => ({ ...window, start: window.start + shift,
      end: window.end + shift, label: train.pending_until == null ? window.label + waiting : window.label }));
    const last = motion?.at(-1);
    if (last && last.end < expires) {
      motion.push({ start: last.end, end: expires, from: last.to, to: last.to, label, heading: last.heading });
    }
    retained.push({ ...train, label, motion, pending_until: expires });
  }
  return { ...result, server_time: result.server_time ?? new Date(serverTime).toISOString(),
    elapsed, trains: [...result.trains, ...retained] };
}

const METERS_PER_DEGREE = 111_320;
const MAX_TRACK_SNAP_METERS = 350;

function trackSegmentLength(a, b) {
  const scale = Math.cos((a[1] + b[1]) * Math.PI / 360);
  return Math.hypot((b[0] - a[0]) * scale * METERS_PER_DEGREE,
    (b[1] - a[1]) * METERS_PER_DEGREE);
}

function projectToTrack(point, coordinates) {
  let distanceAlong = 0;
  let best;
  for (let i = 1; i < coordinates.length; i++) {
    const a = coordinates[i - 1], b = coordinates[i];
    const scale = Math.cos((a[1] + b[1] + point[1]) * Math.PI / 540);
    const dx = (b[0] - a[0]) * scale * METERS_PER_DEGREE;
    const dy = (b[1] - a[1]) * METERS_PER_DEGREE;
    const px = (point[0] - a[0]) * scale * METERS_PER_DEGREE;
    const py = (point[1] - a[1]) * METERS_PER_DEGREE;
    const lengthSq = dx * dx + dy * dy;
    const fraction = lengthSq ? Math.max(0, Math.min(1, (px * dx + py * dy) / lengthSq)) : 0;
    const coordinate = [a[0] + (b[0] - a[0]) * fraction, a[1] + (b[1] - a[1]) * fraction];
    const segmentLength = Math.sqrt(lengthSq);
    const separation = Math.hypot(px - dx * fraction, py - dy * fraction);
    if (!best || separation < best.separation) {
      best = { coordinate, separation, nextVertex:i, distanceAlong: distanceAlong + segmentLength * fraction };
    }
    distanceAlong += segmentLength;
  }
  return best;
}

function motionTrackPath(motion, tracks) {
  if (!motion.from || !motion.to) return null;
  const directLength = trackSegmentLength(motion.from, motion.to);
  let best;
  for (const path of tracks) {
    if (path.length < 2) continue;
    const start = projectToTrack(motion.from, path);
    const end = projectToTrack(motion.to, path);
    if (!start || !end || start.separation > MAX_TRACK_SNAP_METERS || end.separation > MAX_TRACK_SNAP_METERS) continue;
    const pathLength = Math.abs(end.distanceAlong - start.distanceAlong);
    if (directLength > 20 && (pathLength < directLength * 0.4 || pathLength > directLength * 4 + 200)) continue;
    const score = start.separation + end.separation + Math.abs(pathLength - directLength) * 0.05;
    if (best && score >= best.score) continue;
    const low = Math.min(start.distanceAlong, end.distanceAlong);
    const high = Math.max(start.distanceAlong, end.distanceAlong);
    const middle = [];
    let along = 0;
    for (let i = 1; i < path.length; i++) {
      along += trackSegmentLength(path[i - 1], path[i]);
      if (along > low + 0.01 && along < high - 0.01) middle.push(path[i]);
    }
    if (start.distanceAlong > end.distanceAlong) middle.reverse();
    best = { score, path: [start.coordinate, ...middle, end.coordinate] };
  }
  return best?.path ?? null;
}

function nearestTrackCoordinate(point, tracks) {
  let best;
  for (const path of tracks) {
    const projected = path.length > 1 && projectToTrack(point, path);
    if (projected && (!best || projected.separation < best.separation)) best = projected;
  }
  return best?.separation <= MAX_TRACK_SNAP_METERS ? best.coordinate : null;
}

function trackPosition(path, progress) {
  const lengths = path.slice(1).map((point, index) => trackSegmentLength(path[index], point));
  const total = lengths.reduce((sum, length) => sum + length, 0);
  if (!total) return { coordinate: path[0], heading: undefined };
  let remaining = total * Math.max(0, Math.min(1, progress));
  for (let i = 0; i < lengths.length; i++) {
    if (remaining <= lengths[i] || i === lengths.length - 1) {
      const fraction = lengths[i] ? remaining / lengths[i] : 0;
      const a = path[i], b = path[i + 1];
      const latitude = (a[1] + b[1]) / 2;
      const east = (b[0] - a[0]) * Math.cos(latitude * Math.PI / 180);
      const north = b[1] - a[1];
      const heading = (Math.atan2(east, north) * 180 / Math.PI + 360) % 360;
      return { coordinate: [a[0] + (b[0] - a[0]) * fraction, a[1] + (b[1] - a[1]) * fraction], heading };
    }
    remaining -= lengths[i];
  }
  return { coordinate: path.at(-1), heading: undefined };
}

function prepareMetroTrainTracks(snapshot, routeData) {
  const tracks = new Map((routeData?.features || []).map(route => [route.id ?? route.properties?.code,
    route.geometry?.type === "LineString" ? [route.geometry.coordinates] : route.geometry?.coordinates || []]));
  return { ...snapshot, trackRoutesApplied: true, trains: (snapshot.trains || []).map(train => {
    const lineTracks = tracks.get(train.line_id) || [];
    return { ...train,
      trackStation: train.coordinates ? nearestTrackCoordinate(train.coordinates, lineTracks) : null,
      motion: train.motion?.map(motion => ({ ...motion, trackPath: motionTrackPath(motion, lineTracks) })) };
  }) };
}

function trainPositions(snapshot, elapsed) {
  const features = [];
  const retainedScopes = new Set(snapshot.trains.filter(train => elapsed < train.pending_until)
    .map(train => train.scope ?? train.line_id));
  for (const train of snapshot.trains) {
    if (train.pending_until != null && elapsed >= train.pending_until) continue;
    if (train.source !== "openfun" && retainedScopes.has(train.scope ?? train.line_id)) continue;
    let coordinates = train.coordinates;
    let label = train.label;
    let heading = train.heading;
    let badge = `${train.line_id} 班表推估`;
    if (!train.position_kind || train.motion) {
      const motion = train.motion.find(window => window.start <= elapsed && elapsed < window.end);
      if (!motion) continue;
      const progress = (elapsed - motion.start) / (motion.end - motion.start);
      if (snapshot.trackRoutesApplied) {
        if (!motion.trackPath) continue;
        const position = trackPosition(motion.trackPath, progress);
        coordinates = position.coordinate;
        heading = position.heading ?? motion.heading ?? heading;
      } else {
        coordinates = motion.from.map((start, axis) => start + (motion.to[axis] - start) * progress);
      }
      label = motion.label;
      if (!snapshot.trackRoutesApplied) heading = motion.heading ?? heading;
      badge = train.source === "openfun" ? `${train.line_id} 歐噴｜站間推估` : `${train.line_id} 班表推估`;
    } else if (train.source === "openfun") {
      if (snapshot.trackRoutesApplied) {
        if (!train.trackStation) continue;
        coordinates = train.trackStation;
      }
      badge = `${train.line_id} 歐噴｜列車進站`;
    }
    features.push({
      type: "Feature", id: train.id, geometry: { type: "Point", coordinates },
      properties: { color: train.color, label, badge, line_id: train.line_id,
        ...(Number.isFinite(heading) ? { heading } : {}),
        line: train.line, terminal: train.terminal, updated_at: train.updated_at ?? "",
        atStation: train.source === "openfun" && train.position_kind === "station" && train.pending_until == null,
        train_number: train.train_number ?? "" },
    });
  }
  return { type: "FeatureCollection", features };
}

function bindCrowdingEmbed(control, frame, link) {
  control.addEventListener("change", () => {
    frame.title = `${control.selectedOptions[0].textContent.trim()}擁擠程度`;
    frame.src = control.value;
    link.href = control.value;
  });
}

function visibleFeatures(snapshot, mode, visible = {}) {
  const data = snapshot || {};
  const kind = SCENARIOS[mode]?.kind;
  const corridors = (data.corridors || EMPTY).features.filter(feature => !kind || feature.properties.kind === kind);
  return corridors.concat([...POINT_LAYERS, ...MRT_LAYERS]
    .flatMap(id => visible[id] === false ? [] : (data[id] || EMPTY).features));
}

function bindPointLayers(map, controls, onChange, ids = POINT_LAYERS) {
  for (const id of ids) {
    const input = controls[id];
    const update = () => {
      const visibility = input.checked ? "visible" : "none";
      map.setLayoutProperty(id, "visibility", visibility);
      if (MRT_LABEL_FIELDS[id]) map.setLayoutProperty(`${id}_labels`, "visibility", visibility);
    };
    input.addEventListener("change", () => { update(); onChange(); });
    input.disabled = false;
    update();
  }
}

function bindMetroView(button, controls, onChange, startInMetro = false) {
  let metroOnly = false;
  button.addEventListener("click", () => {
    metroOnly = !metroOnly;
    for (const [id, input] of Object.entries(controls)) {
      const checked = !metroOnly || MRT_LAYERS.includes(id);
      if (input.checked === checked) continue;
      input.checked = checked;
      input.dispatchEvent(new Event("change"));
    }
    button.textContent = metroOnly ? "恢復預設圖層" : "只看捷運";
    onChange(metroOnly);
  });
  button.disabled = false;
  if (startInMetro) button.click();
}

function metroFitPadding(mapWidth, legendWidth) {
  return { top: 68, right: Math.min(legendWidth + 20, Math.max(24, mapWidth - 124)), bottom: 36, left: 24 };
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
  return arrivals.map(({ route_name, direction, eta_seconds, adjusted_eta_seconds, status }) => [
    `${route_name} ${directionLabel(direction)}`,
    adjusted_eta_seconds != null ? `約 ${Math.ceil(adjusted_eta_seconds / 60)} 分鐘（GPS 修正）` :
      eta_seconds == null ? statuses[status] ?? "暫無預估" :
      eta_seconds === 0 ? "即將到站" : `約 ${Math.ceil(eta_seconds / 60)} 分鐘`,
  ]);
}

async function getJson(path, options = {}) {
  const response = await fetch(path, { cache: "no-store", ...options });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw Error(typeof error.detail === "string" ? error.detail : `HTTP ${response.status}`);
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

function addVehicleImages(map, prefix, color, outlineColor) {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 40;
  const ctx = canvas.getContext("2d");
  ctx.scale(2, 2);
  ctx.fillStyle = color;
  ctx.strokeStyle = outlineColor;
  ctx.lineWidth = 1.2;
  ctx.lineJoin = "round";
  for (const [id, outline] of [
    ["arrow", [[5, 15], [5, 7], [3, 7], [10, 1], [17, 7], [15, 7], [15, 15]]],
    ["square", [[5, 5], [15, 5], [15, 15], [5, 15]]],
  ]) {
    ctx.clearRect(0, 0, 20, 20);
    ctx.beginPath();
    ctx.moveTo(...outline[0]);
    for (const vertex of outline.slice(1)) ctx.lineTo(...vertex);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
    map.addImage(`${prefix}-${id}`, ctx.getImageData(0, 0, canvas.width, canvas.height), { pixelRatio: 2 });
  }
}

function addStationSplitImages(map, stations) {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 20;
  const ctx = canvas.getContext("2d");
  for (const { properties: { color, secondary_color: lower } } of stations.features) {
    const id = `mrt-station-${color}-${lower}`;
    if (!lower || map.hasImage(id)) continue;
    ctx.clearRect(0, 0, 20, 20);
    ctx.save();
    ctx.beginPath();
    ctx.arc(10, 10, 10, 0, Math.PI * 2);
    ctx.clip();
    ctx.fillStyle = color;
    ctx.fillRect(0, 0, 20, 10);
    ctx.fillStyle = lower;
    ctx.fillRect(0, 10, 20, 10);
    ctx.restore();
    map.addImage(id, ctx.getImageData(0, 0, 20, 20), { pixelRatio: 2 });
  }
}

function pointLabelLayout(field, offset) {
  return { "text-field": ["get", field], "text-font": ["Noto Sans Regular"], "text-size": 12,
    "text-anchor": "bottom", "text-offset": [0, offset], "text-rotation-alignment": "viewport",
    "text-allow-overlap": false };
}

function updateMetroStationStyle(map, controls) {
  const colored = !controls.mrt_routes.checked;
  map.setPaintProperty("mrt_stations", "circle-color", colored ? ["get", "color"] : MRT_STATION_WHITE);
  map.setLayoutProperty("mrt_station_splits", "visibility", colored && controls.mrt_stations.checked ? "visible" : "none");
}

function addMapLayers(map) {
  for (const id of ["corridors", "advice-route", "selected-bus-route", ...POINT_LAYERS, ...MRT_LAYERS, TRAIN_LAYER]) {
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
      ...pointLabelLayout("route_name", -0.9), "text-optional": true,
    },
    paint: LABEL_PAINT,
  });
  map.addLayer({
    id: "mrt_routes", type: "line", source: "mrt_routes",
    layout: { "line-cap": "round", "line-join": "round" },
    paint: { "line-color": ["get", "color"], "line-width": 4 },
  });
  map.addLayer({
    id: "mrt_exits", type: "circle", source: "mrt_exits",
    paint: { "circle-color": "#d5adff", "circle-radius": ["interpolate", ["linear"], ["zoom"], 9, 1, 11, 1.6, 16, 5],
      "circle-stroke-color": "#29203d", "circle-stroke-width": ["interpolate", ["linear"], ["zoom"], 9, 0.4, 15, 1] },
  });
  map.addLayer({
    id: "mrt_stations", type: "circle", source: "mrt_stations",
    paint: { "circle-color": MRT_STATION_WHITE, "circle-radius": ["interpolate", ["linear"], ["zoom"], 9, 1.8, 11, 3, 14, 5],
      "circle-stroke-color": "#263648", "circle-stroke-width": ["interpolate", ["linear"], ["zoom"], 9, 0.7, 14, 2] },
  });
  map.addLayer({
    id: "mrt_station_splits", type: "symbol", source: "mrt_stations",
    filter: ["!=", ["get", "secondary_color"], ""],
    layout: { visibility: "none",
      "icon-image": ["concat", "mrt-station-", ["get", "color"], "-", ["get", "secondary_color"]],
      "icon-size": ["interpolate", ["linear"], ["zoom"], 9, 0.36, 11, 0.6, 14, 1],
      "icon-allow-overlap": true, "icon-ignore-placement": true },
  });
  for (const [id, field] of Object.entries(MRT_LABEL_FIELDS)) {
    map.addLayer({ id: `${id}_labels`, type: "symbol", source: id,
      layout: pointLabelLayout(field, -0.64), paint: LABEL_PAINT });
  }
  map.addLayer({ id: TRAIN_LAYER, type: "symbol", source: TRAIN_LAYER, layout: {
    "icon-image": ["coalesce",
      ["image", ["concat", "metro-", ["get", "color"], "-", ["case", ["has", "heading"], "arrow", "square"]]],
      ["image", ["case", ["has", "heading"], "bus-arrow", "bus-square"]]],
    "icon-rotate": ["coalesce", ["get", "heading"], 0],
    "icon-rotation-alignment": "map", "icon-allow-overlap": true, "icon-ignore-placement": true,
  } });
  map.addLayer({ id: `${TRAIN_LAYER}_labels`, type: "symbol", source: TRAIN_LAYER,
    layout: { ...pointLabelLayout("line_id", -0.85), "text-allow-overlap": true }, paint: LABEL_PAINT });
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
    if (!vehicle) {
      for (const key of ["name", "label"]) {
        if (properties[key] != null && properties[key] !== "") display[key] = properties[key];
      }
    }
    if (vehicle) {
      display.route_name = properties.route_name;
      for (const key of ["RouteName", "SubRoute", "SubRouteUID", "route_id", "direction", "Direction", "city"]) {
        if (properties[key] != null && properties[key] !== "") display[key] = properties[key];
      }
      if (Number.isFinite(properties.heading)) display.heading = properties.heading;
    }
    return { ...feature, properties: display };
  }) };
}

function mapHits(map, point) {
  const labels = Object.keys(MRT_LABEL_FIELDS).map(id => `${id}_labels`);
  const hits = map.queryRenderedFeatures(point, { layers: [...CLICK_POINT_LAYERS, ...labels, "corridors", "mrt_routes"] });
  if (hits.length) return hits;
  const { x, y } = point;
  return map.queryRenderedFeatures([[x - 6, y - 6], [x + 6, y + 6]], { layers: ["mrt_exits"] });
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

function formatJourneyDuration(seconds) {
  const minutes = Math.max(0, Math.round((Number(seconds) || 0) / 60));
  if (minutes < 60) return `${minutes} 分鐘`;
  return `${Math.floor(minutes / 60)} 小時 ${minutes % 60} 分鐘`;
}

function remainingOptions(route, fresh) {
  const [reached, ...tail] = route.legs;
  if (!tail.length) return [];
  const legs = tail.map(l => ({ ...l, end: l.end - reached.end, ...(l.depart == null ? {} : {depart:l.depart-reached.end}) }));
  const old = { legs, degraded: route.degraded, seconds: legs.at(-1).end, original: true, missing: legs.filter(l => l.missing).length };
  const key = r => JSON.stringify(r.legs.map(l => [l.mode.split(" 往")[0], l.name, l.point, l.path]));
  const next = fresh[0];
  if (!next) return [old];
  if (key(old) === key(next)) return [next];
  return [old, next];
}

function watchTrip(tick, start = setInterval, stop = clearInterval) {
  const id = start(tick, 180000);
  return () => stop(id);
}

function sourceWarnings(name, data) {
  if (name === "metro") {
    const reasons = {unauthorized:"驗證失敗（401）", forbidden:"權限不足（403）",
      rate_limited:"超過流量限制（429）", network:"連線失敗", timeout:"連線逾時",
      response_format:"來源格式錯誤", upstream:"來源服務異常"};
    const failure = Object.values(data.arrival ?? {}).find(line => line.status === "error");
    if (failure) return reasons[failure.reason] ?? "到站資料暫時無法取得";
    return data.status === "unavailable" ? "班表暫時無法取得" : "";
  }
  const feeds = {buses:"公車定位", bus_vehicles:"公車圖層", etas:"公車到站",
    bus_stops:"公車站牌", taipei:"臺北 YouBike", new_taipei:"新北 YouBike"};
  return Object.entries(data.source_status ?? {}).filter(([, source]) => source.error)
    .map(([id, source]) => feeds[id] + " " + source.error.replaceAll("TimeoutError", "連線逾時")
      .replaceAll("new_taipei", "新北").replaceAll("taipei", "臺北")).join("、");
}

function dashboardUpdates(status, renderLive, renderMetro) {
  const labels = {live: "公車／YouBike", metro: "捷運", stream: "即時推播"};
  const errors = new Map();
  function report(name, message) {
    if (message) errors.set(name, labels[name] + "：" + message);
    else errors.delete(name);
    status.textContent = [...errors.values()].join(" · ");
  }
  function error(name, cause) {
    let message = cause.message;
    if (cause.name === "AbortError") message = "請求逾時";
    if (cause instanceof SyntaxError) message = "回應不是有效的 JSON，請確認登入狀態";
    if (cause instanceof TypeError) message = "網路連線失敗";
    report(name, message);
  }
  function apply(name, data, valid, render) {
    if (!valid) {
      report(name, "資料格式錯誤");
      return;
    }
    try {
      render(data);
      report(name, sourceWarnings(name, data));
    } catch {
      report(name, "畫面更新失敗");
    }
  }
  return {
    error,
    connected: () => report("stream", ""),
    live(data) {
      const valid = [...POINT_LAYERS, "corridors"].every(key =>
        Array.isArray(data?.[key]?.features) && data[key].features.every(f => f?.properties && f.geometry));
      apply("live", data, valid, renderLive);
    },
    metro(data) {
      const valid = Array.isArray(data?.trains) && data.trains.every(train => train?.id != null &&
        (Array.isArray(train.motion) || (train.position_kind === "station" && Array.isArray(train.coordinates))));
      apply("metro", data, valid, renderMetro);
    },
  };
}

function pollSnapshot(path, interval, display, showError) {
  let pending = null;
  async function refresh() {
    if (pending) return;
    const controller = new AbortController();
    pending = controller;
    const timeout = setTimeout(() => controller.abort(), 30000);
    try {
      const snapshot = await getJson(path, { signal: controller.signal });
      if (!controller.signal.aborted) display(snapshot);
    } catch (error) {
      if (pending) showError(error);
    } finally {
      clearTimeout(timeout);
      pending = null;
    }
  }
  refresh();
  const timer = setInterval(refresh, interval);
  return () => {
    clearInterval(timer);
    pending?.abort();
    pending = null;
  };
}

function subscribeDashboard(showLive, showMetro, showError, connect, connected = () => {}) {
  let stopPolling;
  function startPolling() {
    if (stopPolling) return;
    const stopLive = pollSnapshot("/api/live", 45000, showLive, error => showError("live", error));
    const stopMetro = pollSnapshot("/api/mrt-schedule", 5000, showMetro, error => showError("metro", error));
    stopPolling = () => {
      stopLive();
      stopMetro();
      stopPolling = undefined;
    };
  }

  const hostname = globalThis.location?.hostname ?? "";
  if (hostname.endsWith(".trycloudflare.com") || (!connect && typeof EventSource === "undefined")) {
    startPolling();
    return;
  }
  const openStream = connect ?? (url => new EventSource(url));
  const stream = openStream("/api/live-stream");
  for (const [name, display] of [["live", showLive], ["metro", showMetro]]) {
    stream.addEventListener(name, event => {
      let snapshot;
      try {
        snapshot = JSON.parse(event.data);
      } catch (error) {
        showError(name, error);
        startPolling();
        return;
      }
      stopPolling?.();
      connected();
      display(snapshot);
    });
  }
  stream.addEventListener("error", () => {
    showError("stream", Error("連線中斷，暫用輪詢"));
    startPolling();
  });
}

function shiftLeg(leg, delta) {
  const shifted = {...leg, end:leg.end + delta};
  if (leg.depart != null) shifted.depart = leg.depart + delta;
  return shifted;
}

// 候車與非大眾運輸不做定位。每次上車各有獨立的識別碼，避免換車時沿用前一班。
function currentRide(route, elapsed) {
  const leg = route.legs.find(l => elapsed < l.end);
  return leg && leg.depart <= elapsed && /^(公車|捷運) /.test(leg.mode) ? leg : null;
}

function rideObservation(ride,f,now,lock) {
  const bus = ride.mode.startsWith("公車 ");
  const [,line,terminal] = ride.mode.match(/^捷運 (\S+) 往(.+)$/) || [];
  const p = f.properties;
  const key = bus ? f.id : p.train_number;
  if (!key || (lock && key !== lock.key)) return null;
  if (bus ? (!p.vehicle_id || !String(key).startsWith(ride.city + ":") ||
      p.route_id !== ride.route_id || p.direction !== ride.direction)
    : (!line || p.line_id !== line || p.terminal !== terminal)) return null;
  const age = (now - Date.parse(bus ? p.located_at : p.updated_at)) / 1000;
  if (!(age >= -5 && age <= 90)) return null;
  const point = f.geometry.coordinates;
  return {key,point,age};
}

// 位置只能用同方向的班次，捷運動畫的預估抵站不代表實際進站。
function observedArrival(route, elapsed, now, vehicles, locks) {
  const index = route.legs.findIndex(l => l.ride_id != null && /^(公車|捷運) /.test(l.mode));
  if (index < 0) return -1;
  const leg = route.legs[index];
  if (elapsed < leg.depart) return -1;
  const feed = vehicles(leg);
  const id = leg.ride_id;
  if (!locks.has(id)) {
    // 允許實際車輛晚於班表抵達，仍只配對本段的班次。
    locateRide(route, Math.min(elapsed, leg.end - .001), now, feed, locks);
  }
  const lock = locks.get(id);
  if (!lock) return -1;
  const bus = leg.mode.startsWith("公車 ");
  for (const f of feed) {
    const observation = rideObservation(leg,f,now,lock);
    if (!observation) continue;
    const {point,age} = observation;
    const stamp = now - age*1000;
    if (elapsed-age < leg.depart-5 || stamp <= (lock.used ?? -Infinity)) continue;
    if (!bus && !f.properties.atStation) continue;
    let reached = -1;
    let nearest = bus ? 35 : 120;
    // 低頻 GPS 可能已經跳過一站，只能沿同一班車的連續站序前進。
    for (let j=index; j<route.legs.length; j++) {
      const next = route.legs[j];
      if (next.ride_id !== id || next.mode !== leg.mode) break;
      if (j>index && elapsed-age < next.depart-15) break;
      const distance = trackSegmentLength(point,next.point);
      if (distance < nearest) {
        nearest = distance;
        reached = j;
      }
    }
    if (reached >= index) {
      lock.used = stamp;
      return reached;
    }
  }
  return -1;
}

function locateRide(route, elapsed, now, features, locks) {
  const ride = currentRide(route, elapsed);
  if (!ride) return null;
  const bus = ride.mode.startsWith("公車 ");
  const id = ride.ride_id;
  const lock = locks.get(id);
  const candidates = [];
  for (const f of features) {
    const observation = rideObservation(ride,f,now,lock);
    if (!observation) continue;
    const {key,point,age} = observation;
    let match;
    for (const [i,l] of route.legs.entries()) {
      if (l.ride_id !== id || l.mode !== ride.mode || (lock?.route === route && i < lock.index)) continue;
      const pos = projectToTrack(point,l.path);
      if (!pos || pos.separation > (bus ? 100 : 160)) continue;
      const length = l.path.reduce((n,pt,j) => j ? n + trackSegmentLength(l.path[j-1],pt) : 0,0);
      if (!length) continue;
      const wait = Math.max(0,Math.round((l.end-l.depart)*(1-pos.distanceAlong/length)));
      const drift = Math.abs(l.end-wait - (elapsed - (bus ? age : 0)));
      if (!lock && drift > 90) continue;
      const score = pos.separation + drift * .7;
      if (!match || score < match.score) match = {key,i,pos,wait,score};
    }
    if (match) candidates.push(match);
  }
  candidates.sort((a,b) => a.score-b.score);
  const best = candidates[0];
  if (!best || (candidates[1] && candidates[1].score-best.score < 15)) return null;
  const {i,pos,wait,key} = best;
  locks.set(id,{key,index:i,route,used:lock?.used});
  const segment = route.legs[i];
  // 站間裁短後的起點不能當成下車站，只有真正的停靠站可直接轉乘。
  if (!segment.inMotion && pos.distanceAlong <= 12 && segment.board) {
    const legs = route.legs.slice(i).map(l=>shiftLeg(l,-segment.depart));
    return {stop:segment.board,point:segment.board,wait:0,prefix:[],key,id,
      original:{...route,original:true,legs,seconds:route.seconds-segment.depart,
        missing:legs.filter(l=>l.missing).length}};
  }
  const prefix = wait ? [{...segment,inMotion:true,depart:0,end:wait,board:pos.coordinate,
    path:[pos.coordinate,...segment.path.slice(pos.nextVertex)]}] : [];
  const tail = route.legs.slice(i+1).map(l=>shiftLeg(l,wait-segment.end));
  const legs = [...prefix,...tail];
  const original = {...route,original:true,legs,seconds:route.seconds+wait-segment.end,
    missing:legs.filter(l=>l.missing).length};
  return {stop:segment.point,point:pos.coordinate,wait,prefix,original,key,id};
}

function fasterOption(location, fresh) {
  const {original,wait,prefix} = location;
  if (!fresh || fresh.degraded || fresh.seconds + wait >= original.seconds) return null;
  const legs = [...prefix,...fresh.legs.map(l=>shiftLeg(l,wait))];
  const signature = steps => JSON.stringify(steps.map(l=>[l.mode,l.route_id,l.direction,l.name,l.point]));
  if (signature(legs) === signature(original.legs)) return null;
  // 新建議從下一站重新編號，和正在搭的這一班分開。
  for (const leg of legs.slice(prefix.length)) {
    if (leg.ride_id != null) leg.ride_id = "next:" + leg.ride_id;
  }
  return {...fresh,legs,seconds:fresh.seconds+wait};
}

function transferText(route,index) {
  const stop=route.legs[index-1];
  const lines=["在"+(index===1?"下一站":"第 "+index+" 站")+"「"+stop.name+"」下車，約 "+Math.ceil(stop.end/60)+" 分鐘後"];
  for (let i=index;i<route.legs.length;i++) {
    const leg=route.legs[i];
    if (leg.mode==="步行") {
      const seconds=leg.walk_seconds ?? leg.end-route.legs[i-1].end;
      lines.push("步行至「"+leg.name+"」（走 "+minutesAndSeconds(seconds)+"）");
    } else if (leg.mode==="YouBike") {
      lines.push("騎 YouBike 至「"+leg.name+"」還車");
    } else {
      const station=route.legs[i-1].name;
      while (i+1<route.legs.length && route.legs[i+1].ride_id===leg.ride_id && route.legs[i+1].mode===leg.mode) i++;
      lines.push("於「"+station+"」轉乘"+leg.mode+"，至「"+route.legs[i].name+"」下車");
    }
  }
  return lines.map((x,i)=>(i+1)+". "+x).join("\n");
}

// 舊版只回傳下一站的選項。僅當剩餘行程完全同車，才可用沿線距離重建估算。
function singleRideEstimate(here,next) {
  const legs=here.original.legs;
  if (!here.wait || !legs.length || legs.some(l=>l.ride_id!==here.id || !l.path?.length)) return null;
  let seconds=0;
  const steps=legs.map((l,i)=>{
    const depart=seconds;
    seconds+=i ? Math.ceil(l.path.slice(1).reduce((n,p,k)=>n+trackSegmentLength(l.path[k],p),0)/6)+15 : here.wait;
    return {...l,depart,end:seconds};
  });
  const original={...here.original,legs:steps,seconds};
  const alternative=fasterOption({...here,original},next);
  return {original,alternative,alight:1,estimated:true};
}

function isViaStop(leg, next) {
  return !!next && leg.ride_id != null && leg.ride_id === next.ride_id &&
    /^(公車|捷運) /.test(leg.mode) && leg.mode === next.mode &&
    leg.direction === next.direction && leg.route_id === next.route_id && leg.city === next.city;
}

function minutesAndSeconds(seconds) {
  const total = Math.ceil(seconds);
  return Math.floor(total / 60) + " 分 " + total % 60 + " 秒";
}

function stepInstruction(legs, index, via, detail) {
  const leg = legs[index], next = legs[index + 1];
  if (via) return leg.name;
  const transit = mode => /^(公車|捷運) /.test(mode);
  const walk = leg.mode === "步行";
  let text;
  if (walk) {
    text = !next && index > 0 ? "抵達" + leg.name : "步行至" + leg.name;
  } else if (leg.mode === "YouBike") {
    text = leg.name + "還車";
  } else if (transit(leg.mode)) {
    text = leg.name + "下車";
  } else {
    text = leg.mode + " → " + leg.name;
  }
  text += detail;
  if (!next) return text;
  if (next.mode === "步行") {
    if (walk) return text;
    const after = legs[index + 2];
    const transfer = transit(after?.mode) ? " → 轉乘" + after.mode :
      after?.mode === "YouBike" ? " → 租借 YouBike" : "";
    return text + " → 步行至" + next.name + transfer;
  }
  if (next.mode === "YouBike") return text + " → 租借 YouBike";
  if (transit(next.mode)) {
    return text + (walk ? " → 搭乘" : " → 轉乘") + next.mode;
  }
  return text;
}

function busInfoPanel(panel, body, close, resize) {
  panel.hidden = false;
  resize();
  function remove() {
    if (panel.hidden) return;
    panel.hidden = true;
    body.replaceChildren();
    resize();
  }
  close.onclick = remove;
  return {
    isOpen: () => !panel.hidden,
    setDOMContent: content => body.replaceChildren(content),
    remove
  };
}

function panelSymbol(button, open, name) {
  if (!button) return;
  button.textContent = open ? "[-]" : "[+]";
  button.setAttribute("aria-expanded", String(open));
  button.setAttribute("aria-label", (open ? "收合" : "展開") + name);
}

function bindRoutePanel(button, panel, resize, mobile) {
  panelSymbol(mobile, !panel.hidden, "側欄");
  button.onclick = () => {
    panel.hidden = !panel.hidden;
    button.setAttribute("aria-expanded", String(!panel.hidden));
    button.textContent = panel.hidden ? "展開側欄" : "收合側欄";
    panelSymbol(mobile, !panel.hidden, "側欄");
    resize();
  };
  if (mobile) mobile.onclick = button.onclick;
}

function bindLayerPanel(toggle, legend, mobile) {
  function expand(open) {
    legend.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    toggle.textContent = open ? "收合" : "圖層";
    panelSymbol(mobile, open, "圖層");
  }
  expand(!legend.hidden);
  toggle.onclick = () => expand(legend.hidden);
  if (mobile) mobile.onclick = toggle.onclick;
  return expand;
}

// SSE 與輪詢都只讀同一個工作，斷線時不重新送出起終點。
async function progressiveTrip(path, query, signal, receive) {
  const {id} = await getJson(path + "?" + query, {method:"POST"});
  const url = path + "/jobs/" + encodeURIComponent(id);
  let version = 0, done = false;
  const remove = () => { fetch(url, {method:"DELETE", keepalive:true}).catch(()=>{}); };
  if (signal.aborted) { remove(); return; }
  signal.addEventListener("abort", remove, {once:true});
  function accept(frame) {
    if (signal.aborted || frame.version <= version) return;
    version = frame.version;
    done = frame.done;
    if (frame.detail) throw Error(frame.detail);
    if (frame.options?.length) receive(frame);
  }
  try {
    if (!window.location?.hostname.endsWith(".trycloudflare.com") && window.EventSource) {
      await new Promise((resolve, reject) => {
        let stream, timeout, closed = false;
        function finish(error) {
          if (closed) return;
          closed = true;
          clearTimeout(timeout);
          stream?.close();
          signal.removeEventListener("abort", fallback);
          if (error) reject(error); else resolve();
        }
        const fallback = () => finish();
        try { stream = new window.EventSource(url + "/events"); }
        catch { fallback(); return; }
        signal.addEventListener("abort", fallback, {once:true});
        timeout = setTimeout(fallback, 4000);
        stream.onerror = fallback;
        stream.onmessage = event => {
          if (closed) return;
          clearTimeout(timeout);
          timeout = setTimeout(fallback, 9000);
          try {
            accept(JSON.parse(event.data));
            if (done) finish();
          } catch (error) { finish(error); }
        };
      });
    }
    let failures = 0;
    while (!done && !signal.aborted) {
      let frame;
      try {
        frame = await getJson(url + "?after=" + version, {signal});
        failures = 0;
      } catch (error) {
        if (signal.aborted || ++failures > 2) throw error;
        await new Promise(resolve => setTimeout(resolve, 500 * failures));
        continue;
      }
      accept(frame);
    }
  } finally {
    signal.removeEventListener("abort", remove);
    if (!signal.aborted) remove();
  }
}

function placeTitle(place) {
  return place.branch ? place.name + " · " + place.branch : place.name;
}

function placeDetail(place) {
  if (place.address) return place.address === place.name ? "" : place.address;
  const area = [place.city, place.district].filter(Boolean).join("");
  if (place.kind === "shop" && !place.branch) {
    return [area, place.lon.toFixed(5) + ", " + place.lat.toFixed(5)].filter(Boolean).join(" · ");
  }
  return area;
}

function placeMemory(forget, closeMenus) {
  const key = "trip.recentPlaces.v1";
  const cache = new Map();
  let storage, recent = [];
  try {
    storage = window.localStorage;
    const saved = JSON.parse(storage?.getItem(key) || "[]");
    if (Array.isArray(saved)) recent = saved.filter(p =>
      p && typeof p.id === "string" && typeof p.name === "string" &&
      Number.isFinite(p.lon) && Number.isFinite(p.lat) &&
      Math.abs(p.lon)<=180 && Math.abs(p.lat)<=90).slice(0,8);
  } catch { /* 儲存遭封鎖或資料損毀時仍可使用本頁紀錄。 */ }
  forget.hidden = !recent.length;
  forget.onclick = () => {
    closeMenus();
    recent = [];
    cache.clear();
    forget.hidden = true;
    try { storage?.removeItem(key); } catch { /* 僅清除記憶體。 */ }
  };
  return {
    recent: () => recent,
    remember(place) {
      if (!place.id) return;
      // 上次查詢的相對距離與錯字提示不屬於地點本身。
      const {distance_m, match, ...entry} = place;
      recent = [entry, ...recent.filter(p => p.id !== entry.id)].slice(0,8);
      forget.hidden = false;
      try { storage?.setItem(key, JSON.stringify(recent)); } catch { /* 本頁仍可選取。 */ }
    },
    read(query) {
      const hit = cache.get(query);
      if (!hit) return;
      cache.delete(query);
      if (Date.now() >= hit.expires) return;
      cache.set(query, hit);
      return hit.results;
    },
    save(query, results) {
      cache.set(query, {results, expires:Date.now()+30000});
      if (cache.size > 32) cache.delete(cache.keys().next().value);
    }
  };
}

function bindPlaceInput(input, list, status, reference, edit, choose, selected, memory) {
  let timer, pending, composing = false, options = [], active = -1;
  function close() {
    clearTimeout(timer);
    pending?.abort();
    pending = null;
    active = -1;
    options = [];
    list.hidden = true;
    list.replaceChildren();
    status.textContent = "";
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }
  function accept(i) {
    const place = options[i];
    if (!place) return;
    close();
    memory.remember(place);
    choose(place);
  }
  function render(results) {
    options = results;
    status.textContent = results.length ? "" : "查無地點，請換關鍵字或地圖選點";
    results.forEach((place, i) => {
      const item = document.createElement("div");
      item.id = list.id + "-" + i;
      item.setAttribute("role", "option");
      item.setAttribute("aria-selected", "false");
      const title = document.createElement("strong");
      title.textContent = placeTitle(place);
      const meta = document.createElement("small");
      const distance = place.distance_m;
      const detail = placeDetail(place);
      const range = distance == null ? "" : distance < 1000 ? distance + " 公尺" :
        (distance / 1000).toFixed(1) + " 公里";
      const hint = place.match === "fuzzy" ? "相近名稱" : "";
      meta.textContent = [hint, place.category, detail, range].filter(Boolean).join(" · ");
      item.append(title, meta);
      item.onmousedown = event => event.preventDefault();
      item.onclick = () => accept(i);
      list.append(item);
    });
    list.hidden = !results.length;
    input.setAttribute("aria-expanded", String(!list.hidden));
    if (!list.hidden) list.scrollTop = 0;
  }
  function schedule() {
    close();
    const q = input.value.trim();
    if (composing) return;
    if (!q) {
      const recent = memory.recent();
      if (recent.length) {
        render(recent);
        status.textContent = "近期搜尋";
      }
      return;
    }
    function queryString() {
      const [lon, lat] = reference();
      return new URLSearchParams({q, lon, lat, limit:8}).toString();
    }
    const cached = memory.read(queryString());
    if (cached) {
      render(cached);
      return;
    }
    timer = setTimeout(async () => {
      const controller = new AbortController();
      pending = controller;
      status.textContent = "搜尋地點中…";
      try {
        const query = queryString();
        const data = await getJson("/api/places/search?" + query, {signal:controller.signal});
        if (!controller.signal.aborted) {
          memory.save(query, data.results);
          render(data.results);
        }
      } catch {
        if (!controller.signal.aborted) status.textContent = "查詢失敗，請重試或地圖選點";
      }
    }, 300);
  }
  input.disabled = false;
  input.addEventListener("compositionstart", () => { composing = true; close(); });
  input.addEventListener("compositionend", () => { composing = false; schedule(); });
  input.addEventListener("input", () => { edit(); schedule(); });
  input.addEventListener("focus", () => {
    if (selected()) input.select();
    else schedule();
  });
  input.addEventListener("blur", close);
  input.addEventListener("keydown", event => {
    if (composing || event.isComposing) return;
    if (event.key === "Escape") { close(); return; }
    if (!options.length) return;
    if (event.key === "Enter") {
      event.preventDefault();
      accept(Math.max(0, active));
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const count = options.length;
      if (active >= 0) list.children[active].setAttribute("aria-selected", "false");
      active = event.key === "ArrowDown" ? (active+1)%count : (active < 1 ? count-1 : active-1);
      const item = list.children[active];
      item.setAttribute("aria-selected", "true");
      input.setAttribute("aria-activedescendant", item.id);
      item.scrollIntoView({block:"nearest"});
    }
  });
  return close;
}

// 只補站內與路網吸附點的示意線，不替缺失的步行或乘車路徑造線。
function journeyStops(legs, start, end, layers = {}) {
  const stops = new Map(), links = [];
  const stations = layers.mrt_stations?.features ?? [];
  const exits = layers.mrt_exits?.features ?? [];
  const metro = leg => leg?.mode?.startsWith("捷運 ");
  function dot(coordinates, radius, label = "", exit = false) {
    if (!coordinates) return;
    const key = coordinates.join(",");
    const old = stops.get(key);
    if (old) {
      old.radius = Math.max(old.radius, radius);
      if (!label || old.label) return;
    }
    stops.set(key, {coordinates, radius:old?.radius ?? radius, label, exit});
  }
  function link(a,b,limit=350) {
    if (!a || !b) return;
    const distance = trackSegmentLength(a,b);
    if (distance > .01 && distance <= limit) links.push([a,b]);
  }
  function entrance(id, endpoint, station, pathPoint) {
    const gate = id?.startsWith("mrt:")
      ? exits.find(f => f.properties.id === id.slice(4))
      : endpoint && exits.find(f => trackSegmentLength(endpoint,f.geometry.coordinates)<1);
    if (!gate) return;
    const p = gate.geometry.coordinates;
    dot(p,14,gate.properties.exit_id,true);
    link(station,p,600);
    link(p,pathPoint,100);
    return gate.properties.station;
  }
  dot(start,14);
  dot(end,14);
  legs.forEach((leg,i) => {
    const prev = legs[i-1], next = legs[i+1];
    const via = isViaStop(leg,next);
    if (!metro(leg)) {
      dot(leg.point,via ? 4 : 14);
      if (leg.board && (!prev || !isViaStop(prev,leg))) dot(leg.board,14);
      return;
    }
    const board = leg.board ?? prev?.point ?? start;
    if (!prev || !isViaStop(prev,leg)) {
      const name = entrance(prev?.destination_id, !prev && start, board, prev?.path.at(-1))
        || stations.find(f => board && trackSegmentLength(f.geometry.coordinates,board)<1)?.properties.name
        || prev?.name;
      dot(board,14,name);
      if (metro(prev)) link(prev.point,board);
      else if (!prev?.destination_id) link(prev?.point,board,100);
    }
    dot(leg.point,via ? 6 : 14,leg.name);
    if (leg.path.length >= 2) {
      link(board,leg.path[0]);
      link(leg.path.at(-1),leg.point);
    }
    if (!via) entrance(next?.origin_id, !next && end, leg.point, next?.path[0]);
  });
  return {stops:[...stops.values()],links};
}

function bindTrip(map, onSelect, vehicles = () => [], expandLayers, metroLayers = () => ({})) {
  const element = id => document.getElementById("trip-" + id);
  const picks = [element("start"), element("end")];
  const search = element("search"), clear = element("clear"), info = element("info");
  const arrived = element("arrived"), list = element("options");
  // 表單保留使用者選定的原始座標，途中位置只用於繪圖與下一段重算。
  const points = [null, null], markers = [];
  let progressPoint = null;
  const colors = ["#ff68bd", "#65e1ff", "#ffda78"];
  let picking = null, revision = 0, timer, routes = [], active = 0, epoch, busy = false;
  const offer = element("offer");
  const comparisonButtons = [element("skip"), element("switch")];
  const notice = element("notice");
  let background = null, partial = false, pinned = false, noticeTimer;
  function hideNotice() {
    if (noticeTimer) clearTimeout(noticeTimer);
    notice.hidden = true;
  }
  function notifyShorter(seconds) {
    hideNotice();
    notice.textContent = "找到更短路線，預計可省 " + duration(seconds) + "。請在原路線選單或地圖查看。";
    notice.hidden = false;
    noticeTimer = setTimeout(hideNotice, 7500);
    noticeTimer.unref?.();
  }
  const confirm = element("confirm"), brightness = element("brightness");
  const history = [];
  let mapFirst = false;
  function remember(path) {
    if (path?.length >= 2) history.push({type:"Feature",properties:{},
      geometry:{type:"LineString",coordinates:path}});
  }
  confirm.onclick = () => {
    if (busy || !routes.length) return;
    pinned = true;
    hideNotice();
    routes = [{...routes[active], confirmed:true}];
    offer.hidden = true;
    choose(0,true);
  };
  const locks = new Map();
  let cancelWatch, checking = false, selection = 0;
  let pendingOffer=null, dismissed=null, controller=null;
  function tracked(route,elapsed) {
    // 即使班表時間已過，只要尚未觀測到下車，就不擅自改用下一段。
    return route.legs.find(l=>l.ride_id!=null && locks.has(l.ride_id)) || currentRide(route,elapsed);
  }
  function position() {
    const route=routes[active], now=Date.now(), elapsed=(now-epoch)/1000;
    const ride=tracked(route,elapsed);
    if (!ride) return null;
    const t=locks.has(ride.ride_id) ? Math.min(ride.end-.001,Math.max(ride.depart,elapsed)) : elapsed;
    return locateRide(route,t,now,vehicles(ride),locks);
  }
  function expired() {
    if (!pendingOffer) return false;
    const route=routes[0], ride=route.legs[0], lock=locks.get(ride.ride_id);
    if (!lock) return true;
    const now=Date.now();
    const observation=vehicles(ride).map(f=>rideObservation(ride,f,now,lock)).find(Boolean);
    if (!observation) return true;
    const stop=route.legs[pendingOffer.alight-1];
    const before=projectToTrack(observation.point,stop.path);
    for (const l of route.legs.slice(pendingOffer.alight)) {
      if (l.ride_id!==ride.ride_id) break;
      const after=projectToTrack(observation.point,l.path);
      if (after && after.distanceAlong>35 && after.separation<60 &&
          (!before || after.separation+20<before.separation)) return true;
    }
    const transfer=routes[1].legs.slice(pendingOffer.alight).find(l=>l.depart!=null);
    return Boolean(transfer && now >= epoch+transfer.depart*1000);
  }
  function decide(index) {
    if (busy || !routes[index]) return;
    pinned = true;
    hideNotice();
    if (offer.hidden) {
      if (active !== index) locks.clear();
      choose(index);
      return;
    }
    const invalid=expired();
    if (invalid) index=0;
    if (!index && !invalid) dismissed=pendingOffer;
    pendingOffer=null;
    offer.hidden=true;
    routes=[routes[index]];
    choose(0,!invalid);
    info.textContent=invalid ? "轉乘時機或定位已變更，建議已失效，繼續原路線。" :
      index ? "已更換路線。" : "繼續原路線，已更新剩餘時間。";
  }
  async function recheck() {
    if (busy || partial || checking || !routes.length) return;
    const time=Date.now(), route=routes[active];
    const ride=tracked(route,(time-epoch)/1000);
    if (!ride) return;
    const here=position();
    if (!here) {
      if (!offer.hidden) decide(0);
      info.textContent="無法確認目前班次的位置，保留原路線，3 分鐘後再檢查。";
      return;
    }
    const index=locks.get(here.id).index;
    const legs=route.legs.slice(index);
    if (!legs.length) return;
    const selected=selection;
    checking=true;
    controller=new AbortController();
    const query=new URLSearchParams({lon:here.stop[0],lat:here.stop[1],to_lon:points[1][0],
      to_lat:points[1][1],ready_in:here.wait});
    try {
      const response=await getJson("/api/trip/recheck?"+query,{
        method:"POST",headers:{"Content-Type":"application/json"},signal:controller.signal,
        body:JSON.stringify({vehicle:String(here.key),destination:points[1],legs,position:here.point})});
      if (selected!==selection || busy) return;
      const result=response.original ? response : response.options && singleRideEstimate(here,response.options[0]);
      if (!result?.original) throw Error("缺少更新後的原路線");
      const {original,alternative,alight}=result;
      const stamp=Date.parse(result.departure);
      const now=Date.now();
      if (Number.isFinite(stamp) && now-stamp>90000) throw Error("資料已過期");
      const current=position();
      if (!current || current.key!==here.key || locks.get(here.id)?.index!==index) {
        info.textContent="車輛位置已變更，保留原路線。";
        return;
      }
      for (const leg of route.legs.slice(0,index)) remember(leg.path);
      const ridden=route.legs[index];
      const point=result.position || here.point;
      const pos=projectToTrack(point,ridden.path);
      if (pos && pos.distanceAlong>1) remember([...ridden.path.slice(0,pos.nextVertex),pos.coordinate]);
      progressPoint=point;
      epoch=Number.isFinite(stamp)?stamp:time;
      routes=[{...original,original:true,confirmed:true}];
      offer.hidden=true;
      pendingOffer=null;
      if (alternative && alternative.seconds<original.seconds && alight>0) {
        const saving=original.seconds-alternative.seconds;
        const key=JSON.stringify([here.key,alternative.legs[alight-1].point,
          ...alternative.legs.slice(alight).map(l=>[l.mode,l.name,l.point])]);
        if (dismissed?.key!==key || Math.abs(dismissed.saving-saving)>=120) {
          pendingOffer={key,saving,alight};
          routes.push(alternative);
          if (expired()) { routes.pop(); pendingOffer=null; }
          else {
            offer.hidden=false;
            showComparison();
            element("directions").textContent=transferText(displayRoute(alternative),alight);
          }
        }
      } else dismissed=null;
      choose(0,!offer.hidden);
      if (!offer.hidden) notifyShorter(pendingOffer.saving);
      info.textContent=result.status || "已按最新交通資料更新。"+(result.estimated?"部分路段採站間或班表估算。":"");
    } catch (e) {
      if (selected===selection) {
        if (!offer.hidden) decide(0);
        info.textContent="保留原路線，"+e.message+"。3 分鐘後再檢查。";
      }
    } finally {
      if (selected===selection) { checking=false; controller=null; }
    }
  }
  map.addSource("trip-history", {type:"geojson",data:EMPTY});
  map.addLayer({id:"trip-history",type:"line",source:"trip-history",
    layout:{"line-cap":"round","line-join":"round"},
    paint:{"line-color":"#ee82b9","line-width":5,"line-opacity":.48}});
  map.addSource("journey", { type: "geojson", data: EMPTY });
  map.addLayer({ id: "trip-dim", type: "background", paint: {
    "background-color": "#050914", "background-opacity": 0 } });
  const line = { type: "line", source: "journey", filter: ["==", "$type", "LineString"],
    layout: { "line-cap": "round", "line-join": "round" } };
  const priority = ["get", "selected"];
  map.addLayer({ ...line, id: "journey-border", paint: { "line-color": "#14112b", "line-width": 10 } });
  map.addLayer({ ...line, id: "journey-line", layout: { ...line.layout, "line-sort-key": priority },
    paint: { "line-color": ["get", "color"], "line-width": ["case", ["==", priority, 1], 6, 4] } });
  map.addSource("journey-links", {type:"geojson",data:EMPTY});
  map.addLayer({id:"journey-links", source:"journey-links", type:"line",
    paint:{"line-color":"#ffcf58","line-width":4,"line-dasharray":[2,1]}});
  map.addLayer({ id: "journey-stops", source: "journey", type: "circle",
    filter: ["==", "$type", "Point"], paint: { "circle-color": ["case",["has","transfer"],"#ffe169","#fff"], "circle-radius": ["get", "radius"],
      "circle-stroke-color": "#341633", "circle-stroke-width": 2 } });

  const toggle = element("layers"), legend = document.getElementById("map-legend");
  // 獨立使用路線模組時，仍可由導覽列控制圖層。
  if (!expandLayers) {
    expandLayers = open => {
      legend.hidden = !open;
      toggle.setAttribute("aria-expanded", String(open));
      toggle.textContent = open ? "收合" : "圖層";
    };
    toggle.onclick = () => expandLayers(legend.hidden);
  }
  brightness.onclick = () => {
    mapFirst = !mapFirst;
    draw();
  };
  function shade(show) {
    if (toggle.hidden === show) expandLayers(!show);
    toggle.hidden = !show;
    brightness.hidden = !routes.length;
    brightness.textContent = mapFirst ? "調暗地圖，突顯路線" : "恢復地圖亮度，調暗路線";
    brightness.setAttribute("aria-pressed",String(mapFirst));
    const opacity = mapFirst ? .55 : 1;
    map.setPaintProperty?.("trip-dim", "background-opacity", show && !mapFirst ? .42 : 0);
    map.setPaintProperty?.("journey-line", "line-opacity", opacity);
    map.setPaintProperty?.("journey-links", "line-opacity", opacity);
    map.setPaintProperty?.("journey-border", "line-opacity", mapFirst ? .24 : 1);
    map.setPaintProperty?.("journey-stops", "circle-opacity", opacity);
    map.setPaintProperty?.("journey-stops", "circle-stroke-opacity", opacity);
    map.setPaintProperty?.("trip-history", "line-opacity", mapFirst ? .25 : .48);
  }
  function duration(seconds) {
    const total = Math.round(seconds);
    const m = Math.floor(total / 60), s = total % 60;
    if (!m) return s + " 秒";
    return m + (s ? " 分 " + s + " 秒" : " 分鐘");
  }
  function showComparison() {
    element("saving").textContent = "原路線剩餘 " + duration(routes[0].seconds)
      + "\n新路線剩餘 " + duration(routes[1].seconds)
      + "\n預計節省 " + duration(pendingOffer.saving);
  }
  const minutes = r => pendingOffer ? duration(r.seconds) : Math.ceil(r.seconds / 60) + " 分";
  const code = i => String.fromCharCode(65 + i);
  // 用畫面像素避開圓圈與已排好的標籤，縮放後再計算，不移動實際站點。
  const captions = [], circles = [];
  function positionCaptions() {
    if (!map.project || !circles.some(stop=>stop.label)) return;
    const {clientWidth,clientHeight} = map.getContainer();
    const occupied = circles.map(({coordinates,radius}) =>
      ({...map.project(coordinates),w:radius+2,h:radius+2}));
    for (const {marker,coordinates,offset} of captions) {
      const p = map.project(coordinates), el = marker.getElement();
      const w = el.offsetWidth/2+2, h = el.offsetHeight/2+1;
      const dy = offset + Math.sign(offset)*h;
      const dx = w + Math.abs(offset);
      const choices = [[0,dy],[0,-dy],[dx,0],[-dx,0]];
      for (let row=0; row<=3; row++) {
        const y = Math.abs(dy)+row*2*h;
        for (const x of [0,w/2,-w/2,w,-w,dx,-dx]) choices.push([x,-y],[x,y]);
      }
      const best = choices.find(([a,b]) => {
        const x = p.x+a, y = p.y+b;
        return x>=w && x<=clientWidth-w && y>=h && y<=clientHeight-h &&
          !occupied.some(r=>Math.abs(x-r.x)<w+r.w && Math.abs(y-r.y)<h+r.h);
      }) ?? choices[0];
      marker.setOffset(best);
      occupied.push({x:p.x+best[0],y:p.y+best[1],w,h});
    }
  }
  map.on?.("moveend", positionCaptions);
  function draw(fit = false) {
    markers.splice(0).forEach(m => m.remove());
    captions.length = circles.length = 0;
    const features = [], bounds = [];
    shade(routes.length > 0);
    function dot(coordinates, radius) {
      features.push({ type: "Feature", geometry: { type: "Point", coordinates }, properties: {radius} });
      bounds.push(coordinates);
    }
    const origin = progressPoint ?? points[0];
    const links = [];
    if (!routes.length) [origin, points[1]].filter(Boolean).forEach(p => dot(p, 14));
    let alt = 1;
    routes.forEach((route, i) => {
      const selected = Number(i === active), color = colors[selected ? 0 : alt++];
      const trail = [];
      for (const leg of route.legs) {
        if (leg.path.length >= 2) {
          features.push({type:"Feature", geometry:{type:"LineString", coordinates:leg.path}, properties:{selected, color}});
          trail.push(...leg.path);
          bounds.push(...leg.path);
        }
      }
      if (selected) {
        const overlay = journeyStops(route.legs,origin,points[1],metroLayers());
        for (const pair of overlay.links) links.push({type:"Feature", properties:{},
          geometry:{type:"LineString",coordinates:pair}});
        for (const stop of overlay.stops) {
          dot(stop.coordinates,stop.radius);
          circles.push(stop);
          if (!stop.label) continue;
          const label = document.createElement("span");
          label.className = "journey-label" + (stop.exit ? " journey-exit" : "");
          label.textContent = stop.label;
          const marker = new window.maplibregl.Marker({element:label})
            .setLngLat(stop.coordinates).addTo(map);
          markers.push(marker);
          captions.unshift({marker,coordinates:stop.coordinates,offset:stop.exit ? 18 : -stop.radius-4});
        }
      }
      const badge = document.createElement("button");
      badge.type = "button";
      badge.className = "trip-badge";
      badge.style.opacity = mapFirst ? ".7" : "1";
      badge.style.setProperty("--route-color", color);
      badge.textContent = code(i) + " · " + minutes(route);
      badge.onclick = e => { e.stopPropagation(); if (!busy) decide(i); };
      const anchor = trail.length ? trail[Math.floor(trail.length * (i + 1) / (routes.length + 1))] : route.legs[0].point;
      const marker = new window.maplibregl.Marker({element:badge, offset:[0, (i - 1) * 32]})
        .setLngLat(anchor).addTo(map);
      markers.push(marker);
      captions.push({marker,coordinates:anchor,offset:i===0 ? -18 : 18});
    });
    positionCaptions();
    if (!offer.hidden && pendingOffer) {
      routes[1].legs.forEach((leg,i)=>{
        if (i===pendingOffer.alight-1 || (i>=pendingOffer.alight && routes[1].legs[i+1]?.ride_id!=null &&
          routes[1].legs[i+1].ride_id!==leg.ride_id)) {
          features.push({type:"Feature",geometry:{type:"Point",coordinates:leg.point},
            properties:{transfer:true,radius:14}});
        }
      });
    }
    map.getSource("trip-history").setData({type:"FeatureCollection",features:[...history]});
    map.getSource("journey-links").setData({type:"FeatureCollection",features:links});
    map.getSource("journey").setData({ type: "FeatureCollection", features });
    for (const id of ["trip-dim", "trip-history", "journey-border", "journey-line", "journey-links", "journey-stops"]) map.moveLayer(id);
    if (fit && bounds.length) {
      const box = new window.maplibregl.LngLatBounds();
      bounds.forEach(p => box.extend(p));
      const { clientWidth:w, clientHeight:h } = map.getContainer();
      map.fitBounds(box, { maxZoom: 17, duration: 350, padding: {
        top: Math.min(100,h*.28), bottom: Math.min(65,h*.19), left: 42, right: w < 600 ? 89 : 95 } });
    }
  }
  const fields = [element("start-value"), element("end-value")];
  const choices = [null, null];
  const menus = [];
  function closePlaces() {
    menus.forEach(close => close());
  }
  const memory = fields[0].addEventListener && placeMemory(element("forget"), closePlaces);
  const addresses = [element("start-address"), element("end-address")];
  function showEndpoints() {
    points.forEach((point, i) => {
      const place = choices[i];
      const address = place ? placeDetail(place) : "";
      addresses[i].textContent = address;
      if (!point) return;
      fields[i].value = place ? placeTitle(place) : point.map(n => n.toFixed(5)).join(", ");
      fields[i].title = address || fields[i].value;
    });
  }
  // 「目的地」只在顯示時替換。原路段名稱仍供方案比對及後端重新推薦。
  function displayRoute(route) {
    const last = route.legs.at(-1);
    const name = choices[1] && placeTitle(choices[1]);
    if (!name || last?.mode !== "步行" || !["目的地", "終點"].includes(last.name)) return route;
    return {...route, legs:[...route.legs.slice(0,-1), {...last, name}]};
  }
  fields.forEach((field, i) => {
    if (!field.addEventListener) return;
    const side = i ? "end" : "start";
    function reference() {
      if (i && points[0]) return points[0];
      const center = map.getCenter();
      return [center.lng, center.lat];
    }
    function edit() {
      if (points[i]) {
        points[i] = choices[i] = null;
        reset();
      }
      field.title = "";
      select(null);
    }
    function choosePlace(place) {
      onSelect();
      const point = [place.lon, place.lat];
      points[i] = point;
      choices[i] = place;
      draw();
      select(null);
      map.easeTo({center:point, zoom:Math.max(map.getZoom?.() ?? 15, 15), duration:350});
    }
    menus.push(bindPlaceInput(field, element(side+"-results"), element(side+"-status"),
                              reference, edit, choosePlace, () => points[i], memory));
  });
  function select(index) {
    showEndpoints();
    picking = index;
    picks.forEach((button, i) => {
      button.disabled = false;
      button.setAttribute("aria-pressed", String(index === i));
      button.textContent = (points[i] ? "✓ 在地圖選" : "在地圖選") + (i ? "終點" : "起點");
    });
    map.getCanvas().style.cursor = index === null ? "" : "crosshair";
    search.disabled = points.includes(null) || index !== null || busy;
    clear.disabled = !fields.some(field => field.value) && index === null;
    info.textContent = index === null ? (search.disabled ? "請從搜尋結果選擇地點，或在地圖上選點。" : "按搜尋，以現在時間出發") :
      "請點選地圖上的" + (index ? "終點" : "起點");
  }
  function reset(reason = "clear") {
    closePlaces();
    background?.abort();
    background = null;
    partial = pinned = false;
    hideNotice();
    controller?.abort();
    controller=null;
    pendingOffer=null;
    if (reason === "clear") { progressPoint = null; history.length = 0; dismissed=null; }
    if (reason !== "advance") {
      mapFirst = false;
      cancelWatch?.();
      cancelWatch = null;
      locks.clear();
    }
    confirm.hidden = true;
    revision++;
    selection++;
    offer.hidden = true;
    checking = false;
    busy = false;
    routes = [];
    clearInterval(timer);
    list.replaceChildren();
    element("banner").hidden = true;
    element("steps").replaceChildren();
    map.resize();
    draw();
  }
  function choose(i, fit = false) {
    controller?.abort();
    controller=null;
    selection++;
    checking = false;
    if (!cancelWatch) cancelWatch = watchTrip(recheck);
    active = i;
    const current = routes[i];
    confirm.hidden = !offer.hidden || current.confirmed === true;
    confirm.disabled = busy;
    list.replaceChildren();
    let alt = 1;
    routes.forEach((r, j) => {
      const button = pendingOffer ? comparisonButtons[j] : document.createElement("button");
      button.replaceChildren();
      button.hidden = false;
      button.type = "button";
      button.setAttribute("aria-pressed", String(i === j));
      button.style.setProperty("--route-color", colors[i === j ? 0 : alt++]);
      const modes = [...new Set(r.legs.map(l => l.mode).filter(m => m !== "步行"))];
      const title = r.confirmed ? "導航中" : r.original ? "原路線" : routes[0].original ? "重新推薦" :
        j ? "替代路線" : partial ? "目前最快" : routes.some(other=>other.seconds<r.seconds) ? "推薦" : "最快";
      const heading = document.createElement("strong");
      heading.textContent = code(j) + "　" + title + " · " + minutes(r);
      button.append(heading, document.createTextNode(modes.join(" → ") || "全程步行"));
      button.onclick = () => { if (!busy) decide(j); };
      list.append(button);
    });
    const steps = element("steps");
    steps.replaceChildren();
    showEndpoints();
    const displayLegs = displayRoute(current).legs;
    const countdowns = [];
    let number = 0;
    for (const [index, leg] of current.legs.entries()) {
      const via = isViaStop(leg, current.legs[index + 1]);
      const row = document.createElement("li");
      const time = new Date(epoch + leg.end * 1000);
      const walking = leg.mode === "步行" && Number.isFinite(leg.walk_seconds) && leg.walk_seconds >= 0;
      const exit = [leg.origin_id,leg.destination_id].filter(id => id?.startsWith("mrt:"))
        .map(id => id.endsWith(":0") ? id.split(":")[1] + " 出口" : id.split(":").slice(1).join(" 出口 ")).join(" → ");
      const notes = [walking ? "走 " + minutesAndSeconds(leg.walk_seconds) : "", exit].filter(Boolean);
      const detail = notes.length ? "（" + notes.join(" · ") + "）" : "";
      if (via) row.className = "via-stop";
      else row.value = ++number;
      const stamp = time.toLocaleTimeString("zh-TW", { hour12:false, hour:"2-digit", minute:"2-digit" });
      const warning = leg.missing ? "（缺路網）" : "";
      const render = eta => {
        const text = stamp + "　" + stepInstruction(displayLegs, index, via, detail + eta) + warning;
        if (row.textContent !== text) row.textContent = text;
      };
      if (!via && /^(公車|捷運) /.test(leg.mode) && Number.isFinite(leg.end)) {
        countdowns.push({render, arrival: time.getTime()});
      } else {
        render("");
      }
      steps.append(row);
    }
    info.textContent = (partial ? "正在比較其他路線，可先選擇行程。" : "") +
      (current.confirmed ? "已選擇此路線，導航中。" : routes[0].original && routes.length > 1 ? "可續走原路線，或切換至重新推薦的路線。" :
      "可選 " + routes.length + " 條路線，時間為估算。") +
      (current.degraded ? "步行資料不完整，部分時間依距離估算。" : "") +
      (current.bike_estimated ? "自行車路網暫時無法核對，騎乘時間為估算。" : "") +
      (current.missing ? "有 " + current.missing + " 段缺少路網，僅標站點。" : "");
    element("banner").hidden = false;
    arrived.disabled = busy;
    const nextStop = "下一站 → " + displayLegs[0].name;
    const boardings = current.legs.filter((leg, i, legs) =>
      Number.isFinite(leg.depart) && (!i || !isViaStop(legs[i-1], leg)));
    function update() {
      if (!busy && current === routes[active]) {
        if (pendingOffer && expired()) { decide(0); return; }
        const now = Date.now();
        const reached = observedArrival(current,(now-epoch)/1000,now,vehicles,locks);
        if (reached >= 0) { arrive(reached); return; }
      }
      const nowMs = Date.now();
      const elapsed = (nowMs - epoch) / 1000;
      const boarding = boardings.find(leg => leg.depart > elapsed);
      // 已過站的原路線以抵達時間重新估算，不能標為表定發車時間。
      const waiting = !current.original && !current.refreshed && boarding?.mode.startsWith("捷運 ") &&
        !currentRide(current, elapsed);
      const firstRide = waiting && boarding === boardings[0];
      const board = firstRide && current.station_board;
      const nextDeparture = board && board.departures.find(t => t > elapsed);
      const stationText = Number.isFinite(nextDeparture) ? " · " + board.name +
        " 下一班表定 " + minutesAndSeconds(nextDeparture - elapsed) + "後發車" : "";
      const planned = firstRide && current.boarding_station ? "行程從" + current.boarding_station + "搭 " : "";
      const label = waiting ? nextStop + stationText + " · " + planned + boarding.mode + " 表定 " +
        minutesAndSeconds(boarding.depart - elapsed) + "後發車" : nextStop;
      if (element("next").textContent !== label) element("next").textContent = label;
      for (const stop of countdowns) {
        const remaining = Math.max(0, Math.ceil((stop.arrival - nowMs) / 1000));
        // 首次顯示實際秒數，之後只在跨過各站的五秒刻度時更新。
        const seconds = Math.min(stop.displayed ?? remaining, Math.ceil(remaining / 5) * 5);
        if (stop.displayed === seconds) continue;
        stop.displayed = seconds;
        stop.render(seconds > 0 ? "（預計 " + minutesAndSeconds(seconds) + "後到站）" : "");
      }
      element("time").textContent = "剩 " + Math.max(0,Math.ceil((current.seconds - (nowMs-epoch)/1000)/60)) + " 分";
    }
    clearInterval(timer);
    timer = setInterval(update, 1000);
    update();
    map.resize();
    draw(fit);
  }
  async function run(previous = null, origin = points[0]) {
    const request = ++revision;
    if (!cancelWatch) cancelWatch = watchTrip(recheck);
    busy = search.disabled = arrived.disabled = confirm.disabled = true;
    epoch = Date.now();
    info.textContent = previous ? "已抵達，正在重新計算…" : "正在比較各種路線…";
    const query = new URLSearchParams({lon:origin[0], lat:origin[1], to_lon:points[1][0],
      to_lat:points[1][1], departure:new Date(epoch).toISOString()});
    const key = r => JSON.stringify(r.legs.map(l=>[l.mode,l.name,l.point,l.depart,l.end]));
    let shown = false, shortest = Infinity;
    function display(trip) {
      if (revision !== request) return;
      const selected = shown && routes[active];
      const next = previous ? remainingOptions(previous, trip.options) : trip.options.slice();
      const best = Math.min(...next.map(row=>row.seconds));
      let index = selected ? next.findIndex(r=>key(r)===key(selected)) : -1;
      if (selected && pinned) {
        if (index === -1) {
          index = Math.min(2, next.length);
          next[index] = selected;
        } else if (selected.confirmed) next[index] = selected;
      }
      if (selected && best < shortest && best < selected.seconds) notifyShorter(selected.seconds - best);
      shortest = Math.min(shortest, best);
      if (selected && index < 0) locks.clear();
      routes = next;
      partial = trip.done === false;
      busy = arrived.disabled = search.disabled = confirm.disabled = false;
      if (previous && !routes[0]?.original) locks.clear();
      choose(Math.max(0,index),!shown);
      shown = true;
      if (!previous && !pinned && routes.length === 3 && window.matchMedia?.("(max-width: 730px)").matches) {
        document.getElementById("route-panel").scrollTop = 0;
      }
    }
    try {
      if (!previous && search.dataset?.progress) {
        background = new AbortController();
        await progressiveTrip(search.dataset.progress, query, background.signal, display);
      } else {
        display(await getJson("/api/trip?" + query));
      }
    } catch (error) {
      if (revision !== request) return;
      partial = false;
      if (shown) choose(active);
      else if (previous) choose(0,true);
      else { cancelWatch?.(); cancelWatch = null; }
      info.textContent = (shown ? "其餘方案搜尋中斷，保留已顯示的路線。" : previous ? "已保留原路線。重算失敗，" : "") + error.message;
    } finally {
      if (revision === request) {
        background = null;
        busy = arrived.disabled = search.disabled = confirm.disabled = false;
        if (routes.length) position();
      }
    }
  }
  picks.forEach((button, index) => button.onclick = () => {
    onSelect();
    reset();
    select(picking === index ? null : index);
  });
  clear.onclick = () => {
    points.fill(null);
    choices.fill(null);
    fields.forEach(field => { field.value = field.title = ""; });
    reset();
    select(null);
  };
  search.onclick = () => { onSelect(); reset(); run(); };
  function arrive(index = 0) {
    if (busy || !routes.length) return;
    const route = routes[active];
    const reached = route.legs[index];
    const previous = {...route, legs:route.legs.slice(index)};
    const origin = [...reached.point];
    for (const leg of route.legs.slice(0,index+1)) remember(leg.path);
    progressPoint = origin;
    if (pendingOffer && index+1<pendingOffer.alight) {
      const passed=index+1;
      routes=routes.map(r=>({...r,legs:r.legs.slice(passed).map(l=>shiftLeg(l,-reached.end)),
        seconds:r.seconds-reached.end}));
      pendingOffer.alight-=passed;
      epoch=Date.now();
      element("directions").textContent=transferText(displayRoute(routes[1]),pendingOffer.alight);
      showComparison();
      choose(0);
      return;
    }
    const tail = remainingOptions(previous, []);
    reset(tail.length ? "advance" : "finish");
    select(null);
    if (!tail.length) {
      info.textContent = choices[1]?.name ? "已抵達「" + placeTitle(choices[1]) + "」。" : "已抵達目的地。";
      search.disabled = true;
      return;
    }
    routes = tail;
    epoch = Date.now();
    choose(0);
    run(previous,origin);
  }
  arrived.onclick = () => arrive();
  // 初始圖層與未選取的表單同步，候選文字本身不代表選點。
  draw();
  select(null);
  const pick = event => {
    if (picking === null) return false;
    closePlaces();
    choices[picking] = null;
    points[picking] = event.lngLat.toArray();
    draw();
    select(points.indexOf(null) === -1 ? null : points.indexOf(null));
    return true;
  };
  pick.cancel = () => { reset(); select(null); };
  pick.refreshStations = () => { if (routes.length) draw(); };
  return pick;
}

function parseBasemapStyle(text) {
  try {
    const style = JSON.parse(text);
    if (style?.version === 8 && style.sources && style.layers?.length) return style;
  } catch {
    // 舊版靜態頁或被截斷的內嵌設定改由同源端點載入。
  }
  return null;
}

async function loadBasemapStyle(text, load = getJson, wait = ms => new Promise(resolve => setTimeout(resolve, ms))) {
  const embedded = parseBasemapStyle(text);
  if (embedded) return embedded;
  let delay = 1000;
  while (true) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 10000);
    try {
      const style = await load("/basemap.style.json", {signal: controller.signal});
      if (style?.version === 8 && style.sources && style.layers?.length) return style;
    } catch {
      // 等待下一次重試，交通圖層可繼續顯示。
    } finally {
      clearTimeout(timer);
    }
    await wait(delay);
    delay = Math.min(delay * 2, 30000);
  }
}

function retryBasemapSources(map, sources, status, schedule = setTimeout) {
  const pending = new Map();
  const attempts = new Map();
  map.on("error", ({sourceId}) => {
    const config = sources[sourceId];
    if (!config || pending.has(sourceId)) return;
    const count = attempts.get(sourceId) ?? 0;
    attempts.set(sourceId, count + 1);
    status.textContent = "部分底圖資源無法載入，正在重試…";
    const timer = schedule(() => {
      pending.delete(sourceId);
      const source = map.getSource(sourceId);
      if (config.url) source?.setUrl(config.url);
      else if (config.tiles) source?.setTiles(config.tiles);
    }, Math.min(1000 * 2 ** count, 30000));
    pending.set(sourceId, timer);
  });
  map.on("sourcedata", ({sourceId, isSourceLoaded, sourceDataType}) => {
    if (!attempts.has(sourceId) || !isSourceLoaded || sourceDataType !== "content") return;
    clearTimeout(pending.get(sourceId));
    pending.delete(sourceId);
    attempts.delete(sourceId);
    if (!attempts.size) status.textContent = "";
  });
}

function startDashboard() {
  const params = new URLSearchParams(location.search);
  const ui = Object.fromEntries([
    "map", "map-status", "map-legend", "basemap", "basemap-theme", "fit-data",
    "snapshot-status", "advice-form", "advice-result", "request-advice", "route-panel", "route-toggle", "mrt-status", "metro-view",
    "mrt-schedule-toggle", "update-errors", "basemap-status",
    "mrt-crowding-line", "mrt-crowding-frame", "mrt-crowding-link",
  ].map(id => [id, document.getElementById(id)]));
  const layerControls = Object.fromEntries([...POINT_LAYERS, ...MRT_LAYERS]
    .map(id => [id, document.getElementById("layer-" + id)]));
  const state = { snapshot: null, map: null,
    mapReady: false, adviceRevision: 0, adviceRoute: EMPTY,
    mrtLayers: {}, metroOnly: false };
  bindRoutePanel(ui["route-toggle"], ui["route-panel"], () => state.map?.resize(),
    document.getElementById("mobile-route-toggle"));
  const toggle = document.getElementById("trip-layers");
  const expand = bindLayerPanel(toggle, ui["map-legend"], document.getElementById("mobile-layers-toggle"));
  window.matchMedia("(max-width: 730px) and (orientation: portrait)").addEventListener("change", event => {
    if (!event.matches && toggle.hidden) expand(true);
    state.map?.resize();
  });
  const shownFeatures = () => {
    const data = { ...state.snapshot, ...state.mrtLayers };
    if (state.metroOnly) data.corridors = EMPTY;
    const visibility = Object.fromEntries(Object.entries(layerControls).map(([id, input]) => [id, input.checked]));
    return visibleFeatures(data, null, visibility);
  };
  let selectedPoints = [];
  let pointPopup;
  let routeSelectionRevision = 0;
  let routeNotice = "";
  let trainSnapshot = { trains: [] };
  let scheduleReceived = 0;
  let lastTrainFrame = 0;
  let trainsRendered = false;
  const timeFormat = new Intl.DateTimeFormat("zh-TW", {
    timeZone: "Asia/Taipei", dateStyle: "short", timeStyle: "medium", hourCycle: "h23",
  });
  const formatTime = stamp => stamp ? timeFormat.format(new Date(stamp)) : "尚無資料";
  const formatFlag = flag => flag == null ? "未知" : flag ? "有" : "無";

  bindCrowdingEmbed(ui["mrt-crowding-line"], ui["mrt-crowding-frame"], ui["mrt-crowding-link"]);

  const metroMap = getJson("/api/mrt-map");
  function renderMetro(result) {
    const received = performance.now();
    const next = keepMissingTrains(trainSnapshot, result, (received - scheduleReceived) / 1000);
    trainSnapshot = state.mrtLayers.mrt_routes ? prepareMetroTrainTracks(next, state.mrtLayers.mrt_routes) : next;
    scheduleReceived = received;
    updatePointPopup();
  }

  function animateTrains(frame) {
    const enabled = ui["mrt-schedule-toggle"].checked;
    if (frame - lastTrainFrame >= 65 && ((enabled && trainSnapshot.trains.length) || trainsRendered)) {
      lastTrainFrame = frame;
      const elapsed = trainSnapshot.elapsed + (performance.now() - scheduleReceived) / 1000;
      const data = enabled && trainSnapshot.trackRoutesApplied
        ? trainPositions(trainSnapshot, elapsed) : EMPTY;
      state.map.getSource(TRAIN_LAYER).setData(data);
      trainsRendered = Boolean(data.features.length);
    }
    requestAnimationFrame(animateTrains);
  }

  function updatePointPopup() {
    if (!pointPopup?.isOpen()) return;
    const content = document.createElement("div");
    content.className = "point-popup";
    for (const { layer, id } of selectedPoints) {
      if (!layerControls[layer].checked) continue;
      const source = state.mrtLayers[layer] ?? state.snapshot?.[layer];
      const feature = source?.features.find(item => (item.id ?? item.properties.id) === id);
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
      } else if (layer === "mrt_stations") {
        putDetails(section, [["路線", props.lines || "未知"], ["站碼", props.codes || "未提供"]]);
        const now = Date.parse(trainSnapshot.server_time) + performance.now() - scheduleReceived;
        for (const code of props.codes?.split("、") ?? []) {
          const line = MRT_LINE_NAMES[code.match(/^[A-Z]+/)?.[0]];
          for (const arrival of trainSnapshot.arrivals?.[code] ?? []) {
            const remaining = Math.ceil((Date.parse(arrival.expected_at) - now) / 1000);
            if (remaining < 0) continue;
            const countdown = arrival.status === "entering" ? "列車進站" :
              `${Math.floor(remaining / 60)} 分 ${remaining % 60} 秒`;
            putDetails(section, [[`${line}往${arrival.terminal}${arrival.train_number ? `｜車次 ${arrival.train_number}` : ""}`,
              `${countdown}｜歐噴／臺北捷運 ${formatTime(arrival.updated_at)}`]]);
          }
        }
      } else if (layer === "mrt_exits") {
        putDetails(section, [["車站", props.station], ["出口", props.exit_id],
          ["無障礙資訊", formatFlag(props.accessible)], ["電梯", formatFlag(props.has_elevator)]]);
      } else {
        putDetails(section, [
          ["可借", props.available_rent], ["可還", props.available_return],
          ["狀態", props.fresh ? (props.active ? "營運" : "暫停營運") : "資料待更新"],
        ]);
      }
      content.append(section);
      if (selectedPoints.length === 1) pointPopup.setLngLat?.(feature.geometry.coordinates);
    }
    if (content.childElementCount) {
      pointPopup.setDOMContent(content);
    } else {
      pointPopup.remove();
    }
  }

  function setRouteNotice(message) {
    const status = ui["map-status"];
    if (message || status.textContent === routeNotice) status.textContent = message;
    routeNotice = message;
  }

  function clearSelectedBusRoute() {
    routeSelectionRevision += 1;
    state.map?.getSource("selected-bus-route")?.setData(EMPTY);
    setRouteNotice("");
  }

  async function showSelectedBusRoute(vehicle) {
    const revision = routeSelectionRevision;
    setRouteNotice("載入公車路線中…");
    try {
      const routeData = await loadBusRoutes();
      if (revision !== routeSelectionRevision) return;
      const selected = selectVehicleRoute(vehicle, routeData);
      state.map.getSource("selected-bus-route").setData({
        type: "FeatureCollection", features: selected.features,
      });
      if (!selected.fallback) setRouteNotice("");
      else if (selected.features.length) setRouteNotice("找不到相符方向或支線，已改顯示同路線軌跡。");
      else setRouteNotice("公車調度中或離線，找不到可對應的路線軌跡。");
    } catch (error) {
      if (revision === routeSelectionRevision) setRouteNotice(error.message || "公車路線資料暫不可用");
    }
  }

  function updateFitControl() {
    ui["fit-data"].disabled = !window.turf || !shownFeatures().length;
  }

  function onLayerChange() {
    if (!layerControls.bus_vehicles.checked) clearSelectedBusRoute();
    updateMetroStationStyle(state.map, layerControls);
    updateFitControl();
    updatePointPopup();
  }

  async function loadMrtLayers(map) {
    try {
      state.mrtLayers = await metroMap;
      trainSnapshot = prepareMetroTrainTracks(trainSnapshot, state.mrtLayers.mrt_routes);
      for (const color of new Set(state.mrtLayers.mrt_routes.features.map(route => route.properties.color))) {
        addVehicleImages(map, `metro-${color}`, color, "#fff");
      }
      addStationSplitImages(map, state.mrtLayers.mrt_stations);
      for (const id of MRT_LAYERS) map.getSource(id).setData(state.mrtLayers[id]);
      bindPointLayers(map, layerControls, onLayerChange, MRT_LAYERS);
      updateMetroStationStyle(map, layerControls);
      bindMetroView(ui["metro-view"], layerControls, metroOnly => {
        state.metroOnly = metroOnly;
        for (const id of ["corridors", "advice-route"]) {
          map.setLayoutProperty(id, "visibility", metroOnly ? "none" : "visible");
        }
        updateFitControl();
        if (metroOnly) fitShownFeatures();
      }, params.get("view") === "metro");
      updateFitControl();
    } catch {
      ui["mrt-status"].textContent = "捷運圖層暫時無法載入";
    }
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
    updateFitControl();
    updatePointPopup();
  }

  function renderLive(snapshot) {
    const previous = state.snapshot;
    state.snapshot = snapshot;
    try {
      paintMap();
    } catch (error) {
      state.snapshot = previous;
      paintMap();
      throw error;
    }
    const sources = Object.values(snapshot.source_status || {});
    const displayCount = snapshot.youbike.features.length;
    const corridorCount = snapshot.corridors.features.filter(f => f.properties.avg_speed != null ||
      f.properties.eta_stalled).length;
    const stale = sources.filter(source => source.stale).length;
    ui["snapshot-status"].textContent = `即時 ${formatTime(snapshot.timestamp)} · ${corridorCount} 條有觀測走廊 · ${displayCount} 站` +
      (stale ? ` · ${stale} 個來源尚無新鮮資料` : "");
  }

  function invalidateAdvice() {
    state.adviceRevision++;
    ui["request-advice"].disabled = false;
    ui["advice-result"].replaceChildren();
    state.adviceRoute = EMPTY;
    paintMap();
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
    if (advice.mrt_transfer) {
      const transfer = advice.mrt_transfer;
      if (transfer.status === "unavailable") {
        details.push(["即時轉乘", "目前未取得這個方向的可用到站時間"]);
      } else {
        const wait = transfer.status === "can_board" ? `預計到月台後等候 ${transfer.wait_seconds} 秒` :
          `預計抵達月台時，這批回報的列車已到站 ${-transfer.platform_margin_seconds} 秒`;
        const source = transfer.source === "timetable" ? "班表推估" : "歐噴／臺北捷運";
        details.push(["轉乘候車", `${wait}｜${source} ${formatTime(transfer.expected_at)}`]);
      }
    }
    putDetails(output, details);
    paintMap();
  }

  ui["advice-form"].addEventListener("submit", async event => {
    event.preventDefault();
    invalidateAdvice();
    const revision = state.adviceRevision;
    ui["request-advice"].disabled = true;
    ui["advice-result"].textContent = "計算中…";
    const query = new URLSearchParams(new FormData(ui["advice-form"]));
    try {
      const advice = await getJson("/api/bailout-advice?" + query);
      if (revision === state.adviceRevision) showAdvice(advice);
    } catch (error) {
      if (revision === state.adviceRevision) ui["advice-result"].textContent = error.message;
    } finally {
      if (revision === state.adviceRevision) ui["request-advice"].disabled = false;
    }
  });
  function fitShownFeatures() {
    const features = shownFeatures();
    if (features.length && window.turf && state.mapReady) {
      const padding = state.metroOnly ? metroFitPadding(ui.map.clientWidth, ui["map-legend"].offsetWidth) : 45;
      state.map.fitBounds(window.turf.bbox({ type: "FeatureCollection", features }),
                          { padding, maxZoom: 15, duration: 450 });
    }
  }
  ui["fit-data"].addEventListener("click", fitShownFeatures);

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
      const offline = document.body.dataset.offline === "true";
      const embedded = document.getElementById("basemap-style")?.textContent;
      const style = offline ? neutral : parseBasemapStyle(embedded) ?? neutral;
      style.glyphs ??= "https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf";
      const map = new window.maplibregl.Map({ container: ui.map, style, center: [121.52, 25.045],
        zoom: 11.4, dragPan: true, scrollZoom: true });
      state.map = map;
      map.addControl(new window.maplibregl.NavigationControl({ showCompass: false }), "bottom-right");
      const basemapStatus = ui["basemap-status"];
      if (!offline && style !== neutral) retryBasemapSources(map, style.sources, basemapStatus);
      map.once("style.load", () => {
        addVehicleImages(map, "bus", "#ffd169", "#13191d");
        addMapLayers(map);
        bindPointLayers(map, { [TRAIN_LAYER]: ui["mrt-schedule-toggle"] }, () => {
          const visible = ui["mrt-schedule-toggle"].checked;
          map.setLayoutProperty(`${TRAIN_LAYER}_labels`, "visibility", visible ? "visible" : "none");
        }, [TRAIN_LAYER]);
        requestAnimationFrame(animateTrains);
        bindPointLayers(map, layerControls, onLayerChange);
        if (style !== neutral) {
          bindBasemapControls(map, ui.basemap, ui["basemap-theme"]);
        } else if (!offline) {
          basemapStatus.textContent = "正在重新載入底圖設定…";
          loadBasemapStyle(embedded).then(restored => {
            retryBasemapSources(map, restored.sources, basemapStatus);
            for (const [id, config] of Object.entries(restored.sources)) map.addSource(id, config);
            for (const layer of restored.layers) {
              if (layer.id !== "background") map.addLayer(layer, "corridors");
            }
            bindBasemapControls(map, ui.basemap, ui["basemap-theme"]);
            basemapStatus.textContent = "";
          });
        }
        state.mapReady = true;
        ui["map-status"].textContent = "";
        paintMap();
        const pickTrip = bindTrip(map, () => {
          ui["map-status"].textContent = "";
        }, ride => {
          if (ride.mode.startsWith("公車 ")) {
            return state.snapshot?.source_status?.bus_vehicles?.stale ? [] :
              state.snapshot?.bus_vehicles?.features ?? [];
          }
          const elapsed = trainSnapshot.elapsed + (performance.now()-scheduleReceived)/1000;
          return trainPositions(trainSnapshot,elapsed).features.filter(f => f.properties.train_number);
        }, expand, () => state.mrtLayers);
        loadMrtLayers(map).then(pickTrip.refreshStations);
        map.on("click", event => {
          if (pickTrip(event)) return;
          clearSelectedBusRoute();
          const train = map.queryRenderedFeatures(event.point, {
            layers: [TRAIN_LAYER, `${TRAIN_LAYER}_labels`],
          })[0];
          if (train) {
            pointPopup?.remove();
            const { label, line, terminal, updated_at, train_number } = train.properties;
            new window.maplibregl.Popup().setLngLat(event.lngLat)
              .setText(`${label}（${line}，往${terminal}）${train_number ? `｜車次 ${train_number}` : ""}${updated_at ? `｜更新 ${formatTime(updated_at)}` : ""}`).addTo(map);
            return;
          }
          const hits = mapHits(map, event.point);
          const points = hits.filter(feature => CLICK_POINT_LAYERS.includes(feature.layer.source));
          if (points.length) {
            const seen = new Map();
            for (const feature of points) {
              const layer = feature.layer.source;
              const id = feature.properties.id ?? feature.id;
              if (id != null) seen.set(JSON.stringify([layer, id]), { layer, id });
            }
            selectedPoints = [...seen.values()];
            const vehicle = points.find(feature => feature.layer.source === "bus_vehicles");
            if (vehicle) showSelectedBusRoute(vehicle.properties);
            pointPopup?.remove();
            pointPopup = vehicle ? busInfoPanel(
              document.getElementById("bus-info"), document.getElementById("bus-info-body"),
              document.getElementById("bus-info-close"), () => map.resize()
            ) : new window.maplibregl.Popup({ closeOnClick: false })
              .setLngLat(event.lngLat).addTo(map);
            updatePointPopup();
            return;
          }
          pointPopup?.remove();
          const line = hits.find(feature => ["corridors", "mrt_routes"].includes(feature.layer.id));
          if (!line) return;
          const props = line.properties;
          const node = document.createElement("div");
          const name = document.createElement("strong");
          name.textContent = props.name;
          node.append(name);
          if (line.layer.id === "corridors") {
            putDetails(node, [["交通狀態", props.congested ? "塞車卡關" : props.avg_speed == null ? "未知" : "目前未偵測到卡關"]]);
          }
          new window.maplibregl.Popup().setLngLat(event.lngLat).setDOMContent(node).addTo(map);
        });
      });
    } catch {
      ui["map-status"].textContent = "無法顯示地圖，請確認 WebGL 與前端套件已載入。";
    }
  }

  if (params.get("offline") === "1") document.body.dataset.offline = "true";
  const {live: showSnapshot, metro: showMrtSchedule, error, connected} =
    dashboardUpdates(ui["update-errors"], renderLive, renderMetro);
  subscribeDashboard(showSnapshot, showMrtSchedule, error, undefined, connected);
  setupMap();
}

if (typeof module !== "undefined") {
  module.exports = { busInfoPanel, bindRoutePanel, bindLayerPanel, isViaStop, journeyStops, bindTrip, watchTrip, locateRide, fasterOption, bikeColor, corridorColor, scenarioFilter, replayUrl, replayTimestamp, visibleFeatures,
    bindPointLayers, bindMetroView, metroFitPadding, vehicleDetails, arrivalDetails, pointSourceData,
    addMapLayers, mapHits, updateMetroStationStyle, scheduleView, trainPositions, keepMissingTrains,
    prepareMetroTrainTracks, bindCrowdingEmbed, selectVehicleRoute, subscribeDashboard,
    dashboardUpdates, loadBasemapStyle, retryBasemapSources };
}
if (typeof document !== "undefined") document.addEventListener("DOMContentLoaded", startDashboard);
