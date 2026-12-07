import os
from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, Float, Index, Integer, String, Text, create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

DB_PATH = os.getenv("DATABASE_URL") or "sqlite:///./metrics.db"

connect_args = {}
engine_kwargs = {"pool_pre_ping": True}

def _safe_pool_int(name: str, default: int, min_value: int) -> int:
    try:
        val = int(os.getenv(name, str(default)))
        return val if val >= min_value else default
    except (TypeError, ValueError):
        return default


if DB_PATH.startswith("sqlite"):
    connect_args = {"check_same_thread": False, "timeout": 30}
    engine_kwargs["connect_args"] = connect_args
else:
    engine_kwargs["pool_size"] = _safe_pool_int("DB_POOL_SIZE", 10, 1)
    engine_kwargs["max_overflow"] = _safe_pool_int("DB_MAX_OVERFLOW", 20, 0)

engine = create_engine(DB_PATH, **engine_kwargs)


@event.listens_for(engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    if DB_PATH.startswith("sqlite"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


class MetricSnapshot(Base):
    __tablename__ = "metric_snapshots"

    id = Column(Integer, primary_key=True, index=True)
    timestamp = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

    cpu_percent = Column(Float, nullable=False)
    cpu_count = Column(Integer, nullable=False)

    ram_total_mb = Column(Float, nullable=False)
    ram_used_mb = Column(Float, nullable=False)
    ram_percent = Column(Float, nullable=False)

    swap_total_mb = Column(Float, nullable=True, default=0.0)
    swap_used_mb = Column(Float, nullable=True, default=0.0)
    swap_percent = Column(Float, nullable=True, default=0.0)

    disk_total_gb = Column(Float, nullable=False)
    disk_used_gb = Column(Float, nullable=False)
    disk_percent = Column(Float, nullable=False)

    net_bytes_sent = Column(Float, nullable=False)
    net_bytes_recv = Column(Float, nullable=False)

    load_avg_1 = Column(Float, nullable=True)
    load_avg_5 = Column(Float, nullable=True)
    load_avg_15 = Column(Float, nullable=True)

    __table_args__ = (
        Index("ix_metric_snapshots_timestamp", "timestamp"),
    )


class Alert(Base):
    __tablename__ = "alerts"

    id = Column(Integer, primary_key=True, index=True)
    timestamp = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

    alert_type = Column(String(64), nullable=False)
    severity = Column(String(16), nullable=False)
    message = Column(Text, nullable=False)
    ai_analysis = Column(Text, nullable=True)
    telegram_sent = Column(String(16), default="pending")

    is_resolved = Column(Boolean, default=False, nullable=False)
    resolved_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_alerts_timestamp", "timestamp"),
        Index("ix_alerts_resolved", "is_resolved"),
    )


def init_db():
    Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
