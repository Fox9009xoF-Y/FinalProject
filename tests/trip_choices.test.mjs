import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

test("抵達後原路線保留並重算剩餘秒數，去除相同推薦", () => {
  const app = readFileSync(new URL("../frontend/app.js", import.meta.url), "utf8");
  const fn = app.slice(app.indexOf("function remainingOptions("), app.indexOf("\n}", app.indexOf("function remainingOptions(")) + 2);
  const options = vm.runInNewContext("(" + fn + ")");
  const first = {point:[121,25], end:80, mode:"步行", name:"甲"};
  const second = {point:[122,25], end:180, mode:"公車 1", name:"乙"};
  const route = {seconds:180, legs:[first,second]};
  const result = options(route, [{seconds:60,legs:[{...second,mode:"公車 2",end:60}]}]);
  assert.equal(result.length,2);
  assert.equal(result[0].seconds,100);
  assert.equal(result[0].legs[0].end,100);
  assert.equal(options(route,[{seconds:99,legs:[second]}]).length,1);
  assert.equal(second.end,180);
  assert.equal(options({legs:[first]},[]).length,0);
});

test("地圖及抵達按鈕", () => {
  const read = f => readFileSync(new URL("../frontend/"+f, import.meta.url),"utf8");
  assert.match(read("index.html"), /id="trip-arrived"[^>]*>已抵達/);
  assert.match(read("app.js"), /trip-dim/);
  assert.match(read("app.js"), /#ff68bd/i);
});
