"""定稿章改动保险：操作前数据库快照，操作后定稿章数大幅减少则自动回滚。"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
from pathlib import Path

from . import store

log = logging.getLogger(__name__)

DEFAULT_KEEP = 3
_MIN_FREE_MARGIN = 16 * 1024 * 1024


def db_path() -> Path:
    return store.home() / "studio.sqlite"


def _keep_count(keep: int | None = None) -> int:
    if keep is None:
        raw = os.environ.get("NOVEL_GUARD_KEEP", "").strip()
        try:
            keep = int(raw) if raw else DEFAULT_KEEP
        except ValueError:
            keep = DEFAULT_KEEP
    return max(0, int(keep))


def _snapshot_dir() -> Path:
    target = store.home() / "snapshots"
    target.mkdir(parents=True, exist_ok=True)
    return target


def _free_bytes() -> int:
    return shutil.disk_usage(_snapshot_dir()).free


def _cleanup_snapshots(book_id: str, keep: int | None = None) -> None:
    limit = _keep_count(keep)
    files = sorted(
        _snapshot_dir().glob(f"{book_id}-*.sqlite"),
        key=lambda p: (p.stat().st_mtime_ns, p.name),
    )
    for path in files[: max(0, len(files) - limit)]:
        try:
            path.unlink()
        except OSError as exc:  # 清旧快照失败不影响主流程
            log.warning("guard 快照清理失败 %s: %s", path, exc)


def _backup_db(tmp: Path) -> None:
    src = sqlite3.connect(db_path())
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def snapshot(book_id: str, tag: str = "", *, keep: int | None = None) -> str | None:
    """用 SQLite backup 给整库做一致性快照，返回快照路径；不能安全写入时返回 None。

    写前检查磁盘余量，写临时文件成功后原子换名，任何失败都清理临时文件并记日志；
    只保留最近 keep 个本书记账快照（默认 3，可用 NOVEL_GUARD_KEEP 或参数覆盖）。
    """
    target_dir = _snapshot_dir()
    safe = "".join(ch for ch in tag if ch.isalnum() or ch in "-_")[:40]
    path = target_dir / f"{book_id}-{safe}.sqlite"
    try:
        needed = db_path().stat().st_size + _MIN_FREE_MARGIN
        free = _free_bytes()
    except OSError as exc:
        log.warning("guard 快照跳过（无法读取磁盘余量）: %s", exc)
        return None
    if free < needed:
        log.warning("guard 快照跳过：磁盘余量 %d 字节，不足 %d 字节", free, needed)
        return None
    tmp = path.with_name(path.name + ".tmp")
    try:
        _backup_db(tmp)
        os.replace(tmp, path)
    except (sqlite3.Error, OSError) as exc:
        log.warning("guard 快照写入失败，已跳过: %s", exc)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    try:
        _cleanup_snapshots(book_id, keep)
    except OSError as exc:
        log.warning("guard 快照清理失败: %s", exc)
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
