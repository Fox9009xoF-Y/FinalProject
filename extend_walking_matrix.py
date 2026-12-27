"""在獨立副本擴充已完成的 1200 公尺有向步行矩陣。"""
import argparse
import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from backend.walking_matrix import (
    BOUNDS, Point, ValhallaPedestrianMatrix, chunks, input_signature,
    load_all_points, sparse_batches, validate_durations,
)
from places_archive import restore

DATA = Path("data")
ACTIVE = DATA / "walking_times_1200m.sqlite3"
OUTPUT = DATA / "walking_extended.sqlite3"
ARCHIVE = DATA / "walking-archive"
RADIUS = 1200.0


def signature(points, size):
    return f"sparse-v1:{RADIUS}:" + input_signature(points, size)


def extend(source, output, candidates, router, workers=1):
    source, output = Path(source).resolve(), Path(output).resolve()
    if source == output:
        raise ValueError("來源與增量副本必須不同")
    with closing(sqlite3.connect(source.as_uri()+"?mode=ro", uri=True)) as src:
        meta = dict(src.execute("SELECT * FROM build_info"))
        old = [Point(*row) for row in src.execute(
            "SELECT id,kind,source_id,lon,lat FROM points ORDER BY point_index")]
        size = int(meta["batch_size"])
        if (meta.get("complete") != "true" or meta.get("costing") != "pedestrian"
                or meta.get("pedestrian_type") != "foot" or float(meta["radius_m"]) != RADIUS
                or meta["input_signature"] != signature(old,size)):
            raise ValueError("原矩陣未完成、設定或站點簽章不符")
        incoming = {p.id:p for p in candidates}
        if len(incoming) != len(candidates) or any(incoming.get(p.id) != p for p in old):
            raise ValueError("站點重複、遺失或既有座標不同")
        existing = {p.id for p in old}
        added = [p for p in candidates if p.id not in existing]
        points = old + added
        sig = signature(points,size)
        with source.open("rb") as stream:
            base = hashlib.file_digest(stream,"sha256").hexdigest()
        resume = output.exists()
        with closing(sqlite3.connect(output)) as db:
            if resume:
                info = dict(db.execute("SELECT * FROM build_info"))
                if (info.get("extension_base") != base or info.get("input_signature") != sig
                        or info.get("complete") != "false"):
                    raise ValueError("副本已完成或來源不同，請另選輸出路徑")
            else:
                src.backup(db)
                with db:
                    db.executemany("INSERT INTO points VALUES(?,?,?,?,?,?)", (
                        (p.id,p.kind,p.source_id,p.lon,p.lat,i) for i,p in enumerate(added,len(old))))
                    db.executemany("INSERT OR REPLACE INTO build_info VALUES(?,?)", [
                        ("complete","false"), ("extension_base",base), ("input_signature",sig),
                        ("bounds",",".join(map(str,BOUNDS)))])
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA cache_size=-131072")
            fill(db,points,size,router,workers)


def fill(db, points, size, router, workers):
    tasks, completed = [], []
    total = 0
    for index, ([origin], groups) in enumerate(sparse_batches(points,RADIUS,size)):
        have = {r[0] for r in db.execute(
            "SELECT destination_id FROM walking_times WHERE origin_id=?", (origin.id,))}
        missing = []
        for block, targets in enumerate(groups):
            completed.append((index,block))
            total += len(targets)
            for p in targets:
                if p.id in have:
                    have.remove(p.id)
                else:
                    missing.append(p)
        if have:
            raise ValueError(f"{origin.id} 存在不符合半徑的既有配對")
        tasks.extend((origin,batch) for batch in chunks(missing,size))

    def query(task):
        start, ends = task
        data = router([start],ends)
        values = validate_durations({"sources_to_targets":{"durations":data}},1,len(ends))[0]
        return [(start.id,p.id,v) for p,v in zip(ends,values)]

    print("points",len(points),"pairs",total,"missing",sum(len(b) for _,b in tasks),
          "requests",len(tasks),flush=True)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, batch in enumerate(chunks(tasks,100)):
            with db:
                for rows in pool.map(query,batch):
                    db.executemany("INSERT INTO walking_times VALUES(?,?,?)",rows)
            if i%5 == 0 or (i+1)*100 >= len(tasks):
                print(min((i+1)*100,len(tasks)), "/",len(tasks),flush=True)
    if (db.execute("SELECT count(*) FROM walking_times").fetchone()[0] != total
            or db.execute("PRAGMA foreign_key_check").fetchone()
            or db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]):
        raise RuntimeError("矩陣驗證失敗")
    with db:
        # 新站使同一來源的目的地分組改變，依最終點序重建批次進度。
        db.execute("DELETE FROM completed_batches")
        db.executemany("INSERT INTO completed_batches VALUES(?,?)",completed)
        db.execute("UPDATE build_info SET value='true' WHERE key='complete'")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--restore",action="store_true",help="從分卷還原至輸出路徑，預設使用網站矩陣位置")
    parser.add_argument("--source",type=Path,default=ACTIVE)
    parser.add_argument("--output",type=Path)
    parser.add_argument("--workers",type=int,choices=range(1,5),default=2)
    args = parser.parse_args()
    if args.restore:
        target = args.output or ACTIVE
        if target.exists():
            parser.error("目標已存在，請用 --output 指定新路徑")
        restore(ARCHIVE,target)
        print(target)
    else:
        candidates = load_all_points(DATA/"bus-stations.csv",DATA/"matrix-bike.csv",DATA/"mrt_exits.csv")
        extend(args.source,args.output or OUTPUT,candidates,ValhallaPedestrianMatrix(),args.workers)