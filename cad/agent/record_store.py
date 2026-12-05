# 提供工程任务与能力库共用的 SQLite JSON 记录存取及事务管理。
"""SQLite JSON records shared by review work and the capability library.

Schema, default database path, transaction behavior and record keys are unchanged.
"""
from pathlib import Path
from contextlib import contextmanager
from threading import RLock
import json
import sqlite3
import time

from cad.geometry_transport import encode
from settings_store import ROOT

DB_PATH=ROOT/"data"/"harness"/"review.sqlite3"

class Store:
    def __init__(self,path=None):
        self.path=Path(path or DB_PATH)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self.lock=RLock()
        with self.connection() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("""CREATE TABLE IF NOT EXISTS records(
                category TEXT NOT NULL, owner TEXT NOT NULL, key TEXT NOT NULL,
                value TEXT NOT NULL, updated REAL NOT NULL,
                PRIMARY KEY(category,owner,key))""")
    @contextmanager
    def connection(self):
        with self.lock:
            c=sqlite3.connect(str(self.path),timeout=15)
            try:
                yield c
                c.commit()
            except BaseException:
                c.rollback()
                raise
            finally:c.close()
    def get(self,category,owner,key):
        with self.connection() as c:
            row=c.execute("SELECT value FROM records WHERE category=? AND owner=? AND key=?",
                          (category,owner,key)).fetchone()
        return json.loads(row[0]) if row else None
    def all(self,category,owner):
        with self.connection() as c:
            rows=c.execute("SELECT key,value FROM records WHERE category=? AND owner=? ORDER BY updated,key",
                           (category,owner)).fetchall()
        return {k:json.loads(v) for k,v in rows}
    def put(self,category,owner,key,value):
        with self.connection() as c:
            c.execute("""INSERT INTO records VALUES(?,?,?,?,?) ON CONFLICT(category,owner,key)
                DO UPDATE SET value=excluded.value,updated=excluded.updated""",
                (category,owner,key,encode(value),time.time()))
    def put_many(self,rows):
        with self.connection() as c:
            c.executemany("""INSERT INTO records VALUES(?,?,?,?,?) ON CONFLICT(category,owner,key)
                DO UPDATE SET value=excluded.value,updated=excluded.updated""",
                [(cat,owner,key,encode(v),time.time()) for cat,owner,key,v in rows])
