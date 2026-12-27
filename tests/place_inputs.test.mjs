import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import app from "../frontend/app.js";

const html=readFileSync(new URL("../frontend/index.html",import.meta.url),"utf8");
test("兩端皆可輸入並關聯候選清單，保留地圖選點",()=>{
  for(const side of ["start","end"]){
    const tag=html.match(new RegExp('<input[^>]*id="trip-'+side+'-value"[^>]*>'))[0];
    assert.doesNotMatch(tag,/readonly/);
    assert.match(tag,/role="combobox"/);
    assert.ok(tag.includes('aria-controls="trip-'+side+'-results"'));
    assert.ok(html.includes('id="trip-'+side+'-results"'));
    assert.ok(html.includes('id="trip-'+side+'"'));
  }
});

const tick=()=>new Promise(r=>setImmediate(r));
const row=(name,lon)=>({name,lon,lat:25,category:"捷運站",city:"臺北市",distance_m:300});
function setup(t){
  const nodes={}, calls=[], layers={}, timers=new Map();
  const el=()=>({value:"",style:{setProperty(){}},children:[],events:{},
    addEventListener(k,f){this.events[k]=f;},emit(k,e={}){this.events[k]?.({preventDefault(){},...e});},
    setAttribute(k,v){this[k]=v;},removeAttribute(k){delete this[k];},scrollIntoView(){},
    append(...a){this.children.push(...a);},replaceChildren(...a){this.children=a;}});
  const get=id=>nodes[id]??=el();
  const doc={getElementById:get,createElement:el};
  const map={getCenter:()=>({lng:121.52,lat:25.05}),getCanvas:()=>el(),resize(){},moveLayer(){},
    addLayer(){},addSource(){},getSource:k=>({setData:d=>layers[k]=d.features}),easeTo(v){this.view=v;}};
  for(const [k,v] of Object.entries({document:doc,setTimeout:(fn,ms)=>{timers.set(fn,ms);return fn;},
    clearTimeout:fn=>timers.delete(fn),fetch:(url,opts)=>new Promise(resolve=>calls.push({
      url:new URL(url,"http://localhost"),signal:opts.signal,reply:(results,ok=true)=>resolve({ok,json:async()=>({results})})}))})){
    const prior=globalThis[k];globalThis[k]=v;t.after(()=>{if(prior===undefined)delete globalThis[k];else globalThis[k]=prior;});
  }
  const pick=app.bindTrip(map,()=>{});
  const run=()=>{assert.deepEqual([...timers.values()],[300]);const fn=[...timers.keys()][0];timers.clear();fn();};
  const btn=k=>get("trip-"+k);
  return {run,btn,calls,layers,map,pick,timers,start:btn("start-value"),end:btn("end-value")};
}
function type(input,q){input.value=q;input.emit("input");}

test("中文組字與快速輸入只發送最後查詢，舊回應不能覆寫，鍵盤選取後可混用地圖",async t=>{
  const {start,end,btn,calls,timers,run,layers,pick,map}=setup(t);
  start.emit("compositionstart");type(start,"ㄊ");assert.equal(timers.size,0);
  start.value="台";start.emit("compositionend");run();
  type(start,"台北");type(start,"台北車站");run();
  assert.ok(calls[0].signal.aborted);
  assert.equal(calls[1].url.pathname,"/api/places/search");
  assert.equal(calls[1].url.searchParams.get("q"),"台北車站");
  assert.equal(calls[1].url.searchParams.get("lon"),"121.52");
  calls[1].reply([row("車站",121.5),row("北門",121.51)]);await tick();
  calls[0].reply([row("舊",121.4)]);await tick();
  start.emit("keydown",{key:"ArrowDown"});start.emit("keydown",{key:"Enter"});
  assert.equal(start.value,"車站");assert.deepEqual(map.view.center,[121.5,25]);
  btn("end").onclick();assert.ok(pick({lngLat:{toArray:()=>[121.6,25]}}));
  assert.equal(start.value,"車站");assert.match(end.value,/121.6/);
  assert.equal(btn("search").disabled,false);
  type(end,"西門");assert.equal(btn("search").disabled,true);
  assert.equal(layers.journey.length,1);run();
  assert.equal(calls[2].url.searchParams.get("lon"),"121.5");
  btn("clear").onclick();calls[2].reply([row("西門",121.51)]);await tick();
  assert.equal(start.value+end.value,"");assert.ok(btn("end-results").hidden);
  assert.equal(layers.journey.length,0);
});
test("滑鼠選取、Esc、查無結果與 API 失敗後仍可在地圖選點",async t=>{
  const {start,end,btn,calls,run,pick}=setup(t);
  type(start,"西門");run();calls[0].reply([row("西門",121.51)]);await tick();
  btn("start-results").children[0].onclick();assert.equal(start.value,"西門");
  type(end,"空");run();calls[1].reply([]);await tick();
  assert.match(btn("end-status").textContent,/查無|找不到/);
  type(end,"故障");run();calls[2].reply([],false);await tick();
  assert.match(btn("end-status").textContent,/地圖/);
  type(end,"淡水");run();end.emit("keydown",{key:"Escape"});
  assert.ok(calls[3].signal.aborted);
  btn("end").onclick();assert.ok(pick({lngLat:{toArray:()=>[121.4,25.2]}}));
  assert.equal(btn("search").disabled,false);
});
