"""墨卷命令行，所有业务操作由本地服务执行。"""

import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import quote

import httpx

API = (os.environ.get("NOVEL_API") or "http://127.0.0.1:8765").rstrip("/") + "/api/"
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


def chapter_list(value: str) -> list[int]:
    try:
        parts = [int(item.strip()) for item in value.replace("，", ",").split(",") if item.strip()]
    except ValueError:
        raise argparse.ArgumentTypeError("章节号请使用逗号分隔的正整数，如 339,343") from None
    if not parts or any(item < 1 for item in parts):
        raise argparse.ArgumentTypeError("章节号请使用逗号分隔的正整数，如 339,343")
    return sorted(set(parts))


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
    p = command("diagnose", "调用模型诊断指定章节，输出结构化问题清单", "章节")
    p.add_argument("--instruction", help="补充诊断关注点")
    p.add_argument("--no-wait", action="store_true", help="返回运行 ID 和初始状态，不等待完成")
    p = command("fix", "一键修复指定章节：按问题清单局部改写或整章重生成，并自动复审", "章节")
    p.add_argument("--mode", choices=("auto", "local", "regenerate"), default="auto", help="修复方式，默认按诊断建议自动选择")
    p.add_argument("--attempts", type=int, choices=range(1, 6), default=4, help="修复重试上限，默认 4 次")
    p.add_argument("--instruction", help="补充修复要求")
    p.add_argument("--no-wait", action="store_true", help="返回运行 ID 和初始状态，不等待完成")
    command("repairs", "查看章节的修复记录", "章节")
    p = command("flag", "标记章节待处理", "章节")
    p.add_argument("--reason", default="", help="标记原因")
    command("unflag", "取消章节标记", "章节")
    p = command("scan", "批量诊断书籍章节，输出结构化问题清单", "书籍")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--chapters", type=chapter_list, help="章节号列表，如 339,343,346,351")
    group.add_argument("--flagged", action="store_true", help="诊断已标记章节")
    group.add_argument("--unfinal", action="store_true", help="诊断未定稿或待复核章节")
    group.add_argument("--all", action="store_true", help="诊断全书章节")
    p.add_argument("--instruction", help="补充诊断关注点")
    p.add_argument("--no-wait", action="store_true", help="返回运行 ID 和初始状态，不等待完成")
    command("issues", "查看书籍最新问题清单", "书籍")
    p = command("repair", "批量修复书籍中已标记或指定的章节", "书籍")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--flagged", action="store_true", help="批量修复已标记章节")
    group.add_argument("--chapters", type=chapter_list, help="章节号列表，如 339,343")
    p.add_argument("--mode", choices=("auto", "local", "regenerate"), default="auto", help="修复方式")
    p.add_argument("--attempts", type=int, choices=range(1, 6), default=4, help="每章修复重试上限")
    p.add_argument("--instruction", help="补充修复要求")
    p.add_argument("--no-wait", action="store_true", help="返回运行 ID 和初始状态，不等待完成")
    command("rollback", "回滚一次修复，恢复修复前原件", "修复记录")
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
    if cmd == "rollback":
        return client.post(f"repairs/{ident}/rollback").raise_for_status().json()
    if cmd in ("scan", "issues", "repair"):
        if cmd == "issues":
            return client.get(f"{book}/issues").raise_for_status().json()
        payload = {}
        if cmd == "scan":
            if args.chapters:
                payload["chapters"] = args.chapters
            elif args.all:
                payload["scope"] = "all"
            elif args.unfinal:
                payload["scope"] = "unfinal"
            else:
                payload["scope"] = "flagged"
            if args.instruction:
                payload["instructions"] = args.instruction
            endpoint = f"{book}/diagnose"
        else:
            if args.chapters:
                payload["chapters"] = args.chapters
            payload["mode"] = args.mode
            payload["max_attempts"] = args.attempts
            if args.instruction:
                payload["instructions"] = args.instruction
            endpoint = f"{book}/repair"
        run = client.post(endpoint, json=payload).raise_for_status().json()
        run = run_result(client, run, not args.no_wait)
        if args.no_wait or run["status"] == "running":
            return run
        if cmd == "scan":
            return {
                "run": run,
                "issues": client.get(f"{book}/issues").raise_for_status().json(),
            }
        repairs = client.get(f"{book}/repairs").raise_for_status().json()
        return {
            "run": run,
            "repairs": [item for item in repairs if item.get("run_id") == run["id"]],
        }

    chapter = f"chapters/{ident}"
    if cmd == "read":
        return client.get(chapter).raise_for_status().json()
    if cmd in ("history", "context"):
        return client.get(f"{chapter}/{cmd}").raise_for_status().json()
    if cmd == "check":
        return client.post(f"{chapter}/check").raise_for_status().json()
    if cmd == "repairs":
        return client.get(f"{chapter}/repairs").raise_for_status().json()
    if cmd in ("flag", "unflag"):
        payload = {"flagged": cmd == "flag"}
        if cmd == "flag":
            payload["reason"] = args.reason
        return client.post(f"{chapter}/flag", json=payload).raise_for_status().json()
    if cmd in ("diagnose", "fix"):
        if cmd == "diagnose":
            payload = {}
            if args.instruction:
                payload["instructions"] = args.instruction
            endpoint = f"{chapter}/diagnose"
        else:
            payload = {"mode": args.mode, "max_attempts": args.attempts}
            if args.instruction:
                payload["instructions"] = args.instruction
            endpoint = f"{chapter}/repair"
        run = client.post(endpoint, json=payload).raise_for_status().json()
        run = run_result(client, run, not args.no_wait)
        if args.no_wait or run["status"] == "running":
            return run
        if cmd == "diagnose":
            return {
                "run": run,
                "report": client.get(f"{chapter}/diagnosis").raise_for_status().json(),
            }
        repairs = client.get(f"{chapter}/repairs").raise_for_status().json()
        match = next((item for item in repairs if item.get("run_id") == run["id"]), None)
        return {"run": run, "repair": match or (repairs[0] if repairs else None)}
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


SEVERITY_LABEL = {"high": "高", "medium": "中", "low": "低"}
FIX_LABEL = {"local": "局部改写", "regenerate": "整章重生成"}
REPAIR_LABEL = {
    "fixed": "已修复并通过复审",
    "clean": "无需修复",
    "failed": "未通过",
    "running": "进行中",
    "stopped": "已停止",
}


def render_issues(issues, *, indent=""):
    lines = []
    for issue in issues:
        severity = SEVERITY_LABEL.get(issue.get("severity"), issue.get("severity", ""))
        paragraph = issue.get("paragraph") or 0
        location = f"第{paragraph}段" if paragraph else "全章"
        fix = FIX_LABEL.get(issue.get("fix"), issue.get("fix", ""))
        lines.append(indent + f"[{severity}] {issue.get('type', '其他')} · {location} · 建议{fix}")
        lines.append(indent + f"  问题：{issue.get('message', '')}")
        if issue.get("quote"):
            lines.append(indent + f"  原文：{issue['quote']}")
        if issue.get("evidence"):
            lines.append(
                indent
                + f"  依据：第{issue.get('other', 0)}章「{issue['evidence']}」"
            )
        lines.append(indent + f"  修法：{issue.get('suggestion', '')}")
    return lines


def render_report(entry, prefix="第"):
    idx = entry.get("chapter_idx") or entry.get("idx")
    title = entry.get("title", "")
    lines = [f"{prefix}{idx}章 {title}".strip()]
    if entry.get("stale"):
        lines.append("  诊断基于旧版本，建议重新诊断。")
    if entry.get("summary"):
        lines.append(f"  判断：{entry['summary']}")
    issues = entry.get("issues", [])
    if not issues:
        lines.append("  未检出问题。")
    else:
        lines.extend(render_issues(issues, indent="  "))
    return lines


def render_repair(record):
    label = REPAIR_LABEL.get(record.get("status"), record.get("status", ""))
    lines = [
        (
            f"修复 {record.get('id')} · 第{record.get('chapter_idx')}章 · {label} · "
            f"{record.get('attempts', 0)}/{record.get('max_attempts', 0)} 次 · "
            f"版本 {record.get('before_rev')} → {record.get('after_rev')}"
        )
    ]
    if record.get("rolled_back"):
        lines.append(f"  已于 {record['rolled_back']} 回滚")
    if record.get("error"):
        lines.append(f"  错误：{record['error']}")
    for step in record.get("steps", []):
        action = step.get("action", "")
        lines.append(
            f"  第 {step.get('attempt')} 次：{action} · 修订 {len(step.get('issue_ids', []))} 个问题"
        )
        if action == "local":
            for item in step.get("replacements", []):
                lines.append(f"    · 第{item.get('paragraph')}段改写")
        if step.get("after_chars"):
            lines.append(f"    · 重生成后 {step['after_chars']} 字，版本 {step.get('after_rev')}")
    remaining = record.get("issues_after") or []
    if remaining:
        if record.get("status") == "fixed":
            lines.append("  本次诊断问题已修复；复审另发现以下问题（已保留标记供下一轮处理）：")
        else:
            lines.append("  修复后仍存问题：")
        lines.extend(render_issues(remaining, indent="    "))
    elif record.get("status") in ("fixed", "clean"):
        lines.append("  复审通过，无剩余问题。")
    return lines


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
    elif args.command in ("diagnose", "scan", "fix", "repair") and "run" not in result:
        print(
            f"运行 {result['id']} · {result.get('kind')} · {result.get('status')}\n"
            f"{result.get('progress', '')}"
        )
        if result.get("error"):
            print(f"错误：{result['error']}")
    elif args.command == "diagnose":
        run = result["run"]
        print(f"运行 {run['id']} · {run.get('status')} · {run.get('progress', '')}")
        for line in render_report(result["report"]):
            print(line)
    elif args.command == "scan":
        run = result["run"]
        print(f"运行 {run['id']} · {run.get('status')} · {run.get('progress', '')}")
        if run.get("error"):
            print(f"错误：{run['error']}")
        data = result["issues"]
        print(
            f"共 {len(data.get('chapters', []))} 章有诊断记录，"
            f"需修复问题 {data.get('blocking_issues', 0)} 个，已标记 {data.get('flagged_count', 0)} 章。"
        )
        for entry in data.get("chapters", []):
            for line in render_report(entry):
                print(line)
    elif args.command == "issues":
        for entry in result.get("chapters", []):
            for line in render_report(entry):
                print(line)
        if not result.get("chapters"):
            print("暂无诊断记录。")
    elif args.command == "fix":
        run = result["run"]
        print(f"运行 {run['id']} · {run.get('status')} · {run.get('progress', '')}")
        if run.get("error"):
            print(f"错误：{run['error']}")
        if result.get("repair"):
            for line in render_repair(result["repair"]):
                print(line)
    elif args.command == "repair":
        run = result["run"]
        print(f"运行 {run['id']} · {run.get('status')} · {run.get('progress', '')}")
        if run.get("error"):
            print(f"错误：{run['error']}")
        for record in result.get("repairs", []):
            for line in render_repair(record):
                print(line)
    elif args.command == "repairs":
        if not result:
            print("暂无修复记录。")
        for record in result:
            for line in render_repair(record):
                print(line)
    elif args.command == "rollback":
        print(f"已回滚修复 {result['id']}，章节版本恢复为 {result.get('after_rev')}。")
    elif args.command in ("flag", "unflag"):
        print(
            f"第{result['chapter_idx']}章：{'已标记' if result['flagged'] else '未标记'}"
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
        if (
            args.command in ("diagnose", "scan", "fix", "repair")
            and "run" not in result
            and result.get("status") in ("failed", "stopped", "interrupted")
        ):
            return 1
        if args.command in ("diagnose", "scan"):
            run = (result or {}).get("run") if isinstance(result, dict) else None
            if run and run.get("status") in ("failed", "stopped", "interrupted"):
                return 1
        if args.command in ("fix", "repair"):
            run = result.get("run") or {}
            if run.get("status") in ("failed", "stopped", "interrupted"):
                return 1
            if args.command == "fix":
                record = result.get("repair") or {}
                if record.get("status") == "failed":
                    return 1
            else:
                if any(item.get("status") == "failed" for item in result.get("repairs", [])):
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
