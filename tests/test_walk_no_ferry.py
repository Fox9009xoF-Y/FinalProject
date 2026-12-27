import io
import json
import unittest
from unittest.mock import patch
from backend.trip_shapes import _route_data, road
from backend.walking_matrix import Point, ValhallaPedestrianMatrix
from mrt_module import ValhallaWalkingRouter

A = (121.445502,25.168266)
B = (121.4186124,25.1820049)


def response(payload):
    return io.BytesIO(json.dumps(payload).encode())


def trip(ferry):
    summary = {"length":3.35,"time":2532,"has_ferry":ferry}
    return {"trip":{"units":"kilometers","summary":summary,
                    "legs":[{"summary":summary,"shape":{"coordinates":[A,B]}}]}}


class WalkNoFerry(unittest.TestCase):
    def setUp(self):
        _route_data.cache_clear()
        self.addCleanup(_route_data.cache_clear)

    def check_request(self, mock, fields, mode="foot"):
        payload = json.loads(mock.call_args.args[0].data)
        cost = payload["costing_options"]["pedestrian"]
        self.assertEqual(cost["type"],mode)
        self.assertTrue(cost["exclude_ferries"])
        self.assertEqual(cost["use_ferry"],0)
        for field in fields:
            for p in payload[field]:
                self.assertTrue(p["search_filter"]["exclude_ferry"])

    def test_shape(self):
        with patch("backend.trip_shapes.urlopen",return_value=response(trip(False))) as mock:
            self.assertTrue(road("步行",A,B))
            self.check_request(mock,["locations"])

    def test_matrix_both_directions(self):
        a,b=Point("a","bus","a",*A),Point("b","bus","b",*B)
        data={"sources_to_targets":{"durations":[[0,2532],[2650,0]]}}
        with patch("backend.walking_matrix.LOCAL_HTTP.open",return_value=response(data)) as mock:
            self.assertEqual(ValhallaPedestrianMatrix()([a,b],[a,b]),[[0,2532],[2650,0]])
            self.check_request(mock,["sources","targets"])

    def test_reject_water_shape(self):
        for field in ("summary","leg","maneuver"):
            data=trip(False)
            leg=data["trip"]["legs"][0]
            if field=="maneuver":
                leg["maneuvers"]=[{"type":28}]
            elif field=="summary":
                data["trip"]["summary"]={"has_ferry":True}
            else:
                leg["summary"]={"has_ferry":True}
            with patch("backend.trip_shapes.urlopen",return_value=response(data)):
                self.assertEqual(road("步行",A,B),[])

    def test_exit(self):
        for accessible in (True,False):
            with patch("mrt_module.LOCAL_HTTP.open",return_value=response(trip(False))) as mock:
                self.assertIsNotNone(ValhallaWalkingRouter()(A,B,accessible_only=accessible))
                self.check_request(mock,["locations"],"wheelchair" if accessible else "foot")
        with patch("mrt_module.LOCAL_HTTP.open",return_value=response(trip(True))):
            self.assertIsNone(ValhallaWalkingRouter()(A,B))
