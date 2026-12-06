import asyncio
from datetime import datetime, timedelta, timezone
import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from .ai_analyzer import analyze_metrics
from .alerting import _safe_int_env, check_thresholds, send_telegram_alert
from .collector import collect_and_save
from .database import MetricSnapshot, SessionLocal

logger = logging.getLogger(__name__)

COLLECT_INTERVAL = _safe_int_env("COLLECT_INTERVAL_SECONDS", 60, min_value=5)
AI_INTERVAL = _safe_int_env("AI_INTERVAL_SECONDS", 300, min_value=15)
RETENTION_DAYS = _safe_int_env("RETENTION_DAYS", 30, min_value=1)

_scheduler = BackgroundScheduler(timezone="UTC")


def is_scheduler_healthy() -> bool:
    return _scheduler.running


async def _dispatch_threshold_alerts(triggered: list[dict]) -> None:
    await asyncio.gather(
        *(
            send_telegram_alert(
                alert_type=alert["alert_type"],
                severity=alert["severity"],
                message=alert["message"],
            )
            for alert in triggered
        )
    )


def _run_collection_job():
    try:
        snapshot = collect_and_save()

        metrics = {
            "cpu_percent": snapshot.cpu_percent,
            "cpu_count": snapshot.cpu_count,
            "ram_total_mb": snapshot.ram_total_mb,
            "ram_used_mb": snapshot.ram_used_mb,
            "ram_percent": snapshot.ram_percent,
            "disk_total_gb": snapshot.disk_total_gb,
            "disk_used_gb": snapshot.disk_used_gb,
            "disk_percent": snapshot.disk_percent,
        }

        triggered = check_thresholds(metrics)
        if triggered:
            for alert in triggered:
                logger.warning("Threshold alert: %s [%s]", alert["alert_type"], alert["severity"])
            asyncio.run(_dispatch_threshold_alerts(triggered))

    except Exception as e:
        logger.error("Collection job failed: %s", e)


def _run_ai_analysis_job():
    try:
        logger.info("Running AI analysis...")
        result = analyze_metrics()

        if result.get("anomaly_detected") and result.get("severity") != "none":
            logger.warning(
                "AI anomaly detected [%s]: %s",
                result["severity"],
                result["summary"],
            )
            asyncio.run(
                send_telegram_alert(
                    alert_type="ai_anomaly",
                    severity=result["severity"],
                    message=result["summary"],
                    ai_analysis=(
                        f"{result['analysis']}\n\nRecommended: {result['recommended_action']}"
                    ),
                )
            )
        else:
            logger.info("AI analysis: no anomaly — %s", result.get("summary"))

    except Exception as e:
        logger.error("AI analysis job failed: %s", e)


def _run_retention_job():
    cutoff = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
    db = SessionLocal()
    try:
        deleted = (
            db.query(MetricSnapshot)
            .filter(MetricSnapshot.timestamp < cutoff)
            .delete()
        )
        db.commit()
        logger.info(
            "Retention: removed %s snapshots older than %s days",
            deleted,
            RETENTION_DAYS,
        )
    except Exception as e:
        db.rollback()
        logger.error("Retention job failed: %s", e)
    finally:
        db.close()


def start_scheduler():
    global _scheduler
    if _scheduler.running:
        return
    if _scheduler.state == 2:
        _scheduler = BackgroundScheduler(timezone="UTC")

    _scheduler.add_job(
        _run_collection_job,
        trigger=IntervalTrigger(seconds=COLLECT_INTERVAL),
        id="metric_collection",
        name="Collect system metrics",
        replace_existing=True,
        max_instances=1,
        misfire_grace_time=30,
    )

    _scheduler.add_job(
        _run_ai_analysis_job,
        trigger=IntervalTrigger(seconds=AI_INTERVAL),
        id="ai_analysis",
        name="AI metric analysis",
        replace_existing=True,
        max_instances=1,
        misfire_grace_time=60,
    )

    _scheduler.add_job(
        _run_retention_job,
        trigger=CronTrigger(hour=0, minute=0, timezone="UTC"),
        id="retention",
        name="Delete old metrics",
        replace_existing=True,
        max_instances=1,
    )

    _scheduler.start()
    logger.info(
        "Scheduler started — collecting every %ss, AI analysis every %ss, retention policy: %s days",
        COLLECT_INTERVAL,
        AI_INTERVAL,
        RETENTION_DAYS,
    )


def stop_scheduler():
    if _scheduler.running:
        _scheduler.shutdown(wait=True)
        logger.info("Scheduler stopped")
