from datetime import datetime, timezone
import logging
import math
import os
import threading
from typing import Optional

import httpx
from sqlalchemy.orm import Session

from .database import Alert, SessionLocal

logger = logging.getLogger(__name__)

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "")
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "")


def _safe_int_env(name: str, default: int, min_value: int = 0) -> int:
    try:
        val = int(os.getenv(name, str(default)))
        return val if val >= min_value else default
    except (TypeError, ValueError):
        return default


def _safe_float_env(
    name: str,
    default: float,
    min_value: float = 0.0,
    max_value: float = 100.0,
) -> float:
    try:
        val = float(os.getenv(name, str(default)))
        if math.isfinite(val) and min_value <= val <= max_value:
            return val
        return default
    except (TypeError, ValueError):
        return default


ALERT_COOLDOWN_SECONDS = _safe_int_env("ALERT_COOLDOWN_SECONDS", 900, min_value=0)

CPU_WARN_THRESHOLD = _safe_float_env("CPU_WARN_THRESHOLD", 80.0)
CPU_CRIT_THRESHOLD = _safe_float_env("CPU_CRIT_THRESHOLD", 95.0)
RAM_WARN_THRESHOLD = _safe_float_env("RAM_WARN_THRESHOLD", 85.0)
RAM_CRIT_THRESHOLD = _safe_float_env("RAM_CRIT_THRESHOLD", 95.0)
DISK_WARN_THRESHOLD = _safe_float_env("DISK_WARN_THRESHOLD", 85.0)
DISK_CRIT_THRESHOLD = _safe_float_env("DISK_CRIT_THRESHOLD", 95.0)

_cooldown_lock = threading.Lock()
_alert_cooldowns: dict[str, datetime] = {}


def reset_cooldowns() -> None:
    with _cooldown_lock:
        _alert_cooldowns.clear()


def _try_claim_cooldown(alert_type: str) -> tuple[Optional[float], Optional[datetime]]:
    now = datetime.now(timezone.utc)
    with _cooldown_lock:
        last = _alert_cooldowns.get(alert_type)
        if ALERT_COOLDOWN_SECONDS > 0 and last is not None:
            elapsed = (now - last).total_seconds()
            if elapsed < ALERT_COOLDOWN_SECONDS:
                return ALERT_COOLDOWN_SECONDS - elapsed, last
        _alert_cooldowns[alert_type] = now
        return None, last


def _release_cooldown(alert_type: str, previous: Optional[datetime]) -> None:
    with _cooldown_lock:
        if previous is None:
            _alert_cooldowns.pop(alert_type, None)
        else:
            _alert_cooldowns[alert_type] = previous


def _is_on_cooldown(alert_type: str) -> bool:
    if ALERT_COOLDOWN_SECONDS <= 0:
        return False
    with _cooldown_lock:
        last = _alert_cooldowns.get(alert_type)
        if last is None:
            return False
        return (datetime.now(timezone.utc) - last).total_seconds() < ALERT_COOLDOWN_SECONDS


def _mark_sent(alert_type: str) -> None:
    with _cooldown_lock:
        _alert_cooldowns[alert_type] = datetime.now(timezone.utc)


def _format_message(alert_type: str, severity: str, message: str, ai_analysis: str = "") -> str:
    severity_label = {"warning": "WARNING", "critical": "CRITICAL"}.get(severity, severity.upper())

    lines = [
        f"[{severity_label}] Linux Server Alert",
        "",
        f"Type: {alert_type}",
        f"Time: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC",
        "",
        "Details:",
        message,
    ]

    if ai_analysis:
        lines += ["", "AI Analysis:", ai_analysis]

    return "\n".join(lines)


async def _send_slack_webhook(text: str) -> bool:
    if not SLACK_WEBHOOK_URL:
        return False
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(SLACK_WEBHOOK_URL, json={"text": text})
            return resp.status_code == 200
    except Exception as e:
        logger.error("Failed to send Slack webhook: %s", e)
        return False


async def _send_discord_webhook(alert_type: str, severity: str, message: str, ai_analysis: str = "") -> bool:
    if not DISCORD_WEBHOOK_URL:
        return False
    color = 0xFF0000 if severity == "critical" else 0xFFA500
    embed = {
        "title": f"[{severity.upper()}] Linux Server Alert: {alert_type}",
        "description": message,
        "color": color,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "fields": [],
    }
    if ai_analysis:
        embed["fields"].append({"name": "AI Analysis", "value": ai_analysis[:1024], "inline": False})
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(DISCORD_WEBHOOK_URL, json={"embeds": [embed]})
            return resp.status_code in (200, 204)
    except Exception as e:
        logger.error("Failed to send Discord webhook: %s", e)
        return False


async def send_telegram_alert(
    alert_type: str,
    severity: str,
    message: str,
    ai_analysis: str = "",
) -> bool:
    has_channels = bool((TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID) or SLACK_WEBHOOK_URL or DISCORD_WEBHOOK_URL)
    if not has_channels:
        logger.warning("No notification channels configured — recording alert in DB only")

    remaining, prev_cooldown = _try_claim_cooldown(alert_type)
    if remaining is not None:
        logger.info(
            "Alert '%s' suppressed — cooldown active (%.0fs remaining)",
            alert_type,
            remaining,
        )
        _save_alert(alert_type, severity, message, ai_analysis, "suppressed")
        return False

    text = _format_message(alert_type, severity, message, ai_analysis)
    delivery_status = "failed" if has_channels else "pending"

    if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(
                    url,
                    json={"chat_id": TELEGRAM_CHAT_ID, "text": text},
                )
                if response.status_code == 200:
                    delivery_status = "sent"
                    logger.info("Telegram alert sent: %s [%s]", alert_type, severity)
                else:
                    logger.error("Telegram API error %s: %s", response.status_code, response.text)
        except httpx.TimeoutException:
            logger.error("Telegram request timed out")
        except Exception as e:
            logger.error("Failed to send Telegram alert: %s", e)

    if SLACK_WEBHOOK_URL:
        slack_ok = await _send_slack_webhook(text)
        if slack_ok:
            delivery_status = "sent"
            logger.info("Slack webhook sent: %s", alert_type)

    if DISCORD_WEBHOOK_URL:
        discord_ok = await _send_discord_webhook(alert_type, severity, message, ai_analysis)
        if discord_ok:
            delivery_status = "sent"
            logger.info("Discord webhook sent: %s", alert_type)

    if delivery_status != "sent":
        _release_cooldown(alert_type, prev_cooldown)

    _save_alert(alert_type, severity, message, ai_analysis, delivery_status)
    return delivery_status == "sent"


def _save_alert(
    alert_type: str,
    severity: str,
    message: str,
    ai_analysis: str,
    telegram_sent: str,
) -> None:
    db: Session = SessionLocal()
    try:
        alert = Alert(
            alert_type=alert_type,
            severity=severity,
            message=message,
            ai_analysis=ai_analysis or None,
            telegram_sent=telegram_sent,
        )
        db.add(alert)
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error("Failed to save alert to DB: %s", e)
    finally:
        db.close()


def check_thresholds(metrics: dict) -> list[dict]:
    alerts = []

    cpu = metrics.get("cpu_percent", 0.0)
    ram = metrics.get("ram_percent", 0.0)
    ram_used = metrics.get("ram_used_mb", 0.0)
    disk = metrics.get("disk_percent", 0.0)
    disk_used = metrics.get("disk_used_gb", 0.0)
    disk_total = metrics.get("disk_total_gb", 0.0)

    if cpu >= CPU_CRIT_THRESHOLD:
        alerts.append({
            "alert_type": "cpu_critical",
            "severity": "critical",
            "message": f"CPU usage is at {cpu}% (threshold: {CPU_CRIT_THRESHOLD}%)",
        })
    elif cpu >= CPU_WARN_THRESHOLD:
        alerts.append({
            "alert_type": "cpu_high",
            "severity": "warning",
            "message": f"CPU usage is at {cpu}% (threshold: {CPU_WARN_THRESHOLD}%)",
        })

    if ram >= RAM_CRIT_THRESHOLD:
        alerts.append({
            "alert_type": "ram_critical",
            "severity": "critical",
            "message": f"RAM usage is at {ram}% ({ram_used:.0f} MB used, threshold: {RAM_CRIT_THRESHOLD}%)",
        })
    elif ram >= RAM_WARN_THRESHOLD:
        alerts.append({
            "alert_type": "ram_high",
            "severity": "warning",
            "message": f"RAM usage is at {ram}% ({ram_used:.0f} MB used, threshold: {RAM_WARN_THRESHOLD}%)",
        })

    if disk >= DISK_CRIT_THRESHOLD:
        alerts.append({
            "alert_type": "disk_critical",
            "severity": "critical",
            "message": f"Disk usage is at {disk}% ({disk_used:.1f} GB / {disk_total:.1f} GB, threshold: {DISK_CRIT_THRESHOLD}%)",
        })
    elif disk >= DISK_WARN_THRESHOLD:
        alerts.append({
            "alert_type": "disk_high",
            "severity": "warning",
            "message": f"Disk usage is at {disk}% ({disk_used:.1f} GB / {disk_total:.1f} GB, threshold: {DISK_WARN_THRESHOLD}%)",
        })

    return alerts
