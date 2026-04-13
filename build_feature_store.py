"""
Run this from the project root:
    python build_feature_store.py

This script sits at the project root so all imports resolve correctly.
"""

import sys
import os

# Ensure project root is on the path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import logging
from src.data_loader import load_m5_data, get_sample_subset


from Features.features import OfflineFeatureStore

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

if __name__ == "__main__":
    logger.info("=== Building Offline Feature Store ===")

    logger.info("Loading M5 data...")
    df_raw = load_m5_data("data/raw/")

    # Start with 100 SKUs — fast run to verify everything works
    # Change to n_skus=500 or remove get_sample_subset for full dataset
    df_sample = get_sample_subset(df_raw, n_skus=100)
    logger.info(f"Working with {df_sample['sku_id'].nunique()} SKUs")

    store = OfflineFeatureStore()
    df_features = store.build_features(df_sample)
    store.save_to_store(df_features)

    logger.info("=== Done ===")
    logger.info(f"Rows: {len(df_features):,}")
    logger.info(f"Features: {df_features.shape[1]}")
    logger.info("Check data/offline_store/ for Parquet partitions")