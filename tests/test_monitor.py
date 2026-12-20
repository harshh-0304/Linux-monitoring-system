from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from app.ai_analyzer import _parse_ai_response
from app.alerting import _safe_float_env, _try_claim_cooldown, check_thresholds, reset_cooldowns
from app.collector import collect_metrics
from app.database import _safe_pool_int, get_db
from app.main import AlertResponse, MetricResponse, _escape_csv_cell, app
from app.scheduler import is_scheduler_healthy, start_scheduler, stop_scheduler


def test_check_thresholds_boundaries():
    ok = check_thresholds({"cpu_percent": 20.0, "ram_percent": 30.0, "disk_percent": 40.0})
    assert ok == []

    alerts = check_thresholds(
        {
            "cpu_percent": 96.0,
            "ram_percent": 86.0,
            "ram_used_mb": 4096.0,
            "disk_percent": 96.0,
            "disk_used_gb": 96.0,
            "disk_total_gb": 100.0,
        }
    )
    types = {a["alert_type"] for a in alerts}
    assert types == {"cpu_critical", "ram_high", "disk_critical"}


def test_parse_ai_response_sanitizes_markdown_and_nan():
    raw = """
    **ANOMALY_DETECTED:** YES
    **SEVERITY:** warning
    **CONFIDENCE_SCORE:** NaN%
    **SUMMARY:** Elevated CPU spike
    """
    parsed = _parse_ai_response(raw)
    assert parsed["anomaly_detected"] is True
    assert parsed["severity"] == "warning"
    assert parsed["risk_level"] == "medium"
    assert parsed["confidence_score"] == 90
    assert parsed["summary"] == "Elevated CPU spike"


def test_csv_escaping_and_safe_pool_env(monkeypatch):
    assert _escape_csv_cell("=CMD()") == "'=CMD()"
    assert _escape_csv_cell("normal") == "normal"

    monkeypatch.setenv("TEST_POOL_INT", "invalid")
    assert _safe_pool_int("TEST_POOL_INT", 10, 1) == 10
    monkeypatch.setenv("TEST_POOL_INT", "0")
    assert _safe_pool_int("TEST_POOL_INT", 10, 1) == 10


def test_readyz_handles_database_error():
    class BrokenSession:
        def query(self, *_args, **_kwargs):
            raise SQLAlchemyError("connection refused")

    def override_get_db():
        yield BrokenSession()

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        assert client.get("/").json()["status"] == "ok"
        res = client.get("/readyz")
        assert res.status_code == 503
        assert "database unreachable" in res.json()["issues"]
    finally:
        app.dependency_overrides.clear()


def test_collect_metrics_fallbacks(monkeypatch):
    class FakeMem:
        total = 8 * 1024 ** 3
        used = 4 * 1024 ** 3
        percent = 50.0

    class FakeDisk:
        total = 100 * 1024 ** 3
        used = 40 * 1024 ** 3
        percent = 40.0

    class FakeNet:
        bytes_sent = 1024
        bytes_recv = 2048

    monkeypatch.setattr("app.collector.psutil.cpu_percent", lambda interval=1: 12.5)
    monkeypatch.setattr("app.collector.psutil.cpu_count", lambda logical=True: 4)
    monkeypatch.setattr("app.collector.psutil.getloadavg", lambda: (_ for _ in ()).throw(OSError("unsupported")))
    monkeypatch.setattr("app.collector.psutil.virtual_memory", lambda: FakeMem())
    monkeypatch.setattr("app.collector.psutil.swap_memory", lambda: (_ for _ in ()).throw(RuntimeError("no swap")))
    monkeypatch.setattr("app.collector.psutil.disk_usage", lambda _path: FakeDisk())
    monkeypatch.setattr("app.collector.psutil.net_io_counters", lambda: FakeNet())

    metrics = collect_metrics()
    assert metrics["cpu_percent"] == 12.5
    assert metrics["cpu_count"] == 4
    assert metrics["load_avg_1"] is None
    assert metrics["swap_total_mb"] == 0.0
    assert metrics["swap_percent"] == 0.0
    assert metrics["ram_percent"] == 50.0
    assert metrics["disk_percent"] == 40.0


def test_check_thresholds_warning_boundaries():
    alerts = check_thresholds(
        {
            "cpu_percent": 80.0,
            "ram_percent": 85.0,
            "ram_used_mb": 2048.0,
            "disk_percent": 85.0,
            "disk_used_gb": 85.0,
            "disk_total_gb": 100.0,
        }
    )
    types = {a["alert_type"] for a in alerts}
    assert types == {"cpu_high", "ram_high", "disk_high"}


def test_response_models_normalize_naive_utc_timestamps():
    naive = datetime(2026, 12, 15, 10, 0, 0)
    metric = MetricResponse(
        id=1,
        timestamp=naive,
        cpu_percent=10.0,
        cpu_count=4,
        ram_total_mb=8192.0,
        ram_used_mb=2048.0,
        ram_percent=25.0,
        disk_total_gb=100.0,
        disk_used_gb=20.0,
        disk_percent=20.0,
        net_bytes_sent=0.0,
        net_bytes_recv=0.0,
        load_avg_1=0.2,
        load_avg_5=0.1,
        load_avg_15=0.1,
    )
    assert metric.timestamp.tzinfo == timezone.utc

    alert = AlertResponse(
        id=2,
        timestamp=naive,
        alert_type="cpu_high",
        severity="warning",
        message="High CPU",
        ai_analysis=None,
        telegram_sent="pending",
        is_resolved=True,
        resolved_at=naive,
    )
    assert alert.timestamp.tzinfo == timezone.utc
    assert alert.resolved_at is not None and alert.resolved_at.tzinfo == timezone.utc


def test_scheduler_can_restart_after_stop():
    start_scheduler()
    assert is_scheduler_healthy() is True
    stop_scheduler()
    assert is_scheduler_healthy() is False
    start_scheduler()
    assert is_scheduler_healthy() is True
    stop_scheduler()


def test_multiline_ai_parse_and_safe_alert_helpers(monkeypatch):
    raw = """
    ANOMALY_DETECTED: YES
    SEVERITY: critical
    SUMMARY: Memory leak suspected
    ANALYSIS: Worker RSS grew steadily.
    Swap pressure started rising afterwards.
    RECOMMENDED_ACTION: 1. Inspect top processes
    2. Restart leaked worker
    """
    parsed = _parse_ai_response(raw)
    assert "Swap pressure started rising afterwards." in parsed["analysis"]
    assert "2. Restart leaked worker" in parsed["recommended_action"]

    monkeypatch.setenv("CPU_WARN_THRESHOLD", "NaN")
    assert _safe_float_env("CPU_WARN_THRESHOLD", 80.0) == 80.0

    reset_cooldowns()
    rem1, _ = _try_claim_cooldown("cpu_high")
    rem2, _ = _try_claim_cooldown("cpu_high")
    assert rem1 is None
    assert rem2 is not None and rem2 > 0
    reset_cooldowns()


def test_manual_collect_handles_db_error_and_uptime_clamped(monkeypatch):
    import app.main as main_module

    def failing_collect():
        raise SQLAlchemyError("db locked")

    monkeypatch.setattr(main_module, "collect_and_save", failing_collect)
    monkeypatch.setattr(main_module.psutil, "boot_time", lambda: main_module.time.time() + 120)

    client = TestClient(app)
    collect_res = client.post("/metrics/collect")
    assert collect_res.status_code == 503

    info_res = client.get("/system/info")
    assert info_res.status_code == 200
    assert info_res.json()["uptime_seconds"] == 0.0
