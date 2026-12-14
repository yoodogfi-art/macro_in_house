"""Paths and constants for the industrial_production research module.

Resolves the project root (macro_in_house/) by walking up from this file, so the
scripts work regardless of where they're invoked from. Reads the wide CSVs that
pull.py / merge_wide.py write into data/.
"""
from __future__ import annotations

from pathlib import Path

# research/industrial_production/config.py -> project root is two levels up.
HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent

# Where the puller actually writes. macro_data.config honours a DATA_DIR
# override in .env, so read it from there rather than assuming ./data —
# otherwise setting DATA_DIR in .env makes the puller and this module look in
# two different places, and the research just reports stale numbers.
try:
    import sys

    sys.path.insert(0, str(PROJECT_ROOT))
    from macro_data import config as _data_config

    DATA_DIR = _data_config.DATA_DIR
except Exception:          # standalone / no deps: fall back to the default
    DATA_DIR = PROJECT_ROOT / "data"

OUT_DIR = HERE / "output"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# Source CSVs (wide) produced by the puller. Names match the current repo.
VOLUME_CSV = DATA_DIR / "kr_export_volume_index.csv"
TOTAL_CSV = DATA_DIR / "kr_total_production_index.csv"

# image-1 export category -> production-index column (locked-in mapping).
# 선박 uses 강선 as a proxy: no clean shipbuilding line exists in this index.
PRODUCT_MAP = {
    "이차전지": "전지",
    "석유제품": "석탄및석유제품",
    "석유화학": "기초유기화학물질",
    "철강제품": "철강1차제품",
    "반도체": "반도체",
    "평판DP": "LCD평판디스플레이",
    "무선통신": "통신및방송장비",
    "가전": "가정용전기기기",
    "일반기계": "일반목적용기계",
    "자동차": "자동차",
    # 선박 제외: 대용치 강선이 310개월 중 11개월만 있어 전년비가 계산되지 않음
}
PRODUCT_ORDER = list(PRODUCT_MAP.keys())

# All-industry production column in the total-production wide CSV.
ALL_INDUSTRY_COL = "전산업생산지수(농림어업_제외)"

# ---------------------------------------------------------------------------
# Projection settings — bridge regression (leading-indicator nowcast)
# ---------------------------------------------------------------------------
# The forward month is nowcast from a driver that is observed for that month
# BEFORE the production print (exports lead production by ~1 release cycle).
# We never project a month whose driver is not yet observed.
#
# Driver: aggregate export volume (mean of all export-volume items), YoY %.
# Model : production_yoy = alpha + beta * export_yoy   (OLS on history)
BRIDGE_MIN_OBS = 24          # minimum overlapping months required to fit
BRIDGE_BLEND = 0.7           # adjusted = BLEND*bridge + (1-BLEND)*seasonal anchor
ANCHOR_WINDOW = 3            # trailing-months for the seasonal YoY anchor

# ---------------------------------------------------------------------------
# Bias correction (intercept correction)
# ---------------------------------------------------------------------------
# The ex-ante backtest showed the raw bridge over-predicting in 12 of the last
# 12 months, bias +1.90pp against an MAE of 1.90pp - i.e. almost all of the
# recent error was direction, not scatter. A regression fit on 25 years cannot
# track a level shift in the export/production relationship; a trailing mean of
# its own recent misses can.
#
#     corrected YoY = alpha + beta*x + mean(last BIAS_WINDOW residuals)
#
# The window is a trade-off: short reacts fast but chases noise, long is stable
# but lags a genuine shift. Validate any change with
# `python run.py ip --backtest --sweep`, which applies the correction strictly
# ex-ante for each candidate window.
#
# 0 disables the correction entirely (raw bridge).
#
# 3 is not a guess. The sweep over 274 strictly ex-ante forecasts:
#
#   window   MAE(all)   band(all)   bias(all)
#   0 (raw)   1.93pp     +-3.63      +0.98
#   3         1.27pp     +-2.92      +0.04      <- best on every column
#   6         1.37pp     +-3.14      +0.05
#   12        1.60pp     +-3.68      +0.06
#   24        1.72pp     +-3.95      +0.15
#   36        1.80pp     +-4.06      +0.26
#
# A 3-month window is reactive, so a one-off shock month feeds into the next
# three forecasts. That risk is already priced into the numbers above - it
# still wins over 23 years. Use 6 if you want the same bias removal with a
# smoother correction; the cost is about 0.1pp of MAE.
BIAS_WINDOW = 3

# ---------------------------------------------------------------------------
# Forecast interval
# ---------------------------------------------------------------------------
# The bridge explains under half the variance of production YoY, so a bare
# point forecast is not reportable: a 4.8pp miss and a 0.6pp hit look the same
# on the page. Every projection therefore carries a prediction interval.
#
# This is a PREDICTION interval for a single new month, not a confidence
# interval for the fitted line, so it widens when that month's export YoY sits
# far from the historical mean:
#
#     half-width = z * s * sqrt(1 + 1/n + (x0 - xbar)^2 / Sxx)
#
# where s is the residual standard error of the YoY regression. z comes from
# the normal distribution rather than Student t — with n ~ 250 the difference
# is under 1% and it saves a scipy dependency.
BAND_LEVEL = 0.80            # 0.80 -> z ~ 1.28; 0.95 -> z ~ 1.96

# How many most-recent months to show in the main table.
# You have full history (2001.01-2026.07), so 24 months always populate.
TABLE_MONTHS = 24

# Trailing-average windows (months) reported for the all-industry YoY.
# Averages of YoY growth, not of the level.
AVG_WINDOWS = {"3mo": 3, "6mo": 6, "1yr": 12, "2yr": 24}

# ---------------------------------------------------------------------------
# Projection log integrity
# ---------------------------------------------------------------------------
# A logged forecast is only evidence if it was written down BEFORE the answer
# arrived. The forecast month is "the latest month with an export YoY", which
# stays the same month for a few weeks after the production print lands — so a
# re-run in that gap would otherwise overwrite the stored forecast with one
# re-fit on data that now includes the actual. The gap you are measuring would
# quietly shrink every time you pressed Run.
#
# True  : once a row has both a forecast and an actual, the forecast is sealed.
#         Later runs only fill actuals and errors.
# False : always overwrite with the newest calculation (asof_run.py sets this,
#         because a retrospective run is deliberately recomputing the past).
FREEZE_LOGGED_FORECASTS = True

# Consensus / min / max / median block: manually supplied by the analyst.
# Left as None so the paper renders blank cells to fill in.
CONSENSUS_FIELDS = ["consensus_YoY", "min_YoY", "max_YoY", "median_YoY"]