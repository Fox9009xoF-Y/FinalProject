"""僅需 Python 標準庫。預設驗證並還原，--pack 建立分卷。"""
import argparse
from contextlib import closing
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import zlib

DB = Path("data/places.sqlite3")
ARCHIVE = Path("data/places-archive")


def pack(source, directory, size=40*1024*1024):
    if size <= 0:
        raise ValueError("分卷大小必須為正數")
    directory.mkdir(parents=True,exist_ok=True)
    hashes = []
    total = hashlib.sha256()
    compressor = zlib.compressobj(6)
    buf = bytearray()
    with source.open("rb") as f:
        while True:
            chunk = f.read(1024*1024)
            total.update(chunk)
            buf.extend(compressor.compress(chunk) if chunk else compressor.flush())
            while len(buf) >= size or (buf and not chunk):
                data = bytes(buf[:size])
                del buf[:size]
                (directory/f"{len(hashes):04d}.part").write_bytes(data)
                hashes.append(hashlib.sha256(data).hexdigest())
            if not chunk:
                break
    manifest = dict(sha256=total.hexdigest(), parts=hashes)
    (directory/"manifest.json").write_text(json.dumps(manifest,indent=2)+"\n",encoding="utf8")


def apply_doors(directory, path, doors):
    data = (directory/"doors.json.gz").read_bytes()
    if hashlib.sha256(data).hexdigest() != doors["sha256"]:
        raise ValueError("門牌補充檔校驗失敗")
    rows = json.loads(gzip.decompress(data))
    if len(rows) != doors["count"]:
        raise ValueError("門牌筆數不符")
    with closing(sqlite3.connect(path)) as db:
        with db:
            db.executemany("""INSERT INTO places(kind,source_id,name,address,street,city,lon,lat)
                            VALUES ('address',?,'',?,?,?,?,?)""", rows)
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("補入後資料庫檢查失敗")


def upgrade(directory, dest):
    info = json.loads((directory/"manifest.json").read_text(encoding="utf8"))
    if "doors" not in info:
        raise ValueError("此分卷未提供門牌補充檔")
    with TemporaryDirectory(dir=dest.parent) as tmp:
        path = Path(tmp)/"upgrade.db"
        shutil.copyfile(dest, path)
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != info["sha256"]:
                raise ValueError("僅允許升級原始地點庫，請檢查版本或是否已補入")
        apply_doors(directory, path, info["doors"])
        path.replace(dest)


def restore(directory, dest):
    info = json.loads((directory/"manifest.json").read_text(encoding="utf8"))
    decoder = zlib.decompressobj()
    digest = hashlib.sha256()
    with TemporaryDirectory(dir=dest.parent) as tmp:
        path = Path(tmp)/"verified.db"
        with path.open("wb") as out:
            for i, expected in enumerate(info["parts"]):
                data = (directory/f"{i:04d}.part").read_bytes()
                if hashlib.sha256(data).hexdigest() != expected:
                    raise ValueError(f"分卷 {i} 損毀")
                for p in range(0,len(data),65536):
                    chunk = decoder.decompress(data[p:p+65536])
                    digest.update(chunk)
                    out.write(chunk)
        if not decoder.eof or decoder.unused_data or digest.hexdigest()!=info["sha256"]:
            raise ValueError("還原校驗失敗")
        if "doors" in info:
            apply_doors(directory, path, info["doors"])
        path.replace(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--pack",action="store_true")
    mode.add_argument("--upgrade",action="store_true",help="將原版地點庫升級為含政府門牌的版本")
    args = parser.parse_args()
    if args.pack:
        pack(DB,ARCHIVE)
    elif args.upgrade:
        upgrade(ARCHIVE,DB)
    elif DB.exists():
        parser.error("已有 data/places.sqlite3，請先備份並移開")
    else:
        restore(ARCHIVE,DB)
    print(ARCHIVE if args.pack else DB)
