# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

### Full pipeline (run in order)

```bash
# 1. Build offline feature store (uses M5 dataset from Data/raw/)
python build_feature_store.py

# 2. Train LightGBM model (reads from data/offlinestore/, saves to models/)
python train.py

# 3. Compute drift baseline (must run after training, before drift monitor)
python compute_baseline.py

# 4. Start API server locally
uvicorn src.api:app --reload --port 8000

# 5. Run drift monitor (separate process, connects to Kafka)
python drift_monitor.py
```

### Docker (preferred for running all services together)

```bash
docker compose up --build        # Build and start API + Redis + Kafka + MLflow
docker compose up --build api    # Rebuild API only
docker compose logs api --tail 30
```

### MLflow UI

```bash
MLFLOW_DISABLE_AUTHENTICATION=true mlflow ui \
  --backend-store-uri sqlite:///mlflow_tracking/mlflow.db --port 5001
```

### Kafka inspection

```bash
docker compose exec kafka kafka-topics --bootstrap-server localhost:9092 --list
docker compose exec kafka kafka-console-consumer --bootstrap-server localhost:9092 --topic demand-forecast-predictions --from-beginning
```

## Architecture

This is an FMCG demand forecasting system built around the M5 Walmart dataset, structured as a production ML pipeline with four distinct layers:

### 1. Feature Store (`Features/`, `build_feature_store.py`)
`OfflineFeatureStore` in `Features/features.py` builds features from raw M5 data and persists them as Parquet partitioned by `product_category` to `data/offlinestore/`. Feature configuration (lag days, rolling windows, thresholds) lives in `Features/featureconfig.py` — this is the single source of truth for feature definitions shared across training and serving.

Five feature groups are built in dependency order: lag features → rolling features → calendar features → price features → stockout features.

### 2. Training (`train.py`, `src/train_lgbm.py`, `src/mlflow.py`)
`LightGBMForecaster` in `src/train_lgbm.py` trains a single global model across all SKUs (not per-SKU). Uses time-based splits (never random) on M5 day numbers: train < day 1000, validation 1000–1200, test > 1200. Tweedie objective handles zero-inflated sales. Every run is tracked in MLflow via SQLite backend at `mlflow_tracking/mlflow.db`. Saves model to `models/lgbm_model.txt` and feature list to `models/lgbm_model_features.json`.

### 3. Serving (`src/api.py`)
FastAPI app with three endpoints: `GET /health`, `POST /forecast`, `POST /stockout-risk`. At startup the model is loaded once via the lifespan context manager. Request flow: Redis cache check → feature vector construction → LightGBM inference → cache write → async Kafka logging. Redis and Kafka both fail gracefully (warnings logged, serving continues).

The `build_feature_df()` function in `src/api.py` maps API request fields to the exact `FEATURE_COLS` list defined in `src/train_lgbm.py` — if you add features to training, this mapping must be updated.

### 4. Drift Monitoring (`drift_monitor.py`, `compute_baseline.py`)
Runs as an independent process. Consumes the `demand-forecast-predictions` Kafka topic, accumulates feature vectors in a rolling buffer (`WINDOW_SIZE=5`), and computes PSI against the training baseline (`models/baseline_features.parquet`) every N predictions. PSI > 0.2 triggers automated retraining via `subprocess.run(train.py)` with a 1-hour cooldown. Drift reports written to `models/drift_reports/latest.json`.

### Data flow

```
Data/raw/ (M5 CSVs)
    → build_feature_store.py → data/offlinestore/ (Parquet)
    → train.py → models/lgbm_model.txt
    → compute_baseline.py → models/baseline_features.parquet
    → src/api.py (serves predictions, writes to Redis + Kafka)
    → drift_monitor.py (reads Kafka, triggers retraining on drift)
```

### Key environment variables

| Variable | Default | Purpose |
|---|---|---|
| `MODEL_PATH` | `models/lgbm_model.txt` | Model file location |
| `REDIS_HOST` | `redis` (Docker) / `localhost` | Redis cache |
| `REDIS_PORT` | `6379` | |
| `CACHE_TTL_SECONDS` | `3600` | Prediction cache TTL |
| `KAFKA_BOOTSTRAP_SERVERS` | `kafka:9092` (Docker) / `localhost:29092` | Kafka broker |

Note: `drift_monitor.py` defaults Kafka to `localhost:29092` while `src/api.py` defaults to `localhost:9092` — keep this consistent when running outside Docker.

### Known issues fixed

- `requirements.txt` uses `kafka-python` (not `kafka` which is a dead Python 2 package)
- Dockerfile installs `libgomp1` in both builder and runtime stages (LightGBM OpenMP dependency)
