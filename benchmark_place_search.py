"""在本機透過 FastAPI TestClient 量測地點查詢，不包含瀏覽器輸入等待時間。"""
import argparse
import hashlib
import json
import math
import sqlite3
from contextlib import closing
from statistics import median
from time import perf_counter

from fastapi.testclient import TestClient

from backend.main import create_app
from backend.place_search import normalize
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


def bulk_queries(db):
    # 固定抽樣另一批名稱與門牌。資料選取時間不列入 API 延遲。
    queries = list(QUERIES)
    seen = {normalize(q) for q in queries}
    for sql in (
        "SELECT name FROM places WHERE name_key>'' AND id%127=0 ORDER BY name_key,id",
        "SELECT address FROM places WHERE kind='address' AND id%31117=0 ORDER BY id",
    ):
        count = 0
        for value, in db.execute(sql):
            key = normalize(value)
            if key not in seen and 3 <= len(key) <= 50 and len(value) <= 100:
                queries.append(value)
                seen.add(key)
                count += 1
                if count == 52:
                    break
        if count < 52:
            raise ValueError("實庫樣本不足")
    return queries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bulk", action="store_true", help="128 組查詢各跑 8 次")
    bulk = parser.parse_args().bulk
    with closing(sqlite3.connect(DB.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        print("places", db.execute("SELECT count(*) FROM places").fetchone()[0],flush=True)
        queries = bulk_queries(db) if bulk else QUERIES
    with TestClient(create_app(offline=True, places_path=DB)) as client:
        first, repeats = [], []
        answers = {}
        for turn in range(8 if bulk else 4):
            for q in queries:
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
                    if not bulk:
                        print(q,round(elapsed,2),flush=True)
                else:
                    repeats.append(elapsed)
        report("first", first)
        report("repeated", repeats)
        print("results",hashlib.sha256(json.dumps(answers,sort_keys=True).encode()).hexdigest())


if __name__ == "__main__":
    main()
