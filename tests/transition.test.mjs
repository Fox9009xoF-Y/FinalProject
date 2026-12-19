import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

test("最快路線優先，舊版轉乘推薦收合，兩種地圖選點互斥", () => {
  const read = name => readFileSync(new URL("../frontend/" + name, import.meta.url), "utf8");
  const html = read("index.html");
  const app = read("app.js");
  assert.ok(html.indexOf('id="trip-start"') >= 0 && html.indexOf('id="trip-start"') < html.indexOf('id="journey-form"'));
  assert.match(html, /<details>\s*<summary>轉乘推薦/);
  const nodes = {};
  const document = { getElementById: id => nodes[id] ??= { setAttribute(){}, replaceChildren(){} } };
  const map = { addLayer(){}, addSource(){}, resize(){}, moveLayer(){}, getCanvas: () => ({style:{}}),
    getSource: () => ({setData(){}}) };
  const bind = vm.runInNewContext("(" + app.slice(app.indexOf("function bindTrip("), app.indexOf("\n}", app.indexOf("function bindTrip(")) + 2) + ")", {document, EMPTY:{}, clearInterval});
  let legacy = true;
  const pick = bind(map, () => legacy = false);
  nodes["trip-start"].onclick();
  assert.equal(legacy, false);
  pick.cancel();
  assert.equal(pick({}), false);
  assert.match(app, /pickTrip\.cancel\(\)/);
});
