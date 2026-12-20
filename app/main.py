from contextlib import asynccontextmanager
import csv
from datetime import datetime, timedelta, timezone
import hmac
import io
import logging
import os
import platform
import socket
import time
from typing import Any, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
import psutil
from pydantic import BaseModel, field_validator
from sqlalchemy import case, desc, func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .ai_analyzer import analyze_metrics, get_latest_ai_analysis
from .alerting import _safe_int_env, send_telegram_alert
from .collector import collect_and_save, collect_metrics
from .database import Alert, MetricSnapshot, get_db, init_db
from .scheduler import is_scheduler_healthy, start_scheduler, stop_scheduler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def _collect_interval_seconds() -> int:
    return _safe_int_env("COLLECT_INTERVAL_SECONDS", 60, min_value=5)


def _escape_csv_cell(value: Any) -> Any:
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{value}"
    return value


def _normalize_utc(ts: datetime) -> datetime:
    return ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts


class MetricResponse(BaseModel):
    id: int
    timestamp: datetime
    cpu_percent: float
    cpu_count: int
    ram_total_mb: float
    ram_used_mb: float
    ram_percent: float
    swap_total_mb: Optional[float] = 0.0
    swap_used_mb: Optional[float] = 0.0
    swap_percent: Optional[float] = 0.0
    disk_total_gb: float
    disk_used_gb: float
    disk_percent: float
    net_bytes_sent: float
    net_bytes_recv: float
    load_avg_1: Optional[float]
    load_avg_5: Optional[float]
    load_avg_15: Optional[float]

    model_config = {"from_attributes": True}

    @field_validator("timestamp", mode="after")
    @classmethod
    def _ensure_timestamp_utc(cls, value: datetime) -> datetime:
        return _normalize_utc(value)


class AlertResponse(BaseModel):
    id: int
    timestamp: datetime
    alert_type: str
    severity: str
    message: str
    ai_analysis: Optional[str]
    telegram_sent: str
    is_resolved: bool = False
    resolved_at: Optional[datetime] = None

    model_config = {"from_attributes": True}

    @field_validator("timestamp", "resolved_at", mode="after")
    @classmethod
    def _ensure_dates_utc(cls, value: Optional[datetime]) -> Optional[datetime]:
        return _normalize_utc(value) if value is not None else None


class AlertStatsResponse(BaseModel):
    total_alerts: int
    open_alerts: int
    resolved_alerts: int
    critical_alerts: int
    warning_alerts: int
    alert_types_breakdown: dict[str, int]
    period_hours: int


class StatsResponse(BaseModel):
    avg_cpu_percent: float
    min_cpu_percent: float
    max_cpu_percent: float
    avg_ram_percent: float
    min_ram_percent: float
    max_ram_percent: float
    avg_disk_percent: float
    min_disk_percent: float
    max_disk_percent: float
    total_net_sent_mb: float
    total_net_recv_mb: float
    snapshot_count: int
    period_hours: int


class SystemInfoResponse(BaseModel):
    hostname: str
    os_name: str
    os_version: str
    kernel: str
    architecture: str
    python_version: str
    cpu_count_logical: int
    cpu_count_physical: int
    total_ram_mb: float
    boot_time: str
    uptime_seconds: float


class ProcessInfo(BaseModel):
    pid: int
    name: str
    username: Optional[str] = None
    cpu_percent: float
    memory_percent: float
    status: str
    create_time: Optional[str] = None
    cmdline: Optional[str] = None


class DiskPartitionInfo(BaseModel):
    device: str
    mountpoint: str
    fstype: str
    total_gb: float
    used_gb: float
    free_gb: float
    percent: float


class NetworkInterfaceInfo(BaseModel):
    interface: str
    bytes_sent_mb: float
    bytes_recv_mb: float
    packets_sent: int
    packets_recv: int
    errin: int
    errout: int
    dropin: int
    dropout: int
    addresses: list[str]


class NetworkStatsResponse(BaseModel):
    interfaces: list[NetworkInterfaceInfo]
    total_connections: int
    connection_states: dict[str, int]


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting up Linux Monitoring System...")
    init_db()
    start_scheduler()
    logger.info("Startup complete")

    yield

    logger.info("Shutting down...")
    stop_scheduler()
    logger.info("Shutdown complete")


app = FastAPI(
    title="Linux Server Monitor",
    description=(
        "AI-powered Linux server monitoring system. "
        "Collects CPU, RAM, Disk, and Network metrics. "
        "Uses Gemini AI for anomaly detection. "
        "Sends Telegram alerts."
    ),
    version="1.0.0",
    lifespan=lifespan,
)

_DEFAULT_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]


def _resolve_allowed_origins(env_value: str) -> list[str]:
    extra = [o.strip() for o in (env_value or "").split(",") if o.strip()]
    return list(dict.fromkeys(_DEFAULT_ORIGINS + extra))


_allowed_origins = _resolve_allowed_origins(os.getenv("ALLOWED_ORIGINS", ""))

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
    allow_headers=["Content-Type", "X-API-Key", "Authorization"],
)

_API_KEY = os.getenv("API_KEY", "").strip()
_IS_PRODUCTION = os.getenv("ENVIRONMENT", "").strip().lower() == "production"
_OPEN_PATHS = {"/", "/readyz", "/docs", "/openapi.json", "/redoc"}


@app.middleware("http")
async def api_key_middleware(request: Request, call_next):
    if request.method == "OPTIONS" or request.url.path in _OPEN_PATHS:
        return await call_next(request)
    if not _API_KEY:
        if _IS_PRODUCTION:
            return JSONResponse(
                status_code=503,
                content={"detail": "Server authentication is not configured"},
            )
        return await call_next(request)
    key = request.headers.get("X-API-Key", "")
    if not hmac.compare_digest(key.encode("utf-8"), _API_KEY.encode("utf-8")):
        return JSONResponse(
            status_code=403,
            content={"detail": "Invalid or missing API key. Add header: X-API-Key: <key>"},
        )
    return await call_next(request)


@app.get("/", summary="Health check")
def root():
    return {"status": "ok", "service": "Linux Server Monitor"}


@app.get("/readyz", summary="Readiness check — confirms scheduler is healthy")
def readyz(db: Session = Depends(get_db)):
    issues = []
    age_seconds = None
    collect_interval = _collect_interval_seconds()

    if not is_scheduler_healthy():
        issues.append("scheduler is not running")

    try:
        recent = db.query(MetricSnapshot).order_by(desc(MetricSnapshot.timestamp)).first()
        if recent:
            ts = _normalize_utc(recent.timestamp)
            age_seconds = (datetime.now(timezone.utc) - ts).total_seconds()
            if age_seconds > collect_interval * 3:
                issues.append(
                    f"last metric is {age_seconds:.0f}s old "
                    f"(expected < {collect_interval * 3}s)"
                )
    except SQLAlchemyError:
        issues.append("database unreachable")

    if issues:
        return JSONResponse(status_code=503, content={"status": "not ready", "issues": issues})

    return {
        "status": "ready",
        "scheduler_running": True,
        "last_metric_age_seconds": round(age_seconds, 1) if age_seconds is not None else None,
    }


@app.get("/metrics/current", summary="Get current live metrics")
def get_current_metrics():
    return collect_metrics()


@app.get(
    "/metrics",
    response_model=list[MetricResponse],
    summary="Get historical metrics",
)
def get_metrics(
    hours: int = Query(default=1, ge=1, le=168, description="How many hours of history to return"),
    limit: int = Query(default=100, ge=1, le=1000, description="Max number of records"),
    offset: int = Query(default=0, ge=0, description="Number of records to skip (pagination)"),
    db: Session = Depends(get_db),
):
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    return (
        db.query(MetricSnapshot)
        .filter(MetricSnapshot.timestamp >= since)
        .order_by(desc(MetricSnapshot.timestamp))
        .offset(offset)
        .limit(limit)
        .all()
    )


@app.get(
    "/metrics/latest",
    response_model=MetricResponse,
    summary="Get the most recent stored metric snapshot",
)
def get_latest_metric(db: Session = Depends(get_db)):
    snapshot = (
        db.query(MetricSnapshot)
        .order_by(desc(MetricSnapshot.timestamp))
        .first()
    )
    if not snapshot:
        raise HTTPException(status_code=404, detail="No metrics have been collected yet")
    return snapshot


@app.get(
    "/metrics/stats",
    response_model=StatsResponse,
    summary="Get aggregated statistics",
)
def get_stats(
    hours: int = Query(default=24, ge=1, le=168),
    db: Session = Depends(get_db),
):
    since = datetime.now(timezone.utc) - timedelta(hours=hours)

    result = db.query(
        func.avg(MetricSnapshot.cpu_percent).label("avg_cpu"),
        func.min(MetricSnapshot.cpu_percent).label("min_cpu"),
        func.max(MetricSnapshot.cpu_percent).label("max_cpu"),
        func.avg(MetricSnapshot.ram_percent).label("avg_ram"),
        func.min(MetricSnapshot.ram_percent).label("min_ram"),
        func.max(MetricSnapshot.ram_percent).label("max_ram"),
        func.avg(MetricSnapshot.disk_percent).label("avg_disk"),
        func.min(MetricSnapshot.disk_percent).label("min_disk"),
        func.max(MetricSnapshot.disk_percent).label("max_disk"),
        func.count(MetricSnapshot.id).label("count"),
    ).filter(MetricSnapshot.timestamp >= since).first()

    if not result or result.count == 0:
        raise HTTPException(status_code=404, detail="No data found for the specified period")

    collect_interval = _collect_interval_seconds()
    max_step = float(collect_interval * 5)
    net_rows = (
        db.query(
            MetricSnapshot.timestamp,
            MetricSnapshot.net_bytes_sent,
            MetricSnapshot.net_bytes_recv,
        )
        .filter(MetricSnapshot.timestamp >= since)
        .order_by(MetricSnapshot.timestamp.asc())
        .all()
    )

    total_sent_bytes = 0.0
    total_recv_bytes = 0.0
    prev_ts: Optional[datetime] = None
    for row_ts, sent_rate, recv_rate in net_rows:
        curr_ts = _normalize_utc(row_ts)
        if prev_ts is None:
            dt = float(collect_interval)
        else:
            raw_dt = (curr_ts - prev_ts).total_seconds()
            dt = max(0.0, min(raw_dt, max_step))
        total_sent_bytes += max(0.0, sent_rate or 0.0) * dt
        total_recv_bytes += max(0.0, recv_rate or 0.0) * dt
        prev_ts = curr_ts

    return StatsResponse(
        avg_cpu_percent=round(result.avg_cpu or 0, 2),
        min_cpu_percent=round(result.min_cpu or 0, 2),
        max_cpu_percent=round(result.max_cpu or 0, 2),
        avg_ram_percent=round(result.avg_ram or 0, 2),
        min_ram_percent=round(result.min_ram or 0, 2),
        max_ram_percent=round(result.max_ram or 0, 2),
        avg_disk_percent=round(result.avg_disk or 0, 2),
        min_disk_percent=round(result.min_disk or 0, 2),
        max_disk_percent=round(result.max_disk or 0, 2),
        total_net_sent_mb=round(total_sent_bytes / (1024 ** 2), 2),
        total_net_recv_mb=round(total_recv_bytes / (1024 ** 2), 2),
        snapshot_count=result.count,
        period_hours=hours,
    )


@app.get("/metrics/export", summary="Export metrics snapshots to CSV or JSON")
def export_metrics(
    hours: int = Query(default=24, ge=1, le=168, description="Timeframe to export"),
    format: str = Query(default="csv", pattern="^(csv|json)$", description="Export format: 'csv' or 'json'"),
    db: Session = Depends(get_db),
):
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    snapshots = (
        db.query(MetricSnapshot)
        .filter(MetricSnapshot.timestamp >= since)
        .order_by(MetricSnapshot.timestamp.asc())
        .all()
    )

    timestamp_str = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

    if format == "json":
        data = [
            {
                "id": s.id,
                "timestamp": _normalize_utc(s.timestamp).isoformat(),
                "cpu_percent": s.cpu_percent,
                "cpu_count": s.cpu_count,
                "ram_total_mb": s.ram_total_mb,
                "ram_used_mb": s.ram_used_mb,
                "ram_percent": s.ram_percent,
                "swap_total_mb": s.swap_total_mb,
                "swap_used_mb": s.swap_used_mb,
                "swap_percent": s.swap_percent,
                "disk_total_gb": s.disk_total_gb,
                "disk_used_gb": s.disk_used_gb,
                "disk_percent": s.disk_percent,
                "net_bytes_sent": s.net_bytes_sent,
                "net_bytes_recv": s.net_bytes_recv,
                "load_avg_1": s.load_avg_1,
                "load_avg_5": s.load_avg_5,
                "load_avg_15": s.load_avg_15,
            }
            for s in snapshots
        ]
        return JSONResponse(
            content=data,
            headers={"Content-Disposition": f"attachment; filename=metrics_{timestamp_str}.json"},
        )

    def _csv_rows():
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "timestamp", "cpu_percent", "cpu_count", "ram_total_mb", "ram_used_mb",
            "ram_percent", "swap_total_mb", "swap_used_mb", "swap_percent",
            "disk_total_gb", "disk_used_gb", "disk_percent",
            "net_bytes_sent", "net_bytes_recv", "load_avg_1", "load_avg_5", "load_avg_15",
        ])
        yield buf.getvalue()
        buf.seek(0)
        buf.truncate(0)

        for s in snapshots:
            writer.writerow([
                _escape_csv_cell(_normalize_utc(s.timestamp).isoformat()),
                s.cpu_percent,
                s.cpu_count,
                s.ram_total_mb,
                s.ram_used_mb,
                s.ram_percent,
                s.swap_total_mb,
                s.swap_used_mb,
                s.swap_percent,
                s.disk_total_gb,
                s.disk_used_gb,
                s.disk_percent,
                s.net_bytes_sent,
                s.net_bytes_recv,
                s.load_avg_1,
                s.load_avg_5,
                s.load_avg_15,
            ])
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate(0)

    return StreamingResponse(
        _csv_rows(),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=metrics_{timestamp_str}.csv"},
    )


@app.get(
    "/alerts",
    response_model=list[AlertResponse],
    summary="Get alert history",
)
def get_alerts(
    hours: int = Query(default=24, ge=1, le=168),
    severity: Optional[str] = Query(
        default=None,
        pattern="^(warning|critical)$",
        description="Filter by severity: warning or critical",
    ),
    resolved: Optional[bool] = Query(default=None, description="Filter by resolution status"),
    limit: int = Query(default=100, ge=1, le=1000, description="Max number of records"),
    offset: int = Query(default=0, ge=0, description="Number of records to skip (pagination)"),
    db: Session = Depends(get_db),
):
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    query = (
        db.query(Alert)
        .filter(Alert.timestamp >= since)
        .order_by(desc(Alert.timestamp))
    )
    if severity:
        query = query.filter(Alert.severity == severity)
    if resolved is not None:
        query = query.filter(Alert.is_resolved == resolved)
    return query.offset(offset).limit(limit).all()


@app.patch(
    "/alerts/{alert_id}/resolve",
    response_model=AlertResponse,
    summary="Mark an alert as resolved",
)
def resolve_alert(alert_id: int, db: Session = Depends(get_db)):
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")

    if not alert.is_resolved:
        alert.is_resolved = True
        alert.resolved_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(alert)
    return alert


@app.get(
    "/alerts/stats",
    response_model=AlertStatsResponse,
    summary="Get alert triage and distribution statistics",
)
def get_alert_stats(
    hours: int = Query(default=24, ge=1, le=168),
    db: Session = Depends(get_db),
):
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    agg = db.query(
        func.count(Alert.id).label("total"),
        func.sum(case((Alert.is_resolved.is_(True), 1), else_=0)).label("resolved"),
        func.sum(case((Alert.severity == "critical", 1), else_=0)).label("critical"),
        func.sum(case((Alert.severity == "warning", 1), else_=0)).label("warning"),
    ).filter(Alert.timestamp >= since).first()

    total = int(agg.total or 0) if agg else 0
    resolved = int(agg.resolved or 0) if agg else 0
    critical = int(agg.critical or 0) if agg else 0
    warning = int(agg.warning or 0) if agg else 0

    type_rows = (
        db.query(Alert.alert_type, func.count(Alert.id))
        .filter(Alert.timestamp >= since)
        .group_by(Alert.alert_type)
        .all()
    )
    breakdown = {alert_type: int(cnt) for alert_type, cnt in type_rows}

    return AlertStatsResponse(
        total_alerts=total,
        open_alerts=total - resolved,
        resolved_alerts=resolved,
        critical_alerts=critical,
        warning_alerts=warning,
        alert_types_breakdown=breakdown,
        period_hours=hours,
    )


@app.post("/metrics/collect", summary="Manually trigger a metric collection")
def trigger_collection():
    try:
        snapshot = collect_and_save()
    except SQLAlchemyError as exc:
        logger.error("Manual metric collection failed: %s", exc)
        raise HTTPException(status_code=503, detail="Database unavailable during metric collection")
    return {
        "message": "Metrics collected",
        "snapshot_id": snapshot.id,
        "cpu_percent": snapshot.cpu_percent,
        "ram_percent": snapshot.ram_percent,
        "disk_percent": snapshot.disk_percent,
    }


@app.get("/ai/latest", summary="Get latest cached AI analysis without spending quota")
def get_latest_ai(db: Session = Depends(get_db)):
    cached = get_latest_ai_analysis()
    if cached is not None:
        return cached

    latest_alert = (
        db.query(Alert)
        .filter(Alert.alert_type == "ai_anomaly")
        .order_by(desc(Alert.timestamp))
        .first()
    )
    if latest_alert is not None:
        return {
            "anomaly_detected": True,
            "severity": latest_alert.severity,
            "risk_level": "critical" if latest_alert.severity == "critical" else "medium",
            "confidence_score": 90,
            "summary": latest_alert.message,
            "analysis": latest_alert.ai_analysis or "",
            "recommended_action": "",
            "raw_response": "",
            "status": "ok",
            "analyzed_at": _normalize_utc(latest_alert.timestamp).isoformat(),
        }

    return {
        "anomaly_detected": False,
        "severity": "none",
        "risk_level": "low",
        "confidence_score": 0,
        "summary": "No AI analysis has run yet. Trigger a manual scan or wait for the scheduled job.",
        "analysis": "",
        "recommended_action": "",
        "raw_response": "",
        "status": "pending",
        "analyzed_at": None,
    }


@app.post("/ai/analyze", summary="Manually trigger AI analysis")
def trigger_ai_analysis(db: Session = Depends(get_db)):
    result = analyze_metrics(db)
    status = result.get("status", "ok")
    if status == "rate_limited":
        return JSONResponse(status_code=429, content=result)
    if status == "error":
        return JSONResponse(status_code=503, content=result)
    return result


@app.post("/alerts/test", summary="Send a test Telegram alert")
async def send_test_alert():
    success = await send_telegram_alert(
        alert_type="test",
        severity="warning",
        message="This is a test alert from your Linux Monitoring System. If you see this, Telegram alerts are working correctly!",
    )
    if success:
        return {"status": "sent", "message": "Test alert delivered to Telegram"}
    return JSONResponse(
        status_code=503,
        content={"status": "failed", "message": "Could not send alert — check TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in your .env file"},
    )


@app.get(
    "/system/info",
    response_model=SystemInfoResponse,
    summary="Get system hardware and host metadata",
)
def get_system_info():
    boot_timestamp = psutil.boot_time()
    boot_dt = datetime.fromtimestamp(boot_timestamp, tz=timezone.utc)
    uptime = max(0.0, time.time() - boot_timestamp)
    ram = psutil.virtual_memory()

    return SystemInfoResponse(
        hostname=socket.gethostname(),
        os_name=platform.system(),
        os_version=platform.version() or platform.platform(),
        kernel=platform.release(),
        architecture=platform.machine(),
        python_version=platform.python_version(),
        cpu_count_logical=psutil.cpu_count(logical=True) or 1,
        cpu_count_physical=psutil.cpu_count(logical=False) or psutil.cpu_count(logical=True) or 1,
        total_ram_mb=round(ram.total / (1024 ** 2), 2),
        boot_time=boot_dt.isoformat(),
        uptime_seconds=round(uptime, 1),
    )


@app.get(
    "/system/processes",
    response_model=list[ProcessInfo],
    summary="Get top running processes by CPU or memory usage",
)
def get_top_processes(
    sort_by: str = Query(default="cpu", pattern="^(cpu|memory)$", description="Sort by 'cpu' or 'memory'"),
    limit: int = Query(default=10, ge=1, le=50, description="Max number of processes to return"),
):
    snapshots = []
    for p in psutil.process_iter(["pid", "name", "username", "memory_percent", "status", "create_time", "cmdline"]):
        try:
            p.cpu_percent(None)
            snapshots.append(p)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    if sort_by == "cpu" and snapshots:
        time.sleep(0.05)

    procs = []
    for p in snapshots:
        try:
            with p.oneshot():
                info = p.info
                cpu_pct = p.cpu_percent(None)
                cmdline = " ".join(info.get("cmdline") or [])
                if len(cmdline) > 120:
                    cmdline = cmdline[:117] + "..."
                created = ""
                if info.get("create_time"):
                    created = datetime.fromtimestamp(info["create_time"], tz=timezone.utc).isoformat()

                procs.append(
                    ProcessInfo(
                        pid=info["pid"],
                        name=info.get("name") or "unknown",
                        username=info.get("username"),
                        cpu_percent=round(cpu_pct or 0.0, 2),
                        memory_percent=round(info.get("memory_percent") or 0.0, 2),
                        status=info.get("status") or "running",
                        create_time=created or None,
                        cmdline=cmdline or None,
                    )
                )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    sort_key = "cpu_percent" if sort_by == "cpu" else "memory_percent"
    procs.sort(key=lambda x: getattr(x, sort_key), reverse=True)
    return procs[:limit]


@app.get(
    "/system/disks",
    response_model=list[DiskPartitionInfo],
    summary="Get multi-partition filesystem storage breakdown",
)
def get_disk_partitions():
    partitions = []
    seen_mounts = set()
    for part in psutil.disk_partitions(all=False):
        if part.mountpoint in seen_mounts:
            continue
        seen_mounts.add(part.mountpoint)
        try:
            usage = psutil.disk_usage(part.mountpoint)
            partitions.append(
                DiskPartitionInfo(
                    device=part.device,
                    mountpoint=part.mountpoint,
                    fstype=part.fstype,
                    total_gb=round(usage.total / (1024 ** 3), 2),
                    used_gb=round(usage.used / (1024 ** 3), 2),
                    free_gb=round(usage.free / (1024 ** 3), 2),
                    percent=usage.percent,
                )
            )
        except (PermissionError, OSError):
            continue
    partitions.sort(key=lambda item: item.mountpoint)
    return partitions


@app.get(
    "/system/network",
    response_model=NetworkStatsResponse,
    summary="Get network interfaces and socket connections breakdown",
)
def get_network_details():
    io_counters = psutil.net_io_counters(pernic=True)
    if_addrs = psutil.net_if_addrs()

    interfaces = []
    for iface, io_stat in io_counters.items():
        addrs = []
        if iface in if_addrs:
            for snic in if_addrs[iface]:
                if snic.address:
                    addrs.append(snic.address)

        interfaces.append(
            NetworkInterfaceInfo(
                interface=iface,
                bytes_sent_mb=round(io_stat.bytes_sent / (1024 ** 2), 2),
                bytes_recv_mb=round(io_stat.bytes_recv / (1024 ** 2), 2),
                packets_sent=io_stat.packets_sent,
                packets_recv=io_stat.packets_recv,
                errin=io_stat.errin,
                errout=io_stat.errout,
                dropin=io_stat.dropin,
                dropout=io_stat.dropout,
                addresses=addrs,
            )
        )

    interfaces.sort(key=lambda item: item.interface)
    states: dict[str, int] = {}
    total_conns = 0
    try:
        conns = psutil.net_connections(kind="inet")
        total_conns = len(conns)
        for c in conns:
            status = c.status or "NONE"
            states[status] = states.get(status, 0) + 1
    except (psutil.AccessDenied, PermissionError):
        states = {"RESTRICTED": 1}

    return NetworkStatsResponse(
        interfaces=interfaces,
        total_connections=total_conns,
        connection_states=states,
    )
