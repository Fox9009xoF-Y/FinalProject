import test from "node:test";
import assert from "node:assert/strict";
import { installYouBike, stationSummary } from "../youbike-map.mjs";

test("adds a station overlay and refreshes the existing GeoJSON source", async () => {
  const seen = [];
  const source = { setData: data => seen.push(data) };
  const map = {
    addSource(id, options) { assert.equal(id, "youbike"); assert.equal(options.type, "geojson"); },
    addLayer(layer) { assert.equal(layer.source, "youbike"); },
    getSource() { return source; },
  };
  const data = { type: "FeatureCollection", features: [{ type: "Feature" }] };
  const refresh = installYouBike(map, async () => ({ ok: true, json: async () => data }));
  assert.equal(await refresh(), data);
  assert.deepEqual(seen, [data]);
});

test("represents zero, unknown and stale station inventory separately", () => {
  const time = "2026-12-10T12:00:00+08:00";
  const now = Date.parse(time);
  const station = { station_name: "測試站", city: "臺北市", captured_at: time,
                    source_updated_at: time, bikes_available: 0, docks_available: null, is_active: true };
  assert.match(stationSummary(station, now), /可借 0/);
  assert.match(stationSummary(station, now), /可還未知/);
  assert.match(stationSummary(station, now + 601_000), /資料已過期/);
});
