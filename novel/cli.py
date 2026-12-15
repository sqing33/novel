"""墨卷命令行，所有业务操作由本地服务执行。"""

import argparse
import json
import sys
import time
from pathlib import Path
from urllib.parse import quote

import httpx

API = "http://127.0.0.1:8765/api/"
JOBS = {
    "plan": "生成章纲",
    "draft": "生成正文",
    "polish": "润色正文",
    "extract": "提取摘要与记忆",
    "batch": "从当前未定稿章开始续写，自动定稿并在同弧加章",
}


def positive(value: str) -> int:
    if not value.isdecimal() or int(value) < 1:
        raise argparse.ArgumentTypeError("章数必须为正整数")
    return int(value)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="novel",
        description=f"墨卷 · 请先启动本地服务 {API}，在网页中设置模型和密钥。",
        epilog="示例：novel init 雾港 → novel draft 章节ID → novel read 章节ID。各命令加 -h 查看参数。",
        allow_abbrev=False,
    )
    common = argparse.ArgumentParser(add_help=False)
    for target in (root, common):
        target.add_argument(
            "--json",
            action="store_true",
            default=argparse.SUPPRESS,
            help="输出 JSON，供脚本使用",
        )
    commands = root.add_subparsers(
        dest="command", title="可用命令", required=True, metavar="命令"
    )

    def command(name, help_text, target=None):
        p = commands.add_parser(
            name,
            help=help_text,
            description=help_text,
            parents=[common],
            allow_abbrev=False,
        )
        if target:
            p.add_argument("id", metavar=target + "ID")
        return p

    command("list", "列出书籍")
    p = command("init", "新建书籍，默认同时创建第一卷、第一弧和第一章")
    p.add_argument("title", metavar="书名")
    for key, label in [
        ("premise", "故事梗概"),
        ("genre", "题材"),
        ("rules", "世界规则"),
        ("style", "文风"),
    ]:
        p.add_argument("--" + key, default="", help=label)
    p.add_argument("--empty", action="store_true", help="仅建书，不创建卷、弧和章")
    command("show", "查看书籍目录和运行记录", "书籍")
    command("usage", "查看全书用量和费用", "书籍")
    p = command("add", "在指定故事弧末尾加章", "书籍")
    p.add_argument("title", metavar="章名")
    p.add_argument("--arc", metavar="故事弧ID", help="默认使用最后一个故事弧")
    p = command("export", "导出全书到新文件，已有文件不会覆盖", "书籍")
    p.add_argument("format", choices=("md", "txt", "epub"))
    p.add_argument("path", type=Path, metavar="目标文件")

    for name, label in [
        ("read", "读取稿件，--json 返回完整章节"),
        ("write", "写入稿件，使用 UTF-8 文本"),
    ]:
        p = command(name, label, "章节")
        p.add_argument(
            "--field",
            choices=("content", "plan", "summary", "title", "changes"),
            default="content",
            help="默认正文，changes 使用 JSON 数组",
        )
        if name == "write":
            p.add_argument(
                "source", metavar="文件", help="文件路径，或用 - 从标准输入读取"
            )
    command("context", "查看生成上下文、记忆和被裁剪的内容", "章节")
    command("history", "查看章节历史版本", "章节")
    command("check", "检查章节，有错误时退出码为 1", "章节")
    command("commit", "提交章节定稿", "章节")
    for name, label in JOBS.items():
        p = command(name, label, "章节")
        p.add_argument("--instruction", help="追加写作要求")
        if name == "polish":
            p.add_argument(
                "--selection",
                required=True,
                help="当前正文中待润色的原文，结果仅供预览",
            )
        if name == "batch":
            p.add_argument(
                "--count", type=positive, required=True, help="续写章数（含当前章）"
            )
            p.add_argument(
                "--yes", action="store_true", required=True, help="确认自动续写并定稿"
            )
    command("run", "查看运行详情", "运行").add_argument(
        "--wait", action="store_true", help="等待至运行结束"
    )
    command("stop", "停止运行", "运行")
    command("retry", "重试运行", "运行").add_argument(
        "--yes", action="store_true", help="确认重试自动定稿的批量任务"
    )
    for name in (*JOBS, "retry"):
        commands.choices[name].add_argument(
            "--no-wait", action="store_true", help="返回运行 ID 和初始状态，不等待完成"
        )
    for name in (*JOBS, "commit", "write"):
        commands.choices[name].add_argument(
            "--rev", type=int, help="指定预期章节版本，默认读取最新版本"
        )
    return root


def segment(value: str) -> str:
    if not value.strip() or value in (".", ".."):
        raise ValueError("ID 无效")
    return quote(value, safe="")


def initialize(client, args):
    fields = {
        key: getattr(args, key)
        for key in ("title", "premise", "genre", "rules", "style")
    }
    book = client.post("books", json=fields).raise_for_status().json()
    result = {"book": book}
    if args.empty:
        return result
    base = f"books/{segment(book['id'])}"
    try:
        volume = (
            client.post(f"{base}/volumes", json={"title": "第一卷", "outline": ""})
            .raise_for_status()
            .json()
        )
        arc = (
            client.post(
                f"{base}/arcs",
                json={
                    "title": "第一弧",
                    "outline": "",
                    "volume_id": volume["id"],
                },
            )
            .raise_for_status()
            .json()
        )
        chapter = (
            client.post(
                f"{base}/chapters",
                json={
                    "title": "第一章",
                    "arc_id": arc["id"],
                },
            )
            .raise_for_status()
            .json()
        )
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        print(
            f"书籍已创建，目录初始化未完成，请先查看 novel show {book['id']}。",
            file=sys.stderr,
        )
        raise
    return dict(result, volume=volume, arc=arc, chapter=chapter)


def run_result(client, run, wait):
    if wait and run["status"] == "running":
        path = f"runs/{segment(run['id'])}"
        print(
            f"运行 {run['id']}，Ctrl+C 仅退出等待。停止任务请用 novel stop {run['id']}",
            file=sys.stderr,
        )
        while run["status"] == "running":
            time.sleep(1)
            run = client.get(path).raise_for_status().json()
    return run


def execute(client, args):
    cmd = args.command
    if cmd == "list":
        return client.get("books").raise_for_status().json()
    if cmd == "init":
        return initialize(client, args)
    ident = segment(args.id)
    book = f"books/{ident}"
    if cmd in ("show", "usage"):
        detail = client.get(book).raise_for_status().json()
        return detail if cmd == "show" else detail["usage"]
    if cmd == "add":
        arc = args.arc
        if arc is None:
            arcs = client.get(book).raise_for_status().json()["arcs"]
            if not arcs:
                raise ValueError("本书还没有故事弧，请先在网页中创建。")
            arc = arcs[-1]["id"]
        return (
            client.post(f"{book}/chapters", json={"title": args.title, "arc_id": arc})
            .raise_for_status()
            .json()
        )
    if cmd == "export":
        data = client.get(f"{book}/export/{args.format}").raise_for_status().content
        with args.path.open("xb") as output:
            output.write(data)
        return {"path": str(args.path), "bytes": len(data)}
    if cmd in ("run", "stop", "retry"):
        path = f"runs/{ident}"
        if cmd == "run":
            return run_result(
                client, client.get(path).raise_for_status().json(), args.wait
            )
        if (
            cmd == "retry"
            and not args.yes
            and client.get(path).raise_for_status().json()["kind"] == "batch"
        ):
            raise ValueError("重试批量续写会自动定稿，请加 --yes 确认。")
        run = client.post(f"{path}/{cmd}").raise_for_status().json()
        return run_result(client, run, cmd == "retry" and not args.no_wait)

    chapter = f"chapters/{ident}"
    if cmd == "read":
        return client.get(chapter).raise_for_status().json()
    if cmd in ("history", "context"):
        return client.get(f"{chapter}/{cmd}").raise_for_status().json()
    if cmd == "check":
        return client.post(f"{chapter}/check").raise_for_status().json()
    rev = (
        args.rev
        if args.rev is not None
        else client.get(chapter).raise_for_status().json()["rev"]
    )
    if cmd == "write":
        text = (
            sys.stdin.read()
            if args.source == "-"
            else Path(args.source).read_text(encoding="utf-8-sig")
        )
        value = json.loads(text) if args.field == "changes" else text
        if args.field == "changes" and not isinstance(value, list):
            raise ValueError("changes 必须为 JSON 数组，每条记忆需包含原文引句 quote。")
        return (
            client.patch(chapter, json={"rev": rev, args.field: value})
            .raise_for_status()
            .json()
        )
    if cmd == "commit":
        return (
            client.post(f"{chapter}/commit", json={"rev": rev})
            .raise_for_status()
            .json()
        )
    payload = {"kind": cmd, "rev": rev}
    if args.instruction:
        payload["instruction"] = args.instruction
    if cmd == "polish":
        payload["selection"] = args.selection
    if cmd == "batch":
        payload["count"] = args.count
    run = client.post(f"{chapter}/runs", json=payload).raise_for_status().json()
    return run_result(client, run, not args.no_wait)


def display(args, result):
    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False))
    elif args.command == "list":
        print(
            "\n".join(f"{b['id']}  {b['title']}" for b in result)
            or "暂无书籍。使用 novel init 书名 新建。"
        )
    elif args.command == "show":
        print(f"《{result['book']['title']}》 {result['book']['id']}")
        for volume in result["volumes"]:
            print(f"卷 {volume['id']}  {volume['title']}")
        for arc in result["arcs"]:
            print(f"弧 {arc['id']}  {arc['title']}（卷 {arc['volume_id']}）")
        for ch in result["chapters"]:
            print(
                f"第{ch['idx']}章 {ch['title']}  {ch['id']}（弧 {ch['arc_id']}，{ch['status']}，版本 {ch['rev']}）"
            )
        for run in result["runs"]:
            print(
                f"运行 {run['id']}  {run['kind']}  {run['status']}（章 {run['chapter_id']}）"
            )
    elif args.command == "read" and args.field != "changes":
        sys.stdout.write(result[args.field])
    else:
        if args.command == "read":
            result = result[args.field]
        print(json.dumps(result, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        with httpx.Client(base_url=API, timeout=30, trust_env=False) as client:
            result = execute(client, args)
        display(args, result)
        if args.command == "check" and result["errors"]:
            return 1
        if args.command in (*JOBS, "run", "retry") and result["status"] in (
            "failed",
            "stopped",
            "interrupted",
        ):
            return 1
        return 0
    except KeyboardInterrupt:
        return 130
    except httpx.HTTPStatusError as exc:
        response = exc.response
        try:
            detail = response.json().get("detail")
        except (ValueError, AttributeError):
            detail = None
        print(
            f"服务错误 {response.status_code}：{detail or response.reason_phrase}",
            file=sys.stderr,
        )
    except httpx.RequestError as exc:
        print(f"本地服务请求失败，请检查 {API} 是否可用。{exc}", file=sys.stderr)
    except FileExistsError as exc:
        print(f"目标文件已存在，拒绝覆盖：{exc.filename}", file=sys.stderr)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"操作失败：{exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
