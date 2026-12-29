"""Single-user SQLite store. Serialised writes and optimistic chapter revisions."""

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import HTTPException

from .local_keys import unprotect


def home():
    return Path(os.environ.get("NOVEL_HOME") or Path.cwd() / "data/novels").resolve()


def uid():
    return uuid.uuid4().hex


def now():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@contextmanager
def db(write=True):
    c = sqlite3.connect(home() / "studio.sqlite", timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        with c:
            c.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield c
    finally:
        c.close()


def init():
    home().mkdir(parents=True, exist_ok=True, mode=0o700)
    with db() as c:
        c.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS config(id INTEGER PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS books(id TEXT PRIMARY KEY,title TEXT NOT NULL,premise TEXT DEFAULT '',genre TEXT DEFAULT '',rules TEXT DEFAULT '',style TEXT DEFAULT '',banned TEXT DEFAULT '',budget INTEGER DEFAULT 8192,updated TEXT,epoch INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS volumes(id TEXT PRIMARY KEY,book_id TEXT REFERENCES books,title TEXT,outline TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS arcs(id TEXT PRIMARY KEY,book_id TEXT REFERENCES books,volume_id TEXT REFERENCES volumes,title TEXT,outline TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS chapters(id TEXT PRIMARY KEY,book_id TEXT REFERENCES books,arc_id TEXT REFERENCES arcs,idx INTEGER,title TEXT,plan TEXT DEFAULT '',content TEXT DEFAULT '',summary TEXT DEFAULT '',changes TEXT DEFAULT '[]',status TEXT DEFAULT 'draft',rev INTEGER DEFAULT 1,locked INTEGER DEFAULT 0,UNIQUE(book_id,idx));
        CREATE TABLE IF NOT EXISTS history(chapter_id TEXT REFERENCES chapters,rev INTEGER,snapshot TEXT,saved TEXT,PRIMARY KEY(chapter_id,rev));
        CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,book_id TEXT REFERENCES books,chapter_id TEXT REFERENCES chapters,kind TEXT,status TEXT,output TEXT DEFAULT '',error TEXT DEFAULT '',progress TEXT DEFAULT '',input INTEGER DEFAULT 0,output_tokens INTEGER DEFAULT 0,cost REAL DEFAULT 0,checkpoint TEXT,created TEXT,updated TEXT);
        CREATE UNIQUE INDEX IF NOT EXISTS active_book ON runs(book_id) WHERE status='running';
        CREATE TABLE IF NOT EXISTS expansions(
            book_id TEXT PRIMARY KEY REFERENCES books, source TEXT NOT NULL,
            target INTEGER NOT NULL, chapter_words INTEGER NOT NULL,
            revision INTEGER DEFAULT 1, plan TEXT, partial TEXT DEFAULT '{}',
            confirmed INTEGER DEFAULT 0, complete INTEGER DEFAULT 0,
            issues TEXT DEFAULT '[]', spending_limit REAL DEFAULT 0,
            audit_cursor INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS expansion_reviews(
            chapter_id TEXT REFERENCES chapters, rev INTEGER, stage TEXT,
            ledger TEXT, issues TEXT, created TEXT, run_id TEXT REFERENCES runs);
        CREATE INDEX IF NOT EXISTS review_chapter ON expansion_reviews(chapter_id,rev);
        CREATE TABLE IF NOT EXISTS expansion_calls(
            id TEXT PRIMARY KEY, run_id TEXT REFERENCES runs, stage TEXT,
            model TEXT, reserved REAL, estimated INTEGER DEFAULT 0,
            input INTEGER, output_tokens INTEGER, cost REAL, created TEXT);
        CREATE INDEX IF NOT EXISTS calls_run ON expansion_calls(run_id);
        CREATE TABLE IF NOT EXISTS assets(id TEXT PRIMARY KEY,book_id TEXT REFERENCES books,name TEXT,kind TEXT,chapter_id TEXT,paragraph INTEGER,prompt TEXT,url TEXT,selected INTEGER,cost REAL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS story_deltas(chapter_id TEXT PRIMARY KEY REFERENCES chapters,book_id TEXT,idx INTEGER,rev INTEGER,delta TEXT DEFAULT '{}',updated TEXT);
        CREATE TABLE IF NOT EXISTS story_ledgers(book_id TEXT,idx INTEGER,data TEXT,updated TEXT,PRIMARY KEY(book_id,idx));
        """)


def recover():
    with db() as c:
        c.execute(
            "UPDATE runs SET status='interrupted',error='服务退出，已保留上次进度。可重试继续。',updated=? WHERE status='running'",
            (now(),),
        )


def one(c, table, key):
    row = c.execute(f"SELECT * FROM {table} WHERE id=?", (key,)).fetchone()
    if row is None:
        raise HTTPException(404, "找不到指定记录")
    obj = dict(row)
    if table == "chapters":
        obj["changes"] = json.loads(obj["changes"])
        obj["locked"] = bool(obj["locked"])
    if table == "runs":
        obj.pop("checkpoint")
    return obj


def insert(c, table, values):
    data = {"id": uid(), **values}
    names = ",".join(data)
    marks = ",".join("?" for _ in data)
    c.execute(f"INSERT INTO {table}({names}) VALUES ({marks})", tuple(data.values()))
    return one(c, table, data["id"])


def update(c, table, key, values):
    if values:
        fields = ",".join(f"{k}=?" for k in values)
        c.execute(f"UPDATE {table} SET {fields} WHERE id=?", (*values.values(), key))
    return one(c, table, key)


def touch(c, book_id):
    c.execute("UPDATE books SET updated=?,epoch=epoch+1 WHERE id=?", (now(), book_id))


DEFAULTS = {
    "base_url": "",
    "model": "",
    "key": "",
    "image_url": "",
    "image_model": "",
    "image_key": "",
    "input_price": 0.0,
    "output_price": 0.0,
    "image_price": 0.0,
    "reasoning_effort": "",
    # 裁决模型：规划去重、账本抽取、审校与 agent 取证用；留空则沿用写作模型。
    "judge_model": "",
    "judge_input_price": 0.0,
    "judge_output_price": 0.0,
    # 裁决模型的推理强度与写作模型分开配置：要求自适应思考的模型会拒绝 none，
    # 而默认思考可能把长度上限全部吃掉，导致返回空内容。
    "judge_reasoning_effort": "low",
    # agent 取证：单章最多轮数、单章费用上限、是否自动应用校验过的最小改写。
    "agent_max_turns": 6,
    "agent_max_cost": 0.5,
    "agent_auto_apply": 1,
}


def read_settings(c):
    row = c.execute("SELECT value FROM config WHERE id=1").fetchone()
    return {**DEFAULTS, **(unprotect(json.loads(row[0])) if row else {})}


def settings():
    with db(False) as c:
        return read_settings(c)


def chapters(c, book_id, before=2147483647):
    result = []
    for row in c.execute(
        "SELECT * FROM chapters WHERE book_id=? AND idx<? ORDER BY idx",
        (book_id, before),
    ):
        ch = dict(row)
        ch["changes"] = json.loads(ch["changes"])
        ch["locked"] = bool(ch["locked"])
        result.append(ch)
    return result


def is_expansion(c, bid):
    return (
        c.execute("SELECT 1 FROM expansions WHERE book_id=?", (bid,)).fetchone()
        is not None
    )


def ordinary(c, bid):
    if is_expansion(c, bid):
        raise HTTPException(409, "扩写作品请在「从短篇扩写」中按确认的规划执行和复核")


def book_data(key):
    with db(False) as c:
        data = {"book": one(c, "books", key), "chapters": chapters(c, key)}
        if is_expansion(c, key):
            data["book"]["expansion"] = True
        for table in ("volumes", "arcs", "assets"):
            data[table] = [
                dict(r)
                for r in c.execute(
                    f"SELECT * FROM {table} WHERE book_id=? ORDER BY rowid", (key,)
                )
            ]
        for asset in data["assets"]:
            asset["selected"] = bool(asset["selected"])
        data["runs"] = [
            dict(r)
            for r in c.execute(
                "SELECT id,chapter_id,kind,status,progress,error,input,output_tokens,cost,created,updated,substr(output,1,500) AS output FROM runs WHERE book_id=? ORDER BY rowid DESC",
                (key,),
            )
        ]
        data["usage"] = dict(
            c.execute(
                "SELECT coalesce(sum(input),0) AS input,coalesce(sum(output_tokens),0) AS output,coalesce(sum(cost),0) AS cost FROM runs WHERE book_id=?",
                (key,),
            ).fetchone()
        )
        data["usage"]["cost"] += sum(a["cost"] or 0 for a in data["assets"])
        return data
