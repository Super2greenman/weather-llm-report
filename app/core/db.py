"""数据访问层：同一套 SQL 同时适配 SQLite（默认）与 MySQL。

对外只暴露语义化函数，上层不关心方言差异。
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Iterable, Iterator

from .. import config

IS_MYSQL = config.DB_ENGINE == "mysql"

if IS_MYSQL:
    import pymysql
    from pymysql.cursors import DictCursor


# ---------------------------------------------------------------- 建表语句
DDL_SQLITE = [
    """
    CREATE TABLE IF NOT EXISTS weather_records (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        city         TEXT NOT NULL,
        city_code    TEXT NOT NULL,
        obs_date     TEXT NOT NULL,
        weather_day  TEXT,
        weather_night TEXT,
        temp_high    REAL,
        temp_low     REAL,
        temp_now     REAL,
        wind_dir     TEXT,
        wind_level   TEXT,
        humidity     REAL,
        aqi          REAL,
        rain         REAL,
        source       TEXT,
        status       TEXT NOT NULL DEFAULT 'valid',
        issue        TEXT,
        fetched_at   TEXT NOT NULL,
        UNIQUE (city_code, obs_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS collect_runs (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at  TEXT NOT NULL,
        finished_at TEXT,
        status      TEXT NOT NULL DEFAULT 'running',
        cities_total INTEGER DEFAULT 0,
        cities_ok    INTEGER DEFAULT 0,
        cities_failed INTEGER DEFAULT 0,
        inserted     INTEGER DEFAULT 0,
        updated      INTEGER DEFAULT 0,
        isolated     INTEGER DEFAULT 0,
        message      TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reports (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        report_date TEXT NOT NULL UNIQUE,
        title      TEXT,
        markdown   TEXT NOT NULL,
        generator  TEXT,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS city_cache (
        code        TEXT PRIMARY KEY,
        name        TEXT NOT NULL,
        province    TEXT,
        keyword     TEXT,
        updated_at  TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS chat_messages (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id  TEXT NOT NULL,
        city_code   TEXT,
        city_name   TEXT,
        role        TEXT NOT NULL,
        content     TEXT NOT NULL,
        generator   TEXT,
        created_at  TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_chat_session ON chat_messages (session_id, id)
    """,
]

DDL_MYSQL = [
    """
    CREATE TABLE IF NOT EXISTS weather_records (
        id           INT AUTO_INCREMENT PRIMARY KEY,
        city         VARCHAR(32) NOT NULL,
        city_code    VARCHAR(16) NOT NULL,
        obs_date     DATE NOT NULL,
        weather_day  VARCHAR(32),
        weather_night VARCHAR(32),
        temp_high    DOUBLE,
        temp_low     DOUBLE,
        temp_now     DOUBLE,
        wind_dir     VARCHAR(32),
        wind_level   VARCHAR(32),
        humidity     DOUBLE,
        aqi          DOUBLE,
        rain         DOUBLE,
        source       VARCHAR(32),
        status       VARCHAR(16) NOT NULL DEFAULT 'valid',
        issue        VARCHAR(255),
        fetched_at   DATETIME NOT NULL,
        UNIQUE KEY uk_city_date (city_code, obs_date)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS collect_runs (
        id          INT AUTO_INCREMENT PRIMARY KEY,
        started_at  DATETIME NOT NULL,
        finished_at DATETIME,
        status      VARCHAR(16) NOT NULL DEFAULT 'running',
        cities_total INT DEFAULT 0,
        cities_ok    INT DEFAULT 0,
        cities_failed INT DEFAULT 0,
        inserted     INT DEFAULT 0,
        updated      INT DEFAULT 0,
        isolated     INT DEFAULT 0,
        message      TEXT
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS reports (
        id          INT AUTO_INCREMENT PRIMARY KEY,
        report_date DATE NOT NULL UNIQUE,
        title       VARCHAR(128),
        markdown    LONGTEXT NOT NULL,
        generator   VARCHAR(32),
        created_at  DATETIME NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS city_cache (
        code        VARCHAR(16) PRIMARY KEY,
        name        VARCHAR(64) NOT NULL,
        province    VARCHAR(32),
        keyword     VARCHAR(64),
        updated_at  DATETIME NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS chat_messages (
        id          INT AUTO_INCREMENT PRIMARY KEY,
        session_id  VARCHAR(64) NOT NULL,
        city_code   VARCHAR(16),
        city_name   VARCHAR(64),
        role        VARCHAR(16) NOT NULL,
        content     LONGTEXT NOT NULL,
        generator   VARCHAR(32),
        created_at  DATETIME NOT NULL,
        INDEX idx_chat_session (session_id, id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
]


def _ensure_mysql_database() -> None:
    """目标库不存在时自动建库。"""
    conn = pymysql.connect(
        host=config.MYSQL["host"],
        port=config.MYSQL["port"],
        user=config.MYSQL["user"],
        password=config.MYSQL["password"],
        charset=config.MYSQL["charset"],
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{config.MYSQL['database']}` "
                "DEFAULT CHARACTER SET utf8mb4"
            )
        conn.commit()
    finally:
        conn.close()


@contextmanager
def connect() -> Iterator[Any]:
    if IS_MYSQL:
        conn = pymysql.connect(
            host=config.MYSQL["host"],
            port=config.MYSQL["port"],
            user=config.MYSQL["user"],
            password=config.MYSQL["password"],
            database=config.MYSQL["database"],
            charset=config.MYSQL["charset"],
            cursorclass=DictCursor,
            autocommit=False,
        )
    else:
        conn = sqlite3.connect(str(config.SQLITE_PATH), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _sql(text: str) -> str:
    """SQLite 的 ? 占位符与 MySQL 的 %s 互转。"""
    return text.replace("?", "%s") if IS_MYSQL else text


def _rows(cur) -> list[dict]:
    rows = cur.fetchall()
    if not rows:
        return []
    if IS_MYSQL:
        return [dict(r) for r in rows]
    return [dict(r) for r in rows]


def init_db() -> None:
    if IS_MYSQL:
        _ensure_mysql_database()
        ddl = DDL_MYSQL
    else:
        ddl = DDL_SQLITE
    with connect() as conn:
        cur = conn.cursor()
        for stmt in ddl:
            cur.execute(stmt)
        cur.close()


# ---------------------------------------------------------------- 天气记录
_RECORD_FIELDS = (
    "city", "city_code", "obs_date", "weather_day", "weather_night",
    "temp_high", "temp_low", "temp_now", "wind_dir", "wind_level",
    "humidity", "aqi", "rain", "source", "status", "issue", "fetched_at",
)


def upsert_records(records: Iterable[dict]) -> dict:
    """按 (城市, 日期) 去重写入。已存在则更新，返回新增 / 更新条数。"""
    records = list(records)
    if not records:
        return {"inserted": 0, "updated": 0}

    inserted = updated = 0
    with connect() as conn:
        cur = conn.cursor()
        for row in records:
            cur.execute(
                _sql("SELECT id FROM weather_records WHERE city_code=? AND obs_date=?"),
                (row["city_code"], row["obs_date"]),
            )
            exists = cur.fetchone() is not None
            if exists:
                fields = [f for f in _RECORD_FIELDS if f not in ("city_code", "obs_date")]
                assignments = ", ".join(f"{f}=?" for f in fields)
                values = [row.get(f) for f in fields] + [row["city_code"], row["obs_date"]]
                cur.execute(
                    _sql(f"UPDATE weather_records SET {assignments} WHERE city_code=? AND obs_date=?"),
                    values,
                )
                updated += 1
            else:
                cols = ", ".join(_RECORD_FIELDS)
                marks = ", ".join("?" for _ in _RECORD_FIELDS)
                cur.execute(
                    _sql(f"INSERT INTO weather_records ({cols}) VALUES ({marks})"),
                    [row.get(f) for f in _RECORD_FIELDS],
                )
                inserted += 1
        cur.close()
    return {"inserted": inserted, "updated": updated}


def query_records(city_code: str | None = None, status: str | None = None,
                  start: str | None = None, end: str | None = None,
                  limit: int = 500) -> list[dict]:
    sql = "SELECT * FROM weather_records WHERE 1=1"
    params: list[Any] = []
    if city_code:
        sql += " AND city_code=?"
        params.append(city_code)
    if status:
        sql += " AND status=?"
        params.append(status)
    if start:
        sql += " AND obs_date>=?"
        params.append(start)
    if end:
        sql += " AND obs_date<=?"
        params.append(end)
    sql += " ORDER BY obs_date ASC, city_code ASC LIMIT ?"
    params.append(int(limit))
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(_sql(sql), params)
        rows = _rows(cur)
        cur.close()
    return rows


def latest_by_city() -> list[dict]:
    """每个城市最新一天（今天或未来最近一天）的记录。"""
    sql = """
    SELECT r.* FROM weather_records r
    JOIN (
        SELECT city_code, MIN(obs_date) AS d
        FROM weather_records
        WHERE obs_date >= ?
        GROUP BY city_code
    ) t ON r.city_code = t.city_code AND r.obs_date = t.d
    """
    today = datetime.now().strftime("%Y-%m-%d")
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(_sql(sql), (today,))
        rows = _rows(cur)
        cur.close()
    if not rows:  # 全部数据都在过去时，退回各城市最新一条
        sql2 = """
        SELECT r.* FROM weather_records r
        JOIN (SELECT city_code, MAX(obs_date) AS d FROM weather_records GROUP BY city_code) t
          ON r.city_code = t.city_code AND r.obs_date = t.d
        """
        with connect() as conn:
            cur = conn.cursor()
            cur.execute(sql2)
            rows = _rows(cur)
            cur.close()
    return rows


def stats() -> dict:
    today = datetime.now().strftime("%Y-%m-%d")
    out: dict[str, Any] = {}
    with connect() as conn:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) AS c FROM weather_records")
        out["total"] = int(_rows(cur)[0]["c"])
        cur.execute(_sql("SELECT COUNT(*) AS c FROM weather_records WHERE status=?"), ("valid",))
        out["valid"] = int(_rows(cur)[0]["c"])
        cur.execute(_sql("SELECT COUNT(*) AS c FROM weather_records WHERE status=?"), ("isolated",))
        out["isolated"] = int(_rows(cur)[0]["c"])
        cur.execute("SELECT COUNT(DISTINCT city_code) AS c FROM weather_records")
        out["cities"] = int(_rows(cur)[0]["c"])
        cur.execute(_sql("SELECT COUNT(DISTINCT obs_date) AS c FROM weather_records WHERE obs_date>=?"), (today,))
        out["days_ahead"] = int(_rows(cur)[0]["c"])
        cur.execute("SELECT MAX(fetched_at) AS m FROM weather_records")
        row = _rows(cur)[0]
        out["last_fetched_at"] = row["m"]
        cur.close()
    return out


# ---------------------------------------------------------------- 采集任务
def create_run() -> int:
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(
            _sql("INSERT INTO collect_runs (started_at, status) VALUES (?, ?)"),
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "running"),
        )
        run_id = cur.lastrowid
        cur.close()
    return int(run_id)


def finish_run(run_id: int, **payload) -> None:
    fields = {
        "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        **payload,
    }
    assignments = ", ".join(f"{k}=?" for k in fields)
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(_sql(f"UPDATE collect_runs SET {assignments} WHERE id=?"),
                    [*fields.values(), run_id])
        cur.close()


def list_runs(limit: int = 20) -> list[dict]:
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(_sql("SELECT * FROM collect_runs ORDER BY id DESC LIMIT ?"), (limit,))
        rows = _rows(cur)
        cur.close()
    return rows


# ---------------------------------------------------------------- 日报
def save_report(report_date: str, title: str, markdown: str, generator: str) -> None:
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(_sql("SELECT id FROM reports WHERE report_date=?"), (report_date,))
        exists = cur.fetchone() is not None
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if exists:
            cur.execute(
                _sql("UPDATE reports SET title=?, markdown=?, generator=?, created_at=? WHERE report_date=?"),
                (title, markdown, generator, now, report_date),
            )
        else:
            cur.execute(
                _sql("INSERT INTO reports (report_date, title, markdown, generator, created_at) VALUES (?,?,?,?,?)"),
                (report_date, title, markdown, generator, now),
            )
        cur.close()


def list_reports(limit: int = 30) -> list[dict]:
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(
            _sql("SELECT id, report_date, title, generator, created_at FROM reports "
                 "ORDER BY report_date DESC LIMIT ?"),
            (limit,),
        )
        rows = _rows(cur)
        cur.close()
    return rows


def get_report(report_date: str) -> dict | None:
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(_sql("SELECT * FROM reports WHERE report_date=?"), (report_date,))
        row = cur.fetchone()
        cur.close()
    return dict(row) if row else None


# ---------------------------------------------------------------- 城市缓存
def save_city_cache(cities: list[dict], keyword: str) -> None:
    """把搜索到的城市写入缓存表，供后续联想与离线兜底。"""
    if not cities:
        return
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with connect() as conn:
        cur = conn.cursor()
        for city in cities:
            cur.execute(_sql("SELECT code FROM city_cache WHERE code=?"), (city["code"],))
            if cur.fetchone():
                cur.execute(
                    _sql("UPDATE city_cache SET name=?, province=?, keyword=?, updated_at=? WHERE code=?"),
                    (city["name"], city.get("province"), keyword, now, city["code"]),
                )
            else:
                cur.execute(
                    _sql("INSERT INTO city_cache (code, name, province, keyword, updated_at) VALUES (?,?,?,?,?)"),
                    (city["code"], city["name"], city.get("province"), keyword, now),
                )
        cur.close()


def search_city_cache(keyword: str, limit: int = 10) -> list[dict]:
    """本地模糊匹配：接口不可用时仍能按已搜过的城市联想。"""
    like = f"%{keyword}%"
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(
            _sql("SELECT code, name, province FROM city_cache "
                 "WHERE name LIKE ? OR keyword LIKE ? ORDER BY updated_at DESC LIMIT ?"),
            (like, like, limit),
        )
        rows = _rows(cur)
        cur.close()
    return rows


# ---------------------------------------------------------------- 对话
def save_chat_message(session_id: str, role: str, content: str,
                      city_code: str | None = None, city_name: str | None = None,
                      generator: str | None = None) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(
            _sql("INSERT INTO chat_messages (session_id, city_code, city_name, role, content, generator, created_at) "
                 "VALUES (?,?,?,?,?,?,?)"),
            (session_id, city_code, city_name, role, content, generator, now),
        )
        cur.close()


def list_chat_messages(session_id: str, limit: int = 200) -> list[dict]:
    """取某会话最近 limit 条，按时间正序返回（id 升序）。"""
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(
            _sql("SELECT id, session_id, city_code, city_name, role, content, generator, created_at "
                 "FROM chat_messages WHERE session_id=? ORDER BY id DESC LIMIT ?"),
            (session_id, limit),
        )
        rows = _rows(cur)
        cur.close()
    rows.reverse()
    return rows


def clear_chat_messages(session_id: str) -> int:
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(_sql("DELETE FROM chat_messages WHERE session_id=?"), (session_id,))
        deleted = cur.rowcount
        cur.close()
    return int(deleted or 0)


def purge_stale_chat_sessions(ttl_hours: int | None = None) -> int:
    """回收过期会话（整段删除，不会把一段对话切成半截）。

    正常离开页面时前端会主动清空；这里兜住「直接关掉浏览器、断网、
    请求没发出去」这类残留，避免 chat_messages 表越积越大。
    判断依据是会话里最后一条消息的时间，而不是单条消息的时间。
    """
    hours = config.CHAT_SESSION_TTL_HOURS if ttl_hours is None else ttl_hours
    try:
        hours = max(int(hours), 1)
    except (TypeError, ValueError):
        hours = 3
    cutoff = (datetime.now() - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")

    deleted = 0
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(_sql("SELECT session_id, MAX(created_at) AS last_at "
                         "FROM chat_messages GROUP BY session_id"))
        stale = [r["session_id"] for r in _rows(cur)
                 if str(r.get("last_at") or "") < cutoff]
        for session_id in stale:
            cur.execute(_sql("DELETE FROM chat_messages WHERE session_id=?"), (session_id,))
            deleted += int(cur.rowcount or 0)
        cur.close()
    return deleted


def chat_sessions(limit: int = 20) -> list[dict]:
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(
            _sql("SELECT session_id, MAX(created_at) AS last_at, COUNT(*) AS total "
                 "FROM chat_messages GROUP BY session_id ORDER BY last_at DESC LIMIT ?"),
            (limit,),
        )
        rows = _rows(cur)
        cur.close()
    return rows
