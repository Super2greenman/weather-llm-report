"""大模型出行助手：把天气数据组织成上下文，支持流式对话。

两种模式：
1. 配置了 LLM_API_KEY → 走 OpenAI 兼容接口的流式返回（SSE）
2. 没配置或调用失败 → 规则引擎基于真实数据生成建议，保证功能可演示

设计要点：模型只负责「把结构化天气翻译成人话」，
所有数值（温度、降水、风力、AQI）都由程序算好塞进上下文，避免模型编造。
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta

from .. import config
from . import db, net

log = logging.getLogger("chat")

SYSTEM_PROMPT = """你是一个中文天气出行助手，服务于一个天气数据系统。
用户会问你某个城市未来几天的出行建议。

规则：
1. 只能使用下面提供的天气数据作答，数据里没有的信息（机票、景点门票、路况等）要明确说不知道。
2. 回答要具体，引用真实数值（温度、风力、降水、湿度、AQI），不要泛泛而谈。
3. 结构清晰，用 2-4 条要点，必要时给结论加一句总结。
4. 语气自然口语化，不要写"根据您提供的数据"这类套话。
5. 如果用户问的城市和当前上下文城市不一致，提醒他切换城市。
6. 回答长度控制在 200 字以内。"""

# 规则引擎的意图关键词
_INTENTS = [
    ("rain", ("雨", "伞", "降水", "下雪", "淋")),
    ("cloth", ("穿", "衣服", "冷", "热", "保暖", "外套", "短袖")),
    ("travel", ("出行", "出门", "适合", "旅游", "玩", "户外", "爬山", "跑步", "骑行")),
    ("wind", ("风", "大风", "刮")),
    ("air", ("空气", "aqi", "雾霾", "污染", "霾")),
    ("temp", ("温度", "多少度", "气温", "温差", "几度")),
    ("plan", ("哪天", "周末", "安排", "几天", "行程", "推荐")),
]


# ---------------------------------------------------------------- 上下文
def fetch_city_context(city_code: str | None, city_name: str | None = None) -> dict:
    """取某城市未来天气，组装成给模型用的上下文。"""
    today = date.today()
    start = today.isoformat()
    end = (today + timedelta(days=6)).isoformat()
    rows = db.query_records(city_code=city_code, start=start, end=end, limit=50)
    rows = [r for r in rows if r.get("status") != "isolated"]
    if not rows and city_code:
        rows = db.query_records(city_code=city_code, limit=7)
        rows = [r for r in rows if r.get("status") != "isolated"]
    rows.sort(key=lambda r: r["obs_date"])

    name = city_name or (rows[0]["city"] if rows else (city_code or "未知城市"))
    days = []
    for row in rows:
        days.append({
            "date": row["obs_date"],
            "weekday": _weekday(row["obs_date"]),
            "weather_day": row.get("weather_day"),
            "weather_night": row.get("weather_night"),
            "temp_high": row.get("temp_high"),
            "temp_low": row.get("temp_low"),
            "wind_dir": row.get("wind_dir"),
            "wind_level": row.get("wind_level"),
            "humidity": row.get("humidity"),
            "aqi": row.get("aqi"),
            "temp_now": row.get("temp_now"),
        })

    highs = [d["temp_high"] for d in days if d["temp_high"] is not None]
    lows = [d["temp_low"] for d in days if d["temp_low"] is not None]
    rain_days = [d for d in days if d["weather_day"] and
                 any(k in d["weather_day"] for k in ("雨", "雪", "雷"))]
    summary = {
        "days": len(days),
        "temp_max": max(highs) if highs else None,
        "temp_min": min(lows) if lows else None,
        "rain_days": [d["date"] for d in rain_days],
        "rain_day_count": len(rain_days),
        "max_diff": max((d["temp_high"] - d["temp_low"]
                         for d in days if d["temp_high"] is not None and d["temp_low"] is not None),
                        default=None),
    }
    return {"city": name, "city_code": city_code, "today": today.isoformat(),
            "days": days, "summary": summary}


def _weekday(date_str: str) -> str:
    try:
        d = date.fromisoformat(date_str)
    except ValueError:
        return ""
    names = "一二三四五六日"
    return "周" + names[d.weekday()]


def context_to_text(ctx: dict) -> str:
    """压缩成紧凑文本，省 token 又便于模型引用。"""
    lines = [f"城市：{ctx['city']}", f"今天：{ctx['today']}"]
    for d in ctx["days"]:
        lines.append(
            f"{d['date']}({d['weekday']}) 白天{d['weather_day'] or '未知'} "
            f"夜间{d['weather_night'] or '未知'} "
            f"{_num(d['temp_low'])}~{_num(d['temp_high'])}℃ "
            f"{d['wind_dir'] or ''}{d['wind_level'] or ''} "
            f"湿度{_num(d['humidity'])}% AQI{_num(d['aqi'])}"
            + (f" 实况{_num(d['temp_now'])}℃" if d.get("temp_now") is not None else "")
        )
    s = ctx["summary"]
    lines.append(f"本周概况：最高{s['temp_max']}℃ 最低{s['temp_min']}℃ "
                 f"降水日{s['rain_day_count']}天 最大昼夜温差{s['max_diff']}℃")
    return "\n".join(lines)


def _num(value) -> str:
    if value is None:
        return "—"
    try:
        f = float(value)
    except (TypeError, ValueError):
        return "—"
    return str(int(f)) if f.is_integer() else f"{f:.1f}"


# ---------------------------------------------------------------- 规则引擎
def _detect_intents(question: str) -> list[str]:
    text = question.lower()
    hits = [name for name, words in _INTENTS if any(w in text for w in words)]
    return hits or ["general"]


def _pick_day(ctx: dict, question: str) -> dict | None:
    """从问题里识别「明天 / 后天 / 周六 / 12月1日」等指代。"""
    days = ctx["days"]
    if not days:
        return None
    offset_map = {"今天": 0, "今日": 0, "明天": 1, "明日": 1, "后天": 2, "大后天": 3}
    for word, offset in offset_map.items():
        if word in question:
            idx = offset
            return days[idx] if idx < len(days) else None

    weekday_map = {"周一": 0, "周二": 1, "周三": 2, "周四": 3, "周五": 4, "周六": 5, "周日": 6,
                   "周天": 6, "星期一": 0, "星期二": 1, "星期三": 2, "星期四": 3, "星期五": 4,
                   "星期六": 5, "星期日": 6, "星期天": 6}
    for word, target in weekday_map.items():
        if word in question:
            for d in days:
                try:
                    if date.fromisoformat(d["date"]).weekday() == target:
                        return d
                except ValueError:
                    continue
    m = re.search(r"(\d{1,2})\s*[月/]\s*(\d{1,2})", question)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        for d in days:
            try:
                parsed = date.fromisoformat(d["date"])
            except ValueError:
                continue
            if parsed.month == month and parsed.day == day:
                return d
    return days[0]


def rule_reply(question: str, ctx: dict) -> str:
    """无大模型时的兜底回答：全部基于真实数值，按意图组织。"""
    days = ctx["days"]
    if not days:
        return (f"暂时没有「{ctx['city']}」的天气数据，可以点一下顶部的刷新或重新搜索该城市，"
                f"采集完成后我再给你建议。")

    city = ctx["city"]
    s = ctx["summary"]
    intents = _detect_intents(question)
    target = _pick_day(ctx, question)
    label = _day_label(target, ctx)
    parts: list[str] = []

    if "rain" in intents:
        rain = [d for d in days if d["weather_day"] and
                any(k in d["weather_day"] for k in ("雨", "雪", "雷"))]
        if rain:
            detail = "、".join(f"{_day_label(d, ctx)}{d['weather_day']}" for d in rain[:4])
            parts.append(f"**要带伞**：{detail} 有降水，出门记得备伞；雨天路滑，骑行和开车都放慢点。")
        elif target and target["weather_day"] and any(k in target["weather_day"] for k in ("阴", "多云")):
            parts.append(f"{label}是{target['weather_day']}，暂时没有降水，伞可以不带，"
                         f"但天空云量偏多。")
        else:
            parts.append(f"未来 {len(days)} 天{s}没有降水天气，**不用带伞**。")

    if "cloth" in intents:
        t = target or days[0]
        hi, lo = t["temp_high"], t["temp_low"]
        parts.append(f"**穿衣**：{_day_label(t, ctx)}{_num(lo)}~{_num(hi)}℃"
                     f"（昼夜温差 {_num(_diff(t))}℃），{_cloth_advice(hi, lo)}")

    if "travel" in intents:
        good = [d for d in days
                if d["temp_high"] is not None and 12 <= d["temp_high"] <= 30
                and d["weather_day"] and not any(k in d["weather_day"] for k in ("雨", "雪", "雷"))]
        if good:
            best = good[0]
            parts.append(f"**适合出行**：{_day_label(best, ctx)}{best['weather_day']}，"
                         f"{_num(best['temp_low'])}~{_num(best['temp_high'])}℃，"
                         f"{best['wind_dir'] or ''}{best['wind_level'] or ''}，户外活动条件不错。")
        else:
            parts.append(f"**出行条件一般**：未来 {len(days)} 天里没有特别理想的天气，"
                         f"如果要出门，优先挑降水少的时段。")

    if "wind" in intents:
        windy = [d for d in days if _wind_value(d["wind_level"]) >= 5]
        if windy:
            detail = "、".join(f"{_day_label(d, ctx)}{d['wind_level']}" for d in windy[:3])
            parts.append(f"**风偏大**：{detail}，注意高空坠物，骑车和撑伞会比较吃力。")
        else:
            strongest = max(days, key=lambda d: _wind_value(d["wind_level"]))
            parts.append(f"风力不大，最大也就{strongest['wind_level'] or '微风'}，基本不影响出行。")

    if "air" in intents:
        aqis = [(d, d["aqi"]) for d in days if d["aqi"] is not None]
        if aqis:
            worst = max(aqis, key=lambda x: x[1])
            parts.append(f"**空气质量**：{_day_label(worst[0], ctx)}AQI {_num(worst[1])}"
                         f"（{_aqi_label(worst[1])}），敏感人群适当减少户外剧烈运动。")
        else:
            parts.append("这段时间没有采到 AQI 数据，空气质量暂无法判断。")

    if "temp" in intents:
        parts.append(f"**气温**：未来 {s['days']} 天最高 {_num(s['temp_max'])}℃、"
                     f"最低 {_num(s['temp_min'])}℃，最大昼夜温差 {_num(s['max_diff'])}℃。")

    if "plan" in intents:
        ranked = sorted(days, key=lambda d: _day_score(d), reverse=True)[:3]
        detail = "；".join(f"{_day_label(d, ctx)}{d['weather_day']}，"
                           f"{_num(d['temp_low'])}~{_num(d['temp_high'])}℃" for d in ranked)
        parts.append(f"**推荐时段**：{detail}。")

    if not parts or intents == ["general"]:
        t = target or days[0]
        parts = [
            f"{city}未来 {s['days']} 天：最高 {_num(s['temp_max'])}℃、最低 {_num(s['temp_min'])}℃，"
            f"降水 {s['rain_day_count']} 天。",
            f"{_day_label(t, ctx)}：{t['weather_day'] or '未知'}，"
            f"{_num(t['temp_low'])}~{_num(t['temp_high'])}℃，"
            f"{t['wind_dir'] or ''}{t['wind_level'] or ''}，"
            f"湿度 {_num(t['humidity'])}%，AQI {_num(t['aqi'])}。",
            "想知道更具体的，可以问我「要不要带伞」「穿什么合适」「哪天最适合出门」。",
        ]

    if s["rain_day_count"]:
        parts.append(f"小提示：本周有 {s['rain_day_count']} 天降水，包里长期放把折叠伞更省事。")

    return "\n\n".join(parts)


def _day_label(day: dict | None, ctx: dict) -> str:
    if not day:
        return "今天"
    if day["date"] == ctx["today"]:
        return "今天"
    return f"{day['date'][5:]}（{day['weekday']}）"


def _diff(day: dict) -> float | None:
    if day["temp_high"] is None or day["temp_low"] is None:
        return None
    return day["temp_high"] - day["temp_low"]


def _wind_value(level: str | None) -> float:
    if not level:
        return 0
    m = re.search(r"(\d+)\s*(?:-|~)?\s*(\d+)?", str(level))
    if not m:
        return 0
    return float(m.group(1))


def _cloth_advice(high, low) -> str:
    hi = high if high is not None else 20
    lo = low if low is not None else hi - 5
    if hi <= 5:
        return "羽绒服、厚毛衣，注意手脚保暖。"
    if hi <= 12:
        return "厚外套或薄羽绒，里面加件毛衣。"
    if hi <= 18:
        return "薄外套或风衣，早晚会凉。"
    if hi <= 25:
        return "长袖衬衫或薄针织，很舒服的体感。"
    if hi <= 30:
        return "短袖为主，注意防晒。"
    if hi <= 35:
        return "短袖、短裤，多补水避免正午暴晒。"
    return "轻薄透气为主，尽量避开中午出门。"


def _aqi_label(aqi) -> str:
    try:
        v = float(aqi)
    except (TypeError, ValueError):
        return "未知"
    if v <= 50:
        return "优"
    if v <= 100:
        return "良"
    if v <= 150:
        return "轻度污染"
    if v <= 200:
        return "中度污染"
    return "重度污染"


def _day_score(day: dict) -> float:
    """出行打分：温度舒适 + 不下雨 + 风不大。"""
    score = 0.0
    if day["temp_high"] is not None:
        score += 10 - abs(day["temp_high"] - 22) / 2
    if day["weather_day"]:
        if any(k in day["weather_day"] for k in ("晴", "多云")):
            score += 5
        if any(k in day["weather_day"] for k in ("雨", "雪", "雷")):
            score -= 8
    score -= _wind_value(day["wind_level"]) / 2
    return score


# ---------------------------------------------------------------- 流式对话
def _llm_stream(messages: list[dict]) -> "list[str]":
    """调用 OpenAI 兼容接口的流式补全，逐段产出 delta。"""
    resp = net.post(
        f"{config.LLM_BASE_URL}/chat/completions",
        headers={"Authorization": f"Bearer {config.LLM_API_KEY}",
                 "Content-Type": "application/json"},
        payload={
            "model": config.LLM_MODEL,
            "temperature": config.LLM_TEMPERATURE,
            "stream": True,
            "messages": messages,
        },
        timeout=config.LLM_TIMEOUT,
        stream=True,
    )
    resp.raise_for_status()
    for raw in resp.iter_lines(decode_unicode=False):
        if not raw:
            continue
        line = raw.decode("utf-8", errors="ignore").strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload in ("", "[DONE]"):
            if payload == "[DONE]":
                break
            continue
        try:
            chunk = json.loads(payload)
        except json.JSONDecodeError:
            continue
        choices = chunk.get("choices") or []
        if not choices:
            continue
        delta = choices[0].get("delta") or {}
        content = delta.get("content")
        if content:
            yield content


def _fake_stream(text: str, size: int = 12):
    """把规则引擎的文本按小段吐出，前端体验与真实流式一致。"""
    for i in range(0, len(text), size):
        yield text[i:i + size]


def trim_history(history: list[dict] | None) -> list[dict]:
    """按「轮数 + 总字数」双预算裁剪历史。

    会话本身已经改成「离开页面就清空」，这里再兜一层：
    即使用户在一个会话里连续聊几十轮，也只会带最近几轮、且总字数受限，
    避免每次请求都把上下文越滚越大、token 线性增长。
    """
    items: list[dict] = []
    for item in history or []:
        role = item.get("role")
        content = (item.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            items.append({"role": role, "content": content})
    if not items:
        return []

    # 只保留最近 N 轮（一轮 = 用户问 + 助手答）
    max_msgs = max(int(config.CHAT_CONTEXT_TURNS or 1), 1) * 2
    items = items[-max_msgs:]

    # 从最新往回累加字数，超出预算的旧消息整条丢掉
    budget = max(int(config.CHAT_CONTEXT_MAX_CHARS or 0), 200)
    kept: list[dict] = []
    used = 0
    for item in reversed(items):
        cost = len(item["content"])
        if kept and used + cost > budget:
            break
        if cost > budget:   # 单条就超预算（比如超长回答）→ 截断而不是全丢
            item = {"role": item["role"], "content": item["content"][:budget].rstrip() + "…"}
            cost = len(item["content"])
        kept.append(item)
        used += cost
    kept.reverse()
    return kept


def reply_stream(question: str, ctx: dict, history: list[dict] | None = None):
    """统一入口：返回 (生成器, 生成器名称)。"""
    if not config.LLM_API_KEY:
        text = rule_reply(question, ctx)
        return _fake_stream(text), "rule-engine"

    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(trim_history(history))
    messages.append({
        "role": "user",
        "content": f"【当前天气数据】\n{context_to_text(ctx)}\n\n【用户问题】\n{question}",
    })
    return _llm_stream(messages), f"llm:{config.LLM_MODEL}"


def llm_available() -> bool:
    return bool(config.LLM_API_KEY)
