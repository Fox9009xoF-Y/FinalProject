import assert from "node:assert/strict";
import test from "node:test";
import dashboard from "../frontend/app.js";

test("train symbols share the vehicle rotation, and retained trains keep their heading", () => {
  const layers = [];
  dashboard.addMapLayers({ addSource() {}, addLayer(layer) { layers.push(layer); } });
  const bus = layers.find(layer => layer.id === "bus_vehicles");
  const metro = layers.find(layer => layer.id === "mrt_schedule_trains");
  assert.equal(metro.type, "symbol");
  assert.deepEqual(metro.layout["icon-rotate"], bus.layout["icon-rotate"]);
  assert.equal(metro.layout["icon-rotation-alignment"], "map");
  const train = { id: "openfun/BL/206", line_id: "BL", source: "openfun", position_kind: "segment",
    updated_at: "2026-12-15T13:00:00+08:00", label: "站間推估",
    motion: [{ start: 0, end: 12, from: [1, 2], to: [3, 2], heading: 90, label: "站間推估" }] };
  const snapshot = { trains: [train], elapsed: 0, server_time: train.updated_at };
  const lost = dashboard.keepMissingTrains(snapshot, { trains: [] }, 6);
  for (const elapsed of [8, 13]) {
    assert.equal(dashboard.trainPositions(lost, elapsed).features[0].properties.heading, 90);
  }
  const stopped = { ...train, heading: 270, motion: undefined, position_kind: "station", coordinates: [3, 2] };
  assert.equal(dashboard.trainPositions({ trains: [stopped] }, 13).features[0].properties.heading, 270);
});

test("metro train estimates follow the real route curve and never fall back to station-to-station lines", () => {
  const tracks = { type: "FeatureCollection", features: [{ type: "Feature", id: "BL",
    geometry: { type: "MultiLineString", coordinates: [[[0, 0], [1, 0], [1, 1]]] },
    properties: { name: "板南線", color: "#529fff" } }] };
  const snapshot = { elapsed: 5, trackRoutesApplied: false, trains: [
    { id: "moving", line_id: "BL", motion: [{ start: 0, end: 10, from: [0, 0], to: [1, 1], label: "推估" }] },
    { id: "stopped", line_id: "BL", source: "openfun", position_kind: "station",
      coordinates: [0.5, 0.0002], label: "進站" },
  ] };
  const prepared = dashboard.prepareMetroTrainTracks(snapshot, tracks);
  const positions = dashboard.trainPositions(prepared, 5).features;
  assert.deepEqual(positions.find(feature => feature.id === "moving").geometry.coordinates, [1, 0]);
  assert.deepEqual(positions.find(feature => feature.id === "stopped").geometry.coordinates, [0.5, 0]);

  const missingTrack = dashboard.prepareMetroTrainTracks(snapshot, { features: [{ id: "BL",
    geometry: { type: "MultiLineString", coordinates: [[[10, 10], [11, 10]]] } }] });
  assert.deepEqual(dashboard.trainPositions(missingTrack, 5).features, []);
});

test("a missing OpenFun position keeps moving along its last segment until arrival", () => {
  const id = "openfun/BL/206";
  const stamp = "2026-12-15T13:00:00+08:00";
  const last = { server_time: stamp, elapsed: 100, trains: [{
    id, line_id: "BL", scope: "BL", source: "openfun", updated_at: stamp,
    position_kind: "segment", label: "站間推估",
    motion: [{ start: 100, end: 160, from: [0, 0], to: [6, 0], label: "站間推估" }],
  }] };
  const fallback = { id: "schedule", line_id: "BL", scope: "BL", motion: [
    { start: 110, end: 300, from: [15, 0], to: [15, 0], label: "班表推估" },
  ] };
  const missing = { server_time: "2026-12-15T13:00:15+08:00", elapsed: 115, trains: [fallback] };
  const merged = dashboard.keepMissingTrains(last, missing, 15);
  const at = elapsed => dashboard.trainPositions(merged, elapsed).features;
  assert.deepEqual(at(130).map(f => f.geometry.coordinates), [[3, 0]]);
  assert.match(at(130)[0].properties.label, /位置待更新/);
  assert.deepEqual(at(170).map(f => f.geometry.coordinates), [[6, 0]]);
  assert.deepEqual(at(190).map(f => f.id), ["schedule"]);
  const fresh = { ...last.trains[0], position_kind: "station", motion: undefined, coordinates: [8, 0] };
  const resumed = dashboard.keepMissingTrains(merged, { ...missing, trains: [fresh] }, 0);
  assert.deepEqual(dashboard.trainPositions(resumed, 115).features[0].geometry.coordinates, [8, 0]);
});

test("a failed refresh keeps a train at the last observed stop without extending its freshness", () => {
  const stamp = "2026-12-15T13:00:00+08:00";
  const last = { server_time: stamp, elapsed: 100, trains: [{
    id: "openfun/R/101", source: "openfun", line_id: "R", updated_at: stamp,
    position_kind: "station", coordinates: [8, 1], label: "列車進站",
  }] };
  const missing = dashboard.keepMissingTrains(last, { status: "unavailable", trains: [] }, 10);
  const again = dashboard.keepMissingTrains(missing, { status: "unavailable", trains: [] }, 70);
  assert.equal(again.elapsed, 180);
  assert.deepEqual(dashboard.trainPositions(again, 185).features[0].geometry.coordinates, [8, 1]);
  assert.deepEqual(dashboard.trainPositions(again, 190).features, []);
});

test("metro dots show the English route code as the label above them", () => {
  const layers = [];
  dashboard.addMapLayers({ addSource() {}, addLayer(layer) { layers.push(layer); } });
  const layer = layers.find(item => item.id === "mrt_schedule_trains_labels");
  assert.deepEqual(layer.layout["text-field"], ["get", "line_id"]);
  assert.ok(layer.layout["text-offset"][1] < 0);
  const result = { trains: [{
    id: "train", line_id: "BL", position_kind: "station", coordinates: [0, 0], label: "位置來源",
  }] };
  const [feature] = dashboard.trainPositions(result, 0).features;
  assert.equal(feature.properties.line_id, "BL");
  assert.equal(feature.properties.label, "位置來源");
});

test("OpenFun banner states why authorization or transport failed", () => {
  const messages = new Map([["unauthorized", /token 驗證失敗/], ["timeout", /歐噴連線逾時/],
    ["rate_limited", /歐噴暫時限制請求/]]);
  for (const [reason, message] of messages) {
    const result = { status: "ok", trains: [], arrival: { BL: { status: "error", reason } } };
    assert.match(dashboard.scheduleView(result).status, message);
  }
});

test("OpenFun takes precedence in the banner and its dots retain estimated motion", () => {
  const result = { status: "ok", elapsed: 10,
    arrival: { BL: { status: "fresh", updated_at: "2026-12-14T10:00:00+08:00" } },
    trains: [{ id: "openfun/BL/205", line_id: "BL", source: "openfun", position_kind: "segment",
      motion: [{ start: 0, end: 20, from: [0, 1], to: [2, 3], label: "區段推估" }] }] };
  assert.match(dashboard.scheduleView(result).status, /歐噴即時到站/);
  const [feature] = dashboard.trainPositions(result, 10).features;
  assert.deepEqual(feature.geometry.coordinates, [1, 2]);
  assert.match(feature.properties.badge, /歐噴.*推估/);
});
