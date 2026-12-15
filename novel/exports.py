"""Offline exports of a single book_data snapshot."""

import base64
import re
from collections import defaultdict
from datetime import UTC, datetime
from html import escape
from io import BytesIO
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from fastapi import HTTPException, Response

_TYPES = {"txt": "text/plain", "md": "text/markdown", "epub": "application/epub+zip"}
_CONTAINER = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="EPUB/book.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""


def _xml(text):
    return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", text))


def _xhtml(title, body):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"
      lang="zh-CN" xml:lang="zh-CN">
<head><title>{_xml(title)}</title><style>img {{max-width:100%;height:auto}}</style></head>
<body>{body}</body></html>"""


def _heading(chapter):
    return f"第{chapter['idx']}章 {chapter['title']}".rstrip()


def _illustrations(data):
    selected = defaultdict(list)
    for asset in data["assets"]:
        if asset["selected"] and asset["chapter_id"]:
            selected[asset["chapter_id"]].append(asset)
    return selected


def _blocks(chapter, images):
    # Edits can shorten a chapter. Keep displaced images at the end, even in an empty draft.
    lines = [s for s in chapter["content"].splitlines() if s.strip()]
    after = defaultdict(list)
    for image in images:
        after[min(image["paragraph"], len(lines))].append(image)
    for i, line in enumerate(lines, 1):
        yield line
        yield from after[i]
    yield from after[0]


def _text(data, markdown, read_png):
    title = data["book"]["title"]
    parts = ["# " + title if markdown else title]
    images = _illustrations(data)
    for chapter in data["chapters"]:
        if not markdown:
            parts.extend([_heading(chapter), chapter["content"]])
            continue
        parts.append("## " + _heading(chapter))
        for block in _blocks(chapter, images[chapter["id"]]):
            if isinstance(block, str):
                parts.append(block)
            else:
                alt = re.sub(r"([\\\[\]])", r"\\\1", escape(block["name"]))
                encoded = base64.b64encode(read_png(block["id"])).decode("ascii")
                parts.append(f"![{alt}](data:image/png;base64,{encoded})")
    return "\n\n".join(parts) + "\n"


def _epub(data, read_png):
    book = data["book"]
    images = _illustrations(data)
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", _TYPES["epub"], compress_type=ZIP_STORED)
        archive.writestr("META-INF/container.xml", _CONTAINER)
        manifest = [
            '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        ]
        spine = ['<itemref idref="nav"/>']
        links = []
        for i, chapter in enumerate(data["chapters"], 1):
            title = _heading(chapter)
            path = f"chapter{i}.xhtml"
            links.append(f'<li><a href="{path}">{_xml(title)}</a></li>')
            manifest.append(
                f'<item id="c{i}" href="{path}" media-type="application/xhtml+xml"/>'
            )
            spine.append(f'<itemref idref="c{i}"/>')
            body = [f"<h1>{_xml(title)}</h1>"]
            for block in _blocks(chapter, images[chapter["id"]]):
                if isinstance(block, str):
                    body.append(f"<p>{_xml(block)}</p>")
                    continue
                key = f"img{len(manifest)}"
                src = f"images/{key}.png"
                archive.writestr(
                    "EPUB/" + src, read_png(block["id"]), compress_type=ZIP_STORED
                )
                manifest.append(
                    f'<item id="{key}" href="{src}" media-type="image/png"/>'
                )
                body.append(
                    f'<figure><img src="{src}" alt="{_xml(block["name"])}"/></figure>'
                )
            archive.writestr("EPUB/" + path, _xhtml(title, "\n".join(body)))

        toc = "".join(links) or '<li><a href="nav.xhtml">书名页</a></li>'
        nav = f'<h1>{_xml(book["title"])}</h1><nav epub:type="toc"><h2>目录</h2><ol>{toc}</ol></nav>'
        archive.writestr("EPUB/nav.xhtml", _xhtml(book["title"], nav))
        modified = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        archive.writestr(
            "EPUB/book.opf",
            f"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="uid">{_xml(book["id"])}</dc:identifier>
<dc:title>{_xml(book["title"])}</dc:title><dc:language>zh-CN</dc:language>
<meta property="dcterms:modified">{modified}</meta></metadata>
<manifest>{"".join(manifest)}</manifest><spine>{"".join(spine)}</spine></package>""",
        )
    return output.getvalue()


def export_book(data, fmt, read_png):
    if fmt not in _TYPES:
        raise HTTPException(400, "导出格式仅支持 txt、md 或 epub")
    body = (
        _epub(data, read_png) if fmt == "epub" else _text(data, fmt == "md", read_png)
    )
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", data["book"]["title"])[:64] or "novel"
    return Response(
        body,
        media_type=_TYPES[fmt],
        headers={
            "Content-Disposition": f"attachment; filename=novel.{fmt}; filename*=UTF-8''{quote(name)}.{fmt}"
        },
    )
