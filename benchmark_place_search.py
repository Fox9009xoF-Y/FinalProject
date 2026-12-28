"""在本機透過 FastAPI TestClient 量測地點查詢，不包含瀏覽器輸入等待時間。"""
import hashlib
import json
import math
import sqlite3
from contextlib import closing
from statistics import median
from time import perf_counter

from fastapi.testclient import TestClient

from backend.main import create_app
from places_archive import DB

QUERIES = ("台北車站", "淡水", "信義區星巴克", "麥當勞", "台北101", "7-Eleven",
           "星巴克許昌", "市府路45號", "台大", "北車", "信义区市府路４５", "台北車戰",
           "星巴克", "台北", "板橋區麥當勞", "忠孝東路", "全家", "台",
           "捷運淡水站", "新北市淡水區三空泉16之11號", "Taipei Fine Arts Museum",
           "淡水魚人碼頭", "Apple 台北 101", "松山區三民路113巷8號")


def report(label, times):
    values = sorted(times)
    print(label, "n", len(values), "median", round(median(values),2),
          "p95", round(values[math.ceil(.95*len(values))-1],2),
          "max", round(values[-1],2), "ms", flush=True)


def main():
    with closing(sqlite3.connect(DB.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        print("places", db.execute("SELECT count(*) FROM places").fetchone()[0],flush=True)
    with TestClient(create_app(offline=True, places_path=DB)) as client:
        first, repeats = [], []
        answers = {}
        for turn in range(4):
            for q in QUERIES:
                start = perf_counter()
                response = client.get("/api/places/search", params=dict(q=q,lon=121.517,lat=25.047,limit=8))
                elapsed = (perf_counter()-start)*1000
                response.raise_for_status()
                data = response.json()
                if not data["results"] or (turn and data != answers[q]):
                    raise AssertionError(q)
                if not turn:
                    answers[q] = data
                    first.append(elapsed)
                    print(q,round(elapsed,2),flush=True)
                else:
                    repeats.append(elapsed)
        report("first", first)
        report("repeated", repeats)
        print("results",hashlib.sha256(json.dumps(answers,sort_keys=True).encode()).hexdigest())


if __name__ == "__main__":
    main()
