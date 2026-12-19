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
      best = { coordinate, separation, distanceAlong: distanceAlong + segmentLength * fraction };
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
  const { kind } = SCENARIOS[mode];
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
  for (const id of ["corridors", "advice-route", "selected-bus-route", "journey-route", ...POINT_LAYERS, ...MRT_LAYERS, TRAIN_LAYER]) {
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
  map.addLayer({ id: "journey-route-casing", type: "line", source: "journey-route",
    layout: { "line-cap": "round", "line-join": "round" },
    paint: { "line-color": "#101820", "line-width": 10, "line-opacity": 0.9 } });
  map.addLayer({ id: "journey-route", type: "line", source: "journey-route",
    layout: { "line-cap": "round", "line-join": "round" },
    paint: { "line-color": ["match", ["get", "mode"], "mrt", "#ff62d5", "bus", "#fff176",
      "bike", "#68f5ae", "#7de7ff"], "line-width": 6, "line-opacity": 0.96 } });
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

function bindTrip(map, onSelect) {
  const element = id => document.getElementById("trip-" + id);
  const picks = [element("start"), element("end")];
  const search = element("search"), clear = element("clear"), info = element("info");
  const points = [null, null];
  let picking = null, revision = 0, timer;
  map.addSource("journey", { type: "geojson", data: EMPTY });
  const line = { type: "line", source: "journey", filter: ["==", "$type", "LineString"],
    layout: { "line-cap": "round", "line-join": "round" } };
  map.addLayer({ ...line, id: "journey-border", paint: { "line-color": "#10252c", "line-width": 9 } });
  map.addLayer({ ...line, id: "journey-line", paint: { "line-color": ["get", "color"], "line-width": 5 } });
  map.addLayer({ id: "journey-stops", source: "journey", type: "circle",
    filter: ["==", "$type", "Point"], paint: { "circle-color": "#fff", "circle-radius": 8,
      "circle-stroke-color": "#153647", "circle-stroke-width": 3 } });

  function draw(legs = []) {
    const features = legs.map(({ mode, path }) => ({
      type: "Feature", geometry: { type: "LineString", coordinates: path },
      properties: { color: mode === "步行" ? "#c4d3de" : mode === "YouBike" ? "#55edaf" :
        mode.startsWith("公車") ? "#ffbe54" : "#54bcff" },
    }));
    for (const coordinates of [...points.filter(Boolean), ...legs.map(leg => leg.path.at(-1))]) {
      features.push({ type: "Feature", geometry: { type: "Point", coordinates }, properties: {} });
    }
    map.getSource("journey").setData({ type: "FeatureCollection", features });
    for (const id of ["journey-border", "journey-line", "journey-stops"]) map.moveLayer(id);
  }

  function select(index) {
    picking = index;
    picks.forEach((button, i) => {
      button.disabled = false;
      button.setAttribute("aria-pressed", String(index === i));
      button.textContent = (points[i] ? "✓ " : "選") + (i ? "終點" : "起點");
    });
    map.getCanvas().style.cursor = index === null ? "" : "crosshair";
    search.disabled = points.includes(null) || index !== null;
    clear.disabled = !points.some(Boolean) && index === null;
    info.textContent = index === null ? (search.disabled ? "在地圖上選取起點與終點" : "按搜尋，以現在時間出發") :
      "請點選地圖上的" + (index ? "終點" : "起點");
  }

  function reset() {
    revision++;
    clearInterval(timer);
    element("banner").hidden = true;
    element("steps").replaceChildren();
    map.resize();
    draw();
  }

  picks.forEach((button, index) => button.onclick = () => {
    onSelect();
    reset();
    select(picking === index ? null : index);
  });
  clear.onclick = () => {
    points.fill(null);
    reset();
    select(null);
  };
  select(null);

  search.onclick = async () => {
    const departure = new Date();
    reset();
    const request = revision;
    search.disabled = true;
    info.textContent = "計算最快路線中…";
    const query = new URLSearchParams({ lon: points[0][0], lat: points[0][1],
      to_lon: points[1][0], to_lat: points[1][1], departure: departure.toISOString() });
    try {
      const trip = await getJson("/api/trip?" + query);
      if (request !== revision) return;
      const { legs, counts } = trip;
      info.textContent = `起點候選 · 公車 ${counts.bus} ｜ 捷運 ${counts.metro} ｜ YouBike ${counts.bike}。路線為示意，步行與騎乘按距離估算。`;
      for (const leg of legs) {
        const row = document.createElement("li");
        const time = new Date(departure.getTime() + leg.end * 1000);
        row.textContent = time.toLocaleTimeString("zh-TW", { hour12: false, hour: "2-digit", minute: "2-digit" }) +
          "　" + leg.mode + " → " + leg.name;
        element("steps").append(row);
      }
      function update() {
        const elapsed = (Date.now() - departure.getTime()) / 1000;
        const next = legs.find(leg => leg.end > elapsed);
        element("time").textContent = next ? "剩 " + Math.ceil((trip.seconds - elapsed) / 60) + " 分" : "預計已抵達";
        element("next").textContent = next ? "下一站 → " + next.name : "目的地";
        if (!next) clearInterval(timer);
      }
      timer = setInterval(update, 1000);
      update();
      element("banner").hidden = false;
      map.resize();
      draw(legs);
      const bounds = new window.maplibregl.LngLatBounds();
      for (const leg of legs) for (const point of leg.path) bounds.extend(point);
      const width = map.getContainer().clientWidth;
      const height = map.getContainer().clientHeight;
      map.fitBounds(bounds, { maxZoom: 17, duration: 400, padding: {
        top: Math.min(90, height * .3), bottom: 30, left: 28, right: Math.min(245, width * .52) } });
    } catch (error) {
      if (request === revision) info.textContent = error.message;
    } finally {
      if (request === revision) search.disabled = false;
    }
  };
  const pick = event => {
    if (picking === null) return false;
    points[picking] = event.lngLat.toArray();
    draw();
    select(points.indexOf(null) === -1 ? null : points.indexOf(null));
    return true;
  };
  pick.cancel = () => { reset(); select(null); };
  return pick;
}

function startDashboard() {
  const params = new URLSearchParams(location.search);
  const ui = Object.fromEntries([
    "map", "map-status", "map-legend", "basemap", "basemap-theme", "fit-data", "scenario-info", "replay-slider", "replay-caption", "resume-live",
    "snapshot-status", "advice-form", "advice-result", "night-fields", "request-advice", "journey-form", "journey-result",
    "journey-summary", "pick-journey-origin", "pick-journey-destination", "scenario-buttons", "mrt-status", "metro-view",
    "mrt-schedule-toggle",
    "mrt-crowding-line", "mrt-crowding-frame", "mrt-crowding-link",
  ].map(id => [id, document.getElementById(id)]));
  const layerControls = Object.fromEntries([...POINT_LAYERS, ...MRT_LAYERS]
    .map(id => [id, document.getElementById("layer-" + id)]));
  const state = { scenario: "morning", replayStamp: null, stamps: [], snapshot: null, map: null,
    mapReady: false, viewRevision: 0, adviceRevision: 0, adviceRoute: EMPTY, journeyRoute: EMPTY,
    mrtLayers: {}, metroOnly: false };
  const shownFeatures = () => {
    const data = { ...state.snapshot, ...state.mrtLayers };
    if (state.metroOnly) data.corridors = EMPTY;
    const visibility = Object.fromEntries(Object.entries(layerControls).map(([id, input]) => [id, input.checked]));
    return visibleFeatures(data, state.scenario, visibility);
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
  const journeyForm = ui["journey-form"];
  const journeyOrigin = journeyForm.elements.origin;
  const journeyDestination = journeyForm.elements.destination;
  let journeyPickTarget = null, pickTrip;
  const pickButtons = { origin: ui["pick-journey-origin"], destination: ui["pick-journey-destination"] };
  for (const [target, button] of Object.entries(pickButtons)) {
    button.addEventListener("click", () => {
      if (pickTrip) pickTrip.cancel();
      journeyPickTarget = target;
      ui["map-status"].textContent = target === "origin" ? "請在地圖點選起點" : "請在地圖點選終點";
      if (state.map) state.map.getCanvas().style.cursor = "crosshair";
    });
  }
  function showJourney(journey, labels) {
    const summary = ui["journey-summary"];
    summary.replaceChildren();
    if (journey.status !== "ok") {
      summary.textContent = journey.message || "目前找不到可用行程";
      ui["journey-result"].textContent = journey.message || "目前找不到可用行程";
      state.journeyRoute = EMPTY;
      paintMap();
      return;
    }
    const values = [
      ["起訖", `${labels.origin} → ${labels.destination}`],
      ["所需時間", formatJourneyDuration(journey.total_seconds)],
      ["抵達時間", formatTime(journey.arrival_at)],
    ];
    for (const [label, value] of values) {
      const item = document.createElement("div");
      const term = document.createElement("strong");
      term.textContent = `${label}：`;
      item.append(term, document.createTextNode(value));
      summary.append(item);
    }
    const list = document.createElement("ol");
    for (const step of journey.steps) {
      const item = document.createElement("li");
      item.textContent = `${step.label}｜${formatJourneyDuration(step.seconds)}` +
        (step.transfer_seconds ? `｜轉乘／候車 ${formatJourneyDuration(step.transfer_seconds)}（${step.transfer_label}）` : "") +
        (step.estimated ? "｜速度估算" : "");
      list.append(item);
    }
    summary.append(list);
    ui["journey-result"].textContent = "行程路線已標示於地圖；速度估算路段已註明。";
    state.journeyRoute = journey.geometry || EMPTY;
    paintMap();
    if (state.mapReady && window.turf && state.journeyRoute.features.length) {
      state.map.fitBounds(window.turf.bbox(state.journeyRoute), { padding: 65, maxZoom: 16, duration: 450 });
    }
  }
  journeyForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (!journeyOrigin.dataset.coordinates || !journeyDestination.dataset.coordinates) {
      ui["journey-result"].textContent = "請先在地圖選擇起點與終點。";
      return;
    }
    journeyForm.setAttribute("aria-busy", "true");
    ui["journey-result"].textContent = "正在搜尋捷運、公車與 YouBike 行程…";
    try {
      const response = await fetch("/api/journey", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ origin: JSON.parse(journeyOrigin.dataset.coordinates),
          destination: JSON.parse(journeyDestination.dataset.coordinates),
          origin_label: journeyOrigin.dataset.label, destination_label: journeyDestination.dataset.label,
          available_in_minutes: Number(journeyForm.elements.available_in_minutes.value) }) });
      const journey = await response.json();
      if (!response.ok) throw Error(journey.detail || "轉乘搜尋暫時失敗");
      showJourney(journey, { origin: journeyOrigin.dataset.label, destination: journeyDestination.dataset.label });
    } catch (error) {
      ui["journey-result"].textContent = error.message;
    } finally {
      journeyForm.removeAttribute("aria-busy");
    }
  });

  async function refreshMrtSchedule() {
    const result = await getJson("/api/mrt-schedule").catch(() => ({ status: "unavailable", trains: [] }));
    const received = performance.now();
    trainSnapshot = keepMissingTrains(trainSnapshot, result, (received - scheduleReceived) / 1000);
    scheduleReceived = received;
    if (state.mrtLayers.mrt_routes) trainSnapshot = prepareMetroTrainTracks(trainSnapshot, state.mrtLayers.mrt_routes);
    updatePointPopup();
    setTimeout(refreshMrtSchedule, 5_000);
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
        if (state.replayStamp === null) {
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
      if (selectedPoints.length === 1) pointPopup.setLngLat(feature.geometry.coordinates);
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
    map.getSource("journey-route").setData(state.journeyRoute);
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
    clearSelectedBusRoute();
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
      const style = document.body.dataset.offline === "true" ? neutral :
        await getJson("/basemap.style.json").catch(() => neutral);
      style.glyphs ??= "https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf";
      const map = new window.maplibregl.Map({ container: ui.map, style, center: [121.52, 25.045],
        zoom: 11.4, dragPan: true, scrollZoom: true });
      state.map = map;
      map.addControl(new window.maplibregl.NavigationControl({ showCompass: false }), "bottom-right");
      map.on("error", () => { ui["map-status"].textContent = "部分底圖資源無法載入"; });
      map.once("style.load", () => {
        addVehicleImages(map, "bus", "#ffd169", "#13191d");
        addMapLayers(map);
        bindPointLayers(map, { [TRAIN_LAYER]: ui["mrt-schedule-toggle"] }, () => {
          const visible = ui["mrt-schedule-toggle"].checked;
          map.setLayoutProperty(`${TRAIN_LAYER}_labels`, "visibility", visible ? "visible" : "none");
        }, [TRAIN_LAYER]);
        requestAnimationFrame(animateTrains);
        bindPointLayers(map, layerControls, onLayerChange);
        if (style !== neutral) bindBasemapControls(map, ui.basemap, ui["basemap-theme"]);
        state.mapReady = true;
        ui["map-status"].textContent = "";
        paintMap();
        loadMrtLayers(map);
        pickTrip = bindTrip(map, () => {
          journeyPickTarget = null;
          ui["map-status"].textContent = "";
          ui["journey-summary"].replaceChildren();
          state.journeyRoute = EMPTY;
          paintMap();
        });
        map.on("click", event => {
          if (journeyPickTarget) {
            const selectable = mapHits(map, event.point).find(feature =>
              ["mrt_stations", "mrt_exits", "bus_stops", "youbike"].includes(feature.layer.source));
            const coordinates = selectable?.geometry?.type === "Point" ? selectable.geometry.coordinates :
              [event.lngLat.lng, event.lngLat.lat];
            const properties = selectable?.properties || {};
            const source = selectable?.layer?.source;
            const label = source === "mrt_stations" ? `${properties.name}捷運站` :
              source === "mrt_exits" ? `${properties.label || properties.name || "捷運出口"}` :
                source === "bus_stops" ? `${properties.name || "公車站"}` :
                  source === "youbike" ? `${properties.name || "YouBike 站"}` :
                    `地圖位置 ${coordinates[0].toFixed(5)}, ${coordinates[1].toFixed(5)}`;
            const input = journeyPickTarget === "origin" ? journeyOrigin : journeyDestination;
            input.value = `${label}（${coordinates[0].toFixed(5)}, ${coordinates[1].toFixed(5)}）`;
            input.dataset.coordinates = JSON.stringify(coordinates);
            input.dataset.label = label;
            journeyPickTarget = null;
            map.getCanvas().style.cursor = "";
            ui["map-status"].textContent = "";
            ui["journey-summary"].replaceChildren();
            ui["journey-result"].textContent = "起訖位置已設定；按「開始搜尋」計算行程。";
            state.journeyRoute = EMPTY;
            paintMap();
            return;
          }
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
            pointPopup = new window.maplibregl.Popup({ closeOnClick: false })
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
  setScenario("morning");
  refreshView();
  refreshMrtSchedule();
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
    bindPointLayers, bindMetroView, metroFitPadding, vehicleDetails, arrivalDetails, pointSourceData,
    addMapLayers, mapHits, updateMetroStationStyle, scheduleView, trainPositions, keepMissingTrains,
    prepareMetroTrainTracks, bindCrowdingEmbed, selectVehicleRoute };
}
if (typeof document !== "undefined") document.addEventListener("DOMContentLoaded", startDashboard);
