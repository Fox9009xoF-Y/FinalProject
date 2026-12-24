import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import app from "../frontend/app.js";

const button = () => ({setAttribute(k,v){this[k]=v}});
test("手機下方欄位有三條路線才將選項和確認按鈕移到起終點之前", () => {
  const css = readFileSync(new URL("../frontend/style.css",import.meta.url),"utf8");
  const block = css.match(/@media\s*\(max-width:\s*730px\)\s*\{[^@]*?:has\(#trip-options > button:nth-child\(3\)\)[^@]*?\n\}/)?.[0];
  assert.ok(block, "限用上下分欄的手機版及三個路線選項");
  assert.match(block, /:has\(#trip-options > button:nth-child\(3\)\)\s*\{[^}]*display:\s*grid/);
  assert.match(block, /#trip-options\s*\{[^}]*grid-row:\s*2/);
  assert.match(block, /#trip-confirm\s*\{[^}]*grid-row:\s*3/);
});
test("直立收合仍保留下方操作列，不與可展開的地圖署名重疊", () => {
  const css = readFileSync(new URL("../frontend/style.css",import.meta.url),"utf8");
  assert.match(css, /orientation:\s*portrait[\s\S]*?\.dashboard:has\(#route-panel\[hidden\]\)\s*\{[^}]*grid-template-rows:\s*minmax\(0,\s*1fr\) 50px/);
});
test("手機直立圖層只佔一半寬度，下方按鈕在路線區外可重新開啟", () => {
  const read = file => readFileSync(new URL("../frontend/"+file,import.meta.url),"utf8");
  assert.match(read("style.css"), /orientation:\s*portrait[\s\S]*?\.map-legend\s*\{[^}]*width:\s*102\.5px/);
  assert.match(read("index.html"), /<main class="dashboard">\s*<button [^>]*id="mobile-route-toggle"/);
  assert.match(read("index.html"), /id="mobile-layers-toggle"[^>]*aria-controls="map-legend"/);
});
test("下方與圖層各自收合並保留狀態，桌面按鈕與下方同步", () => {
  const desktop=button(), mobile=button(), layers=button();
  const panel={hidden:false,origin:"起點"}, legend={hidden:false,checked:true};
  let sizes=0;
  app.bindRoutePanel(desktop,panel,()=>sizes++,mobile);
  const setLayers=app.bindLayerPanel(button(),legend,layers);
  assert.equal(mobile.textContent,"[-]");
  assert.equal(layers.textContent,"[-]");
  layers.onclick();
  assert.equal(layers.textContent,"[+]");
  assert.equal(legend.hidden,true);
  assert.equal(panel.hidden,false);
  mobile.onclick();
  assert.equal(mobile.textContent,"[+]");
  assert.equal(desktop["aria-expanded"],"false");
  desktop.onclick();
  assert.equal(mobile["aria-expanded"],"true");
  assert.equal(panel.origin,"起點");
  assert.equal(sizes,2);
  setLayers(true);
  assert.equal(layers.textContent,"[-]");
  assert.equal(legend.checked,true);
  assert.equal(legend.hidden,false);
});
