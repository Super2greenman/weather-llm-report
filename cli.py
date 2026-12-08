"""命令行入口：不启动 Web 也能采集 / 生成日报，方便定时任务与压测。

用法：
    python cli.py init                 # 建库
    python cli.py collect              # 采集（默认断点续跑）
    python cli.py collect --fresh      # 忽略断点，全量重采
    python cli.py report               # 生成今日日报
    python cli.py report --date 2026-11-24 --force
    python cli.py stats                # 查看库内统计
    python cli.py llmtest               # 自检大模型是否接通
    python cli.py serve                # 启动 Web 服务
"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from app import config
from app.core import collector, db, report


def _print(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _mask(secret: str) -> str:
    if not secret:
        return "(未配置)"
    if len(secret) <= 8:
        return secret[:2] + "****"
    return f"{secret[:5]}****{secret[-4:]}（共 {len(secret)} 位）"


def _llmtest() -> int:
    """大模型连通性自检：配置 → 模型列表 → 真实流式调用。"""
    import time

    import requests

    from app.core import chat

    print("=" * 58)
    print("  大模型配置自检")
    print("=" * 58)
    print(f"  LLM_BASE_URL : {config.LLM_BASE_URL}")
    print(f"  LLM_MODEL    : {config.LLM_MODEL}")
    print(f"  LLM_API_KEY  : {_mask(config.LLM_API_KEY)}")

    if not config.LLM_API_KEY:
        print("\n  [未配置 Key] 系统会走本地规则引擎，功能可用但不调用大模型。")
        print("  填法：打开项目根目录的 .env，把 Key 粘到 LLM_API_KEY= 后面，再跑一次本命令。")
        print("  申请地址：https://platform.deepseek.com/api_keys")
        return 1

    headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"}

    # 1) 模型列表：确认当前 Key 能用，并顺便校验模型名是否有效
    print("\n[1/2] 查询可用模型列表…")
    try:
        resp = requests.get(f"{config.LLM_BASE_URL}/models",
                            headers=headers, timeout=config.LLM_TIMEOUT)
        if resp.status_code == 200:
            items = (resp.json() or {}).get("data") or []
            ids = [str(item.get("id")) for item in items if item.get("id")]
            print(f"      可用模型 {len(ids)} 个：{', '.join(ids[:8]) or '(空)'}")
            if ids and config.LLM_MODEL not in ids:
                print(f"      [警告] 配置的 {config.LLM_MODEL} 不在列表里，"
                      f"建议改成上面其中一个，否则调用可能 404。")
        else:
            print(f"      接口返回 HTTP {resp.status_code}，跳过列表检查（不影响后续测试）")
    except Exception as exc:  # 网络问题不阻断，后面还会再试一次
        print(f"      查询失败（{type(exc).__name__}: {exc}），继续测试对话")

    # 2) 真实流式调用：和用户点「发送」走的是同一条代码路径
    print("\n[2/2] 发起一次流式对话…")
    started = time.perf_counter()
    first_at = None
    chunks: list[str] = []
    try:
        stream = chat._llm_stream([
            {"role": "system", "content": "只回答一句话，不要寒暄。"},
            {"role": "user", "content": "用一句话说明你会怎么帮用户看天气出行。"},
        ])
        for piece in stream:
            if first_at is None:
                first_at = time.perf_counter()
            chunks.append(piece)
    except requests.HTTPError as exc:
        status = getattr(exc.response, "status_code", 0)
        print(f"      失败：HTTP {status}")
        hint = {
            401: "Key 无效或已删除，重建一个；注意不要带引号、前后不要有空格。",
            402: "账户余额不足，去 platform.deepseek.com 充值。",
            404: "模型名或路径不对：检查 LLM_MODEL 是否为 deepseek-flash，"
                 "LLM_BASE_URL 是否为 https://api.deepseek.com。",
            429: "触发限流，稍等再试。",
        }.get(status, "检查网络、代理（可设 HTTP_TRUST_ENV=1）与账户状态。")
        print(f"      原因：{hint}")
        try:
            print(f"      服务端原文：{exc.response.text[:300]}")
        except Exception:
            pass
        return 2
    except Exception as exc:
        print(f"      失败：{type(exc).__name__}: {exc}")
        print("      排查：能正常访问 deepseek 官网吗？公司网络可能需要设 HTTP_TRUST_ENV=1 走代理。")
        return 2

    text = "".join(chunks).strip()
    if not text:
        print("      服务端连通，但没有返回任何文字（可能是模型名不可用或参数被拒）。")
        return 2

    first_ms = (first_at - started) * 1000 if first_at else 0
    total_ms = (time.perf_counter() - started) * 1000
    print(f"\n      首字 {first_ms:.0f} ms · 总计 {total_ms:.0f} ms · "
          f"{len(text)} 字 / {len(chunks)} 段")
    print(f"      回答：{text[:120]}")
    print("\n  [通过] 大模型已接通，重启服务后页面右上角会显示 "
          f"「大模型 · {config.LLM_MODEL}」。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="天气采集与大模型日报系统")
    sub = parser.add_subparsers(dest="command", required=True)

    p_collect = sub.add_parser("collect", help="采集多城市天气")
    p_collect.add_argument("--fresh", action="store_true", help="忽略断点，全量重采")
    p_collect.add_argument("--no-resume", action="store_true", help="不读取断点文件")
    p_collect.add_argument("--verbose", action="store_true")

    p_report = sub.add_parser("report", help="生成日报")
    p_report.add_argument("--date", default=None)
    p_report.add_argument("--force", action="store_true")

    sub.add_parser("init", help="初始化数据库")
    sub.add_parser("stats", help="查看统计")
    sub.add_parser("selftest", help="用构造的异常数据自检校验规则")
    sub.add_parser("llmtest", help="自检大模型 Key / 模型名 / 流式调用是否可用")
    sub.add_parser("serve", help="启动 Web 服务")

    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if getattr(args, "verbose", False) else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    if args.command == "init":
        db.init_db()
        _print({"ok": True, "engine": config.DB_ENGINE})
        return 0

    if args.command == "stats":
        _print(db.stats())
        return 0

    if args.command == "selftest":
        from app.core.validate import validate
        from datetime import date

        today = date.today().isoformat()
        samples = [
            {"city": "样本-缺失", "city_code": "t1", "obs_date": today, "weather_day": "晴",
             "temp_high": None, "temp_low": 5, "humidity": 50},
            {"city": "样本-越界", "city_code": "t2", "obs_date": today, "weather_day": "晴",
             "temp_high": -88, "temp_low": 5, "humidity": 50},
            {"city": "样本-倒挂", "city_code": "t3", "obs_date": today, "weather_day": "晴",
             "temp_high": 5, "temp_low": 18, "humidity": 150},
            {"city": "样本-告警", "city_code": "t4", "obs_date": today, "weather_day": "晴",
             "temp_high": 40, "temp_low": 2, "humidity": 60},
            {"city": "样本-正常", "city_code": "t5", "obs_date": today, "weather_day": "多云",
             "temp_high": 22, "temp_low": 14, "humidity": 65},
        ]
        valid, isolated, summary = validate(samples, today)
        print(f"样本 {summary['total']} 条 → 有效 {summary['valid']} 条，隔离 {summary['isolated']} 条")
        for item in isolated:
            print(f"  [隔离] {item['city']}：{item['issue']}")
        for item in valid:
            print(f"  [有效] {item['city']}：{item['issue'] or '无异常'}")
        return 0

    if args.command == "llmtest":
        return _llmtest()

    if args.command == "collect":
        db.init_db()
        result = collector.run_collection(resume=not (args.fresh or args.no_resume), force=args.fresh)
        _print({k: v for k, v in result.items() if k != "validation"})
        return 0 if result.get("ok") else 1

    if args.command == "report":
        db.init_db()
        result = report.generate_report(args.date, force=args.force)
        print(result["markdown"][:600])
        print(f"\n[已保存] {result.get('path') or '(数据库)'}")
        return 0

    if args.command == "serve":
        import server
        server.main()
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
