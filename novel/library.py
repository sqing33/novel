"""Local library and editorial operations."""

import json
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import manuscript as ms
from .local_keys import protect
from .store import (
    book_data,
    db,
    dump,
    insert,
    is_expansion,
    now,
    one,
    ordinary,
    read_settings,
    settings,
    touch,
    update,
)

api = APIRouter()


class Settings(BaseModel):
    base_url: str | None = None
    image_url: str | None = None
    key: str | None = None
    image_key: str | None = None
    model: str | None = None
    image_model: str | None = None
    input_price: float | None = Field(None, ge=0, allow_inf_nan=False)
    output_price: float | None = Field(None, ge=0, allow_inf_nan=False)
    image_price: float | None = Field(None, ge=0, allow_inf_nan=False)
    reasoning_effort: str | None = Field(None, max_length=20)
    judge_model: str | None = Field(None, max_length=200)
    judge_input_price: float | None = Field(None, ge=0, allow_inf_nan=False)
    judge_output_price: float | None = Field(None, ge=0, allow_inf_nan=False)
    judge_reasoning_effort: str | None = Field(None, max_length=20)
    agent_max_turns: int | None = Field(None, ge=1, le=20)
    agent_max_cost: float | None = Field(None, ge=0, allow_inf_nan=False)
    agent_auto_apply: int | None = Field(None, ge=0, le=1)
    clear_key: bool = False
    clear_image_key: bool = False


def public(config):
    return {
        **{k: v for k, v in config.items() if k not in ("key", "image_key")},
        "has_key": bool(config["key"]),
        "has_image_key": bool(config["image_key"]),
    }


@api.get("/settings")
def get_settings():
    return public(settings())


@api.put("/settings")
def configure(body: Settings):
    with db() as c:
        config = read_settings(c)
        for k, v in body.model_dump(exclude_none=True).items():
            if k not in config:
                continue
            if isinstance(v, str):
                v = v.strip()
            if k in ("key", "image_key") and not v:
                continue
            if k == "reasoning_effort" and v not in (
                "",
                "none",
                "minimal",
                "low",
                "medium",
                "high",
            ):
                raise HTTPException(422, "思考强度可选 none、minimal、low、medium、high 或留空")
            if k in ("base_url", "image_url"):
                v = v.rstrip("/")
                if v:
                    try:
                        parsed = urlsplit(v)
                        valid = (
                            parsed.hostname
                            and parsed.scheme in ("http", "https")
                            and not parsed.username
                            and not parsed.password
                            and not parsed.query
                            and not parsed.fragment
                        )
                    except ValueError:
                        valid = False
                    if not valid:
                        raise HTTPException(
                            422,
                            "接口地址请使用 HTTP 或 HTTPS，地址中不要包含凭据或参数。",
                        )
                if v != config[k]:
                    config["key" if k == "base_url" else "image_key"] = ""
            config[k] = v
        if body.clear_key:
            config["key"] = ""
        if body.clear_image_key:
            config["image_key"] = ""
        c.execute(
            "INSERT OR REPLACE INTO config VALUES (1,?)", (dump(protect(config)),)
        )
        return public(config)


class Title(BaseModel):
    title: str | None = Field(None, max_length=300)

    def fields(self):
        data = self.model_dump(exclude_none=True)
        if "title" in data:
            data["title"] = data["title"].strip()
            if not data["title"]:
                raise HTTPException(422, "请填写标题")
        return data


class Book(Title):
    genre: str | None = None
    premise: str | None = None
    rules: str | None = None
    style: str | None = None
    banned: str | None = None
    budget: int | None = Field(None, ge=256, le=1000000)


class Outline(Title):
    outline: str | None = None


class Arc(Outline):
    volume_id: str


class NewChapter(Title):
    arc_id: str
    plan: str = ""
    content: str = ""


class Edit(Title):
    rev: int
    plan: str | None = None
    content: str | None = None
    summary: str | None = None
    locked: bool | None = None
    changes: list[dict] | None = None


class Version(BaseModel):
    rev: int


@api.get("/books")
def books():
    with db(False) as c:
        return [
            dict(r)
            for r in c.execute("SELECT * FROM books ORDER BY updated DESC,rowid DESC")
        ]


@api.post("/books")
def new_book(body: Book):
    with db() as c:
        return insert(
            c, "books", {"title": "未命名作品", **body.fields(), "updated": now()}
        )


@api.get("/books/{key}")
def book(key: str):
    return book_data(key)


@api.patch("/books/{key}")
def edit_book(key: str, body: Book):
    with db() as c:
        if is_expansion(c, key):
            raise HTTPException(409, "扩写作品的设定请在全书规划中编辑")
        touch(c, key)
        return update(c, "books", key, body.fields())


def owned(c, table, key, bid):
    if one(c, table, key)["book_id"] != bid:
        raise HTTPException(422, "章节或大纲不属于当前书籍")


@api.post("/books/{key}/volumes")
def add_volume(key: str, body: Outline):
    with db() as c:
        one(c, "books", key)
        ordinary(c, key)
        touch(c, key)
        return insert(c, "volumes", {"title": "新卷", **body.fields(), "book_id": key})


@api.post("/books/{key}/arcs")
def add_arc(key: str, body: Arc):
    with db() as c:
        ordinary(c, key)
        owned(c, "volumes", body.volume_id, key)
        touch(c, key)
        return insert(c, "arcs", {"title": "新故事弧", **body.fields(), "book_id": key})


def outline(table, key, body):
    with db() as c:
        ordinary(c, one(c, table, key)["book_id"])
        row = update(c, table, key, body.fields())
        touch(c, row["book_id"])
        return row


@api.patch("/volumes/{key}")
def volume(key: str, body: Outline):
    return outline("volumes", key, body)


@api.patch("/arcs/{key}")
def arc(key: str, body: Outline):
    return outline("arcs", key, body)


def append(c, bid, values):
    ordinary(c, bid)
    owned(c, "arcs", values["arc_id"], bid)
    touch(c, bid)
    idx = c.execute(
        "SELECT COALESCE(MAX(idx),0)+1 FROM chapters WHERE book_id=?", (bid,)
    ).fetchone()[0]
    return insert(
        c, "chapters", {"book_id": bid, "idx": idx, "title": f"第 {idx} 章", **values}
    )


@api.post("/books/{key}/chapters")
def add_chapter(key: str, body: NewChapter):
    with db() as c:
        return append(c, key, body.fields())


@api.get("/chapters/{key}")
def get_chapter(key: str):
    with db(False) as c:
        return one(c, "chapters", key)


@api.patch("/chapters/{key}")
def edit(key: str, body: Edit):
    with db() as c:
        ch = one(c, "chapters", key)
        ms.revision(ch, body.rev)
        bid = ch["book_id"]
        if is_expansion(c, bid):
            if c.execute(
                "SELECT 1 FROM runs WHERE book_id=? AND status='running'", (bid,)
            ).fetchone():
                raise HTTPException(409, "请先停止扩写，保留当前修改后再保存")
            if any(
                k in body.fields() and body.fields()[k] != ch[k]
                for k in ("title", "locked", "plan")
            ):
                raise HTTPException(409, "已确认的扩写章名与章纲已锁定")
            edited = ms.save(c, ch, body.fields())
            if edited["rev"] != ch["rev"]:
                c.execute(
                    "UPDATE expansions SET complete=0,audit_cursor=0,revision=revision+1 WHERE book_id=?",
                    (bid,),
                )
            return edited
        return ms.save(c, ch, body.fields())


@api.get("/chapters/{key}/history")
def revisions(key: str):
    with db(False) as c:
        one(c, "chapters", key)
        return [
            {**json.loads(r[0]), "saved": r[1]}
            for r in c.execute(
                "SELECT snapshot,saved FROM history WHERE chapter_id=? ORDER BY rev DESC",
                (key,),
            )
        ]


@api.get("/chapters/{key}/context")
def preview(key: str):
    with db(False) as c:
        return ms.context(c, one(c, "chapters", key))


@api.post("/chapters/{key}/check")
def review(key: str):
    with db(False) as c:
        return ms.check(c, one(c, "chapters", key))


@api.post("/chapters/{key}/commit")
def accept(key: str, body: Version):
    with db() as c:
        ch = one(c, "chapters", key)
        ms.revision(ch, body.rev)
        ordinary(c, ch["book_id"])
        return ms.commit(c, ch)
