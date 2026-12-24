"""命令行入口：python run.py <command>。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .adapters import ADAPTERS
from .config import Config
from .db import Store
from .pipeline import Pipeline
from .review import build_review
from .search import export_context, search
from .textutil import slugify


def _csv(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def cmd_collect(args: argparse.Namespace, config: Config, store: Store) -> int:
    if args.site:
        config.raw.setdefault("adapters", {}).setdefault("webchat", {})["sites"] = _csv(args.site)
    if args.limit:
        config.raw.setdefault("adapters", {}).setdefault("webchat", {})["limit_per_site"] = args.limit
    if getattr(args, "refresh_unknown", False):
        config.raw.setdefault("adapters", {}).setdefault("webchat", {})["refresh_unknown"] = True
    pipe = Pipeline(config, store)
    results = pipe.run(only=_csv(args.only) or None, skip=_csv(args.skip) or None)
    if not results:
        print("没有启用的适配器（检查 config.toml 的 [adapters.*] enabled）")
        return 1
    print(f"{'适配器':<14}{'对话':>6}{'笔记':>6}{'文件':>8}{'耗时':>8}")
    for r in results:
        print(f"{r['adapter']:<14}{r['conversations']:>6}{r['notes']:>6}{r['files']:>8}{r['seconds']:>7.1f}s")
        for w in r["warnings"]:
            print(f"    ! {w}")
        if r["error"]:
            print(f"    x 失败：{r['error']}")
    s = store.stats()
    print(f"\n库内合计：对话 {s['conversations']}（{s['messages']} 条消息）｜笔记 {s['notes']}｜文件 {s['files']}｜检索块 {s['chunks']}")
    return 0


def cmd_search(args: argparse.Namespace, config: Config, store: Store) -> int:
    hits = search(store, " ".join(args.query), limit=args.limit, entity_type=args.type or "", source=args.source or "")
    if args.json:
        print(json.dumps(hits, ensure_ascii=False, indent=2))
        return 0
    if not hits:
        print("没有命中。")
        return 0
    for i, h in enumerate(hits, 1):
        meta = [h.get("platform") or h["source"], h.get("date", "")[:16], h["type"]]
        if h.get("meta"):
            meta.append(h["meta"])
        print(f"{i}. {h.get('title') or '(无标题)'}  [{' · '.join(m for m in meta if m)}]")
        print(f"   {h.get('snippet', '').strip()}")
        loc = h.get("url") or h.get("path") or h.get("markdown") or ""
        if loc:
            print(f"   -> {loc}")
        if h.get("markdown") and h["markdown"] != loc:
            print(f"   -> 笔记 {h['markdown']}")
    return 0


def cmd_stats(args: argparse.Namespace, config: Config, store: Store) -> int:
    s = store.stats()
    print(f"对话 {s['conversations']}　消息 {s['messages']}　笔记 {s['notes']}　文件 {s['files']}　检索块 {s['chunks']}")
    for row in s["conversations_by_source"]:
        print(f"  - {row['source']}: {row['n']}")
    return 0


def cmd_review(args: argparse.Namespace, config: Config, store: Store) -> int:
    fname, content = build_review(store, days=args.days or config.review_days)
    path = config.reports_dir / fname
    path.write_text(content, encoding="utf-8")
    print(path)
    print()
    print(content)
    return 0


def cmd_export(args: argparse.Namespace, config: Config, store: Store) -> int:
    md = export_context(store, " ".join(args.query), limit=args.limit)
    out = args.output or str(config.reports_dir / f"context-{slugify(' '.join(args.query), 30)}.md")
    with open(out, "w", encoding="utf-8") as f:
        f.write(md)
    print(out)
    return 0


def cmd_reindex(args: argparse.Namespace, config: Config, store: Store) -> int:
    res = store.rebuild_index()
    print(f"已重建索引：{res['entities']} 个实体；文件类仅用已存摘录重建")
    return 0


def cmd_ingest(args: argparse.Namespace, config: Config, store: Store) -> int:
    """显式入库 agent 交来的对话文件（JSONL / JSON），逐条报告接受或跳过原因。"""
    from pathlib import Path

    from .adapters.webingest import load_records, record_to_conversation

    files: list[Path] = []
    for item in args.path:
        p = Path(item)
        if p.is_dir():
            files.extend(sorted(x for x in p.rglob("*") if x.is_file() and x.suffix.lower() in (".jsonl", ".json")))
        elif p.exists():
            files.append(p)
        else:
            print(f"找不到：{item}")
    if not files:
        print("没有可入库的文件。协议见 docs/AGENT_INGEST.md")
        return 1
    pipe = Pipeline(config, store)
    accepted = skipped = 0
    for path in files:
        for no, (rec, err) in enumerate(load_records(path), 1):
            if err:
                print(f"跳过 {path.name} 第{no}条：{err}")
                skipped += 1
                continue
            conv, err = record_to_conversation(rec)
            if err:
                print(f"跳过 {path.name} 第{no}条：{err}")
                skipped += 1
                continue
            pipe.handle_conversation(conv)
            print(f"已入库 {conv.id} | {conv.title} | {len(conv.messages)} 条消息")
            accepted += 1
    s = store.stats()
    print(f"\n接受 {accepted} 条，跳过 {skipped} 条。库内：对话 {s['conversations']}，笔记 {s['notes']}，文件 {s['files']}")
    return 0 if accepted or not skipped else 1


def cmd_reset(args: argparse.Namespace, config: Config, store: Store) -> int:
    if not args.yes:
        print("会删除该来源的库内记录、索引与 vault 里的对应 Markdown（raw 归档保留）。确认请加 --yes")
        return 1
    res = store.delete_source(args.source)
    removed = 0
    for rel in res["markdown_paths"]:
        p = config.vault_dir / rel
        if p.exists():
            p.unlink()
            removed += 1
    # 清掉空的来源目录
    print(f"已移除 {args.source}：对话 {res['conversations']}，笔记 {res['notes']}，文件 {res['files']}，Markdown {removed} 个。重新 collect 即可按最新规则重建。")
    return 0


def cmd_prune(args: argparse.Namespace, config: Config, store: Store) -> int:
    keep: set[str] = set()
    for table in ("conversations", "notes", "files"):
        for r in store.conn.execute(f"SELECT markdown_path FROM {table}"):
            if r[0]:
                keep.add(r[0])
    base = config.vault_dir
    removed = 0
    for sub in ("AI对话", "笔记", "文件索引"):
        d = base / sub
        if not d.exists():
            continue
        for p in d.rglob("*.md"):
            if p.relative_to(base).as_posix() not in keep:
                p.unlink()
                removed += 1
        for dd in sorted((x for x in d.rglob("*") if x.is_dir()), key=lambda x: -len(str(x))):
            try:
                dd.rmdir()
            except OSError:
                pass
    print(f"清理未被库引用的 Markdown：{removed} 个；保留 {len(keep)} 个")
    return 0


def cmd_login(args: argparse.Namespace, config: Config, store: Store) -> int:
    from .adapters.webchat import login
    return login(config, args.site)


def cmd_tag(args: argparse.Namespace, config: Config, store: Store) -> int:
    """个人域标注层：切段 / 导入判定 / 报告 / 图谱导出。"""
    from . import tagging

    action = args.tag_action
    if action == "build":
        res = tagging.build(store, config)
        print(f"切段 {res['segments']} 段；规则噪音 {res['rule_noise']} 条；"
              f"待判定 {res['pending_segments']} 段，分 {res['batches']} 个任务包 -> {Path(config.data_dir) / 'tag' / 'jobs'}")
        return 0
    if action == "import":
        if not args.path:
            print("用法：run.py tag import <jsonl...>（agent 交来的判定文件，一行一个段）")
            return 1
        total_acc = total_rej = 0
        for item in args.path:
            p = Path(item)
            if not p.exists():
                print(f"找不到：{item}")
                total_rej += 1
                continue
            res = tagging.import_labels(store, p)
            total_acc += res["accepted"]
            total_rej += res["rejected"]
            print(f"{p.name}: 接受 {res['accepted']}，拒绝 {res['rejected']}")
            for r in res["rejects"][:50]:
                print("   x " + r)
        print(f"合计接受 {total_acc}，拒绝 {total_rej}")
        return 0 if total_rej == 0 else 1
    if action == "report":
        rep = tagging.report(store)
        print(tagging._fmt_graph(rep))
        return 0
    if action == "report-doc":
        res = tagging.export_report(store, config)
        print(f"个人报告：{res['md']}")
        print(f"网页版：{res['html']}（含 {res['conclusions']} 条结论）")
        return 0
    if action == "graph":
        res = tagging.export_graph(store, config)
        print(f"图谱 JSON：{res['graph']}")
        print(f"图谱页面：{res['html']}")
        print(f"域主页目录：{res['pages_dir']}（{res['conversations_in_graph']} 段对话，域共现边 {res['domain_edges']}，结论 {res['conclusions']} 条）")
        return 0
    if action == "cards":
        if not args.path:
            print("用法：run.py tag cards <jsonl...>（会话卡：conversation_id/what/topics/insight/quotes）")
            return 1
        acc = rej = 0
        for item in args.path:
            p = Path(item)
            if not p.exists():
                print(f"找不到：{item}")
                rej += 1
                continue
            res = tagging.import_cards(store, p)
            acc += res["accepted"]
            rej += res["rejected"]
            print(f"{p.name}: 接受 {res['accepted']}，拒绝 {res['rejected']}")
            for r in res["rejects"][:50]:
                print("   x " + r)
        print(f"合计接受 {acc}，拒绝 {rej}")
        return 0 if rej == 0 else 1
    if action == "conclusion":
        if not args.path:
            print("用法：run.py tag conclusion <jsonl...>")
            return 1
        acc = rej = 0
        for item in args.path:
            p = Path(item)
            if not p.exists():
                print(f"找不到：{item}")
                rej += 1
                continue
            res = tagging.import_conclusions(store, p)
            acc += res["accepted"]
            rej += res["rejected"]
            print(f"{p.name}: 接受 {res['accepted']}，拒绝 {res['rejected']}")
            for r in res["rejects"][:50]:
                print("   x " + r)
        print(f"合计接受 {acc}，拒绝 {rej}")
        return 0 if rej == 0 else 1
    print("未知子命令：tag build | import | report | graph | conclusion")
    return 1


def cmd_doctor(args: argparse.Namespace, config: Config, store: Store) -> int:
    from .adapters.webchat import find_chrome, node_binary

    print(f"Python      {sys.version.split()[0]}")
    print(f"Node        {node_binary() or '未找到（网页采集需要 Node 22+）'}")
    print(f"Chrome      {find_chrome(config) or '未找到'}")
    print(f"数据目录    {config.data_dir}")
    print(f"Vault       {config.vault_dir}")
    print(f"交接目录    {config.inbox_dir / 'web'}（给 agent 投递网页对话 JSONL）")
    print("适配器：")
    for name in ADAPTERS:
        enabled = "on " if config.adapter_enabled(name) else "off"
        print(f"  [{enabled}] {name}")
    s = store.stats()
    print(f"库内：对话 {s['conversations']}｜笔记 {s['notes']}｜文件 {s['files']}｜块 {s['chunks']}")
    return 0


def cmd_serve(args: argparse.Namespace, config: Config, store: Store) -> int:
    """启动本地 HTTP 上下文 API。"""
    from .context import ContextService
    from .server import resolve_token, serve_forever

    service = ContextService.from_config(config)
    token, source = resolve_token(config, args.token)
    print(f"API token 来源：{source}")
    serve_forever(service, args.host, args.port, token)
    return 0


def cmd_mcp(args: argparse.Namespace, config: Config, store: Store) -> int:
    """以 MCP stdio server 运行（给支持 MCP 的 Agent 产品接入）。"""
    from .context import ContextService
    from .mcp_server import serve_stdio

    serve_stdio(ContextService.from_config(config))
    return 0


def cmd_context(args: argparse.Namespace, config: Config, store: Store) -> int:
    """直接在命令行取一个带证据的上下文包，用于调试 / 脚本。"""
    from .context import ContextService

    service = ContextService.from_config(config)
    sources = _csv(args.sources) or None
    kinds = _csv(args.kinds) or None
    result = service.get_context(
        " ".join(args.query), token_budget=args.budget, limit=args.limit,
        sources=sources, kinds=kinds, date_from=args.date_from, date_to=args.date_to,
        max_item_tokens=args.max_item_tokens,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result["context"], end="")
        print(
            f"\n[检索词: {', '.join(result['terms'])}｜证据 {result['evidence_count']} 条"
            f"｜候选 {result['candidate_count']} 条｜估算 {result['estimated_tokens']}/{result['token_budget']} tokens"
            f"｜截断: {result['truncated']}]"
        )
    return 0


def cmd_sources(args: argparse.Namespace, config: Config, store: Store) -> int:
    """查看统一上下文层的来源和覆盖状态。"""
    from .context import ContextService

    data = ContextService.from_config(config).list_sources()
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="run.py", description="个人知识库：采集 / 检索 / 回顾")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("collect", help="运行采集，把各来源归一化写入库与 vault")
    c.add_argument("--only", help="只跑这些适配器，逗号分隔：codex,claude_code,workbuddy,inbox,webingest,local_files,webchat,wechat")
    c.add_argument("--skip", help="跳过这些适配器，逗号分隔")
    c.add_argument("--site", help="只采这些网页站点：deepseek,gemini,chatgpt")
    c.add_argument("--limit", type=int, help="每站最多新采对话数")
    c.add_argument("--refresh-unknown", action="store_true", help="网页采集：只重采含 role=unknown 的对话（失败时用首页点击兜底）")
    c.set_defaults(func=cmd_collect)

    l = sub.add_parser("login", help="打开可见浏览器登录网页版 AI 站点（dedicated 模式用；system_link 走真实配置不用登录）")
    l.add_argument("site", help="站点名：deepseek / gemini / chatgpt")
    l.set_defaults(func=cmd_login)

    ing = sub.add_parser("ingest", help="入库 agent 交来的网页对话 JSONL/JSON（协议见 docs/AGENT_INGEST.md）")
    ing.add_argument("path", nargs="+", help="JSONL/JSON 文件或目录")
    ing.set_defaults(func=cmd_ingest)

    s = sub.add_parser("search", help="全文检索")
    s.add_argument("query", nargs="+")
    s.add_argument("-n", "--limit", type=int, default=10)
    s.add_argument("--type", choices=["conversation", "note", "file"], help="限定类型")
    s.add_argument("--source", help="限定来源，如 codex / web.deepseek")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_search)

    st = sub.add_parser("stats", help="库统计")
    st.set_defaults(func=cmd_stats)

    r = sub.add_parser("review", help="生成近 N 天回顾报告")
    r.add_argument("--days", type=int, default=0)
    r.set_defaults(func=cmd_review)

    e = sub.add_parser("export", help="导出某主题的上下文 Markdown，可直接喂给 AI")
    e.add_argument("query", nargs="+")
    e.add_argument("-n", "--limit", type=int, default=12)
    e.add_argument("-o", "--output")
    e.set_defaults(func=cmd_export)

    ri = sub.add_parser("reindex", help="从库内数据重建全文索引")
    ri.set_defaults(func=cmd_reindex)

    rs = sub.add_parser("reset", help="清掉某个来源的派生数据（库记录、索引、对应 Markdown），用于换解析规则后重建")
    rs.add_argument("--source", required=True, help="如 workbuddy / web.deepseek / local_files")
    rs.add_argument("--yes", action="store_true", help="确认执行")
    rs.set_defaults(func=cmd_reset)

    pr = sub.add_parser("prune", help="清理 vault 里未被库引用的 Markdown（reset 后收尾用）")
    pr.set_defaults(func=cmd_prune)

    d = sub.add_parser("doctor", help="环境与配置体检")
    d.set_defaults(func=cmd_doctor)

    t = sub.add_parser("tag", help="个人域标注层：build 切段出任务 / import 导入判定 / report 报告 / graph 导出可溯源图谱")
    tg = t.add_subparsers(dest="tag_action", required=True)
    tb = tg.add_parser("build", help="切段 + 规则去噪 + 生成待判定任务包")
    tb.set_defaults(func=cmd_tag)
    ti = tg.add_parser("import", help="校验并导入 agent 交来的判定 JSONL")
    ti.add_argument("path", nargs="*", help="判定 JSONL 文件")
    ti.set_defaults(func=cmd_tag)
    tr = tg.add_parser("report", help="覆盖率 / 各域段数 / 复核队列")
    tr.set_defaults(func=cmd_tag)
    trd = tg.add_parser("report-doc", help="生成个人报告 Markdown + HTML（总览/九域结论与证据/跨域观察/局限）")
    trd.set_defaults(func=cmd_tag)
    tgp = tg.add_parser("graph", help="导出 personal_graph.json、personal_graph.html 与 vault/我/ 域主页")
    tgp.set_defaults(func=cmd_tag)
    tc = tg.add_parser("conclusion", help="校验并导入结论卡 JSONL（每条结论带理论 + 证据原文）")
    tc.add_argument("path", nargs="*", help="结论 JSONL 文件")
    tc.set_defaults(func=cmd_tag)
    tcd = tg.add_parser("cards", help="导入会话卡 JSONL（逐段对话：聊了什么/主题/能得出什么结论/原话）")
    tcd.add_argument("path", nargs="*", help="会话卡 JSONL 文件")
    tcd.set_defaults(func=cmd_tag)

    sv = sub.add_parser("serve", help="启动本地 HTTP 上下文 API（任何 Agent / 程序可调用）")
    sv.add_argument("--host", default="127.0.0.1", help="监听地址，默认仅本机回环")
    sv.add_argument("--port", type=int, default=8765, help="端口，默认 8765")
    sv.add_argument("--token", help="Bearer token；默认读 SECOND_BRAIN_API_TOKEN 或 data/api_token（不存在则生成）")
    sv.set_defaults(func=cmd_serve)

    mc = sub.add_parser("mcp", help="启动 MCP stdio server，供任何支持 MCP 的 Agent 产品接入")
    mc.set_defaults(func=cmd_mcp)

    cx = sub.add_parser("context", help="命令行直接取带证据的上下文包（快速验证统一检索）")
    cx.add_argument("query", nargs="+")
    cx.add_argument("-n", "--limit", type=int, default=20, help="最多使用的证据条数，默认 20")
    cx.add_argument("--budget", type=int, default=4000, help="token 预算，默认 4000")
    cx.add_argument("--max-item-tokens", type=int, default=None, help="单条证据最多使用的 token 数")
    cx.add_argument("--sources", help="限定来源，逗号分隔，如 deepseek,wechat,local_files")
    cx.add_argument("--kinds", help="限定类型，逗号分隔：ai_chat,wechat,file,note")
    cx.add_argument("--date-from", help="起始日期 YYYY-MM-DD（含）")
    cx.add_argument("--date-to", help="结束日期 YYYY-MM-DD（含）")
    cx.add_argument("--json", action="store_true", help="输出完整 JSON")
    cx.set_defaults(func=cmd_context)

    src = sub.add_parser("sources", help="查看统一上下文层的来源、覆盖和数据状态")
    src.set_defaults(func=cmd_sources)
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    args = build_parser().parse_args(argv)
    config = Config.load()
    store = Store(config.db_path)
    try:
        return args.func(args, config, store)
    finally:
        store.close()
