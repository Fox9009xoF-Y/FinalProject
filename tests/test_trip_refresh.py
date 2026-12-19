import unittest
from datetime import datetime
from types import SimpleNamespace

from backend.fetcher import TAIPEI
from backend.trip import plan
from backend.mrt_openfun import Arrival

A, B, C, D = [(121.5 + i*.012, 25.) for i in range(4)]
NOW = datetime(2026, 12, 19, 12, tzinfo=TAIPEI)
MODE = "公車 1"


def segment(a,b,name,at,stop,number=0):
    return dict(board=a,point=b,path=[a,b],name=name,mode=MODE,depart=at,end=stop,
                ride_id=number,route_id="52",city="taipei",direction="0")


def line(mode, a, b, depart, end):
    return depart,mode,[("起",a,depart),("終",b,end)]


class Traffic(unittest.TestCase):
    def setUp(self):
        self.legs=[segment(A,B,"乙",0,600),segment(B,C,"丙",600,900),segment(C,D,"丁",900,1200)]

    def test_normal_congested_and_still_best(self):
        from backend.trip_refresh import compare
        for costs,express,expected in [([600,900,1200],1500,None),
                ([600,1800,2400],1500,1500),([600,1800,2400],2600,None)]:
            rides=[line("公車 快",B,D,700,express)]
            result=compare(self.legs,costs,D,([("起",B)],[],[],rides),None)
            self.assertEqual(result["original"]["seconds"],costs[-1])
            self.assertEqual((result["alternative"] or {}).get("seconds"),expected)
            if expected:
                self.assertEqual(result["saving"],900)
                self.assertEqual(result["alight"],1)

    def test_multiple_stops_no_wait_to_continue(self):
        from backend.trip_refresh import compare
        rides=[line("公車 慢",B,D,610,1100),line("公車 快",C,D,901,950),
               line("公車 已錯過",C,D,899,910)]
        r=compare(self.legs,[600,900,1200],D,([],[],[],rides),None)
        self.assertEqual(r["alight"],2)
        self.assertEqual(r["alternative"]["seconds"],950)
        self.assertEqual(r["alternative"]["legs"][0]["end"],600)
        self.assertEqual(r["alternative"]["legs"][1]["end"],900)

    def test_missed_bus_and_metro(self):
        from backend.trip_refresh import compare
        for mode,extra in [("公車 2",0),("捷運 O 往丁",150)]:
            tail=dict(segment(B,D,"丁",610,700,1),mode=mode)
            def service(t):
                return t,mode,[("乙",B,t,t+120),("丁",D,t+120)]
            inputs=([],[],[],[service(700+extra),service(1100+extra)])
            r=compare([self.legs[0],tail],[800],D,inputs,None)
            self.assertEqual(r["original"]["seconds"],1220+extra)
            self.assertTrue(r["missed"])
            self.assertEqual(r["original"]["legs"][-1]["departure"],1100+extra)

    def test_no_fabricated_next_departure_or_bike_stock(self):
        from backend.trip_refresh import compare, Uncertain
        for mode in ["公車 8","YouBike"]:
            with self.assertRaises(Uncertain):
                compare([self.legs[0],dict(self.legs[1],mode=mode,ride_id=2)], [600],C,([],[],[],[]),None)

    def test_live_train_delay_and_schedule_fallback(self):
        from backend.trip_refresh import train_times, compare
        legs=[dict(l,mode="捷運 O 往丁") for l in self.legs]
        stops=[("甲",A,0,100),("乙",B,105,205),("丙",C,210,310),("丁",D,310)]
        records=[Arrival("017","乙","丁","",210,NOW,"O"), Arrival("017","丙","丁","",430,NOW,"O")]
        arrivals,estimated=train_times(legs,"017",NOW,records,[(0,"捷運 O 往丁",stops)],.4)
        self.assertEqual(arrivals,[210,430,535])
        self.assertTrue(estimated)
        r=compare(legs,arrivals,D,([],[],[],[line("公車 快",B,D,220,400)]),None)
        self.assertEqual(r["saving"],135)

    def test_gps_and_corridor_delay_not_counted_twice(self):
        from backend.trip_refresh import bus_times
        corridor={"properties":{"route_names":["1"],"buffer_m":50,"avg_speed":3.6,
                    "sample_count":3,"congested":True},"geometry":{"coordinates":[B,C]}}
        times=bus_times(self.legs,[180,1300,1510],[corridor],None)
        self.assertEqual(times[0],180)
        self.assertGreaterEqual(times[1],1380)
        self.assertLess(times[1],1500)
        self.assertLess(times[2],1750)

    def test_off_route_or_stale_vehicle_rejected(self):
        from backend.trip_refresh import bus_position, Uncertain
        for point,seconds in [(C,0),(A,120)]:
            from datetime import timedelta
            v=dict(id="taipei:X",geometry=dict(coordinates=point),properties=dict(
                located_at=(NOW-timedelta(seconds=seconds)).isoformat(),direction="0",route_id="52"))
            with self.assertRaises(Uncertain):
                bus_position(self.legs[0],"taipei:X",[v],NOW)

    def test_current_ride_not_reboarded_and_same_stop_access(self):
        from backend.trip_refresh import compare
        stops=[("乙",B,0,600,"taipei","0","52"),("丙",C,80,680,"taipei","0","52"),
               ("丁",D,160,760,"taipei","0","52")]
        r=compare(self.legs,[600,1800,2400],D,([],[],[],[(None,MODE,stops)]),None)
        self.assertIsNone(r["alternative"])

    def test_train_boarding_after_station_recalculation(self):
        from backend.trip_refresh import train_times
        stops=[("甲",A,0,100),("乙",B,105,205),("丙",C,210,310),("丁",D,310)]
        legs=[dict(l,mode="捷運 O 往丁") for l in self.legs]
        legs[0]["board"]=(121.501,25.)
        times,estimated=train_times(legs,"017",NOW,[],[(0,"捷運 O 往丁",stops)],.5)
        self.assertEqual(times,[50,155,260])
        self.assertTrue(estimated)

    def test_live_verifier_builds_six_stop_request(self):
        import runpy
        from unittest.mock import patch
        from pathlib import Path
        m=runpy.run_path(str(Path(__file__).with_name("live_trip_check.py")))
        pts=[(121.5+i*.002,25.) for i in range(7)]
        stops=[(str(i),p,i*50,50*i,"taipei","0","52") for i,p in enumerate(pts)]
        snapshot={"bus_vehicles":{"features":[dict(id="taipei:Z",geometry=dict(coordinates=(121.501,25.)),
                  properties=dict(route_name="1",route_id="52",direction="0"))]}}
        geometry={"features":[{"properties":{"City":"台北市","RouteName":"1","Direction":"0"},
                    "geometry":{"type":"LineString","coordinates":pts}}]}
        with patch.dict(m["sample"].__globals__,{"geometry":lambda:geometry,
                "services":lambda *args:([],[],[],[(None,"公車 1",stops)])}):
            request=m["sample"](snapshot)
        self.assertEqual(len(request.legs),6)
        self.assertEqual(request.destination,pts[-1])
