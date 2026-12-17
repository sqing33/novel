"""诊断、修复、标记与回滚 API。"""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from . import diagnose as dg
from . import repair
from .store import db, one

api = APIRouter()


class DiagnoseOptions(BaseModel):
    instructions: str = ""


class DiagnoseRequest(DiagnoseOptions):
    chapters: list[int] | None = None
    scope: Literal["flagged", "unfinal", "all"] = "flagged"


class RepairOptions(BaseModel):
    mode: Literal["auto", "local", "regenerate"] = "auto"
    max_attempts: int = Field(repair.DEFAULT_MAX_ATTEMPTS, ge=1, le=5)
    instructions: str = ""


class RepairRequest(RepairOptions):
    chapters: list[int] | None = None
    scope: Literal["flagged", "chapters"] = "flagged"


class FlagBody(BaseModel):
    flagged: bool
    reason: str = ""


def _chapter(c, key):
    ch = one(c, "chapters", key)
    return ch


@api.post("/chapters/{key}/diagnose")
def diagnose_chapter(key: str, body: DiagnoseOptions | None = None):
    with db() as c:
        dg.ensure_schema(c)
        ch = _chapter(c, key)
    options = body or DiagnoseOptions()
    return repair.launch_diagnose(
        ch["book_id"], [ch["idx"]], options.instructions
    )


@api.post("/chapters/{key}/repair")
def repair_chapter(key: str, body: RepairOptions | None = None):
    with db() as c:
        dg.ensure_schema(c)
        ch = _chapter(c, key)
    options = body or RepairOptions()
    return repair.launch_repair(
        ch["book_id"],
        [ch["idx"]],
        options.mode,
        options.max_attempts,
        options.instructions,
    )


@api.get("/chapters/{key}/diagnosis")
def diagnosis(key: str):
    with db(False) as c:
        ch = _chapter(c, key)
        return dg.latest_report(c, ch)


@api.get("/chapters/{key}/repairs")
def chapter_repairs(key: str):
    with db(False) as c:
        dg.ensure_schema(c)
        _chapter(c, key)
    return repair.list_chapter_repairs(key)


@api.post("/chapters/{key}/flag")
def flag_chapter(key: str, body: FlagBody):
    with db() as c:
        ensure = dg.ensure_schema(c)
        del ensure
        ch = _chapter(c, key)
        bid = ch["book_id"]
    return dg.set_flag(bid, key, body.flagged, body.reason)


@api.post("/books/{bid}/diagnose")
def diagnose_book(bid: str, body: DiagnoseRequest | None = None):
    options = body or DiagnoseRequest()
    with db(False) as c:
        dg.ensure_schema(c)
        one(c, "books", bid)
        indices = dg.resolve_scope(c, bid, options.chapters or [], options.scope)
    return repair.launch_diagnose(bid, indices, options.instructions)


@api.get("/books/{bid}/issues")
def book_issues(bid: str):
    with db(False) as c:
        one(c, "books", bid)
        return dg.book_issues(c, bid)


@api.get("/books/{bid}/flags")
def book_flags(bid: str):
    with db(False) as c:
        one(c, "books", bid)
        dg.ensure_schema(c)
        rows = c.execute(
            "SELECT f.* FROM chapter_flags f JOIN chapters ch ON ch.id=f.chapter_id WHERE ch.book_id=? ORDER BY ch.idx",
            (bid,),
        ).fetchall()
        return [dict(row) for row in rows]


@api.post("/books/{bid}/repair")
def repair_book(bid: str, body: RepairRequest | None = None):
    options = body or RepairRequest()
    with db(False) as c:
        dg.ensure_schema(c)
        one(c, "books", bid)
        if options.chapters:
            indices = dg.resolve_scope(c, bid, options.chapters, options.scope)
        else:
            indices = dg.resolve_scope(c, bid, [], "flagged")
    return repair.launch_repair(
        bid,
        indices,
        options.mode,
        options.max_attempts,
        options.instructions,
    )


@api.get("/books/{bid}/repairs")
def book_repairs(bid: str):
    with db(False) as c:
        one(c, "books", bid)
    return repair.list_book_repairs(bid)


@api.get("/repairs/{rid}")
def repair_detail(rid: str):
    return repair.get_repair(rid)


@api.post("/repairs/{rid}/rollback")
def rollback(rid: str):
    return repair.rollback_repair(rid)
