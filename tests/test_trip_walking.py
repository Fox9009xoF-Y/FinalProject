import sqlite3
import tempfile
import unittest
from pathlib import Path

from backend.trip import choices
from backend.trip_shapes import render_routes

A, B, C, D = [(121.5 + i*.007, 25.) for i in range(4)]
X = (121.5141,25.0002)
S, T = (121.499,25.), (121.522,25.)


class WalkingTests(unittest.TestCase):
    def test_no_long_interchange_after_passing_destination_on_same_train(self):
        from backend.trip_walking import WalkingSearch
        p,q,r,s=[(121.42,25.),(121.45,25.),(121.49,25.),(121.52,25.)]
        start,end=(121.421,25.),(121.451,25.)
        stations=list(zip("東西南北",[p,q,r,s]))
        db=sqlite3.connect(self.path)
        for name,pt in stations:
            db.execute("INSERT INTO points VALUES(?,?,?,?,?)",("mrt:"+name+":1","mrt",name+":1",*pt))
        db.commit()
        db.close()
        rides=[(200,"捷運 R 往北",[("東",p,200,500),("西",q,520,800),("南",r,820,1100),("北",s,1100)]),
               (4000,"捷運 R 往東",[("南",r,4000,4350),("西",q,4370,4700),("東",p,4700)])]
        inputs=([],stations,[],rides)
        times={(start,p):30,(q,end):40,(s,r):2500,(start,end):3500}
        def router(sources,targets):
            return [[times.get(((a.lon,a.lat),(b.lon,b.lat))) for b in targets] for a in sources]
        with WalkingSearch(self.path,start,end,inputs,{},router=router) as w:
            self.assertEqual([r["seconds"] for r in choices(start,end,*inputs,walking=w)],[540,3500])

    def test_long_metro_interchange_is_directed_and_needs_time_to_enter(self):
        from backend.trip_walking import WalkingSearch
        pts = [(121.42,25.),(121.46,25.),(121.49,25.),(121.57,25.)]
        p,q,r,s=pts
        start,end=(121.421,25.),(121.569,25.)
        stations=list(zip("東西南北",pts))
        db=sqlite3.connect(self.path)
        for name,pt in stations:
            db.execute("INSERT INTO points VALUES(?,?,?,?,?)",("mrt:"+name+":1","mrt",name+":1",*pt))
        db.commit()
        db.close()
        def second(t):
            return (t,"捷運 G 往北",[("南",r,t,t+400),("北",s,t+400)])
        rides=[(200,"捷運 R 往西",[("東",p,200,500),("西",q,500)]),second(2500),second(2700)]
        inputs=([],stations,[],rides)
        times={(start,p):30,(s,end):40,(q,r):2000,(r,q):10,(start,end):15000}
        def router(sources,targets):
            return [[times.get(((a.lon,a.lat),(b.lon,b.lat))) for b in targets] for a in sources]
        with WalkingSearch(self.path,start,end,inputs,{},router=router) as w:
            result=choices(start,end,*inputs,walking=w)[0]
            self.assertEqual(result["seconds"],3140)
            self.assertEqual(result["legs"][2]["walk_seconds"],2000)
            self.assertEqual(result["legs"][3]["departure"],2700)
            self.assertIsNone(w.transfer(q,r))
        del times[q,r]
        with WalkingSearch(self.path,start,end,inputs,{},router=router) as w:
            self.assertEqual(choices(start,end,*inputs,walking=w)[0]["seconds"],15000)

    def test_long_tamsui_segments_keep_intermediate_stops_and_times(self):
        from backend.trip_walking import WalkingSearch
        a,b,c = (121.44562,25.16788),(121.459,25.1545),(121.473,25.137)
        start,end=(121.42,25.17),(121.52,25.13)
        db=sqlite3.connect(self.path)
        db.execute("INSERT INTO points VALUES('mrt:竹圍:1','mrt','竹圍:1',?,?)", c)
        db.commit()
        db.close()
        stops=[("淡水",a,2300,2460),("紅樹林",b,2490,2650),("竹圍",c,2650)]
        inputs=([],[("淡水",a),("紅樹林",b),("竹圍",c)],[],[(2300,"捷運 R 往竹圍",stops)])
        def router(sources,targets):
            times={(None,"mrt:淡水:1"):2100,("mrt:竹圍:1",None):4000,(None,None):10000}
            return [[times.get((u.id,v.id)) for v in targets] for u in sources]
        with WalkingSearch(self.path,start,end,inputs,{},router=router) as w:
            result=choices(start,end,*inputs,walking=w)[0]
            self.assertEqual(result["seconds"],6650)
            self.assertEqual(result["legs"][1]["via"],[("紅樹林",b,2460),("竹圍",c,2650)])

    def test_unlimited_endpoints_require_one_train_and_reachable_exits(self):
        from backend.trip_walking import WalkingSearch
        start, end = (121.40,25.), (121.61,25.)
        db = sqlite3.connect(self.path)
        db.execute("INSERT INTO points VALUES('mrt:甲:1','mrt','甲:1',?,?)", A)
        db.commit()
        db.close()
        mode = "捷運 R 往丙"
        def train(t):
            return (t,mode,[("甲",A,t,t+50),("乙",B,t+60,t+100),("丙",C,t+100)])
        def search(rides, reachable=True):
            times = {(start,A):7600,(start,end):23000,(X,end):7300 if reachable else None}
            def router(sources,targets):
                return [[times.get(((a.lon,a.lat),(b.lon,b.lat))) for b in targets] for a in sources]
            inputs = ([],[("甲",A),("丙",C)],[],rides)
            with WalkingSearch(self.path,start,end,inputs,{},router=router) as w:
                routes = choices(start,end,*inputs,walking=w)
                self.assertIsNone(w.access(A))
                self.assertIsNone(w.finish(C))
                return routes
        route = search([train(7700),train(7800)])[0]
        self.assertEqual(route["seconds"],15200)
        self.assertEqual([l["mode"] for l in route["legs"]],["步行",mode,"步行"])
        self.assertEqual(route["legs"][1]["departure"],7800)
        self.assertEqual(route["legs"][-1]["origin_id"],"mrt:丙:2")
        self.assertEqual(search([train(7700)])[0]["seconds"],23000)
        self.assertEqual(len(search([train(7800)],False)),1)
        split = [(7800,mode,[("甲",A,7800,7850),("乙",B,7850)]),
                 (8300,mode,[("乙",B,8300,8400),("丙",C,8400)])]
        self.assertEqual(len(search(split)),1)

    def test_outside_metro_uses_directional_exit_and_keeps_matrix_readonly(self):
        from backend.trip_walking import WalkingSearch
        station = (121.44562, 25.16788)
        entrance = (121.445502, 25.168266)
        self.inputs = ([], [("淡水", station), ("丙", C)], [], [
            (300, "捷運 R 往丙", [("淡水", station, 300, 900), ("丙", C, 900)])])
        def router(sources, targets):
            return [[{(S, entrance): 25, (entrance, S): 49, (C, T): 15,
                      (S, T): 3000}.get(((a.lon,a.lat),(b.lon,b.lat))) for b in targets] for a in sources]
        # 起點必須在淡水出口附近。
        S = (121.445, 25.168)
        with WalkingSearch(self.path, S, T, self.inputs, {}, router=router) as w:
            self.assertEqual(choices(S,T,*self.inputs,walking=w)[0]["seconds"],915)
            self.assertEqual(w.access(station)["destination_id"], "mrt:淡水:1")
            self.assertEqual(w.access(station)["walk_seconds"],25)
        with WalkingSearch(self.path, C, S, self.inputs, {}, router=router) as w:
            self.assertEqual(w.finish(station)["walk_seconds"],49)
        with WalkingSearch(self.path, S, T, self.inputs, {}, router=lambda a,b:[[None]*len(b) for _ in a]) as w:
            self.assertIsNone(w.access(station))
        self.assertEqual(self.path.read_bytes(),self.before)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)/"walking_times_1200m.sqlite3"
        db = sqlite3.connect(self.path)
        db.executescript("""
          CREATE TABLE build_info(key TEXT PRIMARY KEY, value TEXT);
          INSERT INTO build_info VALUES ('complete','true'),('costing','pedestrian'),('radius_m','1200.0');
          CREATE TABLE points(id TEXT PRIMARY KEY,kind TEXT,source_id TEXT,lon REAL,lat REAL);
          CREATE TABLE walking_times(origin_id TEXT,destination_id TEXT,duration_seconds REAL,
                                     PRIMARY KEY(origin_id,destination_id));
          INSERT INTO walking_times VALUES ('bus:b','mrt:丙:1',650),('bus:b','mrt:丙:2',55),
            ('mrt:丙:2','bus:b',88),('bus:a','bus:b',NULL);
        """)
        for k, ident, pt in [('bus','a',A),('bus','b',B),('mrt','丙:1',C),('mrt','丙:2',X),('bus','d',D)]:
            db.execute('INSERT INTO points VALUES(?,?,?,?,?)',(k+':'+ident,k,ident,*pt))
        db.commit()
        db.close()
        self.before = self.path.read_bytes()
        self.inputs = ([("甲",A),("乙",B),("丁",D)], [("丙",C)], [], [
            (30,"公車 1",[("甲",A,30),("乙",B,90)]),
            (310,"捷運 G 往丁",[("丙",C,310,410),("丁",D,410)]),
            (60,"公車 2",[("甲",A,60),("丁",D,600)])])
        self.calls = []

    def router(self, sources, targets):
        self.calls.append((len(sources),len(targets)))
        times = {(S,A):12,(D,T):19,(S,T):2000}
        return [[times.get(((a.lon,a.lat),(b.lon,b.lat)),1500) for b in targets] for a in sources]

    def prepare(self, start=S, end=T):
        from backend.trip_walking import WalkingSearch
        return WalkingSearch(self.path, start, end, self.inputs, {}, router=self.router)

    def test_direction_exit_and_no_fabricated_link(self):
        with self.prepare() as w:
            self.assertEqual(w.transfer(B,C)["walk_seconds"],55)
            self.assertEqual(w.transfer(B,C)["path"][-1],X)
            self.assertEqual(w.transfer(C,B)["walk_seconds"],88)
            self.assertIsNone(w.transfer(A,B))
            self.assertIsNone(w.transfer(B,A))
        self.assertEqual(self.path.read_bytes(), self.before)

    def test_all_choices_and_arrival_share_directed_costs(self):
        with self.prepare() as w:
            calls = len(self.calls)
            routes = choices(S,T,*self.inputs,walking=w)
            self.assertEqual(len(self.calls),calls)
            self.assertEqual([r["seconds"] for r in routes],[429,619,2000])
            render_routes(routes, {}, {}, lambda mode,a,b:[a,b])
            steps = routes[0]["legs"]
            self.assertEqual([l["walk_seconds"] for l in steps if l["mode"]=="步行"],[12,55,19])
            self.assertEqual(steps[2]["destination_id"],"mrt:丙:2")
            self.assertEqual(steps[2]["path"][-1],X)
            self.assertEqual(steps[2]["end"],295)
        with self.prepare(B,T) as w:
            self.assertEqual(w.access(C)["walk_seconds"],55)
            self.assertEqual(w.access(C)["walk_source"],"matrix")
        self.assertEqual(self.path.read_bytes(),self.before)

    def test_missed_train_changes_result(self):
        db = sqlite3.connect(self.path)
        db.execute("UPDATE walking_times SET duration_seconds=80 WHERE origin_id='bus:b'")
        db.commit()
        db.close()
        with self.prepare() as w:
            self.assertEqual(choices(S,T,*self.inputs,walking=w)[0]["seconds"],619)

    def test_incomplete_database_rejected(self):
        from backend.walking_matrix import WalkingMatrixNotReadyError
        db = sqlite3.connect(self.path)
        db.execute("UPDATE build_info SET value='false' WHERE key='complete'")
        db.commit()
        db.close()
        with self.assertRaises(WalkingMatrixNotReadyError):
            with self.prepare():
                pass

    def test_destination_only_expands_in_rings_and_stops_at_first_usable_stop(self):
        from backend.trip_walking import WalkingSearch
        from backend.trip import LON_M_PER_DEGREE
        end = (121.58, 25.)
        distances = [1200, 1201, 2000, 2001, 3000, 3001]
        pts = {d:(end[0]-d/LON_M_PER_DEGREE,25.) for d in distances}
        db = sqlite3.connect(self.path)
        db.executemany("INSERT INTO points VALUES(?,?,?,?,?)",
                       [("bus:"+str(d),"bus",str(d),*pt) for d,pt in pts.items()])
        db.commit()
        db.close()
        inputs = ([("甲",A)]+[(str(d),p) for d,p in pts.items()], [], [],
                  [(30,"公車 "+str(d),[("甲",A,30),(str(d),p,300)]) for d,p in pts.items()])
        for allowed,expected in [(1200,[1200]),(2000,distances[:3]),(3000,distances[:5]),(3001,distances[:5])]:
            with self.subTest(allowed=allowed):
                checked = []
                def router(sources, targets):
                    def seconds(a,b):
                        if a.id is None:
                            return 6000 if b.id is None else 10
                        distance = int(a.source_id)
                        checked.append(distance)
                        return distance if distance == allowed else None
                    return [[seconds(a,b) for b in targets] for a in sources]
                with WalkingSearch(self.path,S,end,inputs,{},router=router) as w:
                    result = choices(S,end,*inputs,walking=w)
                    self.assertCountEqual(checked,expected)
                    self.assertEqual(result[0]["seconds"],300+allowed if allowed <= 3000 else 6000)
                    self.assertIsNone(w.access(pts[1200]))
                    self.assertIsNone(w.transfer(A,pts[2000]))

    def test_missed_nearby_service_does_not_block_farther_arrival(self):
        from backend.trip_walking import WalkingSearch
        inputs = (self.inputs[0], [], [], [
            (1,"公車 已走",[("甲",A,1),("近站",D,45)]),
            (30,"公車 可搭",[("甲",A,30),("乙",B,90)])])
        end = (D[0]+.004,25.)
        with WalkingSearch(self.path,S,end,inputs,{},router=self.router) as w:
            routes = choices(S,end,*inputs,walking=w)
            self.assertTrue(any(step["mode"]=="公車 可搭" for r in routes for step in r["legs"]))
            self.assertIsNone(w.access(D))

    def test_known_destination_beyond_matrix_radius_uses_live_walk(self):
        from backend.trip_walking import WalkingSearch
        inputs = (self.inputs[0], [], [], [self.inputs[3][0]])
        with WalkingSearch(self.path,S,D,inputs,{},router=self.router) as w:
            result = choices(S,D,*inputs,walking=w)
            self.assertTrue(any(step["mode"]=="公車 1" for r in result for step in r["legs"]))
            self.assertEqual(w.finish(B)["walk_source"],"valhalla")
            self.assertIsNone(w.transfer(B,D))
