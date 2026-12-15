from datetime import datetime, timezone
import logging
import os
import threading
import time

import psutil
from sqlalchemy.orm import Session

from .database import MetricSnapshot, SessionLocal

logger = logging.getLogger(__name__)

_net_lock = threading.Lock()
_prev_net_bytes_sent: float = 0.0
_prev_net_bytes_recv: float = 0.0
_prev_net_time: float = 0.0


def collect_metrics() -> dict:
    global _prev_net_bytes_sent, _prev_net_bytes_recv, _prev_net_time

    cpu_percent = psutil.cpu_percent(interval=1)
    cpu_count = psutil.cpu_count(logical=True) or 1

    try:
        load_avg = psutil.getloadavg()
    except (AttributeError, OSError):
        load_avg = (None, None, None)

    ram = psutil.virtual_memory()
    ram_total_mb = ram.total / (1024 ** 2)
    ram_used_mb = ram.used / (1024 ** 2)
    ram_percent = ram.percent

    try:
        swap = psutil.swap_memory()
        swap_total_mb = swap.total / (1024 ** 2)
        swap_used_mb = swap.used / (1024 ** 2)
        swap_percent = swap.percent
    except (RuntimeError, NotImplementedError, OSError):
        swap_total_mb = 0.0
        swap_used_mb = 0.0
        swap_percent = 0.0

    disk_path = os.getenv("DISK_MONITOR_PATH", "/").strip() or "/"
    try:
        disk = psutil.disk_usage(disk_path)
    except OSError as exc:
        if disk_path != "/":
            logger.warning("DISK_MONITOR_PATH %r unavailable (%s); falling back to '/'", disk_path, exc)
            disk = psutil.disk_usage("/")
        else:
            raise
    disk_total_gb = disk.total / (1024 ** 3)
    disk_used_gb = disk.used / (1024 ** 3)
    disk_percent = disk.percent

    with _net_lock:
        net = psutil.net_io_counters()
        now = time.monotonic()
        if net is None:
            net_bytes_sent_rate = 0.0
            net_bytes_recv_rate = 0.0
        else:
            if _prev_net_time > 0:
                elapsed = now - _prev_net_time
                if elapsed > 0:
                    net_bytes_sent_rate = max(0.0, (net.bytes_sent - _prev_net_bytes_sent) / elapsed)
                    net_bytes_recv_rate = max(0.0, (net.bytes_recv - _prev_net_bytes_recv) / elapsed)
                else:
                    net_bytes_sent_rate = 0.0
                    net_bytes_recv_rate = 0.0
            else:
                net_bytes_sent_rate = 0.0
                net_bytes_recv_rate = 0.0

            _prev_net_bytes_sent = net.bytes_sent
            _prev_net_bytes_recv = net.bytes_recv
            _prev_net_time = now

    return {
        "timestamp": datetime.now(timezone.utc),
        "cpu_percent": round(cpu_percent, 2),
        "cpu_count": cpu_count,
        "ram_total_mb": round(ram_total_mb, 2),
        "ram_used_mb": round(ram_used_mb, 2),
        "ram_percent": round(ram_percent, 2),
        "swap_total_mb": round(swap_total_mb, 2),
        "swap_used_mb": round(swap_used_mb, 2),
        "swap_percent": round(swap_percent, 2),
        "disk_total_gb": round(disk_total_gb, 2),
        "disk_used_gb": round(disk_used_gb, 2),
        "disk_percent": round(disk_percent, 2),
        "net_bytes_sent": round(net_bytes_sent_rate, 2),
        "net_bytes_recv": round(net_bytes_recv_rate, 2),
        "load_avg_1": load_avg[0],
        "load_avg_5": load_avg[1],
        "load_avg_15": load_avg[2],
    }


def save_metrics(metrics: dict) -> MetricSnapshot:
    db: Session = SessionLocal()
    try:
        snapshot = MetricSnapshot(**metrics)
        db.add(snapshot)
        db.commit()
        db.refresh(snapshot)
        logger.info(
            "Saved metrics: CPU=%s%% RAM=%s%% Disk=%s%%",
            metrics["cpu_percent"],
            metrics["ram_percent"],
            metrics["disk_percent"],
        )
        return snapshot
    except Exception as e:
        db.rollback()
        logger.error("Failed to save metrics: %s", e)
        raise
    finally:
        db.close()


def collect_and_save() -> MetricSnapshot:
    metrics = collect_metrics()
    return save_metrics(metrics)
