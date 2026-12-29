"""Short story expansion API. The source never becomes a manuscript chapter."""

import json
import math
import threading
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import blueprint, jobs, ledger, store
from .expansion_model import Meter, authorized, usage
from .store import db, dump, insert, now, one, touch

api = APIRouter()


class Source(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    source: str = Field(min_length=1, max_length=32000)
    target: int = Field(1000000, ge=300, le=3000000)
    chapter_words: int = Field(2500, ge=300, le=6000)


class EditPlan(BaseModel):
    revision: int
    plan: dict
    confirm: bool = False


class Dispatch(BaseModel):
    revision: int
    action: Literal["plan", "write", "finish", "audit", "repair", "agent"]
    count: int = Field(10, ge=1, le=100)
    limit: float = Field(gt=0, allow_inf_nan=False)
    consent: bool = False
    model: str
    base_url: str
    input_price: float = Field(ge=0, allow_inf_nan=False)
    output_price: float = Field(ge=0, allow_inf_nan=False)
    judge_model: str = ""
    judge_input_price: float = Field(0, ge=0, allow_inf_nan=False)
    judge_output_price: float = Field(0, ge=0, allow_inf_nan=False)


def project(c, bid):
    row = c.execute("SELECT * FROM expansions WHERE book_id=?", (bid,)).fetchone()
    if row is None:
        raise HTTPException(404, "这不是扩写作品")
    return dict(row)


def editable(c, bid, revision):
    row = project(c, bid)
    if row["revision"] != revision:
        raise HTTPException(409, "扩写进度已变化，请刷新核对")
    if c.execute(
        "SELECT 1 FROM runs WHERE book_id=? AND status='running'", (bid,)
    ).fetchone():
        raise HTTPException(409, "本书已有任务，请等待完成或停止")
    return row


def details(c, bid):
    d = project(c, bid)
    d.pop("partial")
    d["plan"] = json.loads(d["plan"]) if d["plan"] else None
    d["issues"] = json.loads(d["issues"])
    d["confirmed"] = bool(d["confirmed"])
    d["complete"] = bool(d["complete"])
    d["limit"] = d.pop("spending_limit")
    d["usage"], d["reserved"], d["estimated"] = usage(c, bid)
    cfg = store.read_settings(c)
    d.update(
        {
            k: cfg[k]
            for k in (
                "model",
                "base_url",
                "input_price",
                "output_price",
                "judge_model",
                "judge_input_price",
                "judge_output_price",
                "agent_auto_apply",
            )
        }
    )
    last = c.execute(
        "SELECT id,kind,chapter_id,progress,status,error,cost,json_extract(checkpoint,'$.action') AS action,json_extract(checkpoint,'$.count') AS count,substr(output,1,500) AS output FROM runs WHERE book_id=? AND kind='expansion' ORDER BY rowid DESC LIMIT 1",
        (bid,),
    ).fetchone()
    d["run"] = dict(last) if last else None
    d["total"] = (
        sum(len(a["chapters"]) for v in d["plan"]["volumes"] for a in v["arcs"])
        if d["plan"]
        else math.ceil(d["target"] / d["chapter_words"])
    )
    d["words"] = d["final"] = 0
    for text, status in c.execute(
        "SELECT content,status FROM chapters WHERE book_id=?", (bid,)
    ):
        d["words"] += len("".join(text.split()))
        d["final"] += int(status == "final")
    return d


@api.post("/expansions")
def create(body: Source):
    if not body.title.strip() or not body.source.strip() or "\x00" in body.source:
        raise HTTPException(422, "请输入书名与有效的短篇全文")
    if math.ceil(body.target / body.chapter_words) > 1200:
        raise HTTPException(422, "计划超过 1200 章，请调高章均字数")
    with db() as c:
        book = insert(
            c, "books", {"title": body.title.strip(), "updated": now(), "budget": 16384}
        )
        c.execute(
            "INSERT INTO expansions(book_id,source,target,chapter_words) VALUES(?,?,?,?)",
            (book["id"], body.source, body.target, body.chapter_words),
        )
        return {"id": book["id"]}


@api.get("/books/{bid}/expansion")
def detail(bid: str):
    with db(False) as c:
        return details(c, bid)


@api.get("/books/{bid}/ledger")
def story_ledger(bid: str, through: int | None = None):
    """固定结构故事状态账本，供其他模块自诊断、审校与界面读取。"""
    with db() as c:
        if store.one(c, "books", bid) is None:
            raise HTTPException(404, "找不到指定书籍")
        state = ledger.load(c, bid, through=through)
        if state.get("through_chapter"):
            ledger.persist(c, bid, through=through)
        return state


@api.get("/books/{bid}/expansion/evidence")
def evidence(bid: str):
    with db(False) as c:
        project(c, bid)
        rows = c.execute(
            """SELECT ch.idx,ch.id,r.rev,r.stage,r.ledger,r.issues,r.run_id,r.created
                FROM expansion_reviews r JOIN chapters ch ON ch.id=r.chapter_id
                WHERE ch.book_id=? ORDER BY r.rowid""",
            (bid,),
        )
        return [
            {
                **dict(r),
                "issues": json.loads(r["issues"]),
                "ledger": json.loads(r["ledger"]),
            }
            for r in rows
        ]


def materialize(c, bid, plan):
    idx = 0
    for volume in plan["volumes"]:
        vol = insert(
            c,
            "volumes",
            {"book_id": bid, "title": volume["title"], "outline": volume["outline"]},
        )
        for arc in volume["arcs"]:
            group = insert(
                c,
                "arcs",
                {
                    "book_id": bid,
                    "volume_id": vol["id"],
                    "title": arc["title"],
                    "outline": arc["outline"],
                },
            )
            for chapter in arc["chapters"]:
                idx += 1
                insert(
                    c,
                    "chapters",
                    {
                        "book_id": bid,
                        "arc_id": group["id"],
                        "idx": idx,
                        "title": chapter["title"],
                        "plan": chapter["plan"],
                        "locked": 1,
                    },
                )
    if not 1 <= idx <= 1200:
        raise HTTPException(422, "确认计划需要 1 至 1200 章")
    c.execute("UPDATE books SET premise=? WHERE id=?", (plan["synopsis"], bid))


@api.put("/books/{bid}/expansion")
def edit(bid: str, body: EditPlan):
    with db() as c:
        d = editable(c, bid, body.revision)
        if d["confirmed"]:
            raise HTTPException(409, "规划已确认，无法重复创建目录")
        try:
            plan = blueprint.validate(body.plan, d["source"], d["target"])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if body.confirm:
            materialize(c, bid, plan)
        c.execute(
            "UPDATE expansions SET plan=?,confirmed=?,partial='{}',revision=revision+1 WHERE book_id=?",
            (dump(plan), int(body.confirm), bid),
        )
        touch(c, bid)
        return details(c, bid)


@api.post("/books/{bid}/expansion/run")
def start(bid: str, body: Dispatch):
    with db() as c:
        d = editable(c, bid, body.revision)
        if (body.action == "plan") == bool(d["confirmed"]):
            raise HTTPException(409, "请先确认全书规划；确认后不能重新规划")
        if (
            body.action == "audit"
            and c.execute(
                "SELECT 1 FROM chapters WHERE book_id=? AND status!='final'", (bid,)
            ).fetchone()
        ):
            raise HTTPException(409, "请先写完并逐章复核，再进行完结验收")
        authorized(c, body)
        spent, held, _ = usage(c, bid)
        if spent["cost"] + held >= body.limit:
            raise HTTPException(422, "本书累计费用和预留已达到上限")
        run = insert(
            c,
            "runs",
            {
                "book_id": bid,
                "kind": "expansion",
                "progress": "准备扩写",
                "status": "running",
                "created": now(),
                "updated": now(),
                "checkpoint": dump({"action": body.action, "count": body.count}),
            },
        )
        c.execute(
            "UPDATE expansions SET spending_limit=?,revision=revision+1 WHERE book_id=?",
            (body.limit, bid),
        )
    threading.Thread(target=execute, args=(bid, run["id"], body), daemon=True).start()
    return run


def make_plan(meter, d):
    bid = meter.bid
    with db(False) as c:
        title = one(c, "books", bid)["title"]

    def save(partial):
        with db() as c:
            jobs.active(c, meter.rid)
            c.execute(
                "UPDATE expansions SET partial=? WHERE book_id=?", (dump(partial), bid)
            )
            meter.step = f"已规划 {len(partial['chapters'])} 章"

    meter.step = "从短篇扩写"
    result = blueprint.build(
        title,
        d["source"],
        d["target"],
        d["chapter_words"],
        meter,
        json.loads(d["partial"]),
        save,
    )
    with db() as c:
        jobs.active(c, meter.rid)
        c.execute(
            "UPDATE expansions SET plan=?,partial='{}',revision=revision+1 WHERE book_id=?",
            (dump(result), bid),
        )
        touch(c, bid)
        end(c, meter, "规划已生成，请核对原文与创作新增后确认")


def end(c, meter, message):
    meter.progress(c, message)
    c.execute("UPDATE runs SET status='done' WHERE id=?", (meter.rid,))


def execute(bid, rid, body):
    meter = Meter(bid, rid, body)
    guard_snap = guard_before = None
    if body.action != "plan":
        from . import guard

        guard_before = guard.final_count(bid)
        guard_snap = guard.snapshot(bid, f"{body.action}-{rid}")
    try:
        with db(False) as c:
            d = project(c, bid)
        if body.action == "plan":
            make_plan(meter, d)
        else:
            if body.action == "agent":
                from .serial import agent_review

                message = agent_review(meter, d)
            else:
                from .serial import write_book

                message = write_book(meter, d)
                if guard_snap is not None:
                    guard.check(bid, guard_before, guard_snap, body.action)
            with db() as c:
                end(c, meter, message)
    except Exception as exc:  # noqa: BLE001 - persist a terminal state for worker failures
        msg = (
            exc.detail
            if isinstance(exc, HTTPException)
            else str(exc)
            if isinstance(exc, ValueError)
            else "任务中断，请检查书库后继续（" + type(exc).__name__ + "）"
        )
        if guard_snap is not None:
            try:
                guard.check(bid, guard_before, guard_snap, body.action)
            except ValueError as guard_exc:
                msg = str(guard_exc)
        with db() as c:
            c.execute(
                "UPDATE runs SET status='failed',error=?,updated=? WHERE id=? AND status='running'",
                (msg, now(), rid),
            )
