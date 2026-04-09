"""
Feature configuration for FMCG demand forecasting.
Defines all feature groups, their types, and storage strategy.
This is your feature registry — every feature in the system is declared here first.
"""

# ── Lag features ────────────────────────────────────────────────────────────
# Sales from N days ago. Core signal for demand forecasting.
LAG_DAYS = [7, 14, 21, 28, 35, 42]

# ── Rolling window features ──────────────────────────────────────────────────
# Aggregations over trailing windows. Captures trend and volatility.
ROLLING_WINDOWS = [7, 14, 28]
ROLLING_AGG_FUNCTIONS = ["mean", "std", "min", "max"]

# ── Calendar features ────────────────────────────────────────────────────────
# Derived from M5 calendar.csv
CALENDAR_FEATURES = [
    "day_of_week",       # 0-6, strong weekly seasonality in FMCG
    "day_of_month",      # 1-31
    "week_of_year",      # 1-52
    "month",             # 1-12, captures annual seasonality
    "is_weekend",        # Binary — weekend uplift common in grocery
    "is_month_start",    # Salary cycle effect in Indian FMCG context
    "is_month_end",
    "snap_CA",           # SNAP benefit days — drives volume spikes
    "snap_TX",
    "snap_WI",
    "event_name_1",      # Promotional / holiday events
    "event_type_1",
]

# ── Price features ───────────────────────────────────────────────────────────
PRICE_FEATURES = [
    "sell_price",                    # Current week price
    "price_change_vs_last_week",     # Price delta — elasticity signal
    "price_vs_28day_avg",            # Price relative to recent average
]

# ── Stockout risk features ───────────────────────────────────────────────────
# Engineered features specifically for stockout detection
STOCKOUT_FEATURES = [
    "days_since_last_zero_sale",     # How long since last stockout
    "zero_sale_rate_28d",            # Fraction of last 28 days with zero sales
    "demand_volatility_28d",         # Std/mean ratio — high = unpredictable
]

# ── Feature store config ─────────────────────────────────────────────────────
OFFLINE_STORE_PATH = "data/offlinestore/"
ONLINE_STORE_TTL_SECONDS = 3600     # 1 hour TTL for Redis cache

# ── Target variable ──────────────────────────────────────────────────────────
TARGET = "sales"
FORECAST_HORIZON_DAYS = 7           # Predict 7 days ahead

# ── Validation split ─────────────────────────────────────────────────────────
# Always use time-based split for time series — never random split
VALIDATION_START_DAY = 1000         # Last 56 days for validation
TEST_START_DAY = 1200         # Last 28 days for test

# ── Stockout risk threshold ──────────────────────────────────────────────────
STOCKOUT_RISK_THRESHOLD = 0.20      # Flag if predicted demand > inventory by 20%