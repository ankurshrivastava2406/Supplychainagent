"""
M5 data loader.
Loads and merges the three M5 source files into a single
analysis-ready dataframe. Maps Walmart terminology to FMCG
terminology for interview narrative consistency.
"""

import pandas as pd
import numpy as np
import os
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def load_m5_data(data_path: str = "Data/raw/") -> pd.DataFrame:
    """
    Load and merge all M5 source files.
    Returns a long-format dataframe: one row per SKU per store per day.

    Narrative mapping for interviews:
        store_id  → retail_outlet_id
        item_id   → sku_id
        dept_id   → product_category
        sales     → units_sold
    """
    logger.info("Loading M5 source files...")

    # ── Sales data ───────────────────────────────────────────────────────────
    sales = pd.read_csv(os.path.join(data_path, "sales_train_validation.csv"))
    logger.info(f"Sales: {sales.shape[0]} SKU-store combinations, {sales.shape[1]} columns")

    # Melt from wide (one col per day) to long (one row per day)
    id_cols = ["id", "item_id", "dept_id", "cat_id", "store_id", "state_id"]
    day_cols = [c for c in sales.columns if c.startswith("d_")]
    sales_long = sales.melt(
        id_vars=id_cols,
        value_vars=day_cols,
        var_name="d",
        value_name="sales"
    )
    logger.info(f"Sales long format: {sales_long.shape[0]:,} rows")

    # ── Calendar data ────────────────────────────────────────────────────────
    calendar = pd.read_csv(os.path.join(data_path, "calendar.csv"))
    calendar["date"] = pd.to_datetime(calendar["date"])

    # ── Price data ───────────────────────────────────────────────────────────
    prices = pd.read_csv(os.path.join(data_path, "sell_prices.csv"))

    # ── Merge all three ──────────────────────────────────────────────────────
    logger.info("Merging datasets...")
    df = sales_long.merge(calendar[["d", "date", "wm_yr_wk",
                                     "event_name_1", "event_type_1",
                                     "snap_CA", "snap_TX", "snap_WI"]],
                           on="d", how="left")

    df = df.merge(prices, on=["store_id", "item_id", "wm_yr_wk"], how="left")

    # ── Rename for FMCG narrative ────────────────────────────────────────────
    df = df.rename(columns={
        "item_id": "sku_id",
        "dept_id": "product_category",
        "store_id": "outlet_id",
        "sell_price": "unit_price"
    })

    # ── Sort for time series operations ─────────────────────────────────────
    df = df.sort_values(["sku_id", "outlet_id", "date"]).reset_index(drop=True)

    logger.info(f"Final dataset: {df.shape[0]:,} rows, {df.shape[1]} columns")
    logger.info(f"Date range: {df.date.min()} to {df.date.max()}")
    logger.info(f"Unique SKUs: {df.sku_id.nunique():,}")
    logger.info(f"Unique outlets: {df.outlet_id.nunique()}")

    return df


def get_sample_subset(df: pd.DataFrame,
                       n_skus: int = 500,
                       categories: list = None) -> pd.DataFrame:
    """
    Return a manageable subset for development.
    Full M5 has 30,490 SKUs — use a subset for fast iteration,
    full dataset for final training.
    """
    if categories:
        df = df[df["product_category"].isin(categories)]

    sample_skus = df["sku_id"].unique()[:n_skus]
    return df[df["sku_id"].isin(sample_skus)].copy()
