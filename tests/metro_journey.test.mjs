import test from "node:test";
import assert from "node:assert/strict";
import app from "../frontend/app.js";

const point = (x) => [121+x/10000,25];
const [start,entry,a,b,c,d,exit,end] = [0,1,2,20,40,60,61,62].map(point);
const feature = (coordinates,properties) => ({geometry:{coordinates},properties});
const layers = {
  mrt_stations:{features:[feature(a,{name:"台北車站"}),feature(c,{name:"中正紀念堂"})]},
  mrt_exits:{features:[feature(entry,{id:"台北車站:M3",station:"台北車站",exit_id:"M3"}),
    feature(exit,{id:"古亭:1",station:"古亭",exit_id:"1"})]}
};
const legs = [
  {mode:"步行",destination_id:"mrt:台北車站:M3",point:entry,path:[start,point(.8)]},
  {mode:"捷運 R",name:"台大醫院",ride_id:1,board:a,point:b,path:[point(3),b]},
  {mode:"捷運 R",name:"中正紀念堂",ride_id:1,board:b,point:c,path:[b,point(39)]},
  {mode:"捷運 G",name:"古亭",ride_id:3,board:point(41),point:d,path:[point(42),point(59)]},
  {mode:"步行",origin_id:"mrt:古亭:1",point:end,path:[point(61.2),end]}
];
test("起終點、進出站、站內換線與使用的出口半徑均為 14，逐站保留站名",()=>{
  const {stops}=app.journeyStops(legs,start,end,layers);
  const at=p=>stops.find(s=>String(s.coordinates)===String(p));
  for(const p of [start,entry,a,c,d,exit,end]) assert.equal(at(p).radius,14);
  assert.ok(at(b).radius<14);
  assert.deepEqual([a,b,c,d].map(p=>at(p).label),["台北車站","台大醫院","中正紀念堂","古亭"]);
  assert.deepEqual([at(entry).label,at(exit).label],["M3","1"]);
});
test("步道、出入口、站中心、換線與軌道端點連續，保留原始路徑",()=>{
  const saved=structuredClone(legs);
  const {links}=app.journeyStops(legs,start,end,layers);
  for(const [x,y] of [[.8,1],[1,2],[2,3],[39,40],[40,41],[41,42],[59,60],[60,61],[61,61.2]])
    assert.ok(links.some(([u,v])=>[u,v].some(p=>String(p)===String(point(x)))&&
      [u,v].some(p=>String(p)===String(point(y)))),x+" to "+y);
  assert.deepEqual(legs,saved);
});
test("公車換乘放大，同車經過站保留小點，無路徑不得補跨區直線",()=>{
  const ride={mode:"公車 1",ride_id:1,path:[]};
  const {stops,links}=app.journeyStops([{...ride,point:a},{...ride,point:b},
    {...ride,ride_id:2,point:c},{mode:"步行",point:end,path:[],missing:true}],start,end);
  assert.equal(stops.find(s=>s.coordinates===b).radius,14);
  assert.equal(stops.find(s=>s.coordinates===a).radius,4);
  assert.deepEqual(links,[]);
});
test("零距離步行省略時，仍標記選取的捷運出口並接上車站",()=>{
  const {stops,links}=app.journeyStops(legs.slice(1,4),entry,exit,layers);
  assert.ok(stops.some(s=>s.label==="M3"&&s.radius===14));
  assert.ok(stops.some(s=>s.label==="1"&&s.radius===14));
  assert.ok(links.some(pair=>pair.includes(entry)&&pair.includes(a)));
});