"""定时任务：每天固定时间采集 + 生成日报（轻量线程实现，无额外依赖）。"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime

from .. import config
from . import collector, db, report

log = logging.getLogger("scheduler")


class DailyScheduler:
    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._done: dict[str, str] = {}

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="daily-scheduler", daemon=True)
        self._thread.start()
        log.info("定时任务已启动：采集 %s / 日报 %s", config.COLLECT_AT, config.REPORT_AT)

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:
                log.exception("定时任务执行异常")
            self._stop.wait(30)

    def _tick(self) -> None:
        now = datetime.now()
        today = date.today().isoformat()
        hhmm = now.strftime("%H:%M")

        if hhmm == config.COLLECT_AT and self._done.get("collect") != today:
            log.info("到达采集时间 %s，开始采集", hhmm)
            collector.run_collection(resume=True)
            self._done["collect"] = today

        if hhmm == config.REPORT_AT and self._done.get("report") != today:
            log.info("到达日报时间 %s，开始生成日报", hhmm)
            try:
                report.generate_report(today, force=True)
            except Exception as exc:
                log.warning("日报生成失败：%s", exc)
            self._done["report"] = today

        # 跨天清理标记
        for key in list(self._done):
            if self._done[key] != today:
                self._done.pop(key, None)


scheduler = DailyScheduler()


def bootstrap() -> None:
    """启动时初始化数据库；若库里没有任何数据则自动跑一次采集，保证前端有内容。"""
    db.init_db()
    stats = db.stats()
    if stats["total"] == 0:
        log.info("数据库为空，执行首次采集")
        try:
            result = collector.run_collection(resume=False)
            log.info("首次采集完成：%s", result.get("message"))
            report.generate_report(force=True)
        except Exception:
            log.exception("首次采集失败，前端将显示空数据")
