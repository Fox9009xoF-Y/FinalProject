import unittest
from backend import trip

A, B, C = (121.445502,25.168266), (121.459713,25.136949), (121.54,24.96)
R = "捷運 R 往廣慈/奉天宮"
metro = [("淡水",A),("竹圍",B),("新店",C)]

def train(t):
    return t,R,[("淡水",A,t,t+330),("竹圍",B,t+350,t+2000),("新店",C,t+2000)]

def option(seconds, bike=False):
    legs = [trip.leg("YouBike","竹圍", [A,B], 300)] if bike else []
    legs.append(dict(trip.leg(R,"新店",[B if bike else A,C],seconds),departure=600))
    return dict(seconds=seconds, legs=legs)

class StationChoice(unittest.TestCase):
    def test_long_metro_branch_uses_same_exit_rule(self):
        from unittest.mock import Mock
        gate = (121.445502,25.168676)
        w = Mock()
        w.metro_exits = {A:[1],C:[2]}
        w.access.return_value = dict(path=[gate,gate],walk_seconds=0)
        w.finish.return_value = dict(path=[C,C],walk_seconds=0)
        inputs = (gate,C,[],metro,[],[train(149),train(569)])
        routes = trip._metro_options(inputs,w,[],A)
        self.assertEqual(routes[0]["legs"][1]["departure"],149)

    def test_exit_1_outside_station_center(self):
        from types import SimpleNamespace
        center = (121.4456218,25.16787632333333)
        exits = {center:[SimpleNamespace(lon=A[0],lat=A[1])]}
        self.assertEqual(trip.origin_station(A,[("淡水",center)],exits),center)
        self.assertIsNone(trip.origin_station((A[0],A[1]+.0002),[("淡水",center)],exits))

    def test_entry_and_departures(self):
        rides=[train(30),train(149),train(569)]
        route=trip.choices(A,C,[],metro,[],rides)[0]
        self.assertEqual(route["legs"][0]["end"],60)
        self.assertEqual(route["legs"][1]["departure"],149)
        self.assertEqual(route["station_board"],dict(name="淡水", departures=[30,149,569]))
        self.assertEqual(route["boarding_station"],"淡水")
        far=trip.choices((A[0]+.001,A[1]),C,[],metro,[],rides)[0]
        self.assertEqual(far["legs"][1]["departure"],569)
        self.assertNotIn("station_board",far)

    def test_prefer_station_only_for_same_line(self):
        direct=option(2000)
        for seconds,expected in [(1701,direct),(1700,None)]:
            bike=option(seconds,True)
            self.assertIs(trip.station_rank([bike,direct],A)[0],expected or bike)
        other=option(1800,True)
        other["legs"][-1]["mode"]="捷運 G 往新店"
        self.assertIs(trip.station_rank([other,direct],A)[0],other)

    def test_add_station_candidate_when_missing(self):
        rides=[train(200)]
        data=(A,C,[],metro,[],rides)
        routes=trip.station_options(data,None,trip.prepare_boarding(rides,None),[option(2050,True)],A)
        self.assertEqual(routes[0]["seconds"],2200)
        self.assertEqual(routes[0]["legs"][1]["path"][0],A)

    def test_bike_road_retimes_train_and_reuses_cost(self):
        rides=[train(200),train(600)]
        prepared=trip.prepare_boarding(rides,None)
        route=option(2200,True)
        route["legs"].insert(1,dict(mode="步行",name="竹圍",walk_seconds=0,end=450,path=[B,B]))
        calls=[]
        def road(a,b):
            calls.append((a,b))
            return 500.1
        rows=trip.check_bikes([route,route],prepared[0],road)
        self.assertEqual(calls,[(A,B)])
        self.assertEqual(rows[0]["legs"][0]["end"],576)
        self.assertEqual(rows[0]["legs"][-1]["departure"],950)
        self.assertEqual(rows[0]["seconds"],2600)
        self.assertEqual(route["legs"][0]["end"],300)
        self.assertTrue(trip.check_bikes([route],prepared[0],lambda *_:None)[0]["bike_estimated"])
