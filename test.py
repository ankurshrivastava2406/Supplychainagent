


import sys
import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import os, sys, json, numpy as np, pandas as pd, lightgbm as lgb
os.environ['MLFLOW_TRACKING_URI'] = 'sqlite:///mlflow_tracking/mlflow.db'

from Features.features import OfflineFeatureStore
from src.mlflow import compute_wmape

# Load features
store = OfflineFeatureStore()
df = store.load_from_store()

# Recreate split
if 'd' in df.columns:
    df['day_num'] = df['d'].str.extract(r'd_(\d+)').astype(int)

valid = df[(df['day_num'] >= 1000) & (df['day_num'] < 1200)].copy()

# Load model
with open('models/lgbm_model_features.json') as f:
    feature_cols = json.load(f)

model = lgb.Booster(model_file='models/lgbm_model.txt')
X_valid = valid[feature_cols].fillna(0)
y_valid = valid['sales'].values

preds = np.clip(model.predict(X_valid), 0, None)

nz = y_valid > 0
print(f'Non-zero rows      : {nz.sum():,} of {len(y_valid):,} ({nz.mean():.2%})')
print(f'WMAPE (non-zero)   : {compute_wmape(y_valid[nz], preds[nz]):.4f}')
print(f'WMAPE (all rows)   : {compute_wmape(y_valid, preds):.4f}')
print(f'MAE                : {np.mean(np.abs(y_valid - preds)):.2f}')
print(f'Bias               : {np.mean(preds - y_valid):+.2f}')

# Category breakdown
valid["preds"] = preds
for cat in valid['product_category'].unique():
    mask = (valid['product_category'] == cat) & (valid['sales'] > 0)
    if mask.sum() > 0:
        wmape = compute_wmape(valid.loc[mask,'sales'].values,
                              valid.loc[mask,'preds'].values)
        print(f'  {cat:<12} WMAPE: {wmape:.4f}  ({mask.sum():,} non-zero rows)')
