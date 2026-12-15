"""Durable generation runs. Never hold a DB transaction during a model call."""

import json
import threading
import time
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import manuscript as ms
from . import provider
from .library import append
from .store import db, dump, insert, now, one, ordinary, read_settings, update

api = APIRouter()


class Request(BaseModel):
    kind: Literal["plan", "draft", "polish", "extract", "batch"]
    rev: int
    selection: str = ""
    instruction: str = ""
    count: int = Field(1, ge=1, le=100)


def snapshot(c, ch):
    return {
        "chapter": ch["id"],
        "rev": ch["rev"],
        "epoch": one(c, "books", ch["book_id"])["epoch"],
    }


def verify(c, cp):
    if cp["kind"] in ("volume", "arc"):
        book = one(c, "books", cp["book"])
        if book["epoch"] != cp["epoch"]:
            raise HTTPException(409, "设定或大纲已变化，请重新生成建议")
        return {
            "id": None,
            "book_id": cp["book"],
            "title": cp["title"],
            "idx": 0,
            "content": "",
        }
    ch = one(c, "chapters", cp["chapter"])
    ms.revision(ch, cp["rev"])
    if one(c, "books", ch["book_id"])["epoch"] != cp["epoch"]:
        raise HTTPException(
            409, "书稿或设定已有变更，已阻止旧结果覆盖。请从当前章节重新发起。"
        )
    return ch


def launch(c, cp):
    ch = verify(c, cp)
    bid = ch["book_id"]
    ordinary(c, bid)
    cfg = read_settings(c)
    if not cfg["base_url"] or not cfg["model"]:
        raise HTTPException(422, "请先在设置填写文本模型地址和名称")
    if c.execute(
        "SELECT 1 FROM runs WHERE book_id=? AND status='running'", (bid,)
    ).fetchone():
        raise HTTPException(409, "本书已有生成任务，请先停止或等待完成")
    return insert(
        c,
        "runs",
        {
            "book_id": bid,
            "chapter_id": ch["id"],
            "kind": cp["kind"],
            "status": "running",
            "checkpoint": dump(cp),
            "created": now(),
            "updated": now(),
            "progress": "准备生成",
        },
    )


def spawn(job):
    threading.Thread(target=execute, args=(job["id"],), daemon=True).start()
    return job


class OutlineRequest(BaseModel):
    kind: Literal["volume", "arc"]
    title: str = Field(min_length=1, max_length=300)
    volume_id: str = ""
    instruction: str = ""


@api.post("/books/{bid}/outline")
def suggest(bid: str, body: OutlineRequest):
    with db() as c:
        book = one(c, "books", bid)
        info = {k: book[k] for k in ("title", "genre", "premise", "rules", "style")}
        if body.kind == "arc":
            vol = one(c, "volumes", body.volume_id)
            if vol["book_id"] != bid:
                raise HTTPException(422, "请选择本书的卷")
            info["volume"] = {"title": vol["title"], "outline": vol["outline"]}
        info["recent"] = [
            r[0]
            for r in c.execute(
                "SELECT summary FROM chapters WHERE book_id=? AND status='final' ORDER BY idx DESC LIMIT 3",
                (bid,),
            )
        ][::-1]
        if ms.tokens(dump(info) + body.instruction) > book["budget"]:
            raise HTTPException(422, "大纲素材超过预算，请精简或增加预算")
        cp = {
            **body.model_dump(),
            "stage": body.kind,
            "book": bid,
            "epoch": book["epoch"],
            "selection": "",
            "material": dump(info),
        }
        job = launch(c, cp)
    return spawn(job)


@api.post("/chapters/{key}/runs")
def start(key: str, body: Request):
    with db() as c:
        ch = one(c, "chapters", key)
        ms.revision(ch, body.rev)
        if body.kind == "plan" and ch["locked"]:
            raise HTTPException(409, "请先解锁章纲")
        if body.kind == "extract" and not ch["content"].strip():
            raise HTTPException(422, "请先写入正文")
        if body.kind == "polish" and (
            not body.selection.strip() or body.selection not in ch["content"]
        ):
            raise HTTPException(422, "请重新选择当前正文片段")
        if body.kind in ("draft", "plan", "batch"):
            ms.require_previous(c, ch)
        if body.kind == "batch":
            if (
                ch["content"].strip()
                or ch["status"] == "final"
                or c.execute(
                    "SELECT 1 FROM chapters WHERE book_id=? AND idx>?",
                    (ch["book_id"], ch["idx"]),
                ).fetchone()
            ):
                raise HTTPException(
                    409, "为避免覆盖已有正文，请从全书末尾的空白章节开始批量续写"
                )
            if ch["locked"] and not ch["plan"].strip():
                raise HTTPException(409, "请先填写或解锁空章纲")
        stage = (
            body.kind
            if body.kind != "batch"
            else ("draft" if ch["plan"].strip() else "plan")
        )
        cp = {**body.model_dump(), **snapshot(c, ch), "completed": 0, "stage": stage}
        job = launch(c, cp)
    return spawn(job)


@api.get("/runs/{rid}")
def get_run(rid: str):
    with db(False) as c:
        return one(c, "runs", rid)


@api.post("/runs/{rid}/stop")
def stop(rid: str):
    with db() as c:
        job = one(c, "runs", rid)
        if job["status"] == "running":
            return update(
                c,
                "runs",
                rid,
                {
                    "status": "stopped",
                    "updated": now(),
                    "error": "已停止，已保留生成片段",
                },
            )
        return job


@api.post("/runs/{rid}/retry")
def retry(rid: str):
    with db() as c:
        if one(c, "runs", rid)["status"] not in ("stopped", "failed", "interrupted"):
            raise HTTPException(409, "仅可重试失败或中断的任务")
        if one(c, "runs", rid)["kind"] == "expansion":
            raise HTTPException(409, "请从扩写面板核对费用后继续")
        cp = checkpoint(c, rid)
        job = launch(c, cp)
    return spawn(job)


def checkpoint(c, rid):
    return json.loads(
        c.execute("SELECT checkpoint FROM runs WHERE id=?", (rid,)).fetchone()[0]
    )


def active(c, rid):
    if (
        c.execute("SELECT status FROM runs WHERE id=?", (rid,)).fetchone()[0]
        != "running"
    ):
        raise InterruptedError()


def cancelled(rid):
    with db(False) as c:
        return (
            c.execute("SELECT status FROM runs WHERE id=?", (rid,)).fetchone()[0]
            != "running"
        )


def perform(rid):
    with db() as c:
        active(c, rid)
        cp = checkpoint(c, rid)
        ch = verify(c, cp)
        cfg = read_settings(c)
        stage = cp["stage"]
        preview = stage in ("volume", "arc")
        ctx = (
            {"text": cp["material"], "mandatory_missing": []}
            if preview
            else ms.context(c, ch)
        )
        if ctx["mandatory_missing"]:
            raise ValueError(
                "预算不足，请增加上下文预算或缩短："
                + "、".join(ctx["mandatory_missing"])
            )
        step = {
            "volume": "卷纲建议",
            "arc": "故事弧建议",
            "plan": "章纲",
            "draft": "正文",
            "polish": "选区润色",
            "extract": "摘要和事实",
        }[stage]
        step = f"{ch['title']} · {step}" if preview else f"第 {ch['idx']} 章 · {step}"
        if cp["kind"] == "batch":
            step += f"（{cp['completed'] + 1}/{cp['count']}）"
        update(
            c,
            "runs",
            rid,
            {"progress": step, "output": "", "updated": now(), "chapter_id": ch["id"]},
        )
    parts = []
    last = 0.0

    def flush():
        nonlocal last
        if not parts:
            return
        with db() as c:
            c.execute(
                "UPDATE runs SET output=output||?,updated=? WHERE id=?",
                ("".join(parts), now(), rid),
            )
        parts.clear()
        last = time.monotonic()

    def emit(delta):
        parts.append(delta)
        if time.monotonic() - last > 0.12:
            flush()

    def usage(inp, out):
        cost = (cfg["input_price"] * inp + cfg["output_price"] * out) / 1000000
        with db() as c:
            c.execute(
                "UPDATE runs SET input=input+?,output_tokens=output_tokens+?,cost=cost+? WHERE id=?",
                (inp, out, cost, rid),
            )

    # Avoid duplicating unbudgeted chapter metadata and old facts in the model input.
    target = {k: ch[k] for k in ("title", "idx", "content")}
    try:
        result = provider.generate(
            cfg,
            stage,
            ctx["text"],
            target,
            cp["selection"],
            cp["instruction"],
            emit,
            lambda: cancelled(rid),
            usage,
        )
    finally:
        flush()
    with db() as c:
        active(c, rid)
        ch = verify(c, cp)
        if preview:
            update(
                c,
                "runs",
                rid,
                {
                    "output": result["plan"],
                    "status": "done",
                    "progress": step + " · 待采用",
                    "updated": now(),
                },
            )
            return True
        if stage != "polish":
            ch = ms.save(c, ch, result, generated=True)
        done = cp["kind"] != "batch"
        if not done:
            if stage == "plan":
                cp["stage"] = "draft"
            else:
                ch = ms.commit(c, ch)
                cp["completed"] += 1
                done = cp["completed"] == cp["count"]
                if not done:
                    ch = append(c, ch["book_id"], {"arc_id": ch["arc_id"]})
                    cp["stage"] = "plan"
        cp.update(snapshot(c, ch))
        target_field = {
            "plan": "plan",
            "draft": "content",
            "polish": "output",
            "extract": "summary",
        }[stage]
        update(
            c,
            "runs",
            rid,
            {
                "output": result[target_field],
                "checkpoint": dump(cp),
                "updated": now(),
                "status": "done" if done else "running",
                "progress": step + (" · 完成" if done else " · 已保存"),
            },
        )
        return done


def execute(rid):
    try:
        while not perform(rid):
            pass
    except Exception as exc:  # noqa: BLE001 - persist a terminal state even for unexpected provider failures
        if isinstance(exc, HTTPException):
            message = exc.detail
        elif isinstance(exc, ValueError):
            message = str(exc)
        elif isinstance(exc, InterruptedError):
            message = "任务中断，可重试"
        else:
            message = "任务异常（" + type(exc).__name__ + "），请检查本地存储后重试"
        with db() as c:
            c.execute(
                "UPDATE runs SET status='failed',error=?,updated=? WHERE id=? AND status='running'",
                (message, now(), rid),
            )
