import test from "node:test";
import assert from "node:assert/strict";
import app from "../frontend/app.js";
const a=[121.5,25],b=[121.51,25],c=[121.52,25],d=[121.53,25];
const first={mode:"公車 1",name:"乙",ride_id:1,depart:0,end:600,point:b,board:a,path:[a,b],
  route_id:"52",city:"taipei",direction:"0"};
const second={...first,name:"丙",point:c,board:b,path:[b,c],depart:600,end:900};
const last={...first,name:"丁",point:d,board:c,path:[c,d],depart:900,end:1200};
const route={seconds:1200,legs:[first,second,last]};
const original={seconds:2400,legs:[first,{...second,end:1800},{...last,end:2400}]};
const alternative={seconds:1500,legs:[first,{mode:"步行",name:"捷運站",point:c,path:[b,c],walk_seconds:180,end:930},
 {...last,ride_id:3,mode:"捷運 O 往迴龍",depart:1000,end:1500}]};
const result={original,alternative,alight:1,saving:900,estimated:true};
const flush=()=>new Promise(resolve=>setImmediate(resolve));
async function setup(t,initial=route) {
 const nodes={},timers=new Map(),requests=[],sources={};
 const el=()=>({style:{setProperty(){}},setAttribute(){},children:[],append(...v){this.children.push(...v)},replaceChildren(...v){this.children=v}});
 const get=id=>nodes[id]??=el(), btn=id=>get("trip-"+id);
 class Marker {setLngLat(){return this} addTo(){return this} remove(){}}
 class Bounds {extend(){}}
 const map={addSource(){},addLayer(){},moveLayer(){},resize(){},fitBounds(){},getCanvas:el,
  getSource:id=>({setData:d=>sources[id]=d.features}),getContainer:()=>({clientWidth:375,clientHeight:670})};
 let clock=Date.parse("2026-12-19T10:00:00+08:00"),answer=result,pt=a;
 t.mock.method(Date,"now",()=>clock);
 for(const [key,value] of Object.entries({document:{getElementById:get,createElement:el,createTextNode:s=>s},
   window:{maplibregl:{Marker,LngLatBounds:Bounds}},setInterval:(fn,n)=>{assert.ok(!timers.has(n));timers.set(n,fn);return n},
   clearInterval:n=>timers.delete(n),fetch:async (url,opts)=>{
    requests.push([url,opts]);return {ok:true,json:async()=>opts.method==="POST"?answer:{options:[initial]}};
   }})){
   const old=globalThis[key];globalThis[key]=value;t.after(()=>{if(old===undefined)delete globalThis[key];else globalThis[key]=old;});
 }
 const pick=app.bindTrip(map,()=>{},()=>[{id:"taipei:Z",geometry:{coordinates:pt},properties:{
  vehicle_id:"Z",route_id:"52",direction:"0",located_at:new Date(clock).toISOString()}}]);
 const click=id=>btn(id).onclick();
 click("start");for(const p of [a,d])pick({lngLat:{toArray:()=>p}});
 click("search");await flush();
 return {btn,click,requests,timers,sources,
  async cycle(r=result,seconds=180){clock+=seconds*1000;answer=r;pt=[121.505,25];await timers.get(180000)();await flush()},
  async move(p){pt=p;clock+=1000;timers.get(1000)();await flush()}};
}
test("40 分對 25 分，顯示下車時機、轉乘方式及節省，跳過保留更新值且不重複",async t=>{
 const s=await setup(t);await s.cycle();
 assert.equal(s.requests[1][1].method,"POST");
 assert.match(s.btn("saving").textContent,/40.*25.*15/s);
 assert.match(s.btn("directions").textContent,/乙.*步行.*3.*捷運 O.*迴龍/s);
 assert.ok(s.sources.journey.some(f=>f.properties.transfer));
 s.click("skip");assert.match(s.btn("time").textContent,/40/);
 await s.cycle();assert.ok(s.btn("offer").hidden);
 await s.cycle({...result,alternative:{...alternative,seconds:1200},saving:1200});
 assert.equal(s.btn("offer").hidden,false);
});
test("沒有替代也更新，換線前保持原線，接受後使用新班次",async t=>{
 const s=await setup(t);await s.cycle({...result,alternative:null});
 assert.match(s.btn("time").textContent,/40/);assert.ok(s.btn("offer").hidden);
 await s.cycle();assert.match(s.btn("time").textContent,/40/);
 s.click("switch");assert.match(s.btn("time").textContent,/25/);
 assert.equal(s.btn("next").textContent,"下一站 → 乙");
 await s.move(b);assert.equal(s.btn("next").textContent,"下一站 → 捷運站");
});
test("過站立即撤銷，不用倒數認定下車，重搜與清除不殘留計時",async t=>{
 const s=await setup(t);await s.cycle(result,1300);
 assert.equal(s.btn("offer").hidden,false);
 await s.move([121.514,25]);assert.ok(s.btn("offer").hidden);
 s.click("search");await flush();s.click("clear");assert.equal(s.timers.size,0);
});
for(const mode of ["步行","YouBike"])test(mode+" 不觸發重算",async t=>{
 const s=await setup(t,{seconds:1200,legs:[{mode,name:"丁",point:d,path:[a,d],end:1200}]});
 await s.cycle();assert.equal(s.requests.length,1);
});

test("第二站下車提示通過第一站不失效，站數更新，過站才撤銷",async t=>{
 const s=await setup(t);
 const two={seconds:1500,legs:[first,second,{...last,ride_id:8,mode:"公車 9",depart:1300,end:1500}]};
 await s.cycle({...result,alternative:two,alight:2});
 assert.match(s.btn("directions").textContent,/第 2 站/);
 await s.move(b);
 assert.equal(s.btn("offer").hidden,false);
 assert.match(s.btn("directions").textContent,/下一站.*丙/);
 await s.move([121.525,25]);
 assert.ok(s.btn("offer").hidden);
});

test("即時差距僅 25 秒，顯示兩條路線的分秒與節省時間",async t=>{
 const s=await setup(t);
 await s.cycle({...result,original:{...original,seconds:506},alternative:{...alternative,seconds:481},saving:25});
 assert.match(s.btn("saving").textContent,/8 分 26 秒.*8 分 1 秒.*25 秒/s);
});

test("同車途中站只有時間站名，換車及終點保留路線且連號",async t=>{
 const s=await setup(t,{...route,legs:[first,second,{...last,ride_id:2}]});
 const rows=s.btn("steps").children;
 assert.equal(rows[0].className,"via-stop");
 assert.match(rows[0].textContent,/^\d+:\d+\s+乙$/);
 assert.match(rows[1].textContent,/^\d+:\d+\s+丙下車（預計 15 分 0 秒後到站） → 轉乘公車 1$/);
 assert.deepEqual(rows.slice(1).map(r=>r.value),[1,2]);
 assert.equal(app.isViaStop({...first,mode:"捷運 O 往迴龍"},{...second,mode:"捷運 O 往迴龍"}),true);
 assert.equal(app.isViaStop(first,{...second,direction:"1"}),false);
 assert.equal(app.isViaStop(first,{...second,mode:"步行"}),false);
});

test("左欄可重複收放，保留選點並更新地圖大小",()=>{
 let count=0;
 const button={setAttribute(k,v){this[k]=v}}, panel={hidden:false, value:"選定位置"};
 app.bindRoutePanel(button,panel,()=>count++);
 for(const hidden of [true,false]){
   button.onclick();
   assert.equal(panel.hidden,hidden);
   assert.equal(button["aria-expanded"],String(!hidden));
   assert.equal(panel.value,"選定位置");
 }
 assert.equal(count,2);
});

test("步行抵達師大綜合大樓即標明搭公車 18，臺北車站下車後步行",async t=>{
 const s=await setup(t,{seconds:1420,legs:[
   {mode:"步行",name:"師大綜合大樓",walk_seconds:171,walk_source:"valhalla",point:a,path:[a,a],end:171},
   {...first,mode:"公車 18",name:"師大"},
   {...second,mode:"公車 18",name:"臺北車站(開封)"},
   {mode:"步行",name:"目的地",point:d,path:[c,d],end:1420}
 ]});
 const rows=s.btn("steps").children;
 assert.match(rows[0].textContent,/步行至師大綜合大樓（走 2 分 51 秒） → 搭乘公車 18$/);
 assert.match(rows[1].textContent,/^\d+:\d+\s+師大$/);
 assert.match(rows[2].textContent,/^\d+:\d+\s+臺北車站\(開封\)下車（預計 15 分 0 秒後到站） → 步行至目的地$/);
 assert.match(rows[3].textContent,/抵達目的地$/);
});

test("直接轉乘標出捷運方向，借還車與終點不虛構下一班",async t=>{
 const s=await setup(t,{seconds:1250,legs:[
   {...first,mode:"公車 18",name:"古亭"},
   {...second,mode:"捷運 G 往松山",ride_id:2,name:"北門"},
   {mode:"步行",name:"北門站出口",point:c,path:[c,c],end:1000},
   {...last,mode:"YouBike",name:"市民廣場"}
 ]});
 const rows=s.btn("steps").children;
 assert.match(rows[0].textContent,/古亭下車（預計 10 分 0 秒後到站） → 轉乘捷運 G 往松山/);
 assert.match(rows[1].textContent,/北門下車（預計 15 分 0 秒後到站） → 步行至北門站出口/);
 assert.match(rows[2].textContent,/北門站出口 → 租借 YouBike/);
 assert.match(rows[3].textContent,/市民廣場還車$/);
});

test("已在車上、重估及接受更快路線後，下車站一律以站名開頭",async t=>{
 const s=await setup(t);
 const rows=()=>s.btn("steps").children.map(row=>row.textContent);
 assert.match(rows()[2],/^\d+:\d+\s+丁下車（預計 \d+ 分 \d+ 秒後到站）$/);
 await s.cycle();
 assert.match(rows()[2],/^\d+:\d+\s+丁下車（預計 \d+ 分 \d+ 秒後到站）$/);
 s.click("switch");
 assert.match(rows()[0],/^\d+:\d+\s+乙下車（預計 10 分 0 秒後到站） → 步行至捷運站 → 轉乘捷運 O 往迴龍$/);
 assert.match(rows()[2],/^\d+:\d+\s+丁下車（預計 \d+ 分 \d+ 秒後到站）$/);
 await s.move(b);
 assert.match(rows()[0],/步行至捷運站（走 3 分 0 秒） → 搭乘捷運 O 往迴龍/);
});

test("捷運與公車以目的站時刻倒數，步行分秒與出口不隨時鐘縮短",async t=>{
 const s=await setup(t,{seconds:180,legs:[
   {mode:"步行",name:"古亭",walk_source:"matrix",walk_seconds:16,destination_id:"mrt:古亭:5",point:a,path:[a,a],end:16},
   {...first,mode:"捷運 G 往松山",depart:25,end:60},
   {...second,mode:"公車 18",ride_id:2,depart:90,end:180}
 ]});
 const rows=s.btn("steps").children;
 assert.match(rows[0].textContent,/走 0 分 16 秒 · 古亭 出口 5/);
 assert.doesNotMatch(rows[0].textContent,/即時路網|站間矩陣|距離估算|後到站/);
 assert.match(rows[1].textContent,/預計 1 分 0 秒後到站/);
 await s.move(a);
 assert.match(rows[0].textContent,/走 0 分 16 秒/);
 assert.match(rows[1].textContent,/預計 1 分 0 秒後到站/);
 assert.match(rows[2].textContent,/預計 3 分 0 秒後到站/);
 for(let i=0;i<60;i++)await s.move(a);
 assert.doesNotMatch(rows[1].textContent,/後到站|已到站|已抵達/);
 assert.match(rows[2].textContent,/預計 2 分 0 秒後到站/);
});

test("各站首次保留原秒數，再各自對齊 0 或 5，五秒間保持不動",async t=>{
 const s=await setup(t,{seconds:65,legs:[
   {...first,mode:"捷運 G 往松山",end:13},
   {...second,mode:"公車 18",ride_id:2,depart:15,end:62},
   {...last,mode:"公車 19",ride_id:3,depart:62,end:65}
 ]});
 const values=()=>s.btn("steps").children.map(row=>{
   const m=row.textContent.match(/預計 (\d+) 分 (\d+) 秒後到站/);
   return m ? Number(m[1])*60+Number(m[2]) : null;
 });
 assert.deepEqual(values(),[13,62,65]);
 for(const expected of [[13,62,65],[13,60,65],[10,60,65],[10,60,65],[10,60,60],
    [10,60,60],[10,55,60],[5,55,60],[5,55,60],[5,55,55],[5,55,55],[5,50,55],[null,50,55]]){
   await s.move(a);
   assert.deepEqual(values(),expected);
 }
});
