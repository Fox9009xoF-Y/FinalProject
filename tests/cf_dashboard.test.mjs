import assert from "node:assert/strict";
import test from "node:test";
import app from "../frontend/app.js";

test("上游部分失敗時獨立標示原因，捷運無效動態不可覆蓋快照", () => {
  const status = {textContent:""};
  let metro;
  const updates = app.dashboardUpdates(status, () => {}, data => { metro = data; });
  const empty = {features:[]};
  const live = {youbike:empty, corridors:empty, bus_stops:empty, bus_vehicles:empty};
  updates.live({...live, source_status:{taipei:{error:"TimeoutError"}, bus_stops:{error:"HTTPError"}}});
  assert.match(status.textContent, /臺北.*YouBike.*逾時/);
  assert.match(status.textContent, /公車站牌.*HTTPError/);
  const timetable = {trains:[], arrival:{BL:{status:"error", reason:"unauthorized"}}};
  updates.metro(timetable);
  assert.match(status.textContent, /捷運.*401/);
  updates.live(live);
  assert.doesNotMatch(status.textContent, /YouBike/);
  assert.match(status.textContent, /401/);
  updates.metro({trains:[{id:"bad"}]});
  assert.equal(metro, timetable);
  updates.metro({trains:[]});
  assert.equal(status.textContent, "");
});

test("底圖內嵌優先，缺少設定時自動重試", async () => {
  const style = {version:8, sources:{openfreemap:{}}, layers:[{id:"background"}]};
  let requests = 0;
  const load = async () => {
    if (++requests === 1) throw Error("offline");
    return style;
  };
  assert.deepEqual(await app.loadBasemapStyle(JSON.stringify(style), load), style);
  assert.equal(requests, 0);
  const delays = [];
  assert.deepEqual(await app.loadBasemapStyle("", load, async ms => delays.push(ms)), style);
  assert.equal(requests, 2);
  assert.ok(delays[0] > 0);
});

test("圖磚失敗時合併重試且只重新載入出錯的底圖來源", () => {
  const events = {}, timers = [], urls = [];
  const map = {
    on(name, handler) { events[name] = handler; },
    getSource() { return {setUrl: url => urls.push(url)}; },
  };
  const status = {textContent:""};
  app.retryBasemapSources(map, {openfreemap:{url:"tiles"}}, status, fn => timers.push(fn));
  events.error({sourceId:"bus_stops"});
  events.error({sourceId:"openfreemap"});
  events.error({sourceId:"openfreemap"});
  assert.equal(timers.length, 1);
  assert.match(status.textContent, /底圖/);
  timers.shift()();
  assert.deepEqual(urls, ["tiles"]);
  events.sourcedata({sourceId:"openfreemap", isSourceLoaded:true, sourceDataType:"content"});
  assert.equal(status.textContent, "");
});

test("交通和捷運各自保留有效畫面、分開回報及解除錯誤", () => {
  const status = {textContent:""};
  const seen = [];
  const updates = app.dashboardUpdates(status, live => seen.push(live), metro => seen.push(metro));
  const collection = {features:[]};
  const live = {youbike:collection, corridors:collection, bus_stops:collection, bus_vehicles:collection};
  const metro = {trains:[]};
  updates.live(live);
  updates.metro(metro);
  updates.live({error:"invalid"});
  updates.metro({trains:null});
  assert.deepEqual(seen, [live, metro]);
  assert.match(status.textContent, /公車.*YouBike.*格式/);
  assert.match(status.textContent, /捷運.*格式/);
  updates.metro(metro);
  assert.doesNotMatch(status.textContent, /捷運/);
  assert.match(status.textContent, /公車/);
  updates.error("metro", Error("HTTP 502"));
  updates.live(live);
  assert.match(status.textContent, /捷運.*502/);
  assert.doesNotMatch(status.textContent, /公車/);
  updates.metro(metro);
  assert.equal(status.textContent, "");
});

test("輪詢顯示 HTTP 狀態和 JSON 解析問題，成功後各自恢復", async t => {
  const timers = new Map();
  t.mock.method(globalThis, "setInterval", (fn, ms) => timers.set(ms, fn));
  const fetch = t.mock.method(globalThis, "fetch", async path =>
    path === "/api/live" ? new Response("busy", {status:503}) : new Response("<html>login</html>"));
  const status = {textContent:""};
  const updates = app.dashboardUpdates(status, () => {}, () => {});
  const handlers = {};
  app.subscribeDashboard(updates.live, updates.metro, updates.error,
    () => ({addEventListener: (key, fn) => { handlers[key] = fn; }}));
  handlers.error();
  await new Promise(resolve => setImmediate(resolve));
  assert.match(status.textContent, /公車.*503/);
  assert.match(status.textContent, /捷運.*JSON/);
  fetch.mock.mockImplementation(async () => Response.json({trains:[]}));
  await timers.get(5000)();
  assert.doesNotMatch(status.textContent, /捷運/);
  assert.match(status.textContent, /503/);
});
