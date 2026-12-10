import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { createRequire } from "node:module";
import * as basemap from "../basemap.mjs";

const require = createRequire(import.meta.url);
const { bikeColor, corridorColor, scenarioFilter, replayUrl, replayTimestamp, visibleFeatures } = require("../frontend/app.js");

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
  assert.equal(bikeColor(3, true, true), "#6cf3a3");
  assert.equal(bikeColor(2, true, true), "#858b91");
  assert.equal(bikeColor(12, true, false), "#858b91");
  assert.equal(corridorColor(null), "#858b91");
  assert.equal(corridorColor(5), "#f06262");
  assert.equal(corridorColor(30), "#64dc90");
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
  for (const id of ["morning", "parallel", "night", "replay-slider", "advice-form"]) {
    assert.match(html, new RegExp(`id="${id}"`));
  }
});
