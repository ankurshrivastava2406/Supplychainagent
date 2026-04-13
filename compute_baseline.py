"""
Compute training baseline for drift detection.
Run once after training: python compute_baseline.py
 
Saves feature distributions from training data to:
    models/baseline_features.parquet
 
The drift monitor compares incoming prediction features
against this baseline to detect data drift.
"""


import sys
import os 
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import json
import logging 
import pandas as pd
import numpy as np
from pathlib import Path
from Features.features import OfflineFeatureStore
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

Monitored_FEATURES = ["lag_7d", "lag_14d", "lag_21d", "lag_28d", "lag_35d", "lag_42d", "rolling_mean_7d", "rolling_std_7d", "rolling_min_7d", "rolling_max_7d", "rolling_mean_14d", "rolling_std_14d", "rolling_min_14d", "rolling_max_14d", "rolling_mean_28d", "rolling_std_28d", "rolling_min_28d", "rolling_max_28d", "day_of_week", "day_of_month", "week_of_year", "month", "is_weekend", "is_month_start", "is_month_end", "has_event", "snap_CA", "snap_TX", "snap_WI", "unit_price", "price_change_vs_last_week",
                       "price_vs_28day_avg", "zero_sale_rate_28d", "demand_volatility_28d", "days_since_last_zero_sale"]

if __name__ == "__main__":
    logger.info("Computing Baseline feature distributions")
    store =OfflineFeatureStore()
    df=store.load_from_store()
    if "d" in df.columns:
        df['day_num']=df['d'].str.extract(r"d_(\d+)").astype(int)
    train_df=df[df['day_num']< 1000].copy()
    logger.info(f"Training rows for baseline: {len(train_df)}")

##Keep only monitored features
available = [c for c in Monitored_FEATURES if c in train_df.columns]
baseline = train_df[available].dropna()

Path("models").mkdir(exist_ok=True)
baseline_path=Path("models/baseline_features.parquet")
baseline.to_parquet(baseline_path, index=False)

stats = baseline.describe().to_dict()
with open("models/baseline_stats.json","w") as f:
    json.dump(stats,f, indent=4)

logger.info(f"Baseline saved: {baseline_path}")
logger.info(f"Baseline shape: {baseline.shape}")
logger.info(f"Features monitored: {available}")
logger.info("\nBaseline statistics:")
for feat in available[:5]:
    logger.info(f"  {feat}: mean={baseline[feat].mean():.2f}, "
                f"std={baseline[feat].std():.2f}")
logger.info("=== Baseline Complete ===")


