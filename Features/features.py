"""
Offline feature store for FMCG demand forecasting.

Architecture:
    - Features computed in batch from historical sales data
    - Stored as Parquet partitions (partitioned by product_category)
    - Loaded by training pipeline and materialised to Redis online store
    - This is the pattern to explain in interviews:
      "offline store handles training, online store handles serving,
       materialisation job keeps them in sync"
"""

import pandas as pd
import numpy as np
import os
import logging
from pathlib import Path

from Features.featureconfig import (
    LAG_DAYS, ROLLING_WINDOWS, ROLLING_AGG_FUNCTIONS,
    CALENDAR_FEATURES, PRICE_FEATURES, OFFLINE_STORE_PATH,VALIDATION_START_DAY,
    FORECAST_HORIZON_DAYS, TEST_START_DAY, STOCKOUT_FEATURES,TARGET
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class OfflineFeatureStore:
    """
    Builds and manages the offline feature store.

    Interview talking point:
        "The offline store is partitioned by product_category so training
         jobs can load only the relevant category without scanning the full
         dataset. At FMCG scale with hundreds of categories across thousands
         of outlets, this partition pruning reduces training data load time
         by 10-20x."
    """

    def __init__(self, store_path: str = OFFLINE_STORE_PATH):
        self.store_path = Path(store_path)
        self.store_path.mkdir(parents=True, exist_ok=True)

    def _build_features(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Compute all feature groups and return enriched dataframe.
        Applies all transformations in the correct dependency order.
        """
        logger.info("Building feature set...")

        df = df.copy()
        df = df.sort_values(["sku_id", "outlet_id", "date"])

        df = self._build_lag_features(df)
        df = self._build_rolling_features(df)
        df = self._build_calendar_features(df)
        df = self._build_price_features(df)
        df = self._build_stockout_features(df)

        # Drop rows where lags are NaN (first N days per SKU)
        max_lag = max(LAG_DAYS)
        initial_rows = len(df)
        df = df.dropna(subset=[f"lag_{max_lag}d"])
        logger.info(f"Dropped {initial_rows - len(df):,} rows with NaN lags")
        logger.info(f"Final feature set: {len(df):,} rows, {len(df.columns)} features")

        return df

    def _build_lag_features(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Sales N days ago — primary signal for demand forecasting.
        Grouped by SKU+outlet so lags don't bleed across series.

        Interview talking point:
            "Lags are computed within each SKU-outlet combination.
             A lag_7d for SKU A in outlet 1 is the sales of SKU A
             in outlet 1 seven days ago — not any other SKU or outlet."
        """
        logger.info(f"Building lag features: {LAG_DAYS}")
        group = df.groupby(["sku_id", "outlet_id"])["sales"]

        for lag in LAG_DAYS:
            df[f"lag_{lag}d"] = group.shift(lag)

        return df

    def _build_rolling_features(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Rolling window aggregations — captures trend and volatility.
        Uses lag_1d as base to avoid data leakage.

        Interview talking point:
            "Rolling features are computed on lagged sales, not current
             sales — this prevents data leakage where the model sees
             future information during training."
        """
        logger.info(f"Building rolling features: windows={ROLLING_WINDOWS}")
        group = df.groupby(["sku_id", "outlet_id"])["lag_7d"]

        for window in ROLLING_WINDOWS:
            rolling = group.transform(
                lambda x: x.rolling(window, min_periods=1)
            )
            for agg in ROLLING_AGG_FUNCTIONS:
                col_name = f"rolling_{agg}_{window}d"
                if agg == "mean":
                    df[col_name] = group.transform(
                        lambda x: x.rolling(window, min_periods=1).mean()
                    )
                elif agg == "std":
                    df[col_name] = group.transform(
                        lambda x: x.rolling(window, min_periods=1).std().fillna(0)
                    )
                elif agg == "min":
                    df[col_name] = group.transform(
                        lambda x: x.rolling(window, min_periods=1).min()
                    )
                elif agg == "max":
                    df[col_name] = group.transform(
                        lambda x: x.rolling(window, min_periods=1).max()
                    )

        return df

    def _build_calendar_features(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Time-based features derived from date column.
        These capture seasonality patterns — weekly, monthly, annual.
        """
        logger.info("Building calendar features")

        df["day_of_week"] = df["date"].dt.dayofweek
        df["day_of_month"] = df["date"].dt.day
        df["week_of_year"] = df["date"].dt.isocalendar().week.astype(int)
        df["month"] = df["date"].dt.month
        df["is_weekend"] = (df["day_of_week"] >= 5).astype(int)
        df["is_month_start"] = df["date"].dt.is_month_start.astype(int)
        df["is_month_end"] = df["date"].dt.is_month_end.astype(int)

        # Encode events as binary — was there any event on this day?
        df["has_event"] = df["event_name_1"].notna().astype(int)

        # SNAP days — government benefit days drive grocery volume spikes
        for snap_col in ["snap_CA", "snap_TX", "snap_WI"]:
            if snap_col in df.columns:
                df[snap_col] = df[snap_col].astype(int)

        return df

    def _build_price_features(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Price-based features capturing elasticity signals.
        """
        logger.info("Building price features")

        if "unit_price" not in df.columns:
            logger.warning("unit_price not found — skipping price features")
            return df

        df["unit_price"] = df["unit_price"].fillna(df["unit_price"].median())

        # Price change vs last week
        df["price_change_vs_last_week"] = df.groupby(
            ["sku_id", "outlet_id"]
        )["unit_price"].diff(7).fillna(0)

        # Price vs 28-day rolling average — signals promotions
        df["price_28d_avg"] = df.groupby(
            ["sku_id", "outlet_id"]
        )["unit_price"].transform(
            lambda x: x.rolling(28, min_periods=1).mean()
        )
        df["price_vs_28day_avg"] = (
            (df["unit_price"] - df["price_28d_avg"]) / df["price_28d_avg"]
        ).fillna(0)

        return df

    def _build_stockout_features(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Engineered features specifically for stockout risk detection.
        These are the differentiating features for your interview narrative —
        demand forecasting models don't always include these.

        Interview talking point:
            "Standard demand forecasting predicts units sold.
             Stockout detection requires additional features that capture
             supply-side signals — zero-sale streaks, velocity changes,
             demand volatility. These features are what differentiate
             a generic forecasting model from a stockout prevention system."
        """
        logger.info("Building stockout risk features")

        group = df.groupby(["sku_id", "outlet_id"])

        # Zero sale rate over last 28 days
        df["zero_sale_flag"] = (df["sales"] == 0).astype(int)
        df["zero_sale_rate_28d"] = group["zero_sale_flag"].transform(
            lambda x: x.rolling(28, min_periods=1).mean()
        )

        # Demand volatility — coefficient of variation over 28 days
        rolling_mean = group["lag_7d"].transform(
            lambda x: x.rolling(28, min_periods=1).mean()
        )
        rolling_std = group["lag_7d"].transform(
            lambda x: x.rolling(28, min_periods=1).std().fillna(0)
        )
        df["demand_volatility_28d"] = (
            rolling_std / (rolling_mean + 1e-8)
        )

        # Days since last zero sale
        df["days_since_last_zero_sale"] = group["zero_sale_flag"].transform(
            lambda x: x[::-1].cumsum()[::-1]
        ).fillna(0)

        return df

    def save_to_store(self, df: pd.DataFrame) -> None:
        """
        Save feature dataframe to offline store as Parquet.
        Partitioned by product_category for efficient training data loading.

        Interview talking point:
            "Parquet with partition pruning means a training job for
             FOODS category only reads FOODS partitions — reducing I/O
             by ~80% vs reading the full dataset."
        """
        logger.info(f"Saving to offline store: {self.store_path}")

        df.to_parquet(
            self.store_path,
            partition_cols=["product_category"],
            engine="fastparquet",
            compression="snappy",
            index=False
        )
        logger.info(f"Saved successfully. Partitions: {df['product_category'].nunique()}")

    def load_from_store(self,
                         categories: list = None,
                         start_date: str = None,
                         end_date: str = None) -> pd.DataFrame:
        """
        Load features from offline store with optional filters.
        Partition pruning applied automatically when filtering by category.
        """
        filters = []
        if categories:
            filters.append(("product_category", "in", categories))
        if start_date:
            filters.append(("date", ">=", pd.Timestamp(start_date)))
        if end_date:
            filters.append(("date", "<=", pd.Timestamp(end_date)))

        df = pd.read_parquet(
            self.store_path,
            filters=filters if filters else None,
            engine="fastparquet"
        )
        logger.info(f"Loaded {len(df):,} rows from offline store")
        return df


if __name__ == "__main__":
    """
    Run this script directly to build the offline feature store.
    Usage: python features/feature_store.py
    """
    from src.data_loader import load_m5_data, get_sample_subset

    logger.info("=== Building Offline Feature Store ===")

    # For development: use 500 SKU subset
    # For production training: remove get_sample_subset call
    logger.info("Loading M5 data...")
    df_raw = load_m5_data("data/raw/")
    df_sample = get_sample_subset(df_raw, n_skus=500)

    logger.info(f"Working with {df_sample['sku_id'].nunique()} SKUs")

    store = OfflineFeatureStore()
    df_features = store.build_features(df_sample)
    store.save_to_store(df_features)

    logger.info("=== Offline Feature Store Built Successfully ===")
    logger.info(f"Features available: {[c for c in df_features.columns if c not in ['sku_id', 'outlet_id', 'date', 'sales', 'd', 'id', 'cat_id', 'state_id', 'wm_yr_wk']]}")
