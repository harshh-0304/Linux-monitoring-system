from datetime import datetime, timezone
import logging
import os
import threading
from typing import Optional

import google.generativeai as genai
from sqlalchemy import desc
from sqlalchemy.orm import Session

from .alerting import _safe_int_env
from .database import MetricSnapshot, SessionLocal

logger = logging.getLogger(__name__)

GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY", "").strip()
ANALYSIS_WINDOW = _safe_int_env("AI_ANALYSIS_WINDOW", 10, min_value=1)
AI_MODEL = os.getenv("AI_MODEL", "gemini-2.0-flash").strip() or "gemini-2.0-flash"

_cache_lock = threading.Lock()
_latest_ai_analysis: Optional[dict] = None


def get_latest_ai_analysis() -> Optional[dict]:
    with _cache_lock:
        return dict(_latest_ai_analysis) if _latest_ai_analysis is not None else None


def _store_latest_ai_analysis(result: dict) -> None:
    global _latest_ai_analysis
    with _cache_lock:
        _latest_ai_analysis = dict(result)


def _fetch_recent_snapshots(db: Session, n: int) -> list[MetricSnapshot]:
    return (
        db.query(MetricSnapshot)
        .order_by(desc(MetricSnapshot.timestamp))
        .limit(n)
        .all()
    )


def _build_prompt(snapshots: list[MetricSnapshot]) -> str:
    if not snapshots:
        return ""

    rows = []
    for s in reversed(snapshots):
        ts = s.timestamp.strftime("%H:%M:%S")
        load = f"{s.load_avg_1:.2f}" if s.load_avg_1 is not None else "N/A"
        rows.append(
            f"  {ts} | CPU: {s.cpu_percent:5.1f}% | "
            f"RAM: {s.ram_percent:5.1f}% | "
            f"Disk: {s.disk_percent:5.1f}% | "
            f"Load1m: {load}"
        )

    table = "\n".join(rows)
    latest = snapshots[0]

    return f"""You are an expert Linux system administrator analyzing server metrics.

Here are the last {len(snapshots)} metric readings (most recent last):

{table}

Current server specs:
- CPU cores: {latest.cpu_count}
- Total RAM: {latest.ram_total_mb / 1024:.1f} GB
- Total Disk: {latest.disk_total_gb:.1f} GB

Analyze these metrics and respond in this exact format:

ANOMALY_DETECTED: [YES/NO]
SEVERITY: [NONE/WARNING/CRITICAL]
RISK_LEVEL: [LOW/MEDIUM/HIGH/CRITICAL]
CONFIDENCE_SCORE: [0-100]
SUMMARY: [One sentence describing what you see]
ANALYSIS: [2-3 sentences explaining the trend, what might be causing it, and what to investigate]
RECOMMENDED_ACTION: [Specific Linux commands or steps to investigate/fix]

Rules:
- Only flag YES if there is a genuine concern (sustained high usage, worrying trend, or spike)
- A single high reading is less concerning than a sustained trend
- Consider that 80%+ CPU for a brief period during compilation is normal
- Flag CRITICAL only if immediate action is likely needed
- Be specific and actionable in your recommendations
"""


def _unavailable_result(summary: str, status: str = "unavailable") -> dict:
    return {
        "anomaly_detected": False,
        "severity": "none",
        "risk_level": "low",
        "confidence_score": 0,
        "summary": summary,
        "analysis": "",
        "recommended_action": "",
        "raw_response": "",
        "status": status,
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
    }


def analyze_metrics(db: Session | None = None) -> dict:
    if not GOOGLE_API_KEY:
        logger.warning("GOOGLE_API_KEY not set — skipping AI analysis")
        return _unavailable_result("GOOGLE_API_KEY not configured", status="unavailable")

    close_db = False
    if db is None:
        db = SessionLocal()
        close_db = True

    try:
        snapshots = _fetch_recent_snapshots(db, ANALYSIS_WINDOW)
        if len(snapshots) < 3:
            logger.info("Not enough snapshots for AI analysis yet (need >= 3)")
            return _unavailable_result("Insufficient metric snapshots (need >= 3)", status="unavailable")

        prompt = _build_prompt(snapshots)
        genai.configure(api_key=GOOGLE_API_KEY)
        model = genai.GenerativeModel(AI_MODEL)
        response = model.generate_content(prompt, request_options={"timeout": 30})

        raw = getattr(response, "text", None) or ""
        if not raw.strip():
            logger.warning("Gemini returned an empty response body")
            return _unavailable_result("Empty AI response received", status="error")

        result = _parse_ai_response(raw)
        result["raw_response"] = raw
        result["status"] = "ok"
        result["analyzed_at"] = datetime.now(timezone.utc).isoformat()
        _store_latest_ai_analysis(result)
        return result

    except Exception as e:
        err = str(e).lower()
        if "api_key" in err or "permission" in err or "403" in err:
            logger.error("Invalid Google API key or permission denied")
            return _unavailable_result("AI authentication error", status="error")
        if "quota" in err or "429" in err or "rate" in err:
            logger.warning("Google AI rate limit hit — skipping this analysis cycle")
            return _unavailable_result("AI rate limit exceeded", status="rate_limited")
        logger.error("AI analysis failed: %s", e)
        return _unavailable_result("AI analysis request failed", status="error")
    finally:
        if close_db:
            db.close()


def _parse_ai_response(text: str) -> dict:
    import math

    result = {
        "anomaly_detected": False,
        "severity": "none",
        "risk_level": "low",
        "confidence_score": 90,
        "summary": "",
        "analysis": "",
        "recommended_action": "",
    }

    if not isinstance(text, str) or not text.strip():
        return result

    active_field: Optional[str] = None
    multiline_fields = {"summary", "analysis", "recommended_action"}

    for line in text.strip().splitlines():
        clean_line = line.strip().replace("**", "")
        if not clean_line:
            continue
        if clean_line.startswith("ANOMALY_DETECTED:"):
            val = clean_line.split(":", 1)[1].strip().upper()
            result["anomaly_detected"] = val == "YES"
            active_field = None
        elif clean_line.startswith("SEVERITY:"):
            val = clean_line.split(":", 1)[1].strip().lower()
            if val in ("none", "warning", "critical"):
                result["severity"] = val
            active_field = None
        elif clean_line.startswith("RISK_LEVEL:"):
            val = clean_line.split(":", 1)[1].strip().lower()
            if val in ("low", "medium", "high", "critical"):
                result["risk_level"] = val
            active_field = None
        elif clean_line.startswith("CONFIDENCE_SCORE:"):
            val = clean_line.split(":", 1)[1].strip().rstrip("%")
            try:
                parsed = float(val)
                if math.isfinite(parsed):
                    result["confidence_score"] = max(0, min(100, int(parsed)))
            except (ValueError, OverflowError):
                pass
            active_field = None
        elif clean_line.startswith("SUMMARY:"):
            result["summary"] = clean_line.split(":", 1)[1].strip()
            active_field = "summary"
        elif clean_line.startswith("ANALYSIS:"):
            result["analysis"] = clean_line.split(":", 1)[1].strip()
            active_field = "analysis"
        elif clean_line.startswith("RECOMMENDED_ACTION:"):
            result["recommended_action"] = clean_line.split(":", 1)[1].strip()
            active_field = "recommended_action"
        elif active_field in multiline_fields:
            prev = result[active_field]
            result[active_field] = f"{prev}\n{clean_line}" if prev else clean_line

    if result["risk_level"] == "low":
        if result["severity"] == "critical":
            result["risk_level"] = "critical"
        elif result["severity"] == "warning":
            result["risk_level"] = "medium"

    return result
