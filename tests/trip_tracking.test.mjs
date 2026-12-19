import test from "node:test";
import assert from "node:assert/strict";
import app from "../frontend/app.js";
import { readFileSync } from "node:fs";
const { locateRide, fasterOption, watchTrip } = app;
const a=[121.5,25], b=[121.51,25], c=[121.52,25];
const leg={mode:"公車 1", name:"乙", board:a, point:b,path:[a,b], depart:30,end:230,ride_id:1,
  city:"taipei",direction:"0",route_id:"52"};
const route={seconds:430,legs:[leg,{...leg,board:b,point:c,path:[b,c],name:"丙",depart:230,end:430}]};
const now=Date.parse("2026-12-19T12:03:00+08:00");
function bus(id,x,t=now){
  return {id:"taipei:"+id,geometry:{coordinates:[x,25]}, properties:{vehicle_id:id,route_id:"52",
    direction:"0",located_at:new Date(t).toISOString()}};
}
test("車號鎖定，沿公車路線推估進度、延誤與下一站，拒絕失效或其他班車",()=>{
  const locks=new Map();
  const at=(vs,t=now)=>locateRide(route,(t-now)/1000+180,t,vs,locks);
  assert.ok(at([bus("A",121.5,now-150000)],now-150000));
  assert.equal(at([bus("B",121.5075)]),null);
  assert.equal(at([bus("A",121.5075,now-100000)]),null);
  const x=at([bus("B",121.5075),bus("A",121.505)]);
  assert.deepEqual(x.stop,b);
  assert.equal(x.wait,100);
  assert.equal(x.original.seconds,300);
  assert.deepEqual(x.original.legs[0].path[0],[121.505,25]);
  assert.equal(at([bus("A",121.505,now+80000)],now+80000).wait,100);
});
test("候車、步行、單車或方向錯誤時不定位",()=>{
  for(const mode of ["步行","YouBike","公車 1"]){
    const r={legs:[{...leg,mode}],seconds:230};
    assert.equal(locateRide(r,10,now,[bus("A",121.5)],new Map()),null);
    const v=bus("A",121.5075);
    if(mode==="公車 1")v.properties.direction="1";
    assert.equal(locateRide(r,180,now,[v],new Map()),null);
  }
});
test("捷運只接受即時同線同終點及同車次，保留站間路段後再比較",()=>{
  const r={...route,legs:route.legs.map(l=>({...l,mode:"捷運 O 往迴龍"}))};
  const train={geometry:{coordinates:[121.5075,25]},properties:{line_id:"O",terminal:"迴龍",train_number:"017",updated_at:new Date(now).toISOString()}};
  const locks=new Map();
  const at=p=>locateRide(r,180,now,[{...train,properties:{...train.properties,...p}}],locks);
  assert.equal(at({terminal:"蘆洲"}),null);
  const x=at({});
  assert.equal(at({train_number:"018"}),null);
  assert.equal(x.wait,50);
  const next={seconds:150,legs:[{...route.legs[1],mode:"公車 9",depart:10,end:150}]};
  assert.equal(fasterOption(x,{...next,seconds:210}),null);
  assert.equal(fasterOption(x,{...next,legs:[{...r.legs[1],end:150}]}),null);
  const fresh=fasterOption(x,next);
  assert.equal(fresh.seconds,200);
  assert.equal(fresh.legs[1].depart,60);
  assert.equal(fresh.legs[0].name,"乙");
});
test("三分鐘計時持續運作，取消後不再執行",()=>{
  let fn,ms,calls=0,cleared=false;
  const cancel=watchTrip(()=>calls++,(f,n)=>{fn=f;ms=n;return 7;},id=>{cleared=id===7;});
  assert.equal(ms,180000);
  fn();fn();assert.equal(calls,2);
  cancel();assert.ok(cleared);
});
test("更換與跳過均有操作入口",()=>{
  const html=readFileSync(new URL("../frontend/index.html",import.meta.url),"utf8");
  assert.ok(html.includes("偵測到更快路線，是否更換"));
  for(const id of ["trip-switch","trip-skip"])assert.ok(html.includes('id="'+id+'"'));
});

test("實際搜尋事件、提示雙線、跳過、再次提示與接受，清除防止舊回應",async t=>{
  const els={}, timers=new Map(), requests=[];
  const el=()=>({style:{setProperty(){}},setAttribute(){},append(){},replaceChildren(){},hidden:false});
  const doc={getElementById:id=>els[id]??=el(),createElement:el,createTextNode:s=>s};
  class Marker { setLngLat(){return this} addTo(){return this} remove(){} }
  class Bounds { extend(){} }
  let data,clock=now-180000,late;
  const map={addSource(){},addLayer(){},moveLayer(){},resize(){},fitBounds(){},getCanvas:el,
    getSource:()=>({setData:d=>data=d}),getContainer:()=>({clientWidth:800,clientHeight:600})};
  const response=options=>({ok:true,json:async()=>({options})});
  const faster={seconds:90,legs:[{...route.legs[1],mode:"公車 9",end:90,depart:5}]};
  for(const [key,value] of Object.entries({document:doc,window:{maplibregl:{Marker,LngLatBounds:Bounds}},
    setInterval:(fn,n)=>{timers.set(n,fn);return n},clearInterval:n=>timers.delete(n),
    fetch:async url=>{requests.push(url);return late??response(requests.length===1?[route]:[faster]);}})){
    const old=globalThis[key];globalThis[key]=value;
    t.after(()=>{if(old===undefined)delete globalThis[key];else globalThis[key]=old;});
  }
  t.mock.method(Date,"now",()=>clock);
  const pick=app.bindTrip(map,()=>{},()=>[bus("A",121.5075,clock)]);
  const click=id=>els["trip-"+id].onclick();
  click("start");for(const p of [a,c])pick({lngLat:{toArray:()=>p}});
  click("search");await new Promise(resolve=>setImmediate(resolve));
  clock=now;
  await timers.get(180000)();
  assert.ok(requests[1].includes("lon=121.51&"));
  assert.ok(requests[1].includes("ready_in=50"));
  assert.equal(els["trip-offer"].hidden,false);
  const count=()=>data.features.filter(f=>f.geometry.type==="LineString").length;
  assert.equal(count(),4);
  click("skip");assert.equal(count(),2);
  assert.ok(els["trip-offer"].hidden);
  await timers.get(180000)();click("switch");
  assert.ok(els["trip-offer"].hidden);
  assert.equal(count(),2);
  let done;late=new Promise(resolve=>done=resolve);
  const pending=timers.get(180000)();click("clear");done(response([faster]));await pending;
  assert.equal(count(),0);
  assert.equal(timers.size,0);
});

test("抵達車站可直接從該站比較，重設剩餘站序後仍鎖定原車",()=>{
  const locks=new Map();
  const start=locateRide(route,30,now,[bus("A",121.5)],locks);
  assert.deepEqual(start.stop,a);
  assert.equal(start.wait,0);
  const second=locateRide(route,330,now,[bus("A",121.515)],locks);
  assert.equal(second.wait,100);
  const again=locateRide(second.original,10,now,[bus("A",121.516)],locks);
  assert.equal(again.wait,80);
  assert.equal(locateRide(second.original,10,now,[bus("B",121.516)],locks),null);
});
