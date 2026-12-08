"""城市搜索：把「中国天气网城市搜索接口」包一层，支持任意城市查询。

接口返回的是 JSONP 片段，形如：
    ([{"ref":"101210701~zhejiang~温州~Wenzhou~温州~Wenzhou~577~325000~WZ~浙江"}, ...])
其中 ref 用 ~ 分隔 10 个字段：编码~省拼音~中文名~英文名~...~省份。

编码规律：
- 9 位纯数字   → 城市 / 区县，可用于天气预报页
- 带字母后缀   → 景点、旅游点（本项目不用）
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time

from .. import config
from . import db
from .collector import _decode, fetch

log = logging.getLogger("citysearch")

CITY_CODE_RE = re.compile(r"^\d{9}$")

# 关键词 → (时间戳, 结果)，减少重复请求
_mem_cache: dict[str, tuple[float, list[dict]]] = {}
_lock = threading.Lock()
_MEM_TTL = 6 * 3600


def _parse_payload(text: str) -> list[dict]:
    """从 JSONP 片段里取出数组部分并解析。"""
    start = text.find("[")
    end = text.rfind("]")
    if start < 0 or end < start:
        return []
    try:
        items = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        log.warning("城市搜索返回内容无法解析：%s", text[:120])
        return []

    cities: list[dict] = []
    seen: set[str] = set()
    for item in items:
        ref = (item or {}).get("ref") or ""
        fields = ref.split("~")
        if len(fields) < 3:
            continue
        code = fields[0].strip()
        if not CITY_CODE_RE.match(code) or code in seen:
            continue
        name = fields[2].strip()
        if not name:
            continue
        seen.add(code)
        cities.append({
            "code": code,
            "name": name,
            "province": fields[9].strip() if len(fields) > 9 else "",
        })
    return cities


def _rank(cities: list[dict], keyword: str) -> list[dict]:
    """完全匹配 > 前缀匹配 > 包含匹配；同级按名称长度。"""
    def score(city: dict) -> tuple:
        name = city["name"]
        if name == keyword:
            level = 0
        elif name.startswith(keyword):
            level = 1
        elif keyword in name:
            level = 2
        else:
            level = 3
        return (level, len(name), city["code"])

    return sorted(cities, key=score)


def search(keyword: str, limit: int = 10) -> list[dict]:
    """按关键词搜城市。命中内存/数据库缓存则直接用，否则请求上游接口。"""
    keyword = (keyword or "").strip()
    if not keyword:
        return []

    with _lock:
        hit = _mem_cache.get(keyword)
        if hit and time.time() - hit[0] < _MEM_TTL:
            return hit[1][:limit]

    cities: list[dict] = []
    try:
        resp = fetch(config.CITY_SEARCH_URL, params={"cityname": keyword})
        cities = _parse_payload(_decode(resp))
    except Exception as exc:
        log.warning("城市搜索接口失败（%s），改用本地缓存", exc)

    if cities:
        cities = _rank(cities, keyword)
        db.save_city_cache(cities, keyword)
        with _lock:
            _mem_cache[keyword] = (time.time(), cities)
    else:
        # 接口挂了也不至于完全搜不到：回落到库里搜过的城市
        cached = db.search_city_cache(keyword, limit=limit)
        cities = [{"code": c["code"], "name": c["name"], "province": c["province"], "cached": True}
                  for c in cached]

    return cities[:limit]


def resolve(keyword: str) -> dict | None:
    """取最佳匹配城市。"""
    results = search(keyword, limit=1)
    if results:
        return results[0]
    # 兜底：从默认监控城市里找
    for city in config.CITIES:
        if keyword in city["name"] or city["name"] in keyword:
            return {"code": city["code"], "name": city["name"], "province": city.get("province", "")}
    return None


def clear_memory_cache() -> None:
    with _lock:
        _mem_cache.clear()
