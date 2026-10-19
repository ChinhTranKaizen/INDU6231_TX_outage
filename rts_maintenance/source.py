"""Fetch exact upstream bytes; refuse changed or incomplete downloads."""
import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .io import digest


def fetch(raw_dir, lock_path="configs/source_lock.json"):
    lock = json.loads(Path(lock_path).read_text())
    root = Path(raw_dir)

    def one(record):
        path = root / record["path"]
        if path.exists() and digest(path) == record["sha256"]:
            return record["path"]
        url = f"https://raw.githubusercontent.com/GridMod/RTS-GMLC/{lock['revision']}/{record['path']}"
        request = urllib.request.Request(url, headers={"User-Agent": "rts-maintenance-scheduling/0.1"})
        data = urllib.request.urlopen(request, timeout=60).read()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".part")
        temp.write_bytes(data)
        if digest(temp) != record["sha256"]:
            temp.unlink()
            raise ValueError(f"Source checksum mismatch: {record['path']}")
        temp.replace(path)
        return record["path"]

    with ThreadPoolExecutor(max_workers=6) as pool:
        paths = list(pool.map(one, lock["files"]))
    return {"revision": lock["revision"], "verified_files": len(paths)}


def verify(raw_dir, lock_path="configs/source_lock.json"):
    lock = json.loads(Path(lock_path).read_text())
    for record in lock["files"]:
        path = Path(raw_dir) / record["path"]
        if not path.is_file() or digest(path) != record["sha256"]:
            raise ValueError(f"Missing or modified source: {record['path']}; run fetch")
    return lock
