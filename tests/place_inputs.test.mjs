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

test("原始地點與導航進度分離，座標精度、轉乘站名及原始路段不變",async t=>{
  const {start,end,btn,calls,run,map,pick}=setup(t);
  document.createTextNode=s=>s;
  class Marker {setLngLat(){return this} addTo(){return this} remove(){}}
  class LngLatBounds {extend(){}}
  const previous=globalThis.window;
  globalThis.window={maplibregl:{Marker,LngLatBounds}};
  t.after(()=>{if(previous===undefined)delete globalThis.window;else globalThis.window=previous;});
  t.mock.method(globalThis,"setInterval",()=>1);
  t.mock.method(globalThis,"clearInterval",()=>{});
  map.getContainer=()=>({clientWidth:800,clientHeight:600});
  map.fitBounds=()=>{};
  const a=[121.445012345,25.17340987],b=[121.446,25.168],c=[121.56567891,25.03312345];
  async function choose(side,input,name,address,[lon,lat]){
    type(input,name);run();
    calls.at(-1).reply([{...row(name,lon),lat,address}]);await tick();
    btn(side+"-results").children[0].onclick();
    assert.equal(btn(side+"-address").textContent,address);
  }
  await choose("start",start,"淡江大學","新北市淡水區英專路151號",a);
  await choose("end",end,"台北101","臺北市信義區市府路45號",c);
  const leg={mode:"步行",name:"目的地",point:c,path:[b,c],walk_seconds:60,end:150};
  const trip={seconds:150,legs:[{mode:"公車 1",name:"淡水站",board:a,point:b,path:[a,b],depart:0,end:90},leg]};
  const direct={seconds:160,legs:[{...leg,end:160,path:[a,c]}]};
  const requests=[];
  globalThis.fetch=async url=>{
    requests.push(new URL(url,"http://localhost").searchParams);
    return {ok:true,json:async()=>({options:requests.length===1?[trip,direct]:[{seconds:60,legs:[{...leg,end:60}]}]})};
  };
  const coords=params=>["lon","lat","to_lon","to_lat"].map(k=>Number(params.get(k)));
  btn("search").onclick();await tick();
  assert.deepEqual(coords(requests[0]),[...a,...c]);
  assert.match(btn("steps").children[0].textContent,/淡水站下車.*台北101/);
  assert.match(btn("steps").children[1].textContent,/抵達台北101/);
  btn("options").children[1].onclick();
  assert.match(btn("next").textContent,/台北101/);
  btn("options").children[0].onclick();
  btn("confirm").onclick();btn("arrived").onclick();await tick();
  assert.deepEqual(coords(requests[1]),[...b,...c]);
  assert.equal(start.value,"淡江大學");
  assert.equal(end.value,"台北101");
  assert.equal(btn("start-address").textContent,"新北市淡水區英專路151號");
  assert.equal(btn("end-address").textContent,"臺北市信義區市府路45號");
  assert.match(btn("next").textContent,/台北101/);
  assert.equal(leg.name,"目的地");
  btn("arrived").onclick();
  assert.match(btn("info").textContent,/已抵達.*台北101/);
  btn("end").onclick();pick({lngLat:{toArray:()=>b}});
  assert.equal(btn("end-address").textContent,"");
  assert.match(end.value,/121.446/);
  assert.equal(start.value,"淡江大學");
  btn("search").onclick();await tick();
  assert.deepEqual(coords(requests[2]),[...a,...b]);
  assert.doesNotMatch(btn("next").textContent,/台北101/);
  type(start,"改選");
  assert.equal(btn("start-address").textContent,"");
  btn("clear").onclick();
  assert.equal(start.value+end.value+btn("end-address").textContent,"");
});

test("相近名稱有提示，點選前不自動改寫輸入或套用座標",async t=>{
  const {start,btn,calls,run,layers}=setup(t);
  type(start,"台北車戰");run();
  calls[0].reply([{...row("台北車站",121.5),match:"fuzzy"}]);await tick();
  const item=btn("start-results").children[0];
  assert.match(item.children[1].textContent,/相近名稱/);
  assert.equal(start.value,"台北車戰");
  assert.equal(layers.journey.length,0);
  item.onclick();
  assert.equal(start.value,"台北車站");
  assert.deepEqual(layers.journey[0].geometry.coordinates,[121.5,25]);
});

test("同名店家顯示分店與行政區，選取保留分店及原始座標",async t=>{
  const {start,btn,run,calls,layers}=setup(t);
  type(start,"好茶");run();
  const shop={...row("好茶",121.5000123),kind:"shop",category:"店家",district:"中正區",branch:"公園店"};
  calls[0].reply([shop,{...shop,branch:"車站店",lon:121.51}]);await tick();
  const [one,two]=btn("start-results").children;
  assert.match(one.children[0].textContent,/好茶.*公園店/);
  assert.match(two.children[0].textContent,/車站店/);
  assert.match(one.children[1].textContent,/中正區/);
  one.onclick();
  assert.match(start.value,/好茶.*公園店/);
  assert.deepEqual(layers.journey[0].geometry.coordinates,[121.5000123,25]);
});

function storageFor(t,fail=false){
  const old=globalThis.window, store=new Map();
  globalThis.window={localStorage:{
    getItem(k){if(fail)throw Error("storage blocked");return store.get(k)??null},
    setItem(k,v){if(fail)throw Error("storage blocked");store.set(k,v)},
    removeItem(k){store.delete(k)}
  }};
  t.after(()=>{if(old===undefined)delete globalThis.window;else globalThis.window=old});
  return store;
}
test("只記已選地點，兩端共用並可重載、鍵盤選取及單獨清除紀錄",async t=>{
  const store=storageFor(t);
  const s=setup(t);
  type(s.start,"星巴克");s.run();
  s.calls[0].reply([{...row("星巴克",121.518123456),id:"shop:1",kind:"shop",branch:"許昌南陽門市",match:"fuzzy"}]);
  await tick();
  assert.equal(store.size,0);
  s.btn("start-results").children[0].onclick();
  assert.equal(store.size,1);
  s.btn("clear").onclick();
  const next=setup(t);
  next.end.emit("focus");
  assert.match(next.btn("end-status").textContent,/近期/);
  const rows=next.btn("end-results").children;
  assert.equal(rows.length,1);
  assert.match(rows[0].children[0].textContent,/許昌南陽門市/);
  assert.doesNotMatch(rows[0].children[1].textContent,/300 公尺|相近名稱/);
  next.end.emit("keydown",{key:"ArrowDown"});next.end.emit("keydown",{key:"Enter"});
  assert.deepEqual(next.map.view.center,[121.518123456,25]);
  assert.equal(next.calls.length,0);
  next.start.emit("focus");
  next.btn("forget").onclick();
  assert.equal(store.size,0);
  assert.ok(next.btn("start-results").hidden);
  assert.match(next.end.value,/許昌南陽門市/);
});
test("瀏覽器停用儲存時仍可在本頁保存八個近期地點，分店分開、重選移到首位",async t=>{
  storageFor(t,true);
  const s=setup(t);
  for (const i of [0,1,2,3,4,5,6,7,8,2]) {
    type(s.start,"分店"+s.calls.length);s.run();
    s.calls.at(-1).reply([{...row("好茶",121.51+i/1000),id:"shop:"+i,branch:"第"+i+"店"}]);await tick();
    s.btn("start-results").children[0].onclick();
  }
  s.end.emit("focus");
  const items=s.btn("end-results").children;
  assert.equal(items.length,8);
  assert.match(items[0].children[0].textContent,/第2店/);
  assert.match(items[1].children[0].textContent,/第8店/);
  s.end.emit("keydown",{key:"Escape"});
  assert.ok(s.btn("end-results").hidden);
});
test("重複查詢立即顯示，變更座標、逾時或失敗則重新查詢",async t=>{
  const s=setup(t);let now=1000;t.mock.method(Date,"now",()=>now);
  type(s.start,"淡水");s.run();s.calls[0].reply([row("淡水",121.44)]);await tick();
  s.start.emit("blur");type(s.start,"淡水");
  assert.equal(s.timers.size,0);assert.equal(s.btn("start-results").children.length,1);
  s.map.getCenter=()=>({lng:121.521,lat:25.05});
  type(s.start,"淡水");s.run();s.calls[1].reply([],false);await tick();
  type(s.start,"淡水");s.run();s.calls[2].reply([row("淡水",121.44)]);await tick();
  now+=31000;
  type(s.start,"淡水");s.run();
  assert.equal(s.calls.length,4);
});
