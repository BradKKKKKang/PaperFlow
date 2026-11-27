from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from paperflow.config import Settings
from paperflow.pipeline.daily import DailyPipeline
from paperflow.storage.sqlite_repo import SQLiteRepository

if TYPE_CHECKING:
    from paperflow.pipeline.topic_radar import TopicRadar
    from paperflow.pipeline.watchlist_evolver import WatchlistEvolver

logger = logging.getLogger(__name__)

# POSIX crontab day-of-week (0/7=Sun, 1=Mon, ..., 6=Sat) -> APScheduler named weekday
_POSIX_DOW_MAP = {
    "0": "sun",
    "1": "mon",
    "2": "tue",
    "3": "wed",
    "4": "thu",
    "5": "fri",
    "6": "sat",
    "7": "sun",
}


def _posix_dow_to_apscheduler(dow: str) -> str:
    """Convert standard POSIX crontab day-of-week digits (0=Sun, 1=Mon) to APScheduler names."""
    cleaned = (dow or "*").strip()
    if cleaned in ("*", "?"):
        return cleaned
    return re.sub(r"\b([0-7])\b", lambda m: _POSIX_DOW_MAP[m.group(1)], cleaned)


def _cron_trigger_from_posix(cron_expr: str, tz: ZoneInfo) -> CronTrigger | None:
    parts = (cron_expr or "").split()
    if len(parts) != 5:
        return None
    minute, hour, day, month, dow = parts
    return CronTrigger(
        minute=minute,
        hour=hour,
        day=day,
        month=month,
        day_of_week=_posix_dow_to_apscheduler(dow),
        timezone=tz,
    )


def compute_next_cron_iso(cron_expr: str, tz_name: str = "Asia/Shanghai") -> str:
    """Compute the next scheduled fire timestamp (ISO-8601) for a 5-field POSIX cron expression."""
    try:
        tz = ZoneInfo(tz_name)
        trigger = _cron_trigger_from_posix(cron_expr, tz)
        if trigger is None:
            return ""
        now = datetime.now(tz)
        next_fire = trigger.get_next_fire_time(None, now)
        return next_fire.isoformat() if next_fire is not None else ""
    except Exception as exc:
        logger.warning("Failed to compute next cron fire time for %r: %s", cron_expr, exc)
        return ""


def build_scheduler(
    settings: Settings,
    pipeline: DailyPipeline,
    repo: SQLiteRepository,
    *,
    watchlist_evolver: WatchlistEvolver | None = None,
    topic_radar: TopicRadar | None = None,
) -> BackgroundScheduler:
    sched_cfg = settings.config.schedule
    tz = ZoneInfo(sched_cfg.timezone)
    scheduler = BackgroundScheduler(timezone=tz)

    def _run_daily_job() -> None:
        logger.info("Scheduled PaperFlow daily ingest started.")
        try:
            res = pipeline.run_daily(auto_deep_read=False)
            logger.info("Scheduled ingest finished: %s", res)
        except Exception as exc:
            logger.exception("Scheduled ingest failed: %s", exc)

    def _run_watchlist_evolve_job() -> None:
        if watchlist_evolver is None:
            return
        logger.info("Scheduled PaperFlow weekly watchlist self-evolution started.")
        try:
            report = watchlist_evolver.evolve(dry_run=False)
            logger.info(
                "Scheduled watchlist evolution finished: promoted=%s paused=%s pruned=%s",
                report.promoted,
                report.paused,
                report.pruned,
            )
        except Exception as exc:
            logger.exception("Scheduled watchlist evolution failed: %s", exc)

    def _run_topic_radar_job() -> None:
        if topic_radar is None:
            return
        logger.info("Scheduled PaperFlow weekly TopicRadar discovery started.")
        try:
            run, proposals = topic_radar.run_weekly_discovery(force=False, dry_run=False)
            logger.info(
                "Scheduled TopicRadar finished: run_id=%s status=%s proposals=%d",
                run.run_id,
                run.status,
                len(proposals),
            )
        except Exception as exc:
            logger.exception("Scheduled TopicRadar failed: %s", exc)

    if sched_cfg.enabled:
        daily_trigger = _cron_trigger_from_posix(sched_cfg.daily_cron, tz)
        if daily_trigger is not None:
            scheduler.add_job(
                _run_daily_job,
                daily_trigger,
                id="paperflow_daily_ingest",
                replace_existing=True,
                misfire_grace_time=3600,
            )

        if watchlist_evolver is not None and settings.config.watchlist.enabled:
            evolve_trigger = _cron_trigger_from_posix(settings.config.watchlist.evolve_cron, tz)
            if evolve_trigger is not None:
                scheduler.add_job(
                    _run_watchlist_evolve_job,
                    evolve_trigger,
                    id="paperflow_watchlist_evolve",
                    replace_existing=True,
                    misfire_grace_time=7200,
                )

        if topic_radar is not None and settings.config.topic_discovery.enabled:
            radar_trigger = _cron_trigger_from_posix(settings.config.topic_discovery.cron, tz)
            if radar_trigger is not None:
                scheduler.add_job(
                    _run_topic_radar_job,
                    radar_trigger,
                    id="paperflow_topic_radar",
                    replace_existing=True,
                    misfire_grace_time=7200,
                )

        if sched_cfg.catch_up_on_start:
            today = datetime.now(tz).strftime("%Y-%m-%d")
            if repo.get_digest(today) is None:
                logger.info("No digest found for %s; scheduling catch-up run.", today)
                scheduler.add_job(
                    _run_daily_job,
                    "date",
                    id="paperflow_catchup",
                    replace_existing=True,
                )

    return scheduler
