"""
Day 2 runner — trains LightGBM with full MLflow tracking via SQLite.

Run from project root:
    python train_model.py

What this does:
    1. Loads features from offline Parquet store
    2. Splits time-based: train / validation / test
    3. Trains LightGBM global model
    4. Logs everything to MLflow
    5. Saves model to models/lgbm_model.txt for Day 3 serving
"""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import logging
import pandas as pd
from Features.features import OfflineFeatureStore
from src.train_lgbm import LightGBMForecaster

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

if __name__ == "__main__":
    logger.info("=== Day 2: Model Training ===")

    # ── Load features from offline store ─────────────────────────────────────
    logger.info("Loading features from offline store...")
    store = OfflineFeatureStore()
    df = store.load_from_store()
    logger.info(f"Loaded: {df.shape[0]:,} rows, {df.shape[1]} columns")

    # ── Train model ───────────────────────────────────────────────────────────
    forecaster = LightGBMForecaster()
    metrics = forecaster.train(df)

    # ── Save for serving ──────────────────────────────────────────────────────
    forecaster.save("models/lgbm_model.txt")
    
    # ── Summary ───────────────────────────────────────────────────────────────
    logger.info("\n=== Training Complete ===")
    logger.info(f"Validation WMAPE : {metrics['validation_wmape']:.4f}")
    logger.info(f"Test WMAPE       : {metrics['test_wmape']:.4f}")
    logger.info(f"Validation MAE   : {metrics['validation_mae']:.2f}")
    logger.info(f"Bias             : {metrics['validation_bias']:.2f}")
    logger.info("\nNext: python -m uvicorn src.api:app --reload")
    logger.info("MLFLOW_DISABLE_AUTHENTICATION=true mlflow ui --backend-store-uri sqlite:///mlflow_tracking/mlflow.db --port 5001 ")
