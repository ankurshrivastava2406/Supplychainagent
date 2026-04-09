from Features.features import OfflineFeatureStore
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

features= OfflineFeatureStore()

if __name__ == "__main__":
    logger.info("=== Building Offline Feature Store ===")
    logger.info("Loading M5 data...")
    features= OfflineFeatureStore()
    OfflineFeatureStore.save_to_store()
    