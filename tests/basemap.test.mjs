import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import test from "node:test";

const file = (path) => new URL(`../${path}`, import.meta.url);

function loadStyle() {
  assert.ok(existsSync(file("basemap.style.json")), "需要可直接載入的底圖樣式");
  return JSON.parse(readFileSync(file("basemap.style.json"), "utf8"));
}

test("NLSC 兩種 WMTS 設定與向量來源均包含署名", () => {
  const style = loadStyle();
  assert.equal(style.version, 8);
  for (const [id, layer] of [["emap", "EMAP"], ["photo2", "PHOTO2"]]) {
    const source = style.sources[id];
    assert.equal(source.type, "raster");
    assert.equal(source.tileSize, 256);
    assert.equal(source.maxzoom, 19);
    assert.equal(source.tiles[0],
      `https://wmts.nlsc.gov.tw/wmts/${layer}/default/GoogleMapsCompatible/{z}/{y}/{x}`);
    assert.match(source.attribution, /國土測繪中心/);
  }
  assert.equal(style.sources.openfreemap.url, "https://tiles.openfreemap.org/planet/latest");
  assert.equal(style.sources.openfreemap.type, "vector");
  assert.match(style.sources.openfreemap.attribution, /OpenStreetMap/);
});

test("向量預設強調水系、道路及橋梁，省略商店標籤", () => {
  const style = loadStyle();
  const vector = style.layers.filter((layer) => layer.source === "openfreemap");
  assert.ok(vector.some((layer) => layer["source-layer"] === "water"));
  assert.ok(vector.some((layer) => layer["source-layer"] === "waterway"));
  assert.ok(vector.some((layer) => layer["source-layer"] === "transportation"));
  assert.ok(vector.some((layer) => JSON.stringify(layer.filter).includes('"bridge"')));
  assert.ok(vector.every((layer) => layer["source-layer"] !== "poi"));
  assert.ok(style.layers.filter((layer) => layer.type === "raster")
    .every((layer) => layer.layout.visibility === "none"));
});

test("三種底圖及兩種明暗可切換，既有疊加圖層不受影響", async () => {
  assert.ok(existsSync(file("basemap.mjs")), "需要底圖控制程式");
  const { setBasemap } = await import(file("basemap.mjs"));
  const style = loadStyle();
  style.layers.push({id: "bus-speeds", source: "bus", type: "line"});
  const visibility = new Map();
  const paint = new Map();
  const map = {
    getStyle: () => style,
    setLayoutProperty: (id, property, value) => {
      assert.equal(property, "visibility");
      visibility.set(id, value);
    },
    setPaintProperty: (id, property, value) => paint.set(`${id}:${property}`, value),
  };
  for (const id of ["emap", "photo2"]) {
    setBasemap(map, id, false);
    assert.equal(visibility.get(id), "visible");
    assert.equal(visibility.get(id === "emap" ? "photo2" : "emap"), "none");
    assert.equal(visibility.get("water"), "none");
    assert.equal(paint.get(`${id}:raster-brightness-max`), 1);
    setBasemap(map, id, true);
    assert.ok(paint.get(`${id}:raster-brightness-max`) < 0.8);
  }
  setBasemap(map, "openfreemap", true);
  assert.equal(visibility.get("emap"), "none");
  assert.equal(visibility.get("photo2"), "none");
  assert.equal(visibility.get("water"), "visible");
  assert.equal(visibility.has("bus-speeds"), false);
});

test("實際頁面入口啟用滾輪及拖曳，並在右下角加縮放控制", async () => {
  assert.ok(existsSync(file("index.html")), "需要可開啟的頁面");
  const html = readFileSync(file("index.html"), "utf8");
  assert.match(html, /maplibre-gl@\d+\.\d+\.\d+/);
  assert.match(html, /id="basemap"/);
  assert.match(html, /id="theme"/);
  const { createMap } = await import(file("basemap.mjs"));
  class MapStub {
    constructor(options) { this.options = options; }
    addControl(control, position) { this.navigation = {control, position}; }
  }
  class NavigationStub {
    constructor(options) { this.options = options; }
  }
  const map = createMap({Map: MapStub, NavigationControl: NavigationStub});
  assert.equal(map.options.scrollZoom, true);
  assert.equal(map.options.dragPan, true);
  assert.equal(map.navigation.position, "bottom-right");
  assert.equal(map.navigation.control.options.showZoom, true);
});
