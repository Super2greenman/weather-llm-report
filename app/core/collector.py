"""天气采集器：多城市抓取 → 解析 → 校验 → 去重入库。

覆盖简历里的三个要点：
1. 处理编码差异与页面结构变动（多套选择器 + 图标兜底 + JSON 备用源）
2. pandas 校验缺失值/异常值并隔离
3. 断点续跑与失败重试
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any

import requests
from bs4 import BeautifulSoup

from .. import config
from . import db
from .validate import validate

log = logging.getLogger("collector")

# 中国天气网图标编号 → 天气现象（页面结构变动时用于兜底）
ICON_WEATHER = {
    "00": "晴", "01": "多云", "02": "阴", "03": "阵雨", "04": "雷阵雨",
    "05": "雷阵雨伴有冰雹", "06": "雨夹雪", "07": "小雨", "08": "中雨",
    "09": "大雨", "10": "暴雨", "11": "大暴雨", "12": "特大暴雨", "13": "阵雪",
    "14": "小到中雪", "15": "中雪", "16": "大雪", "17": "暴雪", "18": "雾",
    "19": "冻雨", "20": "沙尘暴", "21": "小到中雨", "22": "中到大雨",
    "23": "大到暴雨", "24": "暴雨到大暴雨", "25": "大暴雨到特大暴雨",
    "26": "小到中雪", "27": "中到大雪", "28": "大到暴雪", "29": "浮尘",
    "30": "扬沙", "31": "强沙尘暴", "53": "霾",
}

FORECAST_SELECTORS = [
    "ul.t.clearfix > li",       # 当前线上结构
    "div.t.clearfix li",        # 历史结构
    "#7d li",                   # 更早的容器
    "ul.t li",                  # 兜底
]

# 供前端轮询的采集进度
STATE: dict[str, Any] = {
    "running": False,
    "progress": 0,
    "total": 0,
    "current": "",
    "message": "空闲",
    "started_at": None,
    "finished_at": None,
    "last_result": None,
}
_lock = threading.Lock()


class StructureChanged(RuntimeError):
    """页面结构变化导致解析不到预期节点。"""


class CityMismatch(RuntimeError):
    """页面返回的城市与请求的城市不一致（城市编码写错时容易发生）。"""


# ---------------------------------------------------------------- 网络层
def _session() -> requests.Session:
    s = requests.Session()
    s.trust_env = config.HTTP_TRUST_ENV
    s.headers.update({
        "User-Agent": config.USER_AGENT,
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    return s


SESSION = _session()


def _decode(resp: requests.Response) -> str:
    """处理编码差异：优先 apparent_encoding，乱码时回落 utf-8 / gb18030。"""
    raw = resp.content
    if not raw:
        raise ValueError("响应为空")
    for enc in (resp.apparent_encoding, "utf-8", "gb18030", "utf-8-sig"):
        if not enc:
            continue
        try:
            text = raw.decode(enc, errors="strict")
        except (UnicodeDecodeError, LookupError):
            continue
        if "\ufffd" not in text:
            return text
    return raw.decode("utf-8", errors="ignore")


def fetch(url: str, referer: str = "http://www.weather.com.cn/",
          params: dict | None = None) -> requests.Response:
    """带重试与代理回落的 GET。"""
    last_error: Exception | None = None
    for attempt in range(config.HTTP_RETRIES):
        try:
            resp = SESSION.get(url, timeout=config.HTTP_TIMEOUT, params=params,
                               headers={"Referer": referer})
            if resp.status_code == 200:
                return resp
            last_error = RuntimeError(f"HTTP {resp.status_code}")
        except Exception as exc:  # 网络抖动 / 代理异常
            last_error = exc
            if not SESSION.trust_env:
                # 直连失败时试探系统代理配置
                try:
                    probe = requests.Session()
                    probe.trust_env = True
                    probe.headers.update(SESSION.headers)
                    resp = probe.get(url, timeout=config.HTTP_TIMEOUT, params=params,
                                     headers={"Referer": referer})
                    if resp.status_code == 200:
                        log.warning("直连失败，已改用系统代理访问 %s", url)
                        return resp
                except Exception as exc2:
                    last_error = exc2
        wait = config.HTTP_BACKOFF ** attempt
        if attempt < config.HTTP_RETRIES - 1:
            log.warning("第 %s 次请求失败(%s)，%.1fs 后重试", attempt + 1, last_error, wait)
            time.sleep(wait)
    raise RuntimeError(f"请求失败: {url} ({last_error})")


# ---------------------------------------------------------------- 解析层
def _parse_day_label(label: str, base: date, index: int) -> str:
    """把 '23日（今天）' 解析成具体日期；解析不到则按序号推算。"""
    match = re.search(r"(\d{1,2})\s*日", label or "")
    if not match:
        return (base + timedelta(days=index)).isoformat()
    day = int(match.group(1))
    year, month = base.year, base.month
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        pass
    # 跨月：页面显示 1 日而基准日期在月末
    if day < base.day:
        month += 1
        if month > 12:
            month, year = 1, year + 1
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return (base + timedelta(days=index)).isoformat()


def _to_float(text) -> float | None:
    if text is None:
        return None
    match = re.search(r"-?\d+(?:\.\d+)?", str(text).replace("，", ","))
    return float(match.group()) if match else None


def parse_forecast(html: str, city: dict) -> list[dict]:
    """解析七天预报页。结构变动时抛 StructureChanged，由上层切备用源。"""
    soup = BeautifulSoup(html, "lxml")
    items = []
    used_selector = ""
    for selector in FORECAST_SELECTORS:
        candidates = soup.select(selector)
        # 过滤掉导航类空 li
        candidates = [li for li in candidates if li.select_one("h1") or li.select_one("p.wea")]
        if len(candidates) >= 3:
            items = candidates
            used_selector = selector
            break
    if len(items) < 3:
        raise StructureChanged(f"{city['name']} 页面结构变动：七天预报节点未匹配")

    if used_selector != FORECAST_SELECTORS[0]:
        log.warning("%s 命中备用选择器 %s，页面结构已变化", city["name"], used_selector)

    base = date.today()
    fetched_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records: list[dict] = []

    for index, li in enumerate(items[:7]):
        label_node = li.select_one("h1")
        label = label_node.get_text(strip=True) if label_node else ""
        obs_date = _parse_day_label(label, base, index)

        wea_node = li.select_one("p.wea")
        weather_day = (wea_node.get("title") or wea_node.get_text(strip=True)) if wea_node else None

        # 结构变动兜底：用图标 class（d07/n08）反查天气现象
        if not weather_day:
            icon = li.select_one("big[class*='d']")
            if icon:
                codes = [c for c in icon.get("class", []) if re.fullmatch(r"[dn]\d{2}", c)]
                if codes:
                    weather_day = ICON_WEATHER.get(codes[0][1:])

        night_icon = li.select_one("big[class*='n']")
        weather_night = None
        if night_icon:
            codes = [c for c in night_icon.get("class", []) if re.fullmatch(r"[dn]\d{2}", c)]
            if codes:
                weather_night = ICON_WEATHER.get(codes[0][1:])

        tem_node = li.select_one("p.tem")
        temp_high = temp_low = None
        if tem_node:
            high_node = tem_node.select_one("span")
            low_node = tem_node.select_one("i")
            temp_high = _to_float(high_node.get_text(strip=True) if high_node else None)
            temp_low = _to_float(low_node.get_text(strip=True) if low_node else None)
            if temp_high is None and temp_low is None:
                parts = tem_node.get_text(strip=True).split("/")
                if len(parts) == 2:
                    temp_high, temp_low = _to_float(parts[0]), _to_float(parts[1])

        win_node = li.select_one("p.win")
        wind_dir = wind_level = None
        if win_node:
            dir_node = win_node.select_one("em span[title]") or win_node.select_one("em")
            if dir_node:
                wind_dir = dir_node.get("title") or dir_node.get_text(strip=True)
            level_node = win_node.select_one("i")
            if level_node:
                wind_level = level_node.get_text(strip=True)
            if not wind_dir:
                text = win_node.get_text(strip=True)
                match = re.search(r"([东南西北]+风)", text)
                wind_dir = match.group(1) if match else None

        records.append({
            "city": city["name"],
            "city_code": city["code"],
            "obs_date": obs_date,
            "weather_day": weather_day,
            "weather_night": weather_night,
            "temp_high": temp_high,
            "temp_low": temp_low,
            "temp_now": None,
            "wind_dir": wind_dir,
            "wind_level": wind_level,
            "humidity": None,
            "aqi": None,
            "rain": None,
            "source": "weather.com.cn/shtml",
            "fetched_at": fetched_at,
        })
    return records


def fetch_realtime(city: dict) -> dict | None:
    """实时观测（湿度 / 空气质量 / 现在温度），补到今日记录上。"""
    try:
        resp = fetch(config.REALTIME_URL.format(code=city["code"]))
        text = _decode(resp)
        # 该接口返回 `var dataSK={...}`，结尾可能带也可能不带分号
        match = re.search(r"var\s+dataSK\s*=\s*(\{.*\})", text, re.S)
        if not match:
            return None
        payload = json.loads(match.group(1))
        humidity = payload.get("SD") or payload.get("sd")
        if isinstance(humidity, str):
            humidity = _to_float(humidity.replace("%", ""))
        return {
            "temp_now": _to_float(payload.get("temp")),
            "humidity": humidity,
            "aqi": _to_float(payload.get("aqi")),
            "rain": _to_float(payload.get("rain")),
            "wind_dir": payload.get("WD") or None,
            "wind_level": payload.get("WS") or None,
        }
    except Exception as exc:
        log.warning("%s 实时数据获取失败：%s", city["name"], exc)
        return None


def parse_fallback_api(payload: dict, city: dict) -> list[dict]:
    """备用 JSON 源（结构变动兜底）。"""
    data = (payload or {}).get("data") or {}
    forecasts = data.get("forecast") or []
    fetched_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records = []
    for item in forecasts[:7]:
        records.append({
            "city": city["name"],
            "city_code": city["code"],
            "obs_date": item.get("ymd"),
            "weather_day": (item.get("type") or "").split("转")[0] or None,
            "weather_night": (item.get("type") or "").split("转")[-1] or None,
            "temp_high": _to_float(item.get("high")),
            "temp_low": _to_float(item.get("low")),
            "temp_now": None,
            "wind_dir": item.get("fx"),
            "wind_level": item.get("fl"),
            "humidity": None,
            "aqi": data.get("aqi"),
            "rain": None,
            "source": "itboy/api-fallback",
            "fetched_at": fetched_at,
        })
    return records


def _assert_city_match(html: str, city: dict) -> None:
    """页面 <title> 里带着真实城市名，编码写错时会被重定向到别的城市，必须拦住。"""
    match = re.search(r"<title>\s*([^<,，\s]{2,12}?)天气", html)
    if not match:
        return
    actual = match.group(1).strip()
    expected = city["name"]
    if actual and not (actual in expected or expected in actual):
        raise CityMismatch(f"城市编码 {city['code']} 实际返回「{actual}」，与配置的「{expected}」不符")


def collect_city(city: dict) -> tuple[list[dict], str]:
    """采集单城市七天数据，返回 (记录, 实际使用的数据源)。"""
    try:
        html = _decode(fetch(config.FORECAST_URL.format(code=city["code"])))
        _assert_city_match(html, city)
        records = parse_forecast(html, city)
        source = "weather.com.cn/shtml"
    except StructureChanged as exc:
        log.warning("%s，切换 JSON 备用源", exc)
        resp = fetch(config.FALLBACK_API.format(code=city["code"]))
        records = parse_fallback_api(resp.json(), city)
        source = "itboy/api-fallback"
        if not records:
            raise RuntimeError(f"{city['name']} 备用源同样无数据")

    realtime = fetch_realtime(city)
    if realtime and records:
        today = date.today().isoformat()
        target = next((r for r in records if r["obs_date"] == today), records[0])
        for key, value in realtime.items():
            if value is None:
                continue
            if key in ("wind_dir", "wind_level") and target.get(key):
                continue
            target[key] = value
        if realtime.get("aqi") is not None:
            for record in records:
                record["aqi"] = record["aqi"] or realtime["aqi"]
    return records, source


# ---------------------------------------------------------------- 按需采集
_single_locks: dict[str, threading.Lock] = {}
_single_lock_guard = threading.Lock()


def _lock_for(code: str) -> threading.Lock:
    with _single_lock_guard:
        return _single_locks.setdefault(code, threading.Lock())


def collect_one(city: dict) -> dict:
    """按需采集单个城市（用户搜索后触发）。

    与批量采集共用同一套解析、校验、去重逻辑，
    额外加一把按城市编码的锁，避免用户连点导致重复抓取。
    """
    code = city["code"]
    lock = _lock_for(code)
    if not lock.acquire(timeout=25):
        return {"ok": False, "message": f"{city['name']} 正在采集，请稍候", "city": city["name"]}
    try:
        records, source = collect_city(city)
        today = date.today().isoformat()
        valid, isolated, summary = validate(records, today)
        written = db.upsert_records(valid + isolated)
        return {
            "ok": True,
            "city": city["name"],
            "city_code": code,
            "source": source,
            "total": len(records),
            "valid": len(valid),
            "isolated": len(isolated),
            "inserted": written["inserted"],
            "updated": written["updated"],
            "validation": summary,
            "message": (f"{city['name']} 采集完成：{len(valid)} 条有效、"
                        f"{len(isolated)} 条隔离，新增 {written['inserted']} 条"),
        }
    except Exception as exc:
        log.exception("按需采集 %s 失败", city.get("name"))
        return {"ok": False, "city": city.get("name"), "city_code": code, "message": str(exc)}
    finally:
        lock.release()


# ---------------------------------------------------------------- 断点
def load_checkpoint() -> dict | None:
    if not config.CHECKPOINT_FILE.exists():
        return None
    try:
        return json.loads(config.CHECKPOINT_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_checkpoint(data: dict) -> None:
    data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    config.CHECKPOINT_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def clear_checkpoint() -> None:
    if config.CHECKPOINT_FILE.exists():
        config.CHECKPOINT_FILE.unlink()


# ---------------------------------------------------------------- 主流程
def run_collection(resume: bool = True, force: bool = False) -> dict:
    """执行一次完整采集。resume=True 时按断点续跑上次未完成的城市。"""
    if not _lock.acquire(blocking=False):
        return {"ok": False, "message": "已有采集任务在运行"}

    run_id = db.create_run()
    today = date.today().isoformat()
    checkpoint = load_checkpoint() if resume else None
    if checkpoint and checkpoint.get("job_date") != today and not force:
        checkpoint = None
    done_codes = set(checkpoint.get("done", {}).keys()) if checkpoint else set()
    resumed = bool(done_codes)

    started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    STATE.update({
        "running": True, "progress": 0, "total": len(config.CITIES),
        "current": "", "message": "开始采集", "started_at": started,
        "finished_at": None, "last_result": None,
    })

    result = {
        "run_id": run_id, "started_at": started, "resumed": resumed,
        "cities_total": len(config.CITIES), "cities_ok": 0, "cities_failed": 0,
        "inserted": 0, "updated": 0, "isolated": 0,
        "sources": {}, "failures": [], "validation": {},
        "skipped_by_checkpoint": sorted(done_codes),
    }

    checkpoint_data = {
        "job_date": today,
        "started_at": (checkpoint or {}).get("started_at", started),
        "done": dict(checkpoint.get("done", {})) if checkpoint else {},
        "failed": {},
    }

    try:
        for index, city in enumerate(config.CITIES, start=1):
            STATE["progress"] = index - 1
            STATE["current"] = city["name"]

            if city["code"] in done_codes and not force:
                STATE["message"] = f"{city['name']} 已完成，跳过（断点续跑）"
                result["cities_ok"] += 1
                continue

            STATE["message"] = f"正在采集 {city['name']}"
            try:
                records, source = collect_city(city)
                result["sources"][source] = result["sources"].get(source, 0) + 1
                valid, isolated, summary = validate(records, today)
                write_result = db.upsert_records(valid + isolated)
                result["inserted"] += write_result["inserted"]
                result["updated"] += write_result["updated"]
                result["isolated"] += len(isolated)
                result["cities_ok"] += 1
                if summary.get("isolated_detail"):
                    result["validation"].setdefault("isolated", []).extend(summary["isolated_detail"])
                checkpoint_data["done"][city["code"]] = len(records)
                checkpoint_data["failed"].pop(city["code"], None)
            except Exception as exc:
                log.exception("采集 %s 失败", city["name"])
                result["cities_failed"] += 1
                result["failures"].append({"city": city["name"], "error": str(exc)})
                checkpoint_data["failed"][city["code"]] = str(exc)
            finally:
                save_checkpoint(checkpoint_data)

        result["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if result["cities_failed"] and result["cities_ok"]:
            final_status = "partial"
        elif result["cities_failed"]:
            final_status = "failed"
        else:
            final_status = "success"
        if final_status == "success":
            clear_checkpoint()

        message = (f"{result['cities_ok']}/{result['cities_total']} 城市成功，"
                   f"新增 {result['inserted']} 条，更新 {result['updated']} 条，"
                   f"隔离 {result['isolated']} 条")
        detail = message + ("；" + "；".join(f"{f['city']}:{f['error']}" for f in result["failures"])
                            if result["failures"] else "")
        db.finish_run(
            run_id, status=final_status, cities_total=result["cities_total"],
            cities_ok=result["cities_ok"], cities_failed=result["cities_failed"],
            inserted=result["inserted"], updated=result["updated"],
            isolated=result["isolated"], message=detail,
        )
        result.update({"ok": final_status != "failed", "status": final_status, "message": message})
        STATE.update({"progress": len(config.CITIES), "current": "",
                      "message": message, "last_result": result})
        return result
    finally:
        STATE.update({
            "running": False,
            "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })
        _lock.release()
