#!/usr/bin/env python3
"""Size up the downloads folder for the launchpad (status.py runs this).

    scan.py [--as-user UID:GID] [--skip FOLDER] FOLDER

Prints JSON: bytes on disk, files, folders and the newest files. Only reads,
and follows no symlinks. --skip leaves the folder of unfinished downloads out
of the newest files; its size counts. --as-user becomes that user first, so
that the launchpad, which runs as root, never looks through a folder the apps
can change with more rights than they have.
"""
from __future__ import annotations

import argparse
import heapq
import json
import os

NEWEST = 8
UNFINISHED = (".!qB", ".parts")


def scan(root: str, skip: str = "") -> dict:
    size = files = folders = 0
    newest: list[tuple[float, str, int]] = []
    linked: set[tuple[int, int]] = set()        # hard links share their bytes
    todo = [(root, False)]
    while todo:
        folder, unfinished = todo.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:                         # gone since, or not ours to read
            continue
        for entry in entries:
            try:
                st = entry.stat(follow_symlinks=False)
                if entry.is_dir(follow_symlinks=False):
                    if entry.path != skip:
                        folders += 1
                    todo.append((entry.path, unfinished or entry.path == skip))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            files += 1
            if st.st_nlink == 1 or (st.st_dev, st.st_ino) not in linked:
                size += st.st_blocks * 512
            if st.st_nlink > 1:
                linked.add((st.st_dev, st.st_ino))
            if unfinished or entry.name.startswith(".") or entry.name.endswith(UNFINISHED):
                continue
            item = (st.st_mtime, os.path.relpath(entry.path, root), st.st_size)
            if len(newest) < NEWEST:
                heapq.heappush(newest, item)
            else:
                heapq.heappushpop(newest, item)
    return {"size": size, "files": files, "folders": folders,
            "newest": [{"path": path, "size": length, "time": int(time)}
                       for time, path, length in sorted(newest, reverse=True)]}


def main() -> None:
    ap = argparse.ArgumentParser(description="Size up the downloads folder.")
    ap.add_argument("--as-user", default="")
    ap.add_argument("--skip", default="")
    ap.add_argument("folder")
    args = ap.parse_args()
    if args.as_user:
        uid, gid = map(int, args.as_user.split(":"))
        os.setgroups([gid])
        os.setgid(gid)
        os.setuid(uid)
    os.nice(10)
    root = os.path.abspath(args.folder)
    print(json.dumps(scan(root, os.path.abspath(args.skip) if args.skip else "")))


if __name__ == "__main__":
    main()
