import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import app from "../frontend/app.js";

const a=[121.5,25], b=[121.51,25.001], c=[121.52,25.002];
const first={mode:"公車 1",name:"乙",depart:0,end:90,board:a,point:b,path:[a,b],
  city:"taipei",route_id:"12",direction:"0",ride_id:1};
const second={...first,name:"丙",depart:90,end:180,board:b,point:c,path:[b,c]};
const trip={seconds:180,legs:[first,second]};
const walk={seconds:300,legs:[{mode:"步行",name:"終點",end:300,path:[a,c],point:c}]};
const alternative={seconds:75,legs:[{...walk.legs[0],path:[b,c],end:75}]};
const flush=()=>new Promise(resolve=>setImmediate(resolve));

test("首班車倒數使用上車時間，發車後不再倒數同一列車的中途站",async t=>{
  const train={...first,mode:"捷運 R 往象山",depart:12300,end:12480};
  const route={seconds:12600,legs:[
    {mode:"步行",name:"淡水",end:150,path:[a,a],point:a},
    train,{...train,name:"丙",depart:12480,end:12600,point:c,path:[b,c]}]};
  const s=await setup(t,[route]);
  const banner=()=>s.button("next").textContent;
  assert.match(banner(),/淡水.*表定 205 分 0 秒後發車/);
  await s.tick(180,()=>[]);
  assert.match(banner(),/表定 202 分 0 秒後發車/);
  await s.tick(12120,()=>[]);
  assert.doesNotMatch(banner(),/後發車/);
});

test("分列本站與行程上車站倒數，本站班次過期後往下一班更新",async t=>{
  const train={...first,mode:"捷運 R 往象山",depart:950,end:1200};
  const s=await setup(t,[{seconds:1200,station_board:{name:"淡水",departures:[30,400]},
    boarding_station:"竹圍",legs:[{mode:"YouBike",name:"竹圍",end:500,path:[a,b],point:b},train]}]);
  const banner=()=>s.button("next").textContent;
  assert.match(banner(),/淡水.*下一班.*30 秒.*竹圍.*15 分 50 秒/);
  await s.tick(31,()=>[]);
  assert.match(banner(),/淡水.*下一班.*6 分 9 秒/);
});

async function setup(t,options=[walk,trip]) {
  const nodes={},timers=new Map(),requests=[],paint={},sources={};
  const el=()=>({children:[],style:{setProperty(){}},setAttribute(k,v){this[k]=v;},
    append(...x){this.children.push(...x);},replaceChildren(...x){this.children=x;}});
  const get=id=>nodes[id]??=el();
  const doc={getElementById:get,createElement:el,createTextNode:s=>s};
  class Marker {setLngLat(){return this} addTo(){return this} remove(){}}
  class Bounds {extend(){}}
  const map={addSource(){},addLayer(){},moveLayer(){},resize(){},fitBounds(){},getCanvas:el,
    setPaintProperty(id,key,value){paint[id+"."+key]=value;},
    getSource:id=>({setData:d=>sources[id]=d.features}),getContainer:()=>({clientWidth:800,clientHeight:600})};
  let clock=Date.parse("2026-12-19T09:10:00+08:00"),vehicles=[];
  t.mock.method(Date,"now",()=>clock);
  for(const [key,value] of Object.entries({document:doc,window:{maplibregl:{Marker,LngLatBounds:Bounds}},
    setInterval:(fn,n)=>{timers.set(n,fn);return n;},clearInterval:n=>timers.delete(n),
    fetch:async url=>{requests.push(new URL(url,"http://localhost").searchParams);
      return {ok:true,json:async()=>({options:requests.length===1?options:[alternative]})};}})){
    const old=globalThis[key];globalThis[key]=value;
    t.after(()=>{if(old===undefined)delete globalThis[key];else globalThis[key]=old;});
  }
  const pick=app.bindTrip(map,()=>{},()=>vehicles);
  const button=id=>get("trip-"+id);
  const click=id=>button(id).onclick();
  click("start");for(const p of [a,c])pick({lngLat:{toArray:()=>p}});
  click("search");await flush();
  return {button,click,paint,sources,requests,timers,
    async tick(s,feed){clock+=s*1000;vehicles=feed(clock);timers.get(1000)?.();await flush();}};
}
test("手機重新搜尋三條路線才將下方欄位捲回頂端",async t=>{
  const {click}=await setup(t);
  const panel=document.getElementById("route-panel");
  for (const [mobile,options,expected] of [[false,[walk,trip,alternative],125],
      [true,[walk,trip],125],[true,[walk,trip,alternative],0]]) {
    window.matchMedia=query=>({matches:mobile && query==="(max-width: 730px)"});
    globalThis.fetch=async()=>({ok:true,json:async()=>({options})});
    panel.scrollTop=125;
    click("search");
    await flush();
    assert.equal(panel.scrollTop,expected);
  }
});
test("第一條可先選，串流中斷改查原工作，較快結果只提示並畫在地圖",async t=>{
  const s=await setup(t);
  const calls=[];
  let stream,finish;
  window.EventSource=class {
    constructor(url){this.url=url;stream=this}
    close(){this.closed=true}
  };
  s.button("search").dataset={progress:"/api/trip"};
  globalThis.fetch=async(url,opts={})=>{
    calls.push([url,opts.method]);
    return {ok:true,json:async()=>opts.method==="POST"?{id:"job1"}:
      new Promise(resolve=>{finish=resolve})};
  };
  s.click("search");await flush();
  assert.equal(stream.url,"/api/trip/jobs/job1/events");
  stream.onmessage({data:JSON.stringify({version:1,options:[walk],done:false})});
  assert.equal(s.button("confirm").disabled,false);
  assert.match(s.button("options").children[0].children[0].textContent,/目前最快/);
  assert.equal(s.sources.journey.filter(f=>f.geometry.type==="LineString").length,1);
  s.click("confirm");
  stream.onerror();await flush();
  assert.ok(stream.closed);
  assert.match(calls[1][0],/jobs\/job1\?after=1/);
  finish({version:2,done:true,options:[trip,walk]});await flush();
  assert.equal(s.button("options").children.length,2);
  assert.equal(s.button("options").children[1]["aria-pressed"],"true");
  assert.equal(s.sources.journey.filter(f=>f.geometry.type==="LineString").length,3);
  assert.match(s.button("notice").textContent,/更短/);
  assert.ok(s.button("offer").hidden);
  assert.ok(s.timers.has(180000));
  assert.equal(calls.filter(([,m])=>m==="POST").length,1);
  s.button("options").children[0].onclick();
  assert.equal(s.button("options").children[0]["aria-pressed"],"true");
  s.click("clear");
});

test("Quick Tunnel 直接輪詢，重選起點取消工作並忽略延遲結果",async t=>{
  const s=await setup(t);
  window.location={hostname:"sample.trycloudflare.com"};
  window.EventSource=class {constructor(){assert.fail("不應開啟 SSE")}};
  s.button("search").dataset={progress:"/api/trip"};
  const calls=[];
  let finish;
  globalThis.fetch=async(url,opts={})=>{
    calls.push([url,opts.method]);
    return {ok:true,json:async()=>opts.method==="POST"?{id:"job2"}:
      new Promise(resolve=>{finish=resolve})};
  };
  s.click("search");await flush();
  assert.match(calls[1][0],/jobs\/job2/);
  s.click("start");await flush();
  assert.ok(calls.some(([url,m])=>url.endsWith("/job2")&&m==="DELETE"));
  finish({version:3,done:true,options:[trip]});await flush();
  assert.equal(s.button("options").children.length,0);
  assert.equal(s.sources.journey.filter(f=>f.geometry.type==="LineString").length,0);
});

test("更快提示沒有按鈕，保留原選路區的操作",()=>{
  const page=readFileSync(new URL("../frontend/index.html",import.meta.url),"utf8");
  assert.match(page,/data-progress="\/api\/trip"/);
  assert.match(page,/id="trip-notice"[^>]*role="status"/);
  assert.doesNotMatch(page.split('id="trip-offer"')[1].split('id="trip-options"')[0],/<button/);
});

test("搜尋編號尚未回來就清除，收到舊編號後仍要刪除舊工作",async t=>{
  const s=await setup(t);
  s.button("search").dataset={progress:"/api/trip"};
  let reply;
  const calls=[];
  globalThis.fetch=async(url,opts={})=>{
    calls.push([url,opts.method]);
    return {ok:true,json:async()=>new Promise(resolve=>{reply=resolve})};
  };
  s.click("search");await flush();
  s.click("clear");
  reply({id:"late"});await flush();
  assert.deepEqual(calls.slice(1),[["/api/trip/jobs/late","DELETE"]]);
  assert.equal(s.button("options").children.length,0);
});

function checkOrigin(q) {
  assert.deepEqual(["lon","lat","to_lon","to_lat"].map(k=>Number(q.get(k))),[...b,...c]);
}
test("確認左側第二條後清除其他線，抵達以乙站重算，保存走過的線至清除",async t=>{
  const {button,click,sources,requests}=await setup(t);
  button("options").children[1].onclick();
  click("confirm");
  assert.equal(button("options").children.length,1);
  assert.deepEqual(sources.journey.filter(f=>f.geometry.type==="LineString").map(f=>f.geometry.coordinates),[[a,b],[b,c]]);
  click("arrived");await flush();
  checkOrigin(requests[1]);
  assert.equal(button("options").children.length,2);
  assert.deepEqual(sources["trip-history"].map(f=>f.geometry.coordinates),[[a,b]]);
  button("options").children[1].onclick();click("confirm");click("arrived");
  assert.equal(sources["trip-history"].length,2);
  assert.equal(requests.length,2);
  click("clear");assert.equal(sources["trip-history"].length,0);
});
test("圖層按鈕可反轉明暗，經過抵達仍保留，清除後復原",async t=>{
  const {button,click,paint}=await setup(t,[trip]);
  click("layers");click("brightness");
  assert.equal(paint["trip-dim.background-opacity"],0);
  assert.ok(paint["journey-line.line-opacity"]<1);
  click("arrived");await flush();
  assert.equal(paint["trip-dim.background-opacity"],0);
  click("brightness");assert.ok(paint["trip-dim.background-opacity"]>0);
  assert.equal(paint["journey-line.line-opacity"],1);
  click("clear");assert.ok(button("brightness").hidden);
  assert.equal(paint["trip-dim.background-opacity"],0);
});
function bus(pt,id="A",age=0){
  return now=>[{id:"taipei:"+id,geometry:{coordinates:pt},properties:{vehicle_id:id,route_id:"12",
    direction:"0",located_at:new Date(now-age).toISOString()}}];
}
test("公車晚到，拒絕其他班次與過期位置，原車到站只推進一次並保留車號",async t=>{
  const {tick,requests,timers}=await setup(t,[trip]);
  await tick(1,bus(a));await tick(92,bus(b,"B"));await tick(1,bus(b,"A",94000));
  assert.equal(requests.length,1);
  await tick(2,bus(b));checkOrigin(requests[1]);
  await tick(1,bus(b));await tick(89,bus(c,"B"));assert.equal(timers.has(1000),true);
  await tick(1,bus(c));assert.equal(timers.size,0);assert.equal(requests.length,2);
});
test("捷運排除站間與舊資料，實際進站後以車站而非列車座標重算",async t=>{
  const metro={...trip,legs:trip.legs.map(l=>({...l,mode:"捷運 O 往迴龍"}))};
  const {tick,requests}=await setup(t,[metro]);
  const train=(pt,atStation,number="019")=>now=>[{geometry:{coordinates:pt},properties:{
    line_id:"O",terminal:"迴龍",train_number:number,updated_at:new Date(now).toISOString(),atStation}}];
  await tick(1,train(a,true));await tick(86,train(b,false));await tick(1,train(b,true,"022"));
  assert.equal(requests.length,1);
  await tick(3,train([121.5101,25.001],true));checkOrigin(requests[1]);
});
test("選擇與亮度按鈕位置，捷運只依即時進站標記",()=>{
  const html=readFileSync(new URL("../frontend/index.html",import.meta.url),"utf8");
  assert.match(html,/id="trip-options"[\s\S]*id="trip-confirm"[^>]*>選擇該路線<\/button>[\s\S]*id="trip-steps"/);
  assert.match(html,/id="fit-data"[^<]*<\/button>\s*<button [^>]*id="trip-brightness"/);
  const train={source:"openfun",position_kind:"station",coordinates:b,train_number:"9"};
  const at=t=>app.trainPositions({trains:[t]},1).features[0].properties.atStation;
  assert.equal(at(train),true);assert.equal(at({...train,pending_until:55}),false);
  assert.equal(at({...train,source:"schedule"}),false);
});
