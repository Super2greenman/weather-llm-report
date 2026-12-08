"""Flask 应用：对外提供 REST 接口 + 前端静态页面。"""
from __future__ import annotations

import csv
import io
import json
import logging
import socket
import sys
import threading
import time
from datetime import date, datetime, timedelta
from logging.handlers import RotatingFileHandler

from flask import (Flask, Response, jsonify, request, send_from_directory,
                   stream_with_context)

from app import config
from app.core import chat, citysearch, collector, db, report, scheduler


def _flask_version() -> tuple:
    """返回 (主次版本元组, 原始版本号字符串)。"""
    raw = ""
    try:
        from importlib.metadata import version as _pkg_version
        raw = _pkg_version("flask")
    except Exception:
        raw = getattr(__import__("flask"), "__version__", "0.0")
    parts = []
    for chunk in raw.split(".")[:2]:
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 2:
        parts.append(0)
    return tuple(parts), raw


FLASK_VERSION, FLASK_VERSION_RAW = _flask_version()
# 本项目的路由写法（@app.get / @app.post）与 JSON 配置需要 Flask >= 2.0
if FLASK_VERSION < (2, 0):
    print()
    print("=" * 60)
    print(f"  Flask 版本过低：{FLASK_VERSION_RAW}，本项目需要 2.0 及以上。")
    print()
    print("  这个 Python 是：", sys.executable)
    print()
    print("  三种解决办法，任选一种：")
    print("    1) 升级当前环境的 Flask：")
    print("         python -m pip install -U \"flask>=2.2\"")
    print("    2) 换一个已装好新版 Flask 的解释器直接运行 server.py")
    print("    3) 直接双击 run.bat —— 它会自动跳过版本过低的 Python")
    print("=" * 60)
    print()
    sys.exit(3)

_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
logging.basicConfig(level=logging.INFO, format=_FORMAT, datefmt="%H:%M:%S")

# 同时写一份文件日志，便于启动失败后排查（logs/app.log）
try:
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    _file_handler = RotatingFileHandler(
        config.LOG_DIR / "app.log", maxBytes=2 * 1024 * 1024,
        backupCount=3, encoding="utf-8",
    )
    _file_handler.setFormatter(logging.Formatter(_FORMAT))
    _file_handler.setLevel(logging.INFO)
    logging.getLogger().addHandler(_file_handler)
except Exception as exc:  # 日志文件写不了也不该拖垮服务
    print(f"[警告] 无法写入日志文件：{exc}")

log = logging.getLogger("web")


def _port_in_use(host: str, port: int) -> bool:
    """尝试绑定端口，判断是否已被占用。

    注意：这里绝对不能设 SO_REUSEADDR —— Windows 下该选项允许重复绑定
    已被占用的地址，会让探测恒为「空闲」，反而掩盖端口冲突。
    """
    probe_host = "" if host in ("0.0.0.0", "::") else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((probe_host, port))
            return False
        except OSError:
            return True

app = Flask(__name__, static_folder=str(config.STATIC_DIR), static_url_path="/static")
app.config["JSON_AS_ASCII"] = False          # Flask < 2.3 生效
if hasattr(app, "json"):                     # Flask >= 2.2 生效
    app.json.ensure_ascii = False


# ---------------------------------------------------------------- 工具
def jsonable(value):
    """MySQL 会返回 date/datetime/Decimal，统一转成可序列化类型。"""
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat() if isinstance(value, date) and not isinstance(value, datetime) \
            else value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, float) and value.is_integer():
        return value
    return value


def ok(payload=None, **extra):
    body = {"ok": True}
    if payload is not None:
        body["data"] = jsonable(payload)
    body.update(jsonable(extra))
    return jsonify(body)


def fail(message: str, code: int = 400):
    return jsonify({"ok": False, "message": message}), code


# ---------------------------------------------------------------- 页面
@app.get("/")
def index():
    return send_from_directory(str(config.WEB_DIR / "templates"), "index.html")


@app.get("/favicon.ico")
def favicon():
    return Response(status=204)


@app.get("/api/health")
def health():
    return ok({
        "engine": config.DB_ENGINE,
        "llm_configured": bool(config.LLM_API_KEY),
        "llm_model": config.LLM_MODEL if config.LLM_API_KEY else None,
        "scheduler": {"enabled": config.SCHEDULER_ENABLED,
                      "collect_at": config.COLLECT_AT, "report_at": config.REPORT_AT},
        "server_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    })


@app.get("/api/cities")
def cities():
    return ok(config.CITIES)


@app.get("/api/cities/search")
def cities_search():
    """城市搜索：支持任意城市名/拼音，返回可用的城市编码。"""
    keyword = (request.args.get("q") or "").strip()
    if len(keyword) < 1:
        return ok([], keyword=keyword)
    limit = min(int(request.args.get("limit", 8)), 20)
    results = citysearch.search(keyword, limit=limit)
    # 标注哪些城市库里已有数据，前端可以省一次请求
    codes = {r["city_code"] for r in db.latest_by_city()}
    for item in results:
        item["has_data"] = item["code"] in codes
    return ok(results, keyword=keyword)


@app.get("/api/city/<code>")
def city_detail(code: str):
    """单城市详情：城市信息 + 七天数据 + 是否已过时。"""
    today = date.today()
    start = today.isoformat()
    end = (today + timedelta(days=6)).isoformat()
    rows = db.query_records(city_code=code, start=start, end=end, limit=50)
    if not rows:
        rows = db.query_records(city_code=code, limit=7)
        rows = [r for r in rows if r["obs_date"] >= (today - timedelta(days=1)).isoformat()]
    rows.sort(key=lambda r: r["obs_date"])
    name = rows[0]["city"] if rows else code
    fetched_at = rows[0]["fetched_at"] if rows else None

    stale = True
    if fetched_at:
        try:
            last = datetime.strptime(fetched_at, "%Y-%m-%d %H:%M:%S")
            stale = (datetime.now() - last).total_seconds() > config.CITY_STALE_HOURS * 3600
        except ValueError:
            stale = True

    return ok({
        "city": name,
        "city_code": code,
        "has_data": bool(rows),
        "stale": stale,
        "fetched_at": fetched_at,
        "days": rows,
        "today": start,
    })


@app.post("/api/city/<code>/collect")
def city_collect(code: str):
    """按需采集某个城市（用户搜索到库里没有的城市时调用）。"""
    body = request.json or {}
    name = (body.get("name") or "").strip()
    if not name:
        found = citysearch.search(code, limit=1)
        name = found[0]["name"] if found and found[0]["code"] == code else code
    result = collector.collect_one({"code": code, "name": name})
    if not result.get("ok"):
        return fail(result.get("message") or "采集失败", 502)
    return ok(result)


@app.get("/api/overview")
def overview():
    stats = db.stats()
    latest = db.latest_by_city()
    today = date.today().isoformat()
    upcoming = db.query_records(start=today, limit=2000)
    dates = sorted({r["obs_date"] for r in upcoming})
    return ok({
        "stats": stats,
        "latest": latest,
        "cities": config.CITIES,
        "dates": dates,
        "today": today,
    })


@app.get("/api/weather")
def weather():
    city_code = request.args.get("city") or None
    status = request.args.get("status") or None
    start = request.args.get("start") or None
    end = request.args.get("end") or None
    limit = min(int(request.args.get("limit", 500)), 3000)
    rows = db.query_records(city_code=city_code, status=status,
                            start=start, end=end, limit=limit)
    return ok(rows, total=len(rows))


@app.get("/api/series")
def series():
    """按城市聚合的连续日期序列，供前端趋势图使用。"""
    days = min(int(request.args.get("days", 7)), 15)
    start = request.args.get("start") or date.today().isoformat()
    end = (date.fromisoformat(start) + timedelta(days=days - 1)).isoformat()
    rows = db.query_records(start=start, end=end, limit=3000)
    grouped: dict[str, dict] = {}
    for row in rows:
        item = grouped.setdefault(row["city_code"], {
            "city": row["city"], "city_code": row["city_code"], "days": [],
        })
        item["days"].append(row)
    out = []
    order = {c["code"]: i for i, c in enumerate(config.CITIES)}
    for item in grouped.values():
        item["days"].sort(key=lambda r: r["obs_date"])
        out.append(item)
    out.sort(key=lambda x: order.get(x["city_code"], 99))
    return ok({"start": start, "end": end, "cities": out})


@app.post("/api/collect")
def collect():
    if collector.STATE.get("running"):
        return fail("采集任务正在运行，请稍候", 409)
    resume = request.json.get("resume", True) if request.is_json else True
    force = request.json.get("force", False) if request.is_json else False

    def _run():
        try:
            collector.run_collection(resume=resume, force=force)
        except Exception:
            log.exception("采集失败")

    threading.Thread(target=_run, name="collect-api", daemon=True).start()
    return ok(message="采集任务已启动", resume=resume, force=force)


@app.get("/api/collect/status")
def collect_status():
    state = dict(collector.STATE)
    checkpoint = collector.load_checkpoint()
    state["checkpoint"] = checkpoint
    return ok(state)


@app.get("/api/runs")
def runs():
    limit = min(int(request.args.get("limit", 20)), 100)
    return ok(db.list_runs(limit))


@app.get("/api/reports")
def reports():
    limit = min(int(request.args.get("limit", 30)), 100)
    return ok(db.list_reports(limit))


@app.get("/api/reports/<report_date>")
def report_detail(report_date: str):
    try:
        date.fromisoformat(report_date)
    except ValueError:
        return fail("日期格式应为 YYYY-MM-DD")
    row = db.get_report(report_date)
    if not row:
        return fail("该日期还没有日报", 404)
    return ok(row)


@app.post("/api/reports")
def report_generate():
    body = request.json or {}
    report_date = body.get("date") or date.today().isoformat()
    force = bool(body.get("force", False))
    try:
        result = report.generate_report(report_date, force=force)
    except Exception as exc:
        log.exception("日报生成失败")
        return fail(str(exc), 500)
    return ok({k: v for k, v in result.items() if k != "context"})


_last_chat_purge = 0.0
_purge_lock = threading.Lock()


def _maybe_purge_chat(force: bool = False) -> None:
    """定期回收过期会话记录。

    正常关闭页面时前端会主动清空，这里兜住异常退出（关浏览器、断网、
    任务管理器结束进程）留下的残留，避免 chat_messages 越积越多。
    """
    global _last_chat_purge
    now = time.time()
    with _purge_lock:
        if not force and now - _last_chat_purge < 600:
            return
        _last_chat_purge = now
    try:
        removed = db.purge_stale_chat_sessions()
        if removed:
            log.info("回收过期对话记录 %s 条", removed)
    except Exception:
        log.warning("回收过期对话记录失败", exc_info=True)


@app.get("/api/chat/status")
def chat_status():
    return ok({
        "llm_available": chat.llm_available(),
        "model": config.LLM_MODEL if chat.llm_available() else None,
        "mode": f"llm:{config.LLM_MODEL}" if chat.llm_available() else "rule-engine",
        "context_turns": config.CHAT_CONTEXT_TURNS,
        "context_max_chars": config.CHAT_CONTEXT_MAX_CHARS,
    })


@app.get("/api/chat/history")
def chat_history():
    session_id = request.args.get("session") or "default"
    return ok(db.list_chat_messages(session_id), session=session_id)


@app.delete("/api/chat/history")
def chat_history_clear():
    session_id = request.args.get("session") or "default"
    return ok({"deleted": db.clear_chat_messages(session_id)}, session=session_id)


@app.post("/api/chat/session/close")
def chat_session_close():
    """页面关闭/刷新时由前端 sendBeacon 调用，清空这次访问的上下文。

    会话 ID 每次打开页面都会重新生成，所以这里是「一次访问一份上下文」，
    下次进来是全新对话，既不会串上下文，也不会让历史越长越贵。
    """
    body = request.get_json(silent=True) or {}
    session_id = (body.get("session") or "").strip()[:64]
    if not session_id:
        return ok({"deleted": 0})
    deleted = db.clear_chat_messages(session_id)
    log.info("会话 %s 已随页面关闭清空（%s 条）", session_id, deleted)
    return ok({"deleted": deleted, "session": session_id})


@app.post("/api/chat")
def chat_stream():
    """流式对话：SSE 逐段返回，前端边收边渲染。"""
    body = request.json or {}
    session_id = (body.get("session") or "default").strip()[:64]
    city_code = (body.get("city_code") or "").strip() or None
    city_name = (body.get("city_name") or "").strip() or None
    question = (body.get("message") or "").strip()
    if not question:
        return fail("请输入问题")
    if len(question) > 500:
        return fail("问题太长，请精简到 500 字以内")

    ctx = chat.fetch_city_context(city_code, city_name)
    _maybe_purge_chat()
    history = db.list_chat_messages(session_id, limit=20)
    db.save_chat_message(session_id, "user", question, city_code, ctx["city"])
    stream, generator_name = chat.reply_stream(question, ctx, history)

    def generate():
        pieces: list[str] = []
        label = generator_name
        finished = False          # 是否正常跑完并把 done 事件发出去

        try:
            for piece in stream:
                pieces.append(piece)
                yield "data: " + json.dumps({"delta": piece}, ensure_ascii=False) + "\n\n"
            finished = True
        except GeneratorExit:
            # 浏览器关闭或切换页面：这是 BaseException，不能按调用失败处理，
            # 否则 finally 里的 yield 会触发 "generator ignored GeneratorExit"
            label = f"{generator_name}(partial)"
            raise
        except Exception:
            log.exception("大模型调用失败，降级为规则引擎")
            if not pieces:
                fallback = chat.rule_reply(question, ctx)
                pieces.append(fallback)
                yield "data: " + json.dumps(
                    {"delta": fallback, "fallback": True}, ensure_ascii=False) + "\n\n"
                label = "rule-engine(fallback)"
            else:
                # 已经吐了一部分，保留内容，只把来源标注为中断
                label = f"{generator_name}(interrupted)"
            finished = True
        finally:
            # 无论成功、失败还是客户端断开，都要落库；半截回答也比丢掉强
            try:
                close = getattr(stream, "close", None)
                if callable(close):
                    close()
            except Exception:
                pass
            answer = "".join(pieces)
            if answer:
                try:
                    db.save_chat_message(session_id, "assistant", answer, city_code,
                                         ctx["city"], label)
                except Exception:
                    log.exception("对话记录写入失败")
            if finished:
                yield "data: " + json.dumps(
                    {"done": True, "generator": label,
                     "city": ctx["city"], "days": len(ctx["days"])},
                    ensure_ascii=False) + "\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/export.csv")
def export_csv():
    rows = db.query_records(limit=3000)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["城市", "城市编码", "日期", "白天天气", "夜间天气", "最高温", "最低温",
                     "风向", "风力", "湿度", "AQI", "状态", "问题", "采集时间"])
    for r in rows:
        writer.writerow([r["city"], r["city_code"], r["obs_date"], r["weather_day"],
                         r["weather_night"], r["temp_high"], r["temp_low"], r["wind_dir"],
                         r["wind_level"], r["humidity"], r["aqi"], r["status"],
                         r["issue"], r["fetched_at"]])
    data = "\ufeff" + buffer.getvalue()  # BOM 让 Excel 正确识别 UTF-8
    return Response(
        data, mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=weather-{date.today()}.csv"},
    )


def main() -> None:
    if _port_in_use(config.HOST, config.PORT):
        url = f"http://127.0.0.1:{config.PORT}"
        log.error("端口 %s 已被占用，服务未启动", config.PORT)
        print()
        print("=" * 56)
        print(f"  端口 {config.PORT} 已被占用，本次没有启动新的服务。")
        print()
        print("  通常说明服务本来就在运行（比如另一个窗口已经开着），")
        print(f"  先在浏览器里试试：{url}")
        print()
        print("  如果那边打不开，说明是别的程序占了端口，")
        print(f"  可以改端口：在 .env 里写 PORT=8010 后重新运行。")
        print("=" * 56)
        print()
        sys.exit(2)

    scheduler.bootstrap()
    _maybe_purge_chat(force=True)
    if config.SCHEDULER_ENABLED:
        scheduler.scheduler.start()
    log.info("服务启动：http://%s:%s （数据库 %s）", config.HOST, config.PORT, config.DB_ENGINE)
    print(f"\n  >>> 服务已就绪，用浏览器打开  http://127.0.0.1:{config.PORT}  <<<\n", flush=True)
    if config.OPEN_BROWSER:
        # 等 Flask 真正绑定端口后再拉起浏览器，避免打开空白页
        import webbrowser
        threading.Timer(2.0, lambda: webbrowser.open(f"http://127.0.0.1:{config.PORT}")).start()
    app.run(host=config.HOST, port=config.PORT, debug=False, threaded=True)


if __name__ == "__main__":
    main()
