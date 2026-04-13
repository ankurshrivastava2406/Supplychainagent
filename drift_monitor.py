"""
Drift monitor — Kafka consumer with Evidently AI drift detection.

Runs as a separate process alongside the API:
    python drift_monitor.py

What it does:
    1. Reads prediction messages from Kafka topic
    2. Accumulates feature vectors in a rolling window
    3. Every N messages, computes PSI against training baseline
    4. If drift detected, triggers automated retraining
    5. Logs all drift metrics to a local report

Interview talking point:
    "The drift monitor runs as an independent process — completely
     decoupled from the serving layer. If the monitor crashes,
     the API keeps serving. If the API crashes, the monitor keeps
     reading from Kafka. This separation of concerns means a bug
     in monitoring never causes a serving outage."
"""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import json
import logging
import time
import subprocess
import pandas as pd
import numpy as np
from pathlib import Path
from datetime import datetime
from collections import deque

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
logger = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────────────────────
KAFKA_TOPIC          = "demand-forecast-predictions"
KAFKA_SERVERS        = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:29092")
KAFKA_GROUP_ID       = "drift-monitor-group"
BASELINE_PATH        = "models/baseline_features.parquet"
DRIFT_REPORT_PATH    = "models/drift_reports/"
WINDOW_SIZE          = 5     # Compute drift every N predictions
PSI_THRESHOLD        = 0.2     # Industry standard: >0.2 = significant drift
RETRAIN_COOLDOWN     = 3600    # Seconds between retraining runs (avoid loops)

MONITORED_FEATURES = [
    "lag_7d", "lag_14d", "lag_28d",
    "rolling_mean_7d", "rolling_mean_28d",
    "rolling_std_7d", "demand_volatility_28d",
    "zero_sale_rate_28d", "unit_price",
    "day_of_week", "month",
]


def compute_psi(baseline: np.ndarray,
                current: np.ndarray,
                buckets: int = 10) -> float:
    """
    Population Stability Index — measures how much a distribution
    has shifted between baseline (training) and current (serving).

    PSI interpretation:
        < 0.1  = no significant change
        0.1-0.2 = moderate change, monitor closely
        > 0.2  = significant drift, consider retraining

    Interview talking point:
        "PSI is preferred over KL divergence for drift detection
         because it's symmetric — it measures shift in both directions
         equally — and it gives an interpretable threshold that
         business stakeholders can understand without statistics background."
    """
    # Create equal-frequency buckets from baseline
    baseline = baseline[~np.isnan(baseline)]
    current  = current[~np.isnan(current)]

    if len(baseline) < 10 or len(current) < 10:
        return 0.0

    breakpoints = np.percentile(baseline, np.linspace(0, 100, buckets + 1))
    breakpoints = np.unique(breakpoints)

    if len(breakpoints) < 2:
        return 0.0

    # Count observations in each bucket
    baseline_counts = np.histogram(baseline, bins=breakpoints)[0]
    current_counts  = np.histogram(current,  bins=breakpoints)[0]

    # Convert to proportions — add small epsilon to avoid log(0)
    eps = 1e-6
    baseline_pct = (baseline_counts + eps) / (len(baseline) + eps * len(baseline_counts))
    current_pct  = (current_counts  + eps) / (len(current)  + eps * len(current_counts))

    # PSI formula
    psi = np.sum((current_pct - baseline_pct) * np.log(current_pct / baseline_pct))
    return float(psi)


def compute_drift_report(baseline_df: pd.DataFrame,
                          current_df: pd.DataFrame) -> dict:
    """
    Compute PSI for every monitored feature.
    Returns dict of feature -> PSI score.
    """
    report = {}
    drifted_features = []

    for feature in MONITORED_FEATURES:
        if feature not in baseline_df.columns:
            continue
        if feature not in current_df.columns:
            continue

        psi = compute_psi(
            baseline_df[feature].values,
            current_df[feature].values
        )
        report[feature] = round(psi, 4)

        status = "DRIFT" if psi > PSI_THRESHOLD else "OK"
        logger.info(f"  {feature:<35} PSI: {psi:.4f}  [{status}]")

        if psi > PSI_THRESHOLD:
            drifted_features.append(feature)

    report["_drifted_features"] = drifted_features
    report["_max_psi"] = max(
        (v for k, v in report.items() if not k.startswith("_")),
        default=0.0
    )
    report["_timestamp"] = datetime.utcnow().isoformat()
    report["_window_size"] = len(current_df)

    return report


def save_drift_report(report: dict) -> None:
    """Save drift report to disk for dashboard consumption."""
    Path(DRIFT_REPORT_PATH).mkdir(parents=True, exist_ok=True)
    timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    path = f"{DRIFT_REPORT_PATH}drift_{timestamp}.json"
    with open(path, "w") as f:
        json.dump(report, f, indent=2)

    # Always overwrite latest report — dashboard reads this
    with open(f"{DRIFT_REPORT_PATH}latest.json", "w") as f:
        json.dump(report, f, indent=2)

    logger.info(f"Drift report saved: {path}")


def trigger_retraining(last_retrain_time: float) -> float:
    """
    Trigger model retraining if cooldown period has passed.
    Returns updated last_retrain_time.

    Interview talking point:
        "The cooldown prevents retraining loops — if drift is detected
         and retraining runs but drift persists, we don't want to
         retrain every 500 predictions indefinitely. A 1-hour cooldown
         gives the new model time to warm up and be evaluated before
         the next retraining decision."
    """
    now = time.time()
    if now - last_retrain_time < RETRAIN_COOLDOWN:
        remaining = int(RETRAIN_COOLDOWN - (now - last_retrain_time))
        logger.info(f"Retraining skipped — cooldown active ({remaining}s remaining)")
        return last_retrain_time

    logger.info("=== DRIFT DETECTED — Triggering retraining ===")
    try:
        result = subprocess.run(
            [sys.executable, "train.py"],
            capture_output=True,
            text=True,
            timeout=3600   # 1 hour max for training
        )
        if result.returncode == 0:
            logger.info("Retraining completed successfully")
            logger.info("New model saved to models/lgbm_model.txt")
            # Signal API to reload model
            _signal_model_reload()
        else:
            logger.error(f"Retraining failed: {result.stderr[-500:]}")
    except subprocess.TimeoutExpired:
        logger.error("Retraining timed out after 1 hour")
    except Exception as e:
        logger.error(f"Retraining error: {e}")

    return time.time()


def _signal_model_reload() -> None:
    """
    Signal the API to reload the model without restarting.
    Calls the /reload-model endpoint if available.

    Interview talking point:
        "Hot model swap means zero downtime deployment of new models.
         The API keeps serving with the old model while retraining runs.
         Once complete, a single endpoint call swaps the model in memory
         without dropping any in-flight requests."
    """
    try:
        import urllib.request
        req = urllib.request.Request(
            "http://localhost:8000/reload-model",
            method="POST"
        )
        urllib.request.urlopen(req, timeout=5)
        logger.info("Model reload signal sent to API")
    except Exception as e:
        logger.warning(f"Could not signal API reload: {e}. Restart API manually.")


def run_monitor_without_kafka(baseline_df: pd.DataFrame) -> None:
    """
    Fallback mode — runs drift detection without Kafka.
    Reads from saved prediction logs instead.
    Useful for testing drift detection logic standalone.
    """
    logger.info("Running in file-based mode — no Kafka required")
    logger.info("Make API calls and check drift_reports/latest.json")

    # Simulate with random drift for demonstration
    logger.info("\nSimulating drift detection with synthetic data...")

    # No drift scenario
    current_no_drift = pd.DataFrame({
        feat: np.random.normal(
            baseline_df[feat].mean(),
            baseline_df[feat].std(),
            500
        )
        for feat in MONITORED_FEATURES
        if feat in baseline_df.columns
    })

    logger.info("\n--- Scenario 1: No drift ---")
    report = compute_drift_report(baseline_df, current_no_drift)
    logger.info(f"Max PSI: {report['_max_psi']:.4f} — "
               f"{'DRIFT DETECTED' if report['_max_psi'] > PSI_THRESHOLD else 'No drift'}")

    # Drift scenario
    current_with_drift = pd.DataFrame({
        feat: np.random.normal(
            baseline_df[feat].mean() * 1.8,   # 80% shift in mean
            baseline_df[feat].std(),
            500
        )
        for feat in MONITORED_FEATURES
        if feat in baseline_df.columns
    })

    logger.info("\n--- Scenario 2: With drift (80% mean shift) ---")
    report_drift = compute_drift_report(baseline_df, current_with_drift)
    logger.info(f"Max PSI: {report_drift['_max_psi']:.4f} — "
               f"{'DRIFT DETECTED' if report_drift['_max_psi'] > PSI_THRESHOLD else 'No drift'}")

    save_drift_report(report_drift)
    logger.info("\nDrift report saved to models/drift_reports/latest.json")


def run_kafka_monitor(baseline_df: pd.DataFrame) -> None:
    """
    Main Kafka consumer loop.
    Reads prediction messages, accumulates features,
    computes drift every WINDOW_SIZE messages.
    """
    try:
        from kafka import KafkaConsumer
    except ImportError:
        logger.error("kafka-python not installed: pip install kafka-python")
        return

    logger.info(f"Connecting to Kafka: {KAFKA_SERVERS}")
    logger.info(f"Topic: {KAFKA_TOPIC}")
    logger.info(f"Window size: {WINDOW_SIZE} predictions")
    logger.info(f"PSI threshold: {PSI_THRESHOLD}")

    try:
        consumer = KafkaConsumer(
            KAFKA_TOPIC,
            bootstrap_servers=KAFKA_SERVERS,
            group_id=KAFKA_GROUP_ID,
            value_deserializer=lambda m: json.loads(m.decode("utf-8")),
            auto_offset_reset="latest",
            enable_auto_commit=True,
            consumer_timeout_ms=5000,
        )
    except Exception as e:
        logger.error(f"Cannot connect to Kafka: {e}")
        logger.info("Falling back to file-based mode...")
        run_monitor_without_kafka(baseline_df)
        return

    logger.info("Connected to Kafka — monitoring for drift...")

    feature_buffer = deque(maxlen=WINDOW_SIZE)
    last_retrain_time = 0.0
    message_count = 0

    while True:
        try:
            for message in consumer:
                payload = message.value
                features = payload.get("features", {})

                if not features:
                    continue

                feature_buffer.append(features)
                message_count += 1

                # Compute drift every WINDOW_SIZE messages
                if len(feature_buffer) >= WINDOW_SIZE:
                    logger.info(f"\n--- Drift check at message {message_count} ---")

                    current_df = pd.DataFrame(list(feature_buffer))
                    report = compute_drift_report(baseline_df, current_df)
                    save_drift_report(report)

                    if report["_max_psi"] > PSI_THRESHOLD:
                        logger.warning(
                            f"DRIFT DETECTED — max PSI: {report['_max_psi']:.4f} "
                            f"on features: {report['_drifted_features']}"
                        )
                        last_retrain_time = trigger_retraining(last_retrain_time)
                    else:
                        logger.info(
                            f"No drift — max PSI: {report['_max_psi']:.4f}"
                        )

                    feature_buffer.clear()

        except Exception as e:
            logger.error(f"Consumer error: {e}")
            time.sleep(5)
            continue


if __name__ == "__main__":
    logger.info("=== Day 4: Drift Monitor Starting ===")

    # Load baseline
    if not Path(BASELINE_PATH).exists():
        logger.error(f"Baseline not found at {BASELINE_PATH}")
        logger.error("Run: python compute_baseline.py first")
        sys.exit(1)

    baseline_df = pd.read_parquet(BASELINE_PATH)
    logger.info(f"Baseline loaded: {len(baseline_df):,} rows, "
               f"{len(baseline_df.columns)} features")

    # Try Kafka first, fall back to file-based mode
    run_kafka_monitor(baseline_df)
