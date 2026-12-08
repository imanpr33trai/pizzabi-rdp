#!/usr/bin/env python3
"""Stand-in writer used only by the synthetic quiesce canary."""
from __future__ import annotations

import argparse
import sqlite3
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--text-file", type=Path)
parser.add_argument("--database", type=Path)
parser.add_argument("--iterations", type=int, default=1200)
args = parser.parse_args()
connection = None
if args.database:
    connection = sqlite3.connect(args.database)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA wal_autocheckpoint=0")
handle = args.text_file.open("a", encoding="utf-8") if args.text_file else None
try:
    for index in range(args.iterations):
        if connection:
            connection.execute(
                "INSERT OR REPLACE INTO sessions(id, payload) VALUES(?, ?)",
                (f"writer-{index % 4}", f"synthetic-write-{index}"),
            )
            connection.commit()
        if handle:
            handle.write(f"synthetic-write-{index}\n")
            handle.flush()
        time.sleep(0.1)
finally:
    if handle:
        handle.close()
    if connection:
        connection.close()
