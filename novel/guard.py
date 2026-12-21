"""定稿章改动保险：操作前数据库快照，操作后定稿章数大幅减少则自动回滚。"""

import sqlite3
from pathlib import Path

from . import store


def db_path():
    return store.home() / "studio.sqlite"


def snapshot(book_id: str, tag: str = "") -> str:
    """用 SQLite backup 给整库做一致性快照，返回快照文件路径。"""
    target_dir = store.home() / "snapshots"
    target_dir.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch for ch in tag if ch.isalnum() or ch in "-_")[:40]
    path = target_dir / f"{book_id}-{safe}.sqlite"
    src = sqlite3.connect(db_path())
    dst = sqlite3.connect(path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return str(path)


def final_count(book_id: str) -> int:
    c = sqlite3.connect(db_path())
    try:
        return c.execute(
            "SELECT count(*) FROM chapters WHERE book_id=? AND status='final'", (book_id,)
        ).fetchone()[0]
    finally:
        c.close()


def restore(path: str):
    src = sqlite3.connect(path)
    dst = sqlite3.connect(db_path())
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def stale_list(book_id: str):
    c = sqlite3.connect(db_path())
    try:
        return [
            r[0]
            for r in c.execute(
                "SELECT idx FROM chapters WHERE book_id=? AND status='stale' ORDER BY idx",
                (book_id,),
            ).fetchall()
        ]
    finally:
        c.close()


def check(book_id: str, before: int, snap_path: str, label: str = ""):
    """操作后调用：定稿章数少超 5 章或 2% → 回滚 + 抛错报告。"""
    after = final_count(book_id)
    # 少超过 5 章 或 超过 2% 任一满足即触发
    if before - after > 5 or (before - after) > before * 0.02:
        stale = stale_list(book_id)
        restore(snap_path)
        raise ValueError(
            f"保险触发：{label} 后定稿章从 {before} 降到 {after}（少 {before - after} 章，超阈值 5章或2%），"
            f"已自动回滚到操作前快照。被作废的章：{stale[:80]}"
        )
    return after
