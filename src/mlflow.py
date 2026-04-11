"""
MLflow experiment tracking utilities.

Why MLflow from Day 1:
    Most people add experiment tracking as an afterthought.
    Setting it up on Day 1 means every model you train —
    including your baselines — is logged. In interviews,
    showing a comparison between 5 experiments with different
    feature sets and hyperparameters signals production maturity.

Interview talking point:
    "I set up MLflow before training a single model. Every run
     logs parameters, metrics, feature importance, and the model
     artifact. This means I can reproduce any experiment and show
     exactly how I arrived at the final model — which is what
     a model governance audit requires in a regulated environment."
"""

import mlflow
import mlflow.lightgbm
import mlflow.sklearn
import pandas as pd
import numpy as np
import os
import json
import logging
from pathlib import Path
from datetime import datetime

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ── MLflow configuration ─────────────────────────────────────────────────────
MLFLOW_TRACKING_URI = "mlflow_tracking"
EXPERIMENT_NAME = "fmcg-demand-forecasting"


def setup_mlflow() -> str:
    import os

    # Unset any environment variable that might override this
    os.environ.pop("MLFLOW_TRACKING_URI", None)

    # Use SQLite — avoids file store deprecation + remote server issues
    db_path = os.path.abspath("mlflow_tracking/mlflow.db")
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    mlflow.set_tracking_uri(f"sqlite:///{db_path}")

    experiment = mlflow.get_experiment_by_name(EXPERIMENT_NAME)
    if experiment is None:
        experiment_id = mlflow.create_experiment(EXPERIMENT_NAME)
    else:
        experiment_id = experiment.experiment_id

    mlflow.set_experiment(EXPERIMENT_NAME)
    logger.info(f"MLflow tracking: sqlite:///{db_path}")
    return experiment_id

def log_feature_store_run(feature_df: pd.DataFrame,
                            feature_config: dict) -> str:
    """
    Log the feature engineering run as an MLflow run.
    This creates a traceable record of exactly which features
    were used in each experiment.
    """
    with mlflow.start_run(run_name="feature_store_build") as run:
        # Log feature config
        mlflow.log_params({
            "n_lag_features": len(feature_config.get("lag_days", [])),
            "n_rolling_windows": len(feature_config.get("rolling_windows", [])),
            "total_features": len(feature_df.columns),
            "n_skus": feature_df["sku_id"].nunique(),
            "n_outlets": feature_df["outlet_id"].nunique(),
            "n_rows": len(feature_df),
            "date_range_start": str(feature_df["date"].min()),
            "date_range_end": str(feature_df["date"].max()),
        })

        # Log feature list as artifact
        feature_list = {
            "all_features": list(feature_df.columns),
            "lag_features": [c for c in feature_df.columns if c.startswith("lag_")],
            "rolling_features": [c for c in feature_df.columns if c.startswith("rolling_")],
            "calendar_features": [c for c in feature_df.columns if c in [
                "day_of_week", "month", "is_weekend", "has_event",
                "is_month_start", "is_month_end", "week_of_year"
            ]],
            "stockout_features": [c for c in feature_df.columns if any(
                x in c for x in ["zero_sale", "volatility", "days_since"]
            )],
        }

        # Save feature list as JSON artifact
        Path("artifacts").mkdir(parents=True, exist_ok=True)
        feature_list_path = "artifacts/feature_list.json"
        with open(feature_list_path, "w") as f:
            json.dump(feature_list, f, indent=2)
        mlflow.log_artifact(feature_list_path)

        # Log basic data quality metrics
        mlflow.log_metrics({
            "missing_rate": float(feature_df.isnull().mean().mean()),
            "zero_sale_rate": float((feature_df["sales"] == 0).mean()),
            "avg_daily_sales": float(feature_df["sales"].mean()),
        })

        logger.info(f"Feature store run logged: {run.info.run_id}")
        return run.info.run_id


def get_model_run_context(run_name: str,
                           model_type: str,
                           feature_set: list,
                           hyperparams: dict):
    """
    Returns a context manager for logging a model training run.

    Usage:
        with get_model_run_context("lgbm_v1", "lightgbm", features, params):
            # train model
            mlflow.log_metric("wmape", wmape_score)
            mlflow.lightgbm.log_model(model, "model")

    Interview talking point:
        "Every training run is wrapped in this context so nothing
         gets trained without being tracked. I can compare any two
         runs on the MLflow UI and see exactly what changed."
    """
    mlflow.set_experiment(EXPERIMENT_NAME)

    run = mlflow.start_run(run_name=run_name)

    # Log standard metadata for every run
    mlflow.log_params({
        "model_type": model_type,
        "n_features": len(feature_set),
        "training_timestamp": datetime.now().isoformat(),
        **{f"param_{k}": v for k, v in hyperparams.items()}
    })

    # Log feature set used
    mlflow.log_text(
        "\n".join(feature_set),
        "features_used.txt"
    )

    return run


def compute_wmape(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    """
    Weighted Mean Absolute Percentage Error.

    This is the industry-standard metric for demand forecasting —
    not RMSE, not MAE. WMAPE weights errors by actual volume,
    so a 10-unit error on a 1000-unit SKU is treated differently
    from a 10-unit error on a 20-unit SKU.

    Interview talking point:
        "I used WMAPE rather than RMSE because in FMCG, over-forecasting
         a fast-moving SKU by 5% has very different business consequences
         from over-forecasting a slow-moving SKU by 5%. WMAPE captures
         that asymmetry."

    Formula: sum(|y_true - y_pred|) / sum(y_true)
    Lower is better. 0 = perfect. Industry benchmark: <15% is good.
    """
    numerator = np.sum(np.abs(y_true - y_pred))
    denominator = np.sum(np.abs(y_true))
    if denominator == 0:
        return 0.0
    return float(numerator / denominator)


def log_final_metrics(y_true: np.ndarray,
                       y_pred: np.ndarray,
                       split: str = "validation") -> dict:
    """
    Compute and log all evaluation metrics.
    WMAPE computed on non-zero rows only — standard FMCG practice.
    """
    # Non-zero mask — 62% of M5 rows are zero sales
    nz_mask = y_true > 0

    wmape_nonzero = compute_wmape(y_true[nz_mask], y_pred[nz_mask])
    wmape_all     = compute_wmape(y_true, y_pred)
    mae           = float(np.mean(np.abs(y_true - y_pred)))
    rmse          = float(np.sqrt(np.mean((y_true - y_pred) ** 2)))
    bias          = float(np.mean(y_pred - y_true))
    zero_rate     = float(1 - nz_mask.mean())

    metrics = {
        f"{split}_wmape":         wmape_nonzero,  # Primary — non-zero rows only
        f"{split}_wmape_all":     wmape_all,       # Secondary — all rows
        f"{split}_mae":           mae,
        f"{split}_rmse":          rmse,
        f"{split}_bias":          bias,
        f"{split}_zero_rate":     zero_rate,
    }

    mlflow.log_metrics(metrics)

    logger.info(f"{split.upper()} | "
                f"WMAPE(non-zero): {wmape_nonzero:.4f} | "
                f"WMAPE(all): {wmape_all:.4f} | "
                f"MAE: {mae:.2f} | "
                f"Bias: {bias:+.2f} | "
                f"Zero rate: {zero_rate:.2%}")

    return metrics


if __name__ == "__main__":
    """
    Run this to verify MLflow is set up correctly.
    Usage: python src/mlflow_setup.py
    A test run will appear in your MLflow UI.
    """
    logger.info("=== Setting up MLflow ===")
    experiment_id = setup_mlflow()

    # Log a test run to verify setup
    with mlflow.start_run(run_name="setup_verification"):
        mlflow.log_param("status", "mlflow_configured")
        mlflow.log_metric("test_metric", 1.0)

    logger.info(f"MLflow setup complete. Experiment ID: {experiment_id}")
    logger.info(f"Start MLflow UI with: mlflow ui --backend-store-uri {MLFLOW_TRACKING_URI}")
    logger.info("Then open: http://localhost:5000")
