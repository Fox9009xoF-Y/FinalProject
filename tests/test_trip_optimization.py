import unittest
from unittest.mock import patch
from backend import trip

A, B, C = (121.5,25.), (121.52,25.), (121.55,25.)


class OptimizationTests(unittest.TestCase):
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
