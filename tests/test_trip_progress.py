import json
import unittest
from threading import Event
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend import trip
from backend.main import create_app

A, C = (121.5,25), (121.55,25)
rides = [(n, "公車 "+str(n), [("甲", A, n), ("乙", C, n+100)]) for n in (40,60,80)]
params = dict(lon=A[0],lat=A[1],to_lon=C[0],to_lat=C[1])


class Progress(unittest.TestCase):
    def test_first_precedes_alternatives_and_reuses_work(self):
        args = (A,C,[],[],[],rides)
        progress = []
        with patch.object(trip, "plan", wraps=trip.plan) as plan:
            expected = trip.choices(*args)
            calls = plan.call_count
            plan.reset_mock()
            actual = trip.choices(*args, progress=lambda rows: progress.append(
                (plan.call_count, [r["seconds"] for r in rows])))
            self.assertEqual(plan.call_count, calls)
        self.assertEqual(actual,expected)
        self.assertEqual(progress[0],(1,[140]))
        self.assertIn([140,160],[times for _, times in progress])

    def test_cancellation_stops_exploration(self):
        stop = Event()
        with patch.object(trip, "plan", wraps=trip.plan) as plan:
            with self.assertRaises(InterruptedError):
                trip.choices(A,C,[],[],[],rides,progress=lambda rows:stop.set(),cancelled=stop.is_set)
            self.assertEqual(plan.call_count,1)

    def test_sse_poll_and_cancel_share_job(self):
        entered, release = Event(), Event()
        def compute(*args,progress,cancelled,**kwargs):
            rows = [dict(seconds=500,legs=[trip.leg("步行","目的地",[A,C],500)])]
            progress(rows)
            entered.set()
            release.wait(5)
            return rows
        with TestClient(create_app(offline=True)) as client, patch("backend.main.services",return_value=([],[],[],[])), \
                patch("backend.main.WalkingSearch",side_effect=OSError("no db")), \
                patch("backend.main.choices",side_effect=compute) as calls, \
                patch("backend.main.render_routes",side_effect=lambda rows,*_:rows) as draw:
            try:
                result = client.post("/api/trip",params=params)
                self.assertEqual(result.status_code,200)
                url="/api/trip/jobs/"+result.json()["id"]
                self.assertTrue(entered.wait(3))
                first=client.get(url).json()
                self.assertFalse(first["done"])
                self.assertEqual(first["options"][0]["seconds"],500)
                release.set()
                stream=client.get(url+"/events")
                self.assertIn("text/event-stream",stream.headers["content-type"])
                final=json.loads([l[5:] for l in stream.text.splitlines() if l.startswith("data:")][-1])
                self.assertTrue(final["done"])
                self.assertEqual(final["options"],first["options"])
                self.assertEqual(calls.call_count,1)
                self.assertEqual(draw.call_count,1)
                self.assertEqual(client.delete(url).status_code,204)
                self.assertEqual(client.get(url).status_code,404)
            finally:
                release.set()
