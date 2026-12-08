"""大模型日报：结构化天气 + 趋势 → Prompt → Markdown 落盘。

没有配置 LLM_API_KEY 时自动降级为规则模板生成，保证功能可演示。
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta

from .. import config
from . import db, net

log = logging.getLogger("report")

SYSTEM_PROMPT = (
    "你是一位严谨的中文天气播报与生活服务编辑。你只依据给定的结构化天气数据写日报，"
    "不得编造数据中没有的城市、温度或天气现象。语言简洁、可执行，避免空话套话。"
)

USER_PROMPT_TEMPLATE = """请根据下面的结构化天气数据与趋势指标，生成一份中文天气日报。

【输出要求】
1. 严格使用 Markdown，按以下四级标题结构输出，不要添加额外的代码块包裹：
   # {date_cn} 天气日报
   ## 一、总体概况
   ## 二、重点城市播报
   ## 三、趋势研判
   ## 四、穿衣与出行建议
2. 「重点城市播报」每城 3 行以内：今日天气与温度区间、未来三天变化、一句针对性提醒。
3. 「趋势研判」要指出升降温幅度最大的城市、有降水过程的城市，以及未来 3 天的整体走向。
4. 「穿衣与出行建议」按温度带分层给建议，同时点出降雨/大风/雾霾等需要规避的时段。
5. 温度单位统一用 ℃，城市名用数据中的中文名。

【数据说明】
- date：日期；weather：白天天气；high/low：最高/最低温（℃）
- wind：风向风力；humidity：相对湿度（%）；status=isolated 的记录已被校验隔离，不要引用

【结构化数据】
{payload}
"""

TEMP_BANDS = [
    (28, "短袖、短裤等夏季着装，注意防晒补水"),
    (22, "短袖或薄长袖，早晚可备一件薄外套"),
    (16, "长袖衬衫 + 薄外套或针织衫"),
    (10, "夹克、风衣或薄毛衣，注意早晚温差"),
    (4, "厚外套、毛衣，体感偏冷"),
    (-10, "棉服或羽绒服，做好保暖"),
    (-99, "羽绒服 + 保暖内衣，减少户外停留"),
]


def _band_advice(temp: float) -> str:
    for threshold, advice in TEMP_BANDS:
        if temp >= threshold:
            return advice
    return TEMP_BANDS[-1][1]


def _fmt(value, unit: str = "") -> str:
    if value is None:
        return "—"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return f"{value}{unit}"


def build_context(records: list[dict], report_date: str) -> dict:
    """把数据库记录整理成「按城市分组的 7 天序列 + 趋势指标」。"""
    by_city: dict[str, list[dict]] = {}
    for row in records:
        if row.get("status") != "valid":
            continue
        by_city.setdefault(row["city"], []).append(row)

    cities = []
    for city, rows in by_city.items():
        rows.sort(key=lambda r: r["obs_date"])
        days = []
        for row in rows:
            days.append({
                "date": row["obs_date"],
                "weather": row.get("weather_day"),
                "high": row.get("temp_high"),
                "low": row.get("temp_low"),
                "wind": " ".join(x for x in [row.get("wind_dir"), row.get("wind_level")] if x) or None,
                "humidity": row.get("humidity"),
                "aqi": row.get("aqi"),
            })

        highs = [d["high"] for d in days if d["high"] is not None]
        lows = [d["low"] for d in days if d["low"] is not None]
        today_row = days[0] if days else {}
        next_row = days[1] if len(days) > 1 else {}

        delta = None
        if today_row.get("high") is not None and next_row.get("high") is not None:
            delta = round(next_row["high"] - today_row["high"], 1)

        rainy = [d["date"] for d in days if d["weather"] and any(k in d["weather"] for k in ("雨", "雪"))]

        cities.append({
            "city": city,
            "city_code": rows[0]["city_code"],
            "today": today_row,
            "days": days,
            "high_max": max(highs) if highs else None,
            "high_min": min(highs) if highs else None,
            "low_min": min(lows) if lows else None,
            "delta_next": delta,
            "rain_days": rainy,
            "temp_range": (round(max(highs) - min(lows), 1) if highs and lows else None),
            "advice": _band_advice(today_row.get("low")) if today_row.get("low") is not None else None,
        })

    cities.sort(key=lambda c: c["today"].get("high") if c["today"].get("high") is not None else 0,
                reverse=True)

    today = date.fromisoformat(report_date)
    return {
        "date": report_date,
        "date_cn": f"{today.year}年{today.month}月{today.day}日",
        "cities": cities,
        "overview": {
            "city_count": len(cities),
            "record_count": len(records),
            "isolated_count": sum(1 for r in records if r.get("status") == "isolated"),
            "hottest": cities[0]["city"] if cities else None,
            "coldest": cities[-1]["city"] if cities else None,
            "rain_cities": [c["city"] for c in cities if c["rain_days"]],
            "window": [today.isoformat(), (today + timedelta(days=6)).isoformat()],
        },
    }


def _payload_for_prompt(context: dict) -> str:
    compact = {
        "date": context["date"],
        "cities": [
            {
                "city": c["city"],
                "today": c["today"],
                "next3": c["days"][1:4],
                "delta_next_high": c["delta_next"],
                "week_high_max": c["high_max"],
                "week_low_min": c["low_min"],
                "rain_days": c["rain_days"],
            }
            for c in context["cities"]
        ],
    }
    return json.dumps(compact, ensure_ascii=False, indent=1)


def call_llm(prompt: str) -> str:
    """调用 OpenAI 兼容接口。失败抛异常，由上层降级。"""
    resp = net.post(
        f"{config.LLM_BASE_URL}/chat/completions",
        headers={
            "Authorization": f"Bearer {config.LLM_API_KEY}",
            "Content-Type": "application/json",
        },
        payload={
            "model": config.LLM_MODEL,
            "temperature": config.LLM_TEMPERATURE,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        },
        timeout=config.LLM_TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()
    content = (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
    if not content.strip():
        raise RuntimeError("大模型返回内容为空")
    return content.strip()


def fallback_report(context: dict) -> str:
    """规则模板日报：无 API Key 或接口异常时的兜底产出。"""
    d = date.fromisoformat(context["date"])
    weekdays = "一二三四五六日"
    ov = context["overview"]
    lines = [
        f"# {context['date_cn']} 天气日报",
        "",
        f"> 数据范围：{ov['city_count']} 个城市 · {ov['window'][0]} 至 {ov['window'][1]} · "
        f"有效记录 {ov['record_count']} 条 · 隔离 {ov['isolated_count']} 条",
        "",
        "## 一、总体概况",
        "",
    ]

    if context["cities"]:
        hottest = context["cities"][0]
        coldest = context["cities"][-1]
        rain = ov["rain_cities"]
        lines.append(
            f"今日监测城市中，**{hottest['city']}** 最暖（最高 {_fmt(hottest['today'].get('high'), '℃')}），"
            f"**{coldest['city']}** 最凉（最高 {_fmt(coldest['today'].get('high'), '℃')}）；"
            + (f"{len(rain)} 个城市未来一周有降水过程：" + "、".join(rain) + "。" if rain
               else "未来一周多数城市以晴到多云为主，暂无明显降水。")
        )
        rising = [c for c in context["cities"] if (c["delta_next"] or 0) >= 3]
        falling = [c for c in context["cities"] if (c["delta_next"] or 0) <= -3]
        if rising:
            lines.append("")
            lines.append("明日升温较明显：" + "、".join(
                f"{c['city']}（+{c['delta_next']:.0f}℃）" for c in rising) + "。")
        if falling:
            lines.append("")
            lines.append("明日降温较明显：" + "、".join(
                f"{c['city']}（{c['delta_next']:.0f}℃）" for c in falling) + "。")

    lines += ["", "## 二、重点城市播报", ""]
    for city in context["cities"]:
        today = city["today"] or {}
        lines.append(f"### {city['city']}")
        lines.append("")
        lines.append(
            f"- 今日（{d.month}月{d.day}日 周{weekdays[d.weekday()]}）："
            f"{today.get('weather') or '—'}，"
            f"{_fmt(today.get('low'), '℃')} ~ {_fmt(today.get('high'), '℃')}，"
            f"{today.get('wind') or '风力—'}，湿度 {_fmt(today.get('humidity'), '%')}"
        )
        nxt = city["days"][1:4]
        if nxt:
            trend_text = "、".join(
                f"{x['date'][5:]} {x['weather'] or '—'} {_fmt(x['low'])}~{_fmt(x['high'])}℃" for x in nxt
            )
            lines.append(f"- 未来三天：{trend_text}")
        tips = []
        if city["delta_next"] is not None:
            if city["delta_next"] <= -3:
                tips.append(f"明日最高温下降 {abs(city['delta_next']):.0f}℃，注意加衣")
            elif city["delta_next"] >= 3:
                tips.append(f"明日最高温回升 {city['delta_next']:.0f}℃，可适当减衣")
        if city["rain_days"]:
            tips.append("有降水，随身带伞")
        if not tips:
            tips.append("天气平稳，按常规节奏出行")
        lines.append(f"- 提醒：{'；'.join(tips)}。")
        lines.append("")

    lines += ["## 三、趋势研判", ""]
    deltas = [(c["city"], c["delta_next"]) for c in context["cities"] if c["delta_next"] is not None]
    if deltas:
        up = max(deltas, key=lambda x: x[1])
        down = min(deltas, key=lambda x: x[1])
        lines.append(f"- 升降温幅度：**{up[0]}** 明日最高温变化 {up[1]:+.0f}℃，"
                     f"**{down[0]}** 变化 {down[1]:+.0f}℃。")
    lines.append("- 未来一周温度带："
                 + "；".join(f"{c['city']} {_fmt(c['high_max'])}/{_fmt(c['low_min'])}℃"
                            for c in context["cities"][:5]) + "（最高/最低）。")
    if ov["rain_cities"]:
        lines.append(f"- 降水关注：{'、'.join(ov['rain_cities'])} 未来一周存在雨雪天气，"
                     "通勤建议预留 10 分钟余量。")
    else:
        lines.append("- 降水关注：未来一周监测城市无明显雨雪，空气偏干，注意补水。")

    lines += ["", "## 四、穿衣与出行建议", ""]
    bands: dict[str, list[str]] = {}
    for city in context["cities"]:
        low = city["today"].get("low")
        if low is None:
            continue
        key = _band_advice(low)
        bands.setdefault(key, []).append(city["city"])
    for advice, cities in bands.items():
        lines.append(f"- **{advice}**：{'、'.join(cities)}")
    if ov["rain_cities"]:
        lines.append(f"- 出行：{'、'.join(ov['rain_cities'])} 有雨雪，建议携带雨具、穿防滑鞋，"
                     "驾车注意路面湿滑。")
    aqi_values = [c["today"].get("aqi") for c in context["cities"] if c["today"].get("aqi")]
    if aqi_values and max(aqi_values) > 100:
        lines.append(f"- 空气质量：当前最高 AQI {max(aqi_values):.0f}，敏感人群减少户外剧烈运动。")
    lines.append(f"- 数据来源：中国天气网七天预报与实时观测接口；"
                 f"生成时间 {datetime.now():%Y-%m-%d %H:%M}。")
    return "\n".join(lines)


def generate_report(report_date: str | None = None, force: bool = False) -> dict:
    """生成（或读取已生成）某日日报。"""
    report_date = report_date or date.today().isoformat()
    if not force:
        existing = db.get_report(report_date)
        if existing:
            return {
                "date": report_date,
                "title": existing["title"],
                "markdown": existing["markdown"],
                "generator": existing["generator"],
                "cached": True,
            }

    start = report_date
    end = (date.fromisoformat(report_date) + timedelta(days=6)).isoformat()
    records = db.query_records(start=start, end=end, limit=2000)
    if not records:
        raise RuntimeError(f"{report_date} 起 7 天内没有天气数据，请先执行采集")

    context = build_context(records, report_date)
    generator = "rule-template"
    markdown = ""
    error = None

    if config.LLM_API_KEY:
        prompt = USER_PROMPT_TEMPLATE.format(
            date_cn=context["date_cn"], payload=_payload_for_prompt(context)
        )
        try:
            markdown = call_llm(prompt)
            generator = f"llm:{config.LLM_MODEL}"
        except Exception as exc:
            log.warning("大模型调用失败，降级为模板生成：%s", exc)
            error = str(exc)

    if not markdown:
        markdown = fallback_report(context)
        if config.LLM_API_KEY and error:
            generator = "rule-template(llm-failed)"

    title = f"{context['date_cn']} 天气日报"
    path = config.REPORT_DIR / f"{report_date}.md"
    path.write_text(markdown, encoding="utf-8")
    db.save_report(report_date, title, markdown, generator)

    return {
        "date": report_date,
        "title": title,
        "markdown": markdown,
        "generator": generator,
        "path": str(path),
        "cached": False,
        "context": context,
        "llm_error": error,
    }
