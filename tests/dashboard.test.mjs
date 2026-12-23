import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { createRequire } from "node:module";
import * as basemap from "../basemap.mjs";

const require = createRequire(import.meta.url);

function dashboardClient(t, hostname) {
  const { subscribeDashboard } = require("../frontend/app.js");
  const previous = globalThis.location;
  globalThis.location = { hostname };
  t.after(() => {
    if (previous === undefined) delete globalThis.location;
    else globalThis.location = previous;
  });
  const timers = new Map();
  t.mock.method(globalThis, "setInterval", (callback, delay) => {
    assert.ok(!timers.has(delay));
    timers.set(delay, callback);
    return delay;
  });
  t.mock.method(globalThis, "clearInterval", id => timers.delete(id));
  const fetch = t.mock.method(globalThis, "fetch", async path => Response.json({path}));
  const handlers = new Map();
  const received = [];
  subscribeDashboard(data => received.push(data.path), data => received.push(data.path),
    () => received.push("error"), url => {
      assert.equal(url, "/api/live-stream");
      return { addEventListener: (name, handler) => handlers.set(name, handler) };
    });
  return { timers, fetch, handlers, received };
}

test("Quick Tunnel 開頁立即並行讀取兩份快照，定時重試且不重疊", async t => {
  const { timers, fetch, handlers, received } = dashboardClient(t, "demo.trycloudflare.com");
  assert.equal(handlers.size, 0);
  assert.deepEqual(fetch.mock.calls.map(call => call.arguments[0]).sort(), ["/api/live", "/api/mrt-schedule"]);
  assert.deepEqual([...timers.keys()].sort((a,b) => a-b), [5000, 45000]);
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual([...received].sort(), ["/api/live", "/api/mrt-schedule"]);
  fetch.mock.mockImplementationOnce(async () => { throw Error("offline"); });
  await timers.get(45000)();
  assert.equal(received.at(-1), "error");
  await timers.get(45000)();
  assert.equal(received.at(-1), "/api/live");
  let resolveRequest;
  fetch.mock.mockImplementationOnce(() => new Promise(resolve => { resolveRequest = resolve; }));
  const slow = timers.get(5000)();
  await timers.get(5000)();
  assert.equal(fetch.mock.callCount(), 5);
  resolveRequest(Response.json({path:"metro"}));
  await slow;
  assert.equal(received.at(-1), "metro");
});

test("一般網址優先 SSE，斷線時啟用一次備援，恢復後捨棄晚到的舊快照", async t => {
  const { timers, fetch, handlers, received } = dashboardClient(t, "demo.trycloudflare.com.example.org");
  assert.equal(fetch.mock.callCount(), 0);
  handlers.get("error")();
  handlers.get("error")();
  assert.equal(fetch.mock.callCount(), 2);
  assert.equal(timers.size, 2);
  handlers.get("live")({data:'{"path":"new"}'});
  handlers.get("metro")({data:'{"path":"train"}'});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(timers.size, 0);
  assert.deepEqual(received.slice(-2), ["new", "train"]);
});
const { bikeColor, corridorColor, scenarioFilter, replayUrl, replayTimestamp, visibleFeatures } = require("../frontend/app.js");

test("即時資料共用 SSE 連線並在重連後套用快照，行程檢查維持 180 秒", () => {
  const { subscribeDashboard, watchTrip } = require("../frontend/app.js");
  const app = readFileSync(new URL("../frontend/app.js", import.meta.url), "utf8");
  assert.doesNotMatch(app, /getJson\("\/api\/(?:live|mrt-schedule)"\)|setInterval\(refreshView/);
  assert.match(app, /subscribeDashboard\(showSnapshot, showMrtSchedule,/);
  assert.match(app, /watchTrip\(recheck\)/);
  const handlers = new Map();
  const calls = [];
  const stream = { addEventListener: (name, handler) => handlers.set(name, handler) };
  subscribeDashboard(data => calls.push(["live", data]), data => calls.push(["metro", data]),
    () => calls.push(["error"]), url => {
      assert.equal(url, "/api/live-stream");
      return stream;
    });
  const send = (name, data) => handlers.get(name)({data: JSON.stringify(data)});
  send("live", {timestamp: 1});
  send("metro", {trains: []});
  handlers.get("error")();
  send("live", {timestamp: 2});
  send("metro", {trains: ["updated"]});
  assert.deepEqual(calls, [["live", {timestamp: 1}], ["metro", {trains: []}], ["error"],
    ["live", {timestamp: 2}], ["metro", {trains: ["updated"]}]]);
  let tick;
  const stop = watchTrip(() => calls.push(["recheck"]), (callback, delay) => {
    assert.equal(delay, 180000);
    tick = callback;
    return 1;
  }, id => assert.equal(id, 1));
  tick();
  assert.deepEqual(calls.at(-1), ["recheck"]);
  stop();
});

test("最快路線使用舊轉乘表單式起終點，頁面移除重複搜尋與情境回放", () => {
  const html = readFileSync(new URL("../frontend/index.html", import.meta.url), "utf8");
  const app = readFileSync(new URL("../frontend/app.js", import.meta.url), "utf8");
  assert.doesNotMatch(html, /journey-form|轉乘推薦|交通情境|歷史塞車時間軸|scenario-buttons|resume-live/);
  assert.doesNotMatch(app, /journeyPickTarget|replay-catalog|pick-journey-|journey-form/);
  for (const [id, label] of [["start","起點"],["end","終點"]]) {
    assert.ok(html.includes('id="trip-'+id+'-value"'));
    assert.ok(html.includes('在地圖選'+label+'</button>'));
  }
  assert.match(html, /id="trip-offer"/);
  assert.match(html, /id="mrt-crowding-frame"/);
});

test("轉乘推薦仍載入實際捷運路網並以路網資料配對即時列車", () => {
  const app = readFileSync(new URL("../frontend/app.js", import.meta.url), "utf8");
  assert.match(app, /const metroMap = getJson\("\/api\/mrt-map"\)/);
  assert.match(app, /prepareMetroTrainTracks\(trainSnapshot, state\.mrtLayers\.mrt_routes\)/);
  assert.match(app, /trainSnapshot\.trackRoutesApplied\s*\?\s*trainPositions\(trainSnapshot, elapsed\)\s*:\s*EMPTY/);
});

test("地圖選站時保留公車站與 YouBike 站名稱", () => {
  const { pointSourceData } = require("../frontend/app.js");
  const source = pointSourceData({ features: [
    { id: "taipei:stop", properties: { name: "測試公車站" } },
    { id: "taipei:bike", properties: { name: "測試 YouBike 站" } },
  ] });
  assert.deepEqual(source.features.map(feature => feature.properties), [
    { id: "taipei:stop", name: "測試公車站" },
    { id: "taipei:bike", name: "測試 YouBike 站" },
  ]);
});

test("dashboard shows revised arrival without a road speed legend or the left train list", async () => {
  const { readFile } = await import("node:fs/promises");
  const html = await readFile(new URL("../frontend/index.html", import.meta.url), "utf8");
  const css = await readFile(new URL("../frontend/style.css", import.meta.url), "utf8");
  assert.match(html, /<h1>雙北轉乘服務網站<\/h1>/);
  assert.doesNotMatch(html, /mrt-schedule-list|mrt-schedule-status|speed-labels/);
  assert.match(html, /aria-controls="route-panel"/);
  assert.doesNotMatch(html, /mrt-transfer-form|查詢捷運轉乘/);
  assert.match(html, /mrt-schedule-toggle/);
  assert.match(css, /height:\s*100dvh/);
  assert.match(css, /\.sidebar\s*\{[^}]*overflow-y:\s*auto/);
  const { arrivalDetails } = require("../frontend/app.js");
  assert.deepEqual(arrivalDetails([{ route_name: "234", direction: "0", eta_seconds: 240,
    adjusted_eta_seconds: 152 }])[0][1], "約 3 分鐘（GPS 修正）");
});

test("板南線估算與空結果都保留班表估算字樣", () => {
  const { scheduleView } = require("../frontend/app.js");
  const html = readFileSync(new URL("../frontend/index.html", import.meta.url), "utf8");
  assert.match(html, /id="mrt-schedule-toggle"/);
  assert.deepEqual(scheduleView({ status: "ok", trains: [
    { label: "班表估算位置｜市政府站 → 國父紀念館站", terminal: "頂埔" },
    { label: "班表估算｜停靠板橋站", terminal: "亞東醫院" },
  ] }).rows, ["班表估算位置｜市政府站 → 國父紀念館站（往頂埔）", "班表估算｜停靠板橋站（往亞東醫院）"]);
  assert.match(scheduleView({ status: "ok", trains: [] }).status, /班表估算.*目前無/);
  assert.match(scheduleView({ status: "unavailable", trains: [] }).status, /班表估算.*資料不足/);
});

test("估算列車沿站間線段移動、停站時固定、抵達後消失", () => {
  const { addMapLayers, trainPositions } = require("../frontend/app.js");
  const html = readFileSync(new URL("../frontend/index.html", import.meta.url), "utf8");
  assert.match(html, /id="mrt-schedule-toggle"/);
  const layers = new Map();
  addMapLayers({ addSource() {}, addLayer: layer => layers.set(layer.id, layer) });
  assert.equal(layers.get("mrt_schedule_trains").source, "mrt_schedule_trains");
  const schedule = { trains: [{ id: "BL-1", line_id: "BL", color: "#529fff", terminal: "頂埔", motion: [
    { start: 100, end: 120, from: [121, 25], to: [122, 25], label: "班表估算位置｜甲站 → 乙站" },
    { start: 120, end: 130, from: [122, 25], to: [122, 25], label: "班表估算｜停靠乙站" },
  ] }] };
  const samples = [99, 110, 125, 130].map(t => trainPositions(schedule, t).features);
  assert.deepEqual(samples.map(features => features[0]?.geometry.coordinates),
    [undefined, [121.5, 25], [122, 25], undefined]);
  assert.equal(samples[2][0].properties.label, "班表估算｜停靠乙站");
});

test("擁擠度只留左側 iframe，沒有地圖來源、開關或背景 API", () => {
  const { addMapLayers } = require("../frontend/app.js");
  const layers = [];
  const sources = [];
  addMapLayers({ addSource: id => sources.push(id), addLayer: layer => layers.push(layer.id) });
  assert.ok(!layers.includes("mrt_crowd_stations"));
  assert.ok(!sources.includes("mrt_crowd_stations"));
  const html = readFileSync(new URL("../frontend/index.html", import.meta.url), "utf8");
  const js = readFileSync(new URL("../frontend/app.js", import.meta.url), "utf8");
  assert.match(html, /<iframe[^>]*id="mrt-crowding-frame"/);
  assert.doesNotMatch(html, /id="mrt-crowd-stations-(?:toggle|status)"/);
  assert.doesNotMatch(js, /\/api\/mrt-crowd-stations/);
});

test("擁擠面板切換五條路線的官方 iframe", () => {
  const { bindCrowdingEmbed } = require("../frontend/app.js");
  const html = readFileSync(new URL("../frontend/index.html", import.meta.url), "utf8");
  const root = "https://citydashboard.taipei/embed/";
  assert.match(html, /<iframe[^>]*id="mrt-crowding-frame"/);
  assert.deepEqual([...html.matchAll(/<option value="https:\/\/citydashboard\.taipei\/embed\/(\d+)\/taipei"/g)]
    .map(match => Number(match[1])), [79, 116, 117, 68, 217]);
  const control = Object.assign(new EventTarget(), { value: root + "217/taipei",
    selectedOptions: [{ textContent: "文湖線" }] });
  const frame = {}, link = {};
  bindCrowdingEmbed(control, frame, link);
  control.dispatchEvent(new Event("change"));
  assert.equal(frame.src, root + "217/taipei");
  assert.equal(frame.title, "文湖線擁擠程度");
  assert.equal(link.href, frame.src);
});

test("公車路線比對欄位保留到地圖，且捷運列車圖層仍可獨立顯示", () => {
  const { addMapLayers, pointSourceData, selectVehicleRoute } = require("../frontend/app.js");
  const properties = { route_name: "307區", RouteName: "307", SubRoute: "307區間車",
    SubRouteUID: "307A", direction: "1", city: "台北市", heading: 43 };
  const { features: [vehicle] } = pointSourceData({ features: [{ id: "bus", properties }] }, { vehicle: true });
  assert.deepEqual(vehicle.properties, { ...properties, id: "bus" });
  const features = [
    { properties: { City: "台北市", RouteName: "307", SubRouteUID: "307A", Direction: 0 } },
    { properties: { City: "台北市", RouteName: "307", SubRouteUID: "307A", Direction: 1 } },
    { properties: { City: "台北市", RouteName: "307", SubRouteUID: "307B", Direction: 1 } },
  ];
  assert.deepEqual(selectVehicleRoute(vehicle.properties, { features }), { features: [features[1]], fallback: false });
  const layers = [];
  addMapLayers({ addSource() {}, addLayer: layer => layers.push(layer.id) });
  assert.ok(layers.indexOf("selected-bus-route") < layers.indexOf("bus_vehicles"));
  assert.ok(layers.includes("mrt_schedule_trains"));
});

test("即時來源只有數字路線 ID 時仍以 GeoJSON 的支線代碼和方向選線", () => {
  const { selectVehicleRoute } = require("../frontend/app.js");
  const features = [
    { properties: { City: "台北市", RouteName: "南環幹線", SubRoute: null, Direction: 1 } },
    { properties: { City: "台北市", RouteName: "南環幹線", SubRoute: "TPE10142", Direction: 0 } },
    { properties: { City: "台北市", RouteName: "南環幹線", SubRoute: "TPE10142", Direction: 1 } },
    { properties: { City: "新北市", RouteName: "南環幹線", SubRoute: "NWT10142", Direction: 1 } },
  ];
  const vehicle = { RouteName: "南環幹線", route_id: "10142", city: "台北市", direction: "1" };
  assert.deepEqual(selectVehicleRoute(vehicle, { features }), { features: [features[2]], fallback: false });
  assert.deepEqual(selectVehicleRoute({ ...vehicle, route_id: "99999" }, { features }), {
    features: [features[0], features[2]], fallback: false,
  });
});

test("依車輛支線與方向選出公車軌跡，方向不符時按路線名稱回退", () => {
  const { selectVehicleRoute } = require("../frontend/app.js");
  const routes = { features: [
    { properties: { City: "台北市", RouteName: "307", SubRoute: "307區間車", Direction: 0 }, geometry: { type: "LineString", coordinates: [] } },
    { properties: { City: "台北市", RouteName: "307", SubRoute: "307區間車", Direction: 1 }, geometry: { type: "LineString", coordinates: [] } },
    { properties: { City: "新北市", RouteName: "307", SubRoute: null, Direction: 0 }, geometry: { type: "LineString", coordinates: [] } },
  ] };
  const preferred = selectVehicleRoute({ route_name: "307", SubRoute: "307區間車", direction: "1", city: "台北市" }, routes);
  assert.equal(preferred.fallback, false);
  assert.deepEqual(preferred.features.map(feature => feature.properties.Direction), [1]);
  const fallback = selectVehicleRoute({ route_name: "307", SubRoute: "不存在支線", direction: "0", city: "台北市" }, routes);
  assert.equal(fallback.fallback, true);
  assert.deepEqual(fallback.features.map(feature => feature.properties.Direction), [0]);
  const offline = selectVehicleRoute({ route_name: "公車調度中或離線", direction: "0" }, routes);
  assert.equal(offline.fallback, true);
  assert.equal(offline.features.length, 0);
  const noDirection = selectVehicleRoute({ route_name: "307", city: "台北市" }, routes);
  assert.equal(noDirection.fallback, true);
  assert.deepEqual(noDirection.features.map(feature => feature.properties.Direction), [0, 1]);
});

test("公車路線圖層位於點位下方，並只在點擊後載入路線資料", () => {
  const { addMapLayers } = require("../frontend/app.js");
  const layers = [];
  const sources = [];
  addMapLayers({ addSource: id => sources.push(id), addLayer: layer => layers.push(layer.id) });
  assert.ok(sources.includes("selected-bus-route"));
  assert.ok(layers.indexOf("selected-bus-route") < layers.indexOf("bus_stops"));
  assert.ok(layers.indexOf("selected-bus-route") < layers.indexOf("bus_vehicles"));
  const app = readFileSync(new URL("../frontend/app.js", import.meta.url), "utf8");
  assert.match(app, /function loadBusRoutes\(\)/);
  assert.match(app, /fetch\("\/bus_routes\.geojson"/);
});

test("點位可獨立開關並同時出現在縮放範圍", () => {
  const { bindPointLayers } = require("../frontend/app.js");
  const ids = ["bus_vehicles", "bus_stops", "youbike"];
  const controls = Object.fromEntries(ids.map(id => [id, Object.assign(new EventTarget(), { checked: true })]));
  const visibility = {};
  bindPointLayers({ setLayoutProperty: (id, key, value) => { visibility[id] = value; } }, controls, () => {});
  assert.deepEqual(Object.values(visibility), ["visible", "visible", "visible"]);
  controls.bus_stops.checked = false;
  controls.bus_stops.dispatchEvent(new Event("change"));
  assert.deepEqual(visibility, { bus_vehicles: "visible", bus_stops: "none", youbike: "visible" });
  const data = Object.fromEntries(ids.map(id => [id, { features: [id] }]));
  assert.deepEqual(visibleFeatures(data, "night", { bus_vehicles: true, bus_stops: false, youbike: true }),
                   ["bus_vehicles", "youbike"]);
});

test("捷運路線、車站和出口可獨立控制並納入縮放範圍", () => {
  const { addMapLayers, bindPointLayers } = require("../frontend/app.js");
  const html = readFileSync(new URL("../frontend/index.html", import.meta.url), "utf8");
  const layers = new Map();
  const sources = new Set();
  const visibility = new Map();
  const ids = ["mrt_routes", "mrt_stations", "mrt_exits"];
  const controls = Object.fromEntries(ids.map(id => [id, Object.assign(new EventTarget(), { checked: true })]));
  const map = {
    addSource: id => sources.add(id),
    addLayer: layer => layers.set(layer.id, layer),
    setLayoutProperty: (id, prop, value) => visibility.set(id, value),
  };
  addMapLayers(map);
  for (const id of ids) {
    assert.match(html, new RegExp(`id="layer-${id}"`));
    assert.ok(sources.has(id));
    assert.equal(layers.get(id).source, id);
  }
  assert.equal(layers.get("mrt_routes").type, "line");
  bindPointLayers(map, controls, () => {}, ids);
  controls.mrt_stations.checked = false;
  controls.mrt_stations.dispatchEvent(new Event("change"));
  assert.deepEqual(ids.map(id => visibility.get(id)), ["visible", "none", "visible"]);
  const data = Object.fromEntries(ids.map(id => [id, { features: [id] }]));
  assert.deepEqual(visibleFeatures(data, "night", { mrt_stations: false }), ["mrt_routes", "mrt_exits"]);
});

test("公車及站牌彈窗保留方向，零秒與缺資料有不同顯示", () => {
  const { vehicleDetails, arrivalDetails } = require("../frontend/app.js");
  assert.deepEqual(vehicleDetails({ route_name: "307", vehicle_id: "ABC", direction: "1", located_at: "stamp" }, x => x),
                   [["路線", "307"], ["車號", "ABC"], ["方向", "返程"], ["定位時間", "stamp"]]);
  assert.deepEqual(arrivalDetails([
    { route_name: "307", direction: "0", eta_seconds: 0 },
    { route_name: "307", direction: "1", eta_seconds: 61 },
    { route_name: "藍1", direction: "0", eta_seconds: null, status: -1 },
  ]), [["307 去程", "即將到站"], ["307 返程", "約 2 分鐘"], ["藍1 去程", "尚未發車"]]);
});

test("密集即時點位上方可見捷運線並可切換至只看捷運", () => {
  const { addMapLayers, bindMetroView } = require("../frontend/app.js");
  const html = readFileSync(new URL("../frontend/index.html", import.meta.url), "utf8");
  assert.match(html, /<button id="metro-view"[^>]*disabled>只看捷運<\/button>/);
  assert.ok(html.indexOf('id="metro-view"') < html.indexOf('id="layer-bus_vehicles"'));
  assert.doesNotMatch(html, /路線以相鄰站直線示意/);
  for (const id of ["bus_vehicles", "bus_stops", "youbike", "mrt_routes", "mrt_stations", "mrt_exits"]) {
    assert.match(html, new RegExp(`id="layer-${id}"[^>]*\\bchecked\\b`));
  }
  const layerOrder = [];
  addMapLayers({ addSource() {}, addLayer: layer => layerOrder.push(layer.id) });
  for (const id of ["bus_vehicles", "bus_stops", "youbike"]) {
    assert.ok(layerOrder.indexOf(id) < layerOrder.indexOf("mrt_routes"));
  }

  const previous = { bus_vehicles: true, bus_stops: false, youbike: true,
    mrt_routes: true, mrt_stations: false, mrt_exits: false };
  const controls = Object.fromEntries(Object.entries(previous)
    .map(([id, checked]) => [id, Object.assign(new EventTarget(), { checked })]));
  const button = Object.assign(new EventTarget(), { disabled: true, textContent: "只看捷運" });
  const modes = [];
  const checkboxes = () => Object.fromEntries(Object.entries(controls).map(([id, input]) => [id, input.checked]));
  bindMetroView(button, controls, metroOnly => modes.push(metroOnly));
  assert.equal(button.disabled, false);
  button.dispatchEvent(new Event("click"));
  assert.deepEqual(checkboxes(), { bus_vehicles: false, bus_stops: false, youbike: false,
    mrt_routes: true, mrt_stations: true, mrt_exits: true });
  assert.equal(button.textContent, "恢復預設圖層");
  button.dispatchEvent(new Event("click"));
  assert.deepEqual(checkboxes(), Object.fromEntries(Object.keys(previous).map(id => [id, true])));
  assert.equal(button.textContent, "只看捷運");
  assert.deepEqual(modes, [true, false]);
});

test("捷運出口的小點位支援附近的點擊，既有點位優先", () => {
  const { mapHits } = require("../frontend/app.js");
  const point = { x: 30, y: 50 };
  const exit = { layer: { id: "mrt_exits" } };
  const station = { layer: { id: "mrt_stations" } };
  const calls = [];
  const map = {
    queryRenderedFeatures(target, options) {
      calls.push([target, options.layers]);
      return target === point ? [] : [exit];
    },
  };
  assert.deepEqual(mapHits(map, point), [exit]);
  assert.deepEqual(calls[1], [[[24, 44], [36, 56]], ["mrt_exits"]]);
  const matchingMap = { queryRenderedFeatures: target => target === point ? [station] : [exit] };
  assert.deepEqual(mapHits(matchingMap, point), [station]);
});

test("只看捷運時的縮放範圍避開右上圖層面板", () => {
  const { metroFitPadding } = require("../frontend/app.js");
  assert.deepEqual(metroFitPadding(900, 205), { top: 68, right: 225, bottom: 36, left: 24 });
  assert.deepEqual(metroFitPadding(300, 205), { top: 68, right: 176, bottom: 36, left: 24 });
});

test("批次檔的捷運視圖在圖層可用後自動啟用", () => {
  const { bindMetroView } = require("../frontend/app.js");
  const controls = { bus_vehicles: Object.assign(new EventTarget(), { checked: true }),
    mrt_routes: Object.assign(new EventTarget(), { checked: true }),
    mrt_exits: Object.assign(new EventTarget(), { checked: false }) };
  const button = Object.assign(new EventTarget(), { disabled: true, textContent: "只看捷運" });
  button.click = () => button.dispatchEvent(new Event("click"));
  const modes = [];
  bindMetroView(button, controls, active => modes.push(active), true);
  assert.deepEqual(modes, [true]);
  assert.equal(controls.bus_vehicles.checked, false);
  assert.equal(controls.mrt_exits.checked, true);
  assert.equal(button.textContent, "恢復預設圖層");
});

test("白色捷運站名與出口標籤和點位圖層同步顯示", () => {
  const { addMapLayers, bindPointLayers } = require("../frontend/app.js");
  const layers = new Map();
  const visibility = new Map();
  const map = { addSource() {}, addLayer: layer => layers.set(layer.id, layer),
    setLayoutProperty: (id, key, value) => visibility.set(id, value) };
  addMapLayers(map);
  for (const [id, property] of [["mrt_stations", "name"], ["mrt_exits", "label"]]) {
    const { source, layout, paint } = layers.get(`${id}_labels`);
    assert.equal(source, id);
    assert.deepEqual(layout["text-field"], ["get", property]);
    assert.equal(layout["text-allow-overlap"], false);
    assert.equal(layout["text-rotation-alignment"], "viewport");
    assert.equal(paint["text-color"], "#fff");
    const control = Object.assign(new EventTarget(), { checked: true });
    bindPointLayers(map, { [id]: control }, () => {}, [id]);
    assert.equal(visibility.get(`${id}_labels`), "visible");
    control.checked = false;
    control.dispatchEvent(new Event("change"));
    assert.equal(visibility.get(`${id}_labels`), "none");
  }
});

test("捷運路線關閉時，車站依路線上色且僅顯示可見的轉乘站分色", () => {
  const { addMapLayers, updateMetroStationStyle } = require("../frontend/app.js");
  const layers = new Map();
  const style = new Map();
  const map = { addSource() {}, addLayer: layer => layers.set(layer.id, layer),
    setPaintProperty: (id, key, value) => style.set(`${id}:${key}`, value),
    setLayoutProperty: (id, key, value) => style.set(`${id}:${key}`, value) };
  addMapLayers(map);
  assert.equal(layers.get("mrt_station_splits").source, "mrt_stations");
  const controls = { mrt_routes: { checked: true }, mrt_stations: { checked: true } };
  updateMetroStationStyle(map, controls);
  assert.equal(style.get("mrt_stations:circle-color"), "#f8fbff");
  assert.equal(style.get("mrt_station_splits:visibility"), "none");
  controls.mrt_routes.checked = false;
  updateMetroStationStyle(map, controls);
  assert.deepEqual(style.get("mrt_stations:circle-color"), ["get", "color"]);
  assert.equal(style.get("mrt_station_splits:visibility"), "visible");
  controls.mrt_stations.checked = false;
  updateMetroStationStyle(map, controls);
  assert.equal(style.get("mrt_station_splits:visibility"), "none");
});

test("相鄰出口與車站標籤重疊時，車站名稱優先", () => {
  const { addMapLayers } = require("../frontend/app.js");
  const layers = [];
  addMapLayers({ addSource() {}, addLayer: layer => layers.push(layer.id) });
  assert.ok(layers.indexOf("mrt_stations_labels") > layers.indexOf("mrt_exits_labels"));
});

test("捷運全圖縮小點位以避免站點蓋住站間線段", () => {
  const { addMapLayers } = require("../frontend/app.js");
  const layers = new Map();
  addMapLayers({ addSource() {}, addLayer: layer => layers.set(layer.id, layer) });
  for (const id of ["mrt_stations", "mrt_exits"]) {
    const radius = layers.get(id).paint["circle-radius"];
    assert.deepEqual(radius.slice(0, 3), ["interpolate", ["linear"], ["zoom"]]);
    assert.equal(radius[3], 9);
    assert.ok(radius[4] <= 2);
    assert.ok(radius.at(-1) >= 4);
  }
});

test("站牌轉成圖磚後仍可用字串 ID 找回原始 ETA", () => {
  const { pointSourceData } = require("../frontend/app.js");
  const stop = { type: "Feature", id: "taipei:6017", geometry: { type: "Point", coordinates: [121.5, 25] },
    properties: { arrivals: [{ route_name: "307", eta_seconds: 90 }] } };
  const source = pointSourceData({ type: "FeatureCollection", features: [stop] });
  assert.deepEqual(source.features[0].properties, { id: "taipei:6017" });
  assert.equal(stop.properties.arrivals[0].eta_seconds, 90);
});

test("公車圖標使用 GPS 方位，白色路線字樣留在圖標上方", () => {
  const { addMapLayers, pointSourceData } = require("../frontend/app.js");
  const layers = new Map();
  addMapLayers({ addSource() {}, addLayer: layer => layers.set(layer.id, layer) });
  const { type, layout, paint } = layers.get("bus_vehicles");
  assert.equal(type, "symbol");
  assert.deepEqual(layout["icon-image"], ["case", ["has", "heading"], "bus-arrow", "bus-square"]);
  assert.deepEqual(layout["icon-rotate"], ["coalesce", ["get", "heading"], 0]);
  assert.equal(layout["icon-rotation-alignment"], "map");
  assert.deepEqual(layout["text-field"], ["get", "route_name"]);
  assert.equal(layout["text-rotation-alignment"], "viewport");
  assert.equal(layout["text-anchor"], "bottom");
  assert.ok(layout["text-offset"][1] < 0);
  assert.equal(layout["text-allow-overlap"], false);
  assert.equal(layout["text-optional"], true);
  assert.equal(layout["icon-allow-overlap"], true);
  assert.equal(paint["text-color"], "#fff");

  const source = pointSourceData({ features: [
    { id: "bus:1", properties: { route_name: "307區", heading: 0, vehicle_id: "ABC" } },
    { id: "bus:2", properties: { route_name: "藍1", heading: null } },
  ] }, { vehicle: true });
  assert.deepEqual(source.features.map(feature => feature.properties), [
    { id: "bus:1", route_name: "307區", heading: 0 },
    { id: "bus:2", route_name: "藍1" },
  ]);
});

test("看板提供三種底圖及明暗控制，並載入共用模組", () => {
  const html = readFileSync(new URL("../frontend/index.html", import.meta.url), "utf8");
  const app = readFileSync(new URL("../frontend/app.js", import.meta.url), "utf8");
  const backend = readFileSync(new URL("../backend/main.py", import.meta.url), "utf8");
  const staticModule = readFileSync(new URL("../frontend/basemap.mjs", import.meta.url), "utf8");
  assert.match(html, /<select id="basemap" disabled>/);
  for (const source of ["openfreemap", "emap", "photo2"]) assert.match(html, new RegExp(`value="${source}"`));
  assert.match(html, /<button id="basemap-theme"/);
  assert.match(app, /import\("\.\/basemap\.mjs"\)/);
  assert.match(backend, /@app\.get\("\/basemap\.mjs"/);
  assert.match(backend, /@app\.get\("\/bus_routes\.geojson"/);
  assert.match(staticModule, /export function bindBasemapControls/);
});

test("看板切換原地更新底圖及主題，保留相機和交通圖層", () => {
  const selection = new EventTarget();
  Object.assign(selection, { value: "openfreemap", disabled: true });
  const theme = new EventTarget();
  Object.assign(theme, { hidden: true, disabled: true });
  const layers = ["emap", "photo2", "openfreemap", "corridors", "youbike", "advice-route"];
  const layout = new Map();
  const paint = new Map();
  const map = {
    getStyle: () => ({ layers: layers.map(id => ({ id, source: id })) }),
    setLayoutProperty: (id, property, value) => layout.set(`${id}:${property}`, value),
    setPaintProperty: (id, property, value) => paint.set(`${id}:${property}`, value),
  };

  basemap.bindBasemapControls(map, selection, theme);
  assert.equal(selection.disabled, false);
  assert.equal(theme.hidden, true);
  for (const source of ["emap", "photo2"]) {
    selection.value = source;
    selection.dispatchEvent(new Event("change"));
    assert.equal(layout.get(`${source}:visibility`), "visible");
    assert.equal(theme.hidden, false);
    assert.equal(theme.disabled, false);
    theme.dispatchEvent(new Event("click"));
    assert.equal(paint.get(`${source}:raster-brightness-max`), 0.56);
    theme.dispatchEvent(new Event("click"));
    assert.equal(paint.get(`${source}:raster-brightness-max`), 1);
  }
  selection.value = "openfreemap";
  selection.dispatchEvent(new Event("change"));
  assert.equal(theme.hidden, true);
  assert.equal(layout.get("openfreemap:visibility"), "visible");
  for (const id of layers.slice(3)) assert.equal(layout.has(`${id}:visibility`), false);
});

test("速度與車輛庫存顏色使用可解釋的門檻", () => {
  assert.equal(bikeColor(0, true, true), "#ff9c52");
  assert.equal(bikeColor(1, true, true), "#ffd169");
  assert.equal(bikeColor(3, true, true), "#ffd169");
  assert.equal(bikeColor(4, true, true), "#6cf3a3");
  assert.equal(bikeColor(null, true, true), "#858b91");
  assert.equal(bikeColor(3, false, true), "#858b91");
  assert.equal(bikeColor(12, true, false), "#858b91");
  assert.equal(corridorColor(null), "#858b91");
  assert.equal(corridorColor(5), "#f06262");
  assert.equal(corridorColor(30), "#64dc90");
});

test("YouBike 圖例說明四種庫存狀態", () => {
  const html = readFileSync(new URL("../frontend/index.html", import.meta.url), "utf8");
  const css = readFileSync(new URL("../frontend/style.css", import.meta.url), "utf8");
  for (const [style, label, color] of [
    ["empty", "0 台", "#ff9c52"], ["low", "1–3 台", "#ffd169"],
    ["available", "4 台以上", "#6cf3a3"], ["gray", "停用／待更新", "#858b91"],
  ]) {
    assert.match(html, new RegExp(`class="dot ${style}" aria-hidden="true"></i>${label}`));
    assert.match(css, new RegExp(`\\.dot\\.${style}\\s*\\{[^}]*background:\\s*${color}`));
  }
});

test("回放滑桿保留即時位置，只有一筆快照時也能切換", () => {
  const first = "2026-12-04T07:30:00+08:00";
  const second = "2026-12-04T07:45:00+08:00";
  assert.equal(replayTimestamp([first], "0"), null);
  assert.equal(replayTimestamp([first], "1"), first);
  assert.equal(replayTimestamp([first, second], "2"), second);
  assert.equal(replayTimestamp([], "1"), null);
});

test("縮放至資料範圍只採用當前情境可見的走廊和單車站", () => {
  const arterial = { properties: { kind: "arterial" } };
  const bike = { properties: { id: "station" } };
  const snapshot = { corridors: { features: [arterial] }, youbike: { features: [] } };
  assert.deepEqual(visibleFeatures(snapshot, "morning"), []);
  assert.deepEqual(visibleFeatures(snapshot, "parallel"), [arterial]);
  snapshot.youbike.features.push(bike);
  assert.deepEqual(visibleFeatures(snapshot, "morning"), [bike]);
  assert.deepEqual(visibleFeatures(snapshot, "night"), [arterial, bike]);
});

test("情境走廊與回放查詢只經過後端", () => {
  assert.deepEqual(scenarioFilter("morning"), ["==", ["get", "kind"], "bridge"]);
  assert.deepEqual(scenarioFilter("parallel"), ["==", ["get", "kind"], "arterial"]);
  assert.equal(scenarioFilter("night"), null);
  assert.equal(replayUrl("2026-12-04T07:30:00+08:00"),
               "/api/replay?timestamp=2026-12-04T07%3A30%3A00%2B08%3A00");
  const html = readFileSync(new URL("../frontend/index.html", import.meta.url), "utf8");
  assert.match(html, /id="advice-form"/);
  for (const id of ["morning", "parallel", "night", "replay-slider"]) {
    assert.doesNotMatch(html, new RegExp(`id="${id}"`));
  }
});
