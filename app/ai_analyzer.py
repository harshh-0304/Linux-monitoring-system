import math
import os
import logging
from datetime import datetime, timedelta

import google.generativeai as genai
from sqlalchemy.orm import Session
from sqlalchemy import desc

from .database import MetricSnapshot, SessionLocal

logger = logging.getLogger(__name__)

GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY", "")

def _parse_analysis_window(default: int = 10) -> int:
    try:
        value = int(os.getenv("AI_ANALYSIS_WINDOW", str(default)))
        return value if value >= 1 else default
    except (TypeError, ValueError):
        return default


ANALYSIS_WINDOW = _parse_analysis_window()

AI_MODEL = os.getenv("AI_MODEL", "gemini-2.0-flash")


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

    prompt = f"""You are an expert Linux system administrator analyzing server metrics.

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
    return prompt


def analyze_metrics(db: Session | None = None) -> dict:
    default = {
        "anomaly_detected": False,
        "severity": "none",
        "risk_level": "low",
        "confidence_score": 95,
        "summary": "AI analysis unavailable",
        "analysis": "",
        "recommended_action": "",
        "raw_response": "",
    }

    if not GOOGLE_API_KEY:
        logger.warning("GOOGLE_API_KEY not set — skipping AI analysis")
        return default

    close_db = False
    if db is None:
        db = SessionLocal()
        close_db = True

    try:
        snapshots = _fetch_recent_snapshots(db, ANALYSIS_WINDOW)
        if len(snapshots) < 3:
            logger.info("Not enough snapshots for AI analysis yet (need >= 3)")
            return default

        prompt = _build_prompt(snapshots)

        genai.configure(api_key=GOOGLE_API_KEY)

        model = genai.GenerativeModel(AI_MODEL)
        response = model.generate_content(prompt)

        raw = getattr(response, "text", None) or ""
        if not raw.strip():
            logger.warning("Gemini returned an empty response body")
            return default
        result = _parse_ai_response(raw)
        result["raw_response"] = raw
        return result

    except Exception as e:
        err = str(e).lower()
        logger.error(f"AI analysis error (raw): {e}")
        if "api_key" in err or "permission" in err or "403" in err:
            logger.error("Invalid Google API key or permission denied")
        elif "quota" in err or "429" in err or "rate" in err:
            logger.warning("Google AI rate limit hit — skipping this analysis cycle")
        else:
            logger.error(f"AI analysis failed: {e}")
        return default
    finally:
        if close_db:
            db.close()


def _parse_ai_response(text: str) -> dict:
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

    for line in text.strip().splitlines():
        clean_line = line.strip().replace("**", "")
        if clean_line.startswith("ANOMALY_DETECTED:"):
            val = clean_line.split(":", 1)[1].strip().upper()
            result["anomaly_detected"] = val == "YES"
        elif clean_line.startswith("SEVERITY:"):
            val = clean_line.split(":", 1)[1].strip().lower()
            if val in ("none", "warning", "critical"):
                result["severity"] = val
        elif clean_line.startswith("RISK_LEVEL:"):
            val = clean_line.split(":", 1)[1].strip().lower()
            if val in ("low", "medium", "high", "critical"):
                result["risk_level"] = val
        elif clean_line.startswith("CONFIDENCE_SCORE:"):
            val = clean_line.split(":", 1)[1].strip().rstrip("%")
            try:
                parsed = float(val)
                if math.isfinite(parsed):
                    result["confidence_score"] = max(0, min(100, int(parsed)))
            except (ValueError, OverflowError):
                pass
        elif clean_line.startswith("SUMMARY:"):
            result["summary"] = clean_line.split(":", 1)[1].strip()
        elif clean_line.startswith("ANALYSIS:"):
            result["analysis"] = clean_line.split(":", 1)[1].strip()
        elif clean_line.startswith("RECOMMENDED_ACTION:"):
            result["recommended_action"] = clean_line.split(":", 1)[1].strip()

    if result["risk_level"] == "low":
        if result["severity"] == "critical":
            result["risk_level"] = "critical"
        elif result["severity"] == "warning":
            result["risk_level"] = "medium"

    return result
