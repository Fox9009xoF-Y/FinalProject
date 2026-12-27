"""僅需 Python 標準庫。預設驗證並還原，--pack 建立分卷。"""
import argparse
import hashlib
import json
from pathlib import Path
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
        path.replace(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack",action="store_true")
    args = parser.parse_args()
    if args.pack:
        pack(DB,ARCHIVE)
    elif DB.exists():
        parser.error("已有 data/places.sqlite3，請先備份並移開")
    else:
        restore(ARCHIVE,DB)
    print(ARCHIVE if args.pack else DB)