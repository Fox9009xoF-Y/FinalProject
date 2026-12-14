import assert from "node:assert/strict";
import test from "node:test";
import dashboard from "../frontend/app.js";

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
