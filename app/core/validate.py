"""pandas 数据校验：缺失值 / 异常值检测，异常记录标记隔离。

约定：
- 关键字段（日期、最高温、最低温）缺失或非法 → status=isolated，不进入日报
- 非致命问题（昼夜温差过大、湿度缺失） → 保留为 valid，但把原因写进 issue 供人工复核
"""
from __future__ import annotations

import math

import pandas as pd

from .. import config

NUMERIC_FIELDS = ["temp_high", "temp_low", "temp_now", "humidity", "aqi", "rain"]


def _to_num(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce")


def validate(records: list[dict], today: str) -> tuple[list[dict], list[dict], dict]:
    """返回 (有效记录, 隔离记录, 统计摘要)。"""
    if not records:
        return [], [], {"total": 0, "valid": 0, "isolated": 0}

    df = pd.DataFrame(records)
    for field in NUMERIC_FIELDS:
        if field not in df.columns:
            df[field] = None
        df[field] = _to_num(df[field])
    if "weather_day" not in df.columns:
        df["weather_day"] = None

    severe: list[list[str]] = [[] for _ in range(len(df))]
    warn: list[list[str]] = [[] for _ in range(len(df))]

    for i, row in enumerate(df.itertuples(index=False)):
        high, low = row.temp_high, row.temp_low

        # 1) 关键字段缺失
        if pd.isna(high) or pd.isna(low):
            severe[i].append("最高/最低温缺失")
        else:
            # 2) 温度越界
            if not (config.TEMP_MIN <= high <= config.TEMP_MAX):
                severe[i].append(f"最高温越界({high}℃)")
            if not (config.TEMP_MIN <= low <= config.TEMP_MAX):
                severe[i].append(f"最低温越界({low}℃)")
            # 3) 高低温倒挂
            if high < low:
                severe[i].append("最高温低于最低温")
            # 4) 昼夜温差过大（告警，不隔离）
            elif high - low > config.DIFF_WARN:
                warn[i].append(f"昼夜温差{high - low:.0f}℃")

        # 5) 湿度越界 / 缺失
        humidity = row.humidity
        if not pd.isna(humidity):
            if not (config.HUMIDITY_MIN <= humidity <= config.HUMIDITY_MAX):
                severe[i].append(f"湿度越界({humidity}%)")
        elif row.obs_date == today:
            warn[i].append("今日湿度缺失")

        # 6) 天气现象缺失（用图标兜底后仍为空）
        if not row.weather_day or str(row.weather_day).strip() in {"", "nan", "None"}:
            warn[i].append("天气现象缺失")

    df["_severe"] = ["；".join(items) for items in severe]
    df["_warn"] = ["；".join(items) for items in warn]
    df["status"] = df["_severe"].apply(lambda s: "isolated" if s else "valid")
    df["issue"] = [
        (s + ("；" if s and w else "") + w) if (s or w) else None
        for s, w in zip(df["_severe"], df["_warn"])
    ]

    def _clean(frame: pd.DataFrame) -> list[dict]:
        text_fields = ["weather_day", "weather_night", "wind_dir", "wind_level", "issue", "source"]
        out: list[dict] = []
        for item in frame.to_dict(orient="records"):
            item.pop("_severe", None)
            item.pop("_warn", None)
            for field in NUMERIC_FIELDS:
                value = item.get(field)
                if value is None or (isinstance(value, float) and math.isnan(value)) or value is pd.NaT:
                    item[field] = None
            for field in text_fields:
                value = item.get(field)
                # pandas 会把 None 转成 NaN，写入 MySQL 时会变成字符串 'nan'
                if value is None or (isinstance(value, float) and math.isnan(value)):
                    item[field] = None
            out.append(item)
        return out

    valid = _clean(df[df["status"] == "valid"])
    isolated = _clean(df[df["status"] == "isolated"])

    summary = {
        "total": len(df),
        "valid": len(valid),
        "isolated": len(isolated),
        "warnings": int((df["_warn"] != "").sum()),
        "missing_temp": int(df["_severe"].str.contains("缺失").sum()),
        "out_of_range": int(df["_severe"].str.contains("越界").sum()),
        "reversed": int(df["_severe"].str.contains("最高温低于最低温").sum()),
        "isolated_detail": [
            {"city": r["city"], "obs_date": r["obs_date"], "issue": r["issue"]}
            for r in df[df["status"] == "isolated"].to_dict(orient="records")
        ],
    }
    return valid, isolated, summary


def trend_table(records: list[dict]) -> pd.DataFrame:
    """按城市整理温度趋势，供 Prompt 与前端复用。"""
    if not records:
        return pd.DataFrame()
    df = pd.DataFrame(records)
    df = df[df["status"] == "valid"].copy()
    if df.empty:
        return df
    for field in ["temp_high", "temp_low"]:
        df[field] = _to_num(df[field])
    df = df.sort_values(["city_code", "obs_date"])
    return df
