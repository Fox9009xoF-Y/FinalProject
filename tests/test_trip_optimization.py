import unittest
from unittest.mock import patch
from backend import trip

A, B, C = (121.5,25.), (121.52,25.), (121.55,25.)


class OptimizationTests(unittest.TestCase):
    def test_short_queries_do_not_index_unreached_alighting_nodes(self):
        rides=[(50,"公車 1",[("甲",A,50),("乙",B,150)]),
               (7000,"公車 2",[("甲",A,7000),("丙",C,7200)])]
        prepared=trip.prepare_boarding(rides,None)
        self.assertEqual(trip.plan(A,B,[],[],[],rides,prepared=prepared)["seconds"],150)
        self.assertNotIn(C,prepared[3].off)
        later=trip.plan(A,C,[],[],[],rides,prepared=prepared,require_ride=True,excluded={"公車 1"})
        self.assertEqual(later["seconds"],7200)
        self.assertIn(C,prepared[3].off)

    def test_resident_rows_are_directional_and_do_not_cross_versions(self):
        from backend.trip_walking import preload_matrix, catalog
        from pathlib import Path
        import tempfile,sqlite3
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"matrix.sqlite3"
            db=sqlite3.connect(path)
            db.executescript("""
            CREATE TABLE build_info(key TEXT PRIMARY KEY,value TEXT);
            INSERT INTO build_info VALUES('complete','true'),('costing','pedestrian'),('radius_m','1200');
            CREATE TABLE points(id TEXT PRIMARY KEY,kind TEXT,source_id TEXT,lon REAL,lat REAL);
            INSERT INTO points VALUES ('a','bus','a',121.5,25),('b','bus','b',121.51,25);
            CREATE TABLE walking_times(origin_id TEXT,destination_id TEXT,duration_seconds REAL,
                PRIMARY KEY(origin_id,destination_id));
            INSERT INTO walking_times VALUES ('a','b',50),('b','a',NULL);
            """)
            db.close()
            before=path.read_bytes()
            self.assertTrue(preload_matrix(path))
            def lookup():
                st=path.stat()
                return catalog(path.resolve().as_uri()+"?mode=ro",(st.st_ino,st.st_mtime_ns,st.st_size))[3]
            cache=lookup()
            self.assertEqual(cache.read(None,"a"),{"b":50})
            self.assertEqual(cache.read(None,"b"),{"a":None})
            self.assertEqual(before,path.read_bytes())
            db=sqlite3.connect(path)
            db.execute("UPDATE walking_times SET duration_seconds=71 WHERE origin_id='a'")
            db.execute("CREATE TABLE next_version(id INTEGER)")
            db.commit()
            db.close()
            self.assertTrue(preload_matrix(path))
            self.assertEqual(lookup().read(None,"a"),{"b":71})
            self.assertEqual(cache.read(None,"a"),{"b":50})
            self.assertFalse(preload_matrix(path.parent/"missing.sqlite3"))

    def test_numeric_nodes_keep_boarding_and_alighting_distinct(self):
        rides=[(30,"公車 1",[("甲",A,30),("同名",B,150),("丙",C,900)]),
               (150,"公車 2",[("同名",B,150),("丙",C,300)])]
        with patch.object(trip,"heappush",wraps=trip.heappush) as push:
            route=trip.plan(A,C,[],[],[],rides)
        self.assertTrue(all(isinstance(c.args[1][2],int) for c in push.call_args_list))
        self.assertEqual(route["seconds"],300)
        self.assertEqual([leg.get("via") for leg in route["legs"] if leg["mode"]!="步行"],
                         [[("同名",B,150)],[("丙",C,300)]])
        self.assertEqual(route["legs"][3]["departure"],150)
        self.assertEqual(route["legs"][1]["path"],[A,B])

    def test_binary_departure_lookup_keeps_ties_and_overtaking_trains(self):
        class Indexed(list):
            reads=0
            def __getitem__(self,index):
                self.reads+=1
                return super().__getitem__(index)
        rows=Indexed((i//2,"捷運 R",0,[]) for i in range(8192))
        self.assertEqual(trip.first_departure(rows,3600),7200)
        self.assertLessEqual(rows.reads,14)
        self.assertEqual(trip.first_departure(rows,4096),8192)
        self.assertEqual(trip.first_departure([],20),0)
        trains=[(dep,"捷運 R 往丙",[("甲",A,dep,end),("丙",C,end)])
                for dep,end in [(149,190),(150,420),(150,390),(210,340)]]
        result=trip.plan(A,C,[],[("甲",A),("丙",C)],[],trains)
        self.assertEqual(result["legs"][1]["departure"],210)
        self.assertEqual(result["seconds"],340)

    def test_transfer_index_reused_for_alternatives_and_earlier_arrival(self):
        from unittest.mock import Mock
        w = Mock()
        w.ids = {A:("a",), B:("b",), C:("c",)}
        w.initial = {}
        w.direct = None
        w.finish.side_effect = lambda pt: {"walk_seconds":5,"path":[C,C]} if pt==C else None
        w.transfer.return_value = {"walk_seconds":20,"path":[A,B]}
        w.row.side_effect = lambda ident: {"b":20,"missing":None} if ident=="a" else {}
        rides=[(100,"公車 1",[("乙",B,100),("丙",C,200)]),
               (150,"公車 2",[("乙",B,150),("丙",C,250)])]
        prepared=trip.prepare_boarding(rides,w)
        def run(at,excluded=()):
            return trip.plan(A,C,[],[],[],rides,walking=w,prepared=prepared,excluded=excluded,
                             onboard=[{"point":A,"mode":"公車 3","end":at}])
        self.assertEqual(run(90)["seconds"],255)
        self.assertEqual(run(100,{"公車 1"})["seconds"],255)
        self.assertEqual(sum(c.args==("a",) for c in w.row.call_args_list),1)
        self.assertEqual(run(80)["seconds"],205)

    def test_shared_bike_work_does_not_leak_routing_overrides(self):
        bikes = [("甲",A,1,0),("乙",B,0,1)]
        prepared = trip.prepare_boarding([],None)
        def run(**kwargs):
            return trip.plan(A,C,[],[],bikes,[],prepared=prepared,require_ride=True,**kwargs)
        with patch.object(trip,"metres",wraps=trip.metres) as distance:
            first = run()
            self.assertEqual(run(excluded={"公車 1"}),first)
            self.assertEqual(sum(c.args == (A,B) for c in distance.call_args_list),1)
        self.assertIsNone(run(excluded={"YouBike"}))
        self.assertEqual(run(bike_costs={(A,B):3})["legs"][1]["end"],78)
        self.assertEqual(run(),first)

    def test_three_results_with_direct_metro_need_no_extra_interchange(self):
        from unittest.mock import Mock
        walking = Mock()
        d = (121.60,25.)
        walking.metro_exits = {p:[1] for p in (A,B,C,d)}
        walking.access.side_effect = lambda p: {"walk_seconds":10} if p==A else None
        walking.finish.side_effect = lambda p: {"walk_seconds":10} if p==d else None
        walking.metro_walk.return_value = None
        routes = [{"seconds":600,"legs":[{"mode":"捷運 BL 往丁"}]},
                  {"seconds":800,"legs":[{"mode":"公車 1"}]},
                  {"seconds":1000,"legs":[{"mode":"公車 2"}]}]
        rides = [(180,"捷運 R 往乙",[("甲",A,180,300),("乙",B,300)]),
                 (580,"捷運 G 往丁",[("丙",C,580,850),("丁",d,850)])]
        self.assertEqual(trip._metro_options((A,d,[],[],[],rides),walking,routes),routes)
        walking.metro_walk.assert_not_called()

    def test_only_successful_directed_station_walks_shared_across_queries(self):
        from backend.trip_walking import WalkingSearch, RowCache, Point, ValhallaPedestrianMatrix
        cache = RowCache()
        def query(a,b):
            w = WalkingSearch.__new__(WalkingSearch)
            w.cache, w.router = cache, ValhallaPedestrianMatrix("http://127.0.0.1:8002")
            w.start, w.end, w.live_pairs, w.degraded = A,C,0,False
            w.metro_walks = {}
            w.metro_exits = {p:[Point("mrt:"+n,"mrt",n,*p)] for p,n in [(A,"甲"),(B,"乙")]}
            edge = w.metro_walk(a,b)
            return edge and edge["walk_seconds"]
        with patch.object(ValhallaPedestrianMatrix,"__call__",side_effect=[
                RuntimeError("offline"),[[90]],[[73]],[[25]],[[27]],[[102]]]) as router:
            self.assertIsNone(query(A,B))
            self.assertEqual(query(A,B),90)
            self.assertEqual(query(A,B),90)
            self.assertEqual(router.call_count,2)
            self.assertEqual(query(B,A),73)
            self.assertEqual(query(None,B),25)
            self.assertEqual(query(None,B),27)
            with patch("time.monotonic",return_value=1e15):
                self.assertEqual(query(A,B),102)

    def test_metro_lookup_is_lazy_without_losing_a_faster_train(self):
        from unittest.mock import Mock
        walking = Mock()
        walking.metro_exits = {A:[1], C:[2]}
        walking.access.return_value = walking.finish.return_value = None
        def edge(seconds):
            return {"walk_seconds":seconds,"path":[A,C]}
        walking.metro_walk.return_value = edge(300)
        routes = [{"seconds":t,"legs":[{"mode":"公車 "+str(t)}]} for t in (700,800,900)]
        def query(dep):
            rides = [(dep,"捷運 R 往丙",[("甲",A,dep,dep+50),("丙",C,dep+50)])]
            return trip._metro_options((A,C,[],[("甲",A),("丙",C)],[],rides),walking,routes)
        self.assertEqual(query(1000),routes)
        walking.metro_walk.assert_not_called()
        self.assertEqual([r["seconds"] for r in query(450)],[700,800,800])
        self.assertEqual(walking.metro_walk.call_count,2)

    def test_bike_cost_lower_bound_keeps_corrected_pairs(self):
        far = (121.63,25.)
        bikes = [("起",A,1,0),("遠",far,0,1),("近",B,0,1)]
        with patch.object(trip,"metres",wraps=trip.metres) as distance:
            result = trip.plan(A,B,[],[],bikes,[])
        self.assertNotIn((A,far),[c.args for c in distance.call_args_list])
        self.assertEqual(result["legs"][1]["name"],"近")
        corrected = trip.plan(A,far,[],[],bikes,[],bike_costs={(A,far):51})
        self.assertEqual(corrected["seconds"],126)
        self.assertEqual(corrected["legs"][1]["name"],"遠")

    def test_reuse_fastest_when_it_already_avoids_bikes(self):
        rides = [(i, "公車 "+str(i), [("甲",A,i),("乙",C,i+300)]) for i in (10,20,30)]
        with patch.object(trip, "plan", wraps=trip.plan) as search:
            result = trip.choices(A,C,[],[],[("甲",A,1,0),("乙",C,0,1)],rides)
        self.assertEqual([r["seconds"] for r in result],[310,320,330])
        self.assertEqual(search.call_count,3)
        slow = [(6000,"公車 末班",[("甲",A,6000),("乙",C,7000)])]
        self.assertEqual(len(trip.choices(A,C,[],[],[],slow)),2)
