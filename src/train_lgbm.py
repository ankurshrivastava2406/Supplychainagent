"""
LightGBM demand forecasting model.

Why LightGBM for FMCG demand forecasting:
    - Handles large tabular datasets efficiently (59M rows)
    - Native support for categorical features (store, SKU category)
    - Built-in feature importance — critical for explaining model to stakeholders
    - Faster training than XGBoost with comparable accuracy

Interview talking point:
    "I chose LightGBM over XGBoost for its leaf-wise tree growth
     which is more efficient on high-cardinality tabular data,
     and over neural approaches because FMCG demand forecasting
     is fundamentally a structured data problem where tree-based
     models consistently outperform deep learning."
"""

import pandas as pd
import numpy as np
import lightgbm as lgb
import mlflow
import mlflow.lightgbm
import logging
import json
from pathlib import Path
from src.mlflow import (
    setup_mlflow, compute_wmape, log_final_metrics
)
from Features.features import (
    LAG_DAYS, ROLLING_WINDOWS, ROLLING_AGG_FUNCTIONS,
    VALIDATION_START_DAY, TEST_START_DAY,
    TARGET, FORECAST_HORIZON_DAYS
)


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ── Feature columns used for training ────────────────────────────────────────
# Explicitly defined — never use df.drop(target) as feature selection.
# This list is what gets logged to MLflow and defended in interviews.
FEATURE_COLS = (
    [f"lag_{d}d" for d in LAG_DAYS] +
    [f"rolling_{agg}_{w}d"
     for w in ROLLING_WINDOWS
     for agg in ROLLING_AGG_FUNCTIONS] +
    [
        "day_of_week", "day_of_month", "week_of_year", "month",
        "is_weekend", "is_month_start", "is_month_end", "has_event",
        "snap_CA", "snap_TX", "snap_WI",
        "unit_price", "price_change_vs_last_week", "price_vs_28day_avg",
        "zero_sale_rate_28d", "demand_volatility_28d",
        "days_since_last_zero_sale",
    ]
)

# ── Hyperparameters ───────────────────────────────────────────────────────────
LGBM_PARAMS = {
    "objective": "tweedie",       # Tweedie handles zero-inflated sales better than MSE
    "tweedie_variance_power": 1.1,
    "metric": "rmse",
    "num_leaves": 127,
    "learning_rate": 0.05,
    "feature_fraction": 0.8,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "min_child_samples": 20,
    "n_estimators": 1000,
    "early_stopping_rounds": 50,
    "verbose": -1,
    "n_jobs": -1,
    "random_state": 42,
}


class LightGBMForecaster:
    """
    SKU-level demand forecaster using LightGBM.

    Trains a single global model across all SKUs and stores.
    Global model approach vs per-SKU models:

    Interview talking point:
        "I used a global model rather than per-SKU models for three reasons:
         cold start — new SKUs get predictions immediately from the global model,
         data efficiency — slow-moving SKUs with few observations benefit from
         patterns learned across thousands of similar SKUs,
         and operational simplicity — one model to deploy, monitor, and retrain
         rather than 30,000 individual models."
    """

    def __init__(self):
        self.model = None
        self.feature_cols = None
        self.run_id = None

    def prepare_splits(self, df: pd.DataFrame):
        """
        Time-based train/validation/test split.

        Critical interview point:
            "I never use random splits for time series — that would
             cause data leakage where future data appears in training.
             I split on day number: train on days 1-1885,
             validate on 1886-1913, test on 1914-1941."
        """
        # Extract day number from 'd' column for splitting
        if "d" in df.columns:
            df["day_num"] = df["d"].str.extract(r"d_(\d+)").astype(int)
        else:
            # If d column not present, use date rank
            df["day_num"] = df.groupby(["sku_id", "outlet_id"]).cumcount() + 1

        train = df[df["day_num"] < VALIDATION_START_DAY].copy()
        valid = df[
            (df["day_num"] >= VALIDATION_START_DAY) &
            (df["day_num"] < TEST_START_DAY)
        ].copy()
        test = df[df["day_num"] >= TEST_START_DAY].copy()

        logger.info(f"Train: {len(train):,} rows ({train['day_num'].min()}-{train['day_num'].max()})")
        logger.info(f"Valid: {len(valid):,} rows ({valid['day_num'].min()}-{valid['day_num'].max()})")
        logger.info(f"Test:  {len(test):,} rows ({test['day_num'].min()}-{test['day_num'].max()})")

        return train, valid, test

    def get_available_features(self, df: pd.DataFrame) -> list:
        """Return only feature cols that exist in the dataframe."""
        available = [c for c in FEATURE_COLS if c in df.columns]
        missing = [c for c in FEATURE_COLS if c not in df.columns]
        if missing:
            logger.warning(f"Missing features (will skip): {missing}")
        return available

    def train(self, df: pd.DataFrame) -> dict:
        """
        Train LightGBM model with MLflow tracking.
        Returns dict of validation metrics.
        """
        setup_mlflow()
        train_df, valid_df, test_df = self.prepare_splits(df)
        self.feature_cols = self.get_available_features(df)

        logger.info(f"Training with {len(self.feature_cols)} features")
        logger.info(f"Training on {len(train_df):,} rows")

        X_train = train_df[self.feature_cols].fillna(0)
        y_train = train_df[TARGET]
        X_valid = valid_df[self.feature_cols].fillna(0)
        y_valid = valid_df[TARGET]
        X_test = test_df[self.feature_cols].fillna(0)
        y_test = test_df[TARGET]

        with mlflow.start_run(run_name="lightgbm_global_model") as run:
            self.run_id = run.info.run_id

            # Log params
            mlflow.log_params({
                **LGBM_PARAMS,
                "n_features": len(self.feature_cols),
                "train_rows": len(train_df),
                "valid_rows": len(valid_df),
                "n_skus": df["sku_id"].nunique(),
                "n_outlets": df["outlet_id"].nunique(),
                "model_approach": "global_single_model",
                "split_strategy": "time_based",
            })

            # Train
            self.model = lgb.LGBMRegressor(**LGBM_PARAMS)
            self.model.fit(
                X_train, y_train,
                eval_set=[(X_valid, y_valid)],
                callbacks=[lgb.early_stopping(50), lgb.log_evaluation(100)]
            )

            # Clip negative predictions — sales can't be negative
            valid_preds = np.clip(self.model.predict(X_valid), 0, None)
            test_preds = np.clip(self.model.predict(X_test), 0, None)

            # Log metrics
            valid_metrics = log_final_metrics(
                y_valid.values, valid_preds, split="validation"
            )
            test_metrics = log_final_metrics(
                y_test.values, test_preds, split="test"
            )

            # Feature importance
            importance_df = pd.DataFrame({
                "feature": self.feature_cols,
                "importance": self.model.feature_importances_
            }).sort_values("importance", ascending=False)

            importance_path = "mlflow_tracking/artifacts/feature_importance.csv"
            Path("mlflow_tracking/artifacts").mkdir(parents=True, exist_ok=True)
            importance_df.to_csv(importance_path, index=False)
            mlflow.log_artifact(importance_path)

            logger.info("\nTop 10 features by importance:")
            for _, row in importance_df.head(10).iterrows():
                logger.info(f"  {row['feature']}: {row['importance']:.0f}")

            # Log model artifact
            mlflow.lightgbm.log_model(
                self.model,
                artifact_path="lightgbm_model",
                registered_model_name="fmcg_demand_forecaster"
            )

            logger.info(f"Run ID: {self.run_id}")
            logger.info(f"Validation WMAPE: {valid_metrics['validation_wmape']:.4f}")

            return {**valid_metrics, **test_metrics}

    def predict(self, features: pd.DataFrame) -> np.ndarray:
        """Generate predictions — clips negatives."""
        if self.model is None:
            raise ValueError("Model not trained. Call .train() first.")
        X = features[self.feature_cols].fillna(0)
        return np.clip(self.model.predict(X), 0, None)

    def compute_stockout_risk(self,
                               predicted_demand: float,
                               current_inventory: float,
                               threshold: float = 0.20) -> dict:
        """
        Compute stockout risk score from predicted demand vs inventory.

        Interview talking point:
            "The stockout risk score is not just a demand forecast —
             it's a business decision layer on top of the model.
             A 20% threshold was chosen with the supply chain team
             based on average replenishment lead time of 2 days.
             If predicted demand exceeds inventory by 20%, we alert
             with enough lead time to reorder."
        """
        if current_inventory <= 0:
            return {"risk_level": "HIGH", "risk_score": 1.0,
                    "days_of_stock": 0}

        days_of_stock = current_inventory / max(predicted_demand, 0.01)
        excess_demand_ratio = (
            (predicted_demand - current_inventory) / current_inventory
        )

        if excess_demand_ratio > threshold:
            risk_level = "HIGH"
            risk_score = min(1.0, excess_demand_ratio)
        elif excess_demand_ratio > 0:
            risk_level = "MEDIUM"
            risk_score = excess_demand_ratio
        else:
            risk_level = "LOW"
            risk_score = 0.0

        return {
            "risk_level": risk_level,
            "risk_score": round(risk_score, 4),
            "days_of_stock": round(days_of_stock, 1),
            "predicted_demand": round(predicted_demand, 2),
            "current_inventory": current_inventory,
        }

    def save(self, path: str = "models/lgbm_model.txt") -> None:
        """Save model to disk for serving."""
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.model.booster_.save_model(path)
        # Save feature list alongside model
        feature_path = path.replace(".txt", "_features.json")
        with open(feature_path, "w") as f:
            json.dump(self.feature_cols, f)
        logger.info(f"Model saved: {path}")
        logger.info(f"Features saved: {feature_path}")

    def load(self, path: str = "models/lgbm_model.txt") -> None:
        """Load model from disk."""
        self.model = lgb.Booster(model_file=path)
        feature_path = path.replace(".txt", "_features.json")
        with open(feature_path) as f:
            self.feature_cols = json.load(f)
        logger.info(f"Model loaded from {path}")
