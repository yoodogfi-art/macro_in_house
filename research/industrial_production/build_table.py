#!/usr/bin/env python3
"""전산업생산 전망 — 데이터 읽기, 전망 계산, 엑셀 1개 출력.

직접 실행하지 말고 프로젝트 루트의 `2_make_report.py`를 Run 하세요.

산출물은 output/ip_report_<YYYYMM>.xlsx 하나뿐입니다. 같은 이름이 이미 있으면
덮어쓰지 않고 _2, _3 을 붙입니다 (엑셀에 적어둔 코멘트를 지우지 않기 위해).
전망 기록만 projection_log.csv 로 따로 남습니다. 봉인과 실적채움이 실행 사이에
이어져야 하므로 이것만 파일로 유지합니다.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path
from statistics import NormalDist

import numpy as np
import pandas as pd

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config as C  # noqa: E402

LOG_NAME = "projection_log.csv"
LOG_COLS = [
    "target_month", "run_date", "proj_level", "proj_yoy", "band_pp",
    "proj_lo_yoy", "proj_hi_yoy", "adj_proj_yoy", "export_yoy_used",
    "beta", "bias_corr", "n_obs", "actual_level", "actual_yoy",
    "error_level", "error_yoy", "in_band", "ex_ante",
]


# ---------------------------------------------------------------- load ----

def _load_wide(path: Path) -> pd.DataFrame:
    """wide CSV를 월초 기준으로 정리. 조용히 버리지 않고 경고를 남긴다."""
    if not path.exists():
        raise FileNotFoundError(f"{path} 없음. 먼저 1_update_data.py 를 Run 하세요.")

    df = pd.read_csv(path, parse_dates=["date"])
    before = len(df)
    df["date"] = df["date"].values.astype("datetime64[M]")
    df = (df.sort_values("date")
            .drop_duplicates(subset="date", keep="first")
            .reset_index(drop=True))

    # 날짜 파싱이 틀어지면 여기서 행이 소리 없이 사라진다. 실제로 KOSIS
    # 11월/12월이 1월로 들어오던 버그를 이 자리가 몇 년 동안 가려줬다.
    if before - len(df):
        print(f"[경고] {path.name}: 날짜 중복 {before - len(df)}행 제거됨")

    idx = pd.DatetimeIndex(df["date"])
    if len(idx) > 1:
        gaps = pd.date_range(idx.min(), idx.max(), freq="MS").difference(idx)
        if len(gaps):
            # 구멍이 있으면 pct_change(12)는 12개월 전이 아니라 12'행' 전을 본다
            head = ", ".join(d.strftime("%Y-%m") for d in gaps[:6])
            more = f" 외 {len(gaps) - 6}개" if len(gaps) > 6 else ""
            print(f"[경고] {path.name}: 빠진 달 {len(gaps)}개 → 전년비 부정확: {head}{more}")

    return df


def load_products() -> pd.DataFrame:
    vol = _load_wide(C.VOLUME_CSV)
    keep, rename, missing = ["date"], {}, []
    for label, col in C.PRODUCT_MAP.items():
        if col in vol.columns:
            keep.append(col)
            rename[col] = label
        else:
            missing.append((label, col))
    if missing:
        print(f"[경고] 매칭 안 된 품목: {missing}")
    return vol[keep].rename(columns=rename).set_index("date").sort_index()


def load_all_industry() -> pd.Series:
    tot = _load_wide(C.TOTAL_CSV)
    if C.ALL_INDUSTRY_COL not in tot.columns:
        raise KeyError(f"'{C.ALL_INDUSTRY_COL}' 없음. 열: {list(tot.columns)}")
    return (tot.set_index("date")[C.ALL_INDUSTRY_COL]
               .sort_index().rename("all_industry"))


def load_volume_raw() -> pd.DataFrame:
    """수출물량지수 원자료 전체. 엑셀에 그대로 실려 평균의 근거가 된다."""
    vol = _load_wide(C.VOLUME_CSV).set_index("date").sort_index()
    return vol.apply(pd.to_numeric, errors="coerce")


def load_export_aggregate(num: pd.DataFrame | None = None) -> pd.Series:
    """수출물량지수 전체 품목 단순평균. 엑셀에서는 AVERAGE() 한 줄과 같다."""
    if num is None:
        num = load_volume_raw()
    agg = num.mean(axis=1, skipna=True).where(num.notna().any(axis=1))
    return agg.rename("export_agg")


# ------------------------------------------------------------ 회귀/구간 ----

def _ols(x, y):
    coef, *_ = np.linalg.lstsq(np.column_stack([np.ones_like(x), x]), y, rcond=None)
    return float(coef[0]), float(coef[1])


def _fit_spread(x, y, alpha, beta) -> dict:
    """예측구간에 필요한 잔차 산포."""
    resid = y - (alpha + beta * x)
    xbar = float(x.mean())
    ss_tot = float(((y - y.mean()) ** 2).sum())
    return {
        "s": float(np.sqrt((resid ** 2).sum() / max(len(x) - 2, 1))),
        "xbar": xbar,
        "sxx": float(((x - xbar) ** 2).sum()),
        "r2": 1.0 - float((resid ** 2).sum()) / ss_tot if ss_tot > 0 else np.nan,
        "n": len(x),
    }


def _pred_half_width(x0: float, sp: dict, level: float) -> float:
    """새로운 한 달에 대한 예측구간 반폭(%p).

    1/n은 회귀선 자체의 불확실성, (x0-xbar)^2/sxx는 이번 달 수출 전년비가
    과거 평균에서 떨어진 만큼의 벌점, 1은 월별 고유 변동.
    t 대신 정규분포 z — n이 300 근처라 차이가 1% 미만.
    """
    if sp["sxx"] <= 0 or not np.isfinite(x0):
        return float("nan")
    lever = 1.0 + 1.0 / sp["n"] + (x0 - sp["xbar"]) ** 2 / sp["sxx"]
    z = NormalDist().inv_cdf((1.0 + float(level)) / 2.0)
    return float(z * sp["s"] * np.sqrt(lever))


def bias_correction(x, y, index, alpha, beta, window: int):
    """최근 예측오차 이동평균으로 절편 보정.

    잔차 = 실제 - 예측 이므로 잔차 평균을 더하면 편향이 빠진다.
    series는 shift(1) — 그 달 잔차는 그 달 전망에 쓸 수 없다.
    """
    resid = pd.Series(y - (alpha + beta * x), index=index)
    if not window or window <= 0:
        return pd.Series(0.0, index=index), 0.0, resid

    series = resid.rolling(window, min_periods=min(3, window)).mean().shift(1)
    fallback = float(resid.tail(window).mean())
    return series, fallback, resid - series.fillna(fallback)


# -------------------------------------------------------------- 전망 ----

def project(ai: pd.Series, exp: pd.Series):
    """수출물량 선행지표로 전산업생산 전망.

    전망 대상월은 '수출 전년비가 계산되는 가장 최근 월'. 그 달 생산 실적이
    이미 발표됐더라도 전망값은 그대로 계산하고 저장한다.
    """
    ai, exp = ai.sort_index(), exp.sort_index()
    ai_yoy, exp_yoy = ai.pct_change(12) * 100, exp.pct_change(12) * 100
    fit = pd.concat([ai_yoy.rename("y"), exp_yoy.rename("x")], axis=1).dropna()

    full_idx = ai.index.union(exp_yoy.dropna().index).sort_values()
    blank = pd.Series(np.nan, index=full_idx, dtype=float)

    if len(fit) < C.BRIDGE_MIN_OBS:
        print(f"[경고] 회귀 표본 부족: {len(fit)} < {C.BRIDGE_MIN_OBS}")
        return blank.rename("projection"), blank.copy(), None, None, blank.copy()

    alpha, beta = _ols(fit["x"].values, fit["y"].values)
    sp = _fit_spread(fit["x"].values, fit["y"].values, alpha, beta)
    level = getattr(C, "BAND_LEVEL", 0.80)

    bias_s, bias_fb, resid_adj = bias_correction(
        fit["x"].values, fit["y"].values, fit.index, alpha, beta,
        int(getattr(C, "BIAS_WINDOW", 0) or 0))

    # 보정으로 편향이 빠졌으면 구간도 보정 후 잔차 기준으로 좁힌다
    clean = resid_adj.dropna()
    if len(clean) > 2:
        sp["s"] = float(np.sqrt((clean ** 2).sum() / max(len(clean) - 2, 1)))

    proj, adj, band = blank.copy(), blank.copy(), blank.copy()
    anchor = ai_yoy.dropna().tail(C.ANCHOR_WINDOW).mean()

    def _corr(d):
        v = bias_s.get(d, np.nan)
        return float(v) if pd.notna(v) else float(bias_fb)

    for d in full_idx:
        x_now = exp_yoy.get(d, np.nan)
        base = ai.get(d - pd.DateOffset(months=12), np.nan)
        if pd.isna(x_now) or pd.isna(base):
            continue
        bridge_yoy = alpha + beta * x_now + _corr(d)
        proj.loc[d] = base * (1 + bridge_yoy / 100)
        adj.loc[d] = (C.BRIDGE_BLEND * proj.loc[d]
                      + (1 - C.BRIDGE_BLEND) * base * (1 + anchor / 100))
        band.loc[d] = _pred_half_width(float(x_now), sp, level)

    months = exp_yoy.dropna().index
    if not len(months):
        return proj, adj, None, None, band

    fm = months[-1]
    x_fm = float(exp_yoy.loc[fm])
    stats = {
        "alpha": alpha, "beta": beta, "n_obs": len(fit),
        "bridge_yoy": alpha + beta * x_fm + _corr(fm),
        "export_yoy": x_fm, "anchor_yoy": float(anchor),
        "band_level": float(level), "band_pp": _pred_half_width(x_fm, sp, level),
        "resid_se": sp["s"], "r2": sp["r2"],
        "bias_window": int(getattr(C, "BIAS_WINDOW", 0) or 0),
        "bias_corr": _corr(fm),
    }
    return proj, adj, fm, stats, band


def trailing_yoy_averages(ai: pd.Series) -> dict:
    yoy = (ai.pct_change(12) * 100).dropna()
    return {k: (round(yoy.tail(n).mean(), 2) if len(yoy) else np.nan)
            for k, n in C.AVG_WINDOWS.items()}


# ------------------------------------------------------------- 검증 ----

def backtest() -> pd.DataFrame:
    """엄격한 사전(ex-ante) 검증: M월 '이전' 데이터만으로 적합 후 M월 예측.

    asof 방식과의 차이: asof는 M월 포함으로 자르므로 M월 실적이 학습에 들어간다.
    여기서는 들어가지 않는다. 구간이 정직한지(적중률), 전망이 한쪽으로
    치우쳤는지(편향)를 이 표로만 알 수 있다.
    """
    ai, exp = load_all_industry(), load_export_aggregate()
    pairs = pd.concat([(ai.pct_change(12) * 100).rename("y"),
                       (exp.pct_change(12) * 100).rename("x")], axis=1).dropna()
    level = getattr(C, "BAND_LEVEL", 0.80)
    window = int(getattr(C, "BIAS_WINDOW", 0) or 0)

    rows = []
    for i in range(C.BRIDGE_MIN_OBS, len(pairs)):
        tr = pairs.iloc[:i]
        a, b = _ols(tr["x"].values, tr["y"].values)
        sp = _fit_spread(tr["x"].values, tr["y"].values, a, b)
        _, corr, radj = bias_correction(tr["x"].values, tr["y"].values,
                                        tr.index, a, b, window)
        clean = radj.dropna()
        if len(clean) > 2:
            sp["s"] = float(np.sqrt((clean ** 2).sum() / max(len(clean) - 2, 1)))

        x0, act = float(pairs["x"].iloc[i]), float(pairs["y"].iloc[i])
        pred = a + b * x0 + corr
        half = _pred_half_width(x0, sp, level)
        rows.append({"월": pairs.index[i], "전망": pred, "실적": act,
                     "오차": pred - act, "구간": half,
                     "적중": abs(pred - act) <= half})
    return pd.DataFrame(rows).set_index("월")


def backtest_summary(bt: pd.DataFrame) -> pd.DataFrame:
    def row(label, d):
        if not len(d):
            return None
        return {"구간": label, "표본": len(d), "적중률": round(d["적중"].mean(), 4),
                "평균절대오차": round(d["오차"].abs().mean(), 3),
                "편향": round(d["오차"].mean(), 3),
                "평균구간폭": round(d["구간"].mean(), 3)}

    out = [row("전체", bt),
           row("2010년 이후", bt[bt.index >= "2010-01-01"]),
           row("2020년 이후", bt[bt.index >= "2020-01-01"]),
           row("최근 36개월", bt.tail(36)),
           row("최근 12개월", bt.tail(12))]
    return pd.DataFrame([r for r in out if r])


# -------------------------------------------------------------- 조립 ----

def build() -> dict:
    raw = load_volume_raw()
    prod, ai = load_products(), load_all_industry()
    exp = load_export_aggregate(raw)
    proj, adj, fm, bs, band = project(ai, exp)

    ai_full = ai.reindex(proj.index)
    ai_yoy = ai_full.pct_change(12) * 100
    proj_yoy = (proj / ai_full.shift(12) - 1) * 100

    all_ind = pd.DataFrame({
        "실적": ai_full,
        "전망": proj,
        "조정전망": adj,
        "실적_전년비": ai_yoy,
        "실적_전월비": ai_full.pct_change(1) * 100,
        "전망_전년비": proj_yoy,
        "전망_전월비": (proj / ai_full.shift(1) - 1) * 100,
        "구간_pp": band,
        "전망_하단": proj_yoy - band,
        "전망_상단": proj_yoy + band,
        # 주의: 코드상 정의는 실적 - 전망. docstring의 '전망 - 실적'과 부호가 반대.
        "조정전망_전년비": ai_yoy - proj_yoy,
    })

    return {"prod": prod, "yoy": prod.pct_change(12) * 100,
            "mom": prod.pct_change(1) * 100, "all_ind": all_ind,
            "ai": ai, "vol_raw": raw,
            "avgs": trailing_yoy_averages(ai), "last_actual": ai.index[-1],
            "forecast_month": fm, "bridge": bs}


# ---------------------------------------------------------- 전망 기록 ----

def update_projection_log(R: dict) -> pd.DataFrame:
    path = C.OUT_DIR / LOG_NAME
    if path.exists():
        log = pd.read_csv(path, parse_dates=["target_month"])
        for c in LOG_COLS:
            if c not in log.columns:
                log[c] = np.nan
    else:
        log = pd.DataFrame(columns=LOG_COLS)

    # float 열에 bool을 넣으면 pandas가 TypeError. 먼저 object로 열어둔다.
    for c in ("in_band", "ex_ante"):
        log[c] = log[c].astype("object")

    ai, fm, bs = R["all_ind"], R["forecast_month"], R["bridge"]

    if fm is not None and bs is not None and fm in ai.index:
        g = lambda c: ai.loc[fm, c]  # noqa: E731
        r3 = lambda v: round(float(v), 3) if pd.notna(v) else np.nan  # noqa: E731

        row = {
            "target_month": pd.Timestamp(fm),
            "run_date": dt.date.today().isoformat(),
            "proj_level": r3(g("전망")), "proj_yoy": r3(g("전망_전년비")),
            "band_pp": r3(g("구간_pp")),
            "proj_lo_yoy": r3(g("전망_하단")), "proj_hi_yoy": r3(g("전망_상단")),
            "adj_proj_yoy": r3(g("조정전망_전년비")),
            "export_yoy_used": r3(bs["export_yoy"]),
            "beta": round(float(bs["beta"]), 4),
            "bias_corr": r3(bs.get("bias_corr", 0.0)),
            "n_obs": int(bs["n_obs"]),
            "actual_level": r3(g("실적")), "actual_yoy": r3(g("실적_전년비")),
            "error_level": r3(g("전망") - g("실적")) if pd.notna(g("실적")) else np.nan,
            "error_yoy": (r3(g("전망_전년비") - g("실적_전년비"))
                          if pd.notna(g("실적_전년비")) else np.nan),
            "in_band": (bool(g("전망_하단") <= g("실적_전년비") <= g("전망_상단"))
                        if pd.notna(g("실적_전년비")) else None),
            "ex_ante": bool(pd.isna(g("실적"))),
        }

        # 한 번 기록한 전망은 봉인한다. 실적 발표 후에도 전망월은 한동안 같은
        # 달에 머무르므로, 덮어쓰면 '발표 전 전망'이 '발표 후 추정'으로 바뀌고
        # 측정하려던 오차가 실행할 때마다 줄어든다. 다시 내려면 그 행을 지우거나
        # config.FREEZE_LOGGED_FORECASTS = False.
        prior = log[log["target_month"] == pd.Timestamp(fm)]
        sealed = (getattr(C, "FREEZE_LOGGED_FORECASTS", True)
                  and len(prior) and pd.notna(prior.iloc[0].get("proj_level")))

        if sealed:
            print(f"[전망] {pd.Timestamp(fm):%Y-%m} 기록 유지 "
                  f"(전년비 {float(prior.iloc[0]['proj_yoy']):+.2f}%, "
                  f"{prior.iloc[0]['run_date']} 기록)")
        else:
            log = pd.concat([log[log["target_month"] != pd.Timestamp(fm)],
                             pd.DataFrame([row])], ignore_index=True)
            note = "" if row["ex_ante"] else "  [!] 실적 발표 후 추정"
            print(f"[전망] {pd.Timestamp(fm):%Y-%m} 저장: "
                  f"전년비 {row['proj_yoy']:+.2f}%{note}")

        if pd.notna(g("실적_전년비")):
            logged = float(prior.iloc[0]["proj_yoy"]) if sealed else row["proj_yoy"]
            print(f"[전망] 실적 {g('실적_전년비'):+.2f}%  "
                  f"격차 {g('실적_전년비') - logged:+.2f}%p (실적-전망)")
    else:
        print("[경고] 저장할 전망월이 없습니다")

    # 나중에 발표된 실적을 과거 전망 행에 채워 넣는다 (전망값은 손대지 않는다)
    act_l, act_y = R["all_ind"]["실적"], R["all_ind"]["실적_전년비"]
    for i, r in log.iterrows():
        tm = pd.Timestamp(r["target_month"])
        if tm not in act_l.index or pd.isna(act_l.loc[tm]):
            continue
        av = float(act_l.loc[tm])
        ay = float(act_y.loc[tm]) if pd.notna(act_y.get(tm, np.nan)) else np.nan
        log.at[i, "actual_level"] = round(av, 3)
        log.at[i, "actual_yoy"] = round(ay, 3) if pd.notna(ay) else np.nan
        if pd.notna(r.get("proj_level")):
            log.at[i, "error_level"] = round(float(r["proj_level"]) - av, 3)
        if pd.notna(r.get("proj_yoy")) and pd.notna(ay):
            log.at[i, "error_yoy"] = round(float(r["proj_yoy"]) - ay, 3)
        # 적중 여부는 '그때 기록된' 구간으로 판정한다
        if pd.notna(r.get("proj_lo_yoy")) and pd.notna(r.get("proj_hi_yoy")) and pd.notna(ay):
            log.at[i, "in_band"] = bool(
                float(r["proj_lo_yoy"]) <= ay <= float(r["proj_hi_yoy"]))

    log = log.sort_values("target_month").reset_index(drop=True)[LOG_COLS]
    for c in ("in_band", "ex_ante"):
        log[c] = log[c].astype("boolean")
    log.to_csv(path, index=False, encoding="utf-8-sig")
    return log


# -------------------------------------------------------------- 엑셀 ----

def _out_path(last_actual) -> Path:
    """같은 달 파일이 있으면 덮어쓰지 않고 _2, _3 … 을 붙인다.

    엑셀에 직접 적어둔 요약과 코멘트를 재실행으로 날리지 않기 위해서다.
    """
    base = C.OUT_DIR / f"ip_report_{pd.Timestamp(last_actual):%Y%m}.xlsx"
    if not base.exists():
        return base
    for n in range(2, 100):
        cand = base.with_name(f"{base.stem}_{n}.xlsx")
        if not cand.exists():
            return cand
    return base


# 데이터 시트의 열 배치. 수식이 서로를 참조하므로 한 곳에서만 정의한다.
DATA_COLS = [
    ("A", "날짜"), ("B", "전산업지수"), ("C", "수출물량지수"),
    ("D", "전산업_전년비"), ("E", "수출_전년비"),
    ("F", "회귀y"), ("G", "회귀x"), ("H", "회귀예측"),
    ("I", "잔차"), ("J", "편향보정"), ("K", "보정잔차"),
    ("L", "전망_전년비"), ("M", "전망지수"), ("N", "구간"),
    ("O", "하단"), ("P", "상단"),
    ("Q", "실적_전월비"), ("R", "전망_전월비"), ("S", "격차"),
]

# 이름을 붙여두면 수식이 좌표가 아니라 말로 읽힌다: =절편+기울기*E14
NAMES = {
    "신뢰수준": "설정!$B$3", "편향창": "설정!$B$4",
    "표본수": "회귀!$B$3", "절편": "회귀!$B$4", "기울기": "회귀!$B$5",
    "결정계수": "회귀!$B$6", "X평균": "회귀!$B$7", "SXX": "회귀!$B$8",
    "원표준오차": "회귀!$B$9", "표준오차": "회귀!$B$10",
    "Z값": "회귀!$B$11", "대체보정": "회귀!$B$12",
}

BIG = "9.99E+307"  # 마지막 숫자 행을 찾는 관용구: MATCH(BIG, 열) -> 그 행 번호


def _row_formulas(r: int, raw_last: str, has_12: bool, has_1: bool) -> dict:
    """데이터 시트 한 행의 수식. r 은 엑셀 행 번호(첫 데이터 행 = 2)."""
    r12, r1 = r - 12, r - 1
    f = {}

    # 수출물량지수 = 원자료 201개 품목의 단순평균. 빈 칸은 AVERAGE가 알아서 뺀다.
    f["C"] = f'=IFERROR(AVERAGE(원자료_수출물량!B{r}:{raw_last}{r}),"")'

    # 전년비는 12개월 전과 비교. 12행 위가 없으면 전년비 자체가 없다.
    f["D"] = (f'=IF(OR($B{r}="",$B{r12}=""),"",($B{r}/$B{r12}-1)*100)'
              if has_12 else "")
    f["E"] = (f'=IF(OR($C{r}="",$C{r12}=""),"",($C{r}/$C{r12}-1)*100)'
              if has_12 else "")

    # 회귀에 실제로 쓰이는 짝. 둘 중 하나라도 비면 그 달은 회귀에서 빠진다.
    f["F"] = f'=IF(AND(ISNUMBER($D{r}),ISNUMBER($E{r})),$D{r},"")'
    f["G"] = f'=IF(AND(ISNUMBER($D{r}),ISNUMBER($E{r})),$E{r},"")'

    f["H"] = f'=IF(ISNUMBER($E{r}),절편+기울기*$E{r},"")'
    f["I"] = f'=IF(AND(ISNUMBER($D{r}),ISNUMBER($H{r})),$D{r}-$H{r},"")'

    # 편향보정: 직전 '편향창'개월 잔차의 평균. 그 달 잔차는 쓰지 않는다
    # (아직 모르는 값이므로). 창이 안 차면 전체 말기 평균(대체보정)을 쓴다.
    win = f'OFFSET($I{r},-편향창,0,편향창,1)'
    f["J"] = (f'=IF(편향창<=0,0,IF(ROW()-편향창<2,대체보정,'
              f'IF(COUNT({win})>=MIN(3,편향창),AVERAGE({win}),대체보정)))')
    f["K"] = f'=IF(AND(ISNUMBER($I{r}),ISNUMBER($J{r})),$I{r}-$J{r},"")'

    f["L"] = f'=IF(ISNUMBER($H{r}),$H{r}+$J{r},"")'
    f["M"] = (f'=IF(AND(ISNUMBER($L{r}),ISNUMBER($B{r12})),$B{r12}*(1+$L{r}/100),"")'
              if has_12 else "")

    # 예측구간 반폭. 1/표본수 = 회귀선 자체의 불확실성,
    # (x-X평균)^2/SXX = 이번 달 수출이 과거 평균에서 떨어진 만큼의 벌점,
    # 1 = 월별 고유 변동.
    f["N"] = (f'=IF(ISNUMBER($E{r}),Z값*표준오차*'
              f'SQRT(1+1/표본수+($E{r}-X평균)^2/SXX),"")')
    f["O"] = f'=IF(ISNUMBER($L{r}),$L{r}-$N{r},"")'
    f["P"] = f'=IF(ISNUMBER($L{r}),$L{r}+$N{r},"")'

    f["Q"] = (f'=IF(OR($B{r}="",$B{r1}=""),"",($B{r}/$B{r1}-1)*100)'
              if has_1 else "")
    f["R"] = (f'=IF(OR($M{r}="",$B{r1}=""),"",($M{r}/$B{r1}-1)*100)'
              if has_1 else "")
    f["S"] = f'=IF(AND(ISNUMBER($D{r}),ISNUMBER($L{r})),$D{r}-$L{r},"")'
    return f


def write_excel(R: dict, log: pd.DataFrame, bt: pd.DataFrame) -> Path:
    """수식이 살아 있는 작업판 하나.

    숫자를 박아 넣지 않는다. 원자료(수출물량 201개 품목, 전산업지수)만 값이고
    전년비, 회귀, 전망, 구간, 격차는 전부 엑셀 수식이다. 설정 시트의 신뢰수준이나
    편향창을 바꾸면 표가 즉시 다시 계산된다. 어느 칸이든 수식 입력줄을 보면
    그 숫자가 어디서 왔는지 보이고, 참조되는 셀 추적으로 거슬러 올라갈 수 있다.

    2010년 이후 함수(NORM.S.INV 등)는 쓰지 않는다 — 구버전에서 _xlfn 으로
    깨지기 때문에 NORMSINV 같은 옛 이름만 쓴다.
    """
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.workbook.defined_name import DefinedName

    GREEN = "1B4332"      # 머리글 바탕, 제목 글씨
    EDIT = "D8E8DE"       # 직접 고치는 칸
    SOFT = "F0F6F2"       # 요약/코멘트 칸
    INK = "52635A"        # 보조 설명

    ai, vol = R["ai"], R["vol_raw"]
    prod_cols = [p for p in C.PRODUCT_ORDER if p in R["prod"].columns]
    bs, fm = R["bridge"], R["forecast_month"]

    master = ai.index.union(vol.index).sort_values()
    first, last = 2, len(master) + 1                      # 엑셀 행 번호
    raw_last = get_column_letter(1 + len(vol.columns))
    pos = {d: i + first for i, d in enumerate(master)}

    path = _out_path(R["last_actual"])
    wb = __import__("openpyxl").Workbook()
    wb.remove(wb.active)

    bold = Font(bold=True)
    grey = Font(color=INK)
    fill = PatternFill("solid", fgColor=SOFT)
    inbox = PatternFill("solid", fgColor=EDIT)
    edge = Border(*[Side(style="thin", color=GREEN)] * 4)
    head = PatternFill("solid", fgColor=GREEN)
    headfont = Font(bold=True, color="FFFFFF")
    pct2 = "+0.00;-0.00;0.00"

    # ---------------------------------------------------------- 설정 ----
    ws = wb.create_sheet("설정")
    ws["A1"] = "설정: 테두리 있는 칸만 고치세요. 나머지 시트가 전부 다시 계산됩니다."
    ws["A1"].font = Font(bold=True, size=13, color=GREEN)
    ws["A3"], ws["B3"] = "신뢰수준", float(getattr(C, "BAND_LEVEL", 0.80))
    ws["C3"] = "예측구간 신뢰수준. 0.80 이면 ±는 80% 구간."
    ws["A4"], ws["B4"] = "편향창", int(getattr(C, "BIAS_WINDOW", 3) or 0)
    ws["C4"] = "최근 N개월 예측오차 평균으로 절편 보정. 0 이면 보정 안 함."
    for r in (3, 4):
        ws[f"A{r}"].font = bold
        ws[f"B{r}"].fill = inbox
        ws[f"B{r}"].border = edge
        ws[f"B{r}"].font = bold
        ws[f"C{r}"].font = grey
    ws["B3"].number_format = "0.00"

    ws["A6"] = "값이 든 칸은 원자료_수출물량 시트와 데이터!B열(전산업지수) 둘뿐입니다."
    ws["A7"] = "그 외 모든 숫자는 수식입니다. 수식 입력줄(F2)로 근거를 확인하세요."
    ws["A8"] = "열어도 다시 계산되지 않으면 Ctrl+Alt+F9 를 누르세요."
    for r in (6, 7, 8):
        ws[f"A{r}"].font = grey
    ws.column_dimensions["A"].width = 14
    ws.column_dimensions["B"].width = 10

    # ------------------------------------------------ 원자료_수출물량 ----
    ws = wb.create_sheet("원자료_수출물량")
    ws["A1"] = "날짜"
    for j, name in enumerate(vol.columns):
        ws.cell(row=1, column=2 + j, value=str(name))
    for d in master:
        r = pos[d]
        ws.cell(row=r, column=1, value=d.to_pydatetime()).number_format = "yyyy-mm"
        if d in vol.index:
            for j, name in enumerate(vol.columns):
                v = vol.at[d, name]
                if pd.notna(v):
                    ws.cell(row=r, column=2 + j, value=float(v))
    for cell in ws[1]:
        cell.font = headfont
        cell.fill = head
    ws.freeze_panes = "B2"
    ws.column_dimensions["A"].width = 11

    # ---------------------------------------------------------- 데이터 ----
    ws = wb.create_sheet("데이터")
    for col, name in DATA_COLS:
        c = ws[f"{col}1"]
        c.value = name
        c.font = headfont
        c.fill = head
        c.alignment = Alignment(horizontal="center", wrap_text=True)
    for d in master:
        r = pos[d]
        ws[f"A{r}"] = d.to_pydatetime()
        ws[f"A{r}"].number_format = "yyyy-mm"
        if d in ai.index and pd.notna(ai.get(d)):
            ws[f"B{r}"] = float(ai.loc[d])          # 원자료: 값
            ws[f"B{r}"].fill = inbox
        for col, formula in _row_formulas(
                r, raw_last, r - 12 >= first, r - 1 >= first).items():
            if formula:
                ws[f"{col}{r}"] = formula
        for col, _ in DATA_COLS[1:]:
            ws[f"{col}{r}"].number_format = "0.00"
    ws.freeze_panes = "B2"
    ws.column_dimensions["A"].width = 11
    for col, _ in DATA_COLS[1:]:
        ws.column_dimensions[col].width = 11

    # ------------------------------------------------------------ 회귀 ----
    y_rng, x_rng = f"데이터!$F$2:$F${last}", f"데이터!$G$2:$G${last}"
    k_rng = f"데이터!$K$2:$K${last}"
    ws = wb.create_sheet("회귀")
    ws["A1"] = "브릿지 회귀: 전산업 전년비 = 절편 + 기울기 × 수출물량 전년비"
    ws["A1"].font = Font(bold=True, size=13, color=GREEN)
    rows = [
        ("표본수", f"=COUNT({x_rng})", "회귀에 들어간 월 수"),
        ("절편", f"=INTERCEPT({y_rng},{x_rng})", "수출이 0%일 때의 생산 전년비"),
        ("기울기", f"=SLOPE({y_rng},{x_rng})", "수출 1%p 당 생산 전년비"),
        ("결정계수", f"=RSQ({y_rng},{x_rng})", "R². 설명된 분산의 비율"),
        ("X평균", f"=AVERAGE({x_rng})", "수출 전년비의 표본 평균"),
        ("SXX", f"=DEVSQ({x_rng})", "수출 전년비의 편차제곱합"),
        ("원표준오차", f"=STEYX({y_rng},{x_rng})", "보정 전 잔차 표준오차"),
        ("표준오차",
         f"=IF(COUNT({k_rng})>2,SQRT(SUMSQ({k_rng})/(COUNT({k_rng})-2)),$B$9)",
         "보정 후 잔차 기준. 구간은 이것을 쓴다"),
        ("Z값", "=NORMSINV((1+신뢰수준)/2)", "정규분포 분위수. t 대신 (표본이 크다)"),
        ("대체보정",
         "=IF(편향창<=0,0,AVERAGE(OFFSET(데이터!$I$1,"
         f"MATCH({BIG},데이터!$I:$I)-편향창,0,편향창,1)))",
         "이동평균 창이 안 찬 달에 쓰는 말기 평균오차"),
    ]
    for i, (label, formula, note) in enumerate(rows):
        r = 3 + i
        ws[f"A{r}"], ws[f"B{r}"], ws[f"C{r}"] = label, formula, note
        ws[f"A{r}"].font = bold
        ws[f"B{r}"].number_format = "0.0000"
        ws[f"C{r}"].font = grey
    ws["A14"] = ("SLOPE/INTERCEPT/RSQ/STEYX/DEVSQ 는 엑셀 내장 함수입니다. "
                 "회귀는 파이썬이 아니라 이 시트에서 계산됩니다.")
    ws["A14"].font = grey
    ws.column_dimensions["A"].width = 13
    ws.column_dimensions["B"].width = 13
    ws.column_dimensions["C"].width = 46

    for name, ref in NAMES.items():
        wb.defined_names.add(DefinedName(name, attr_text=ref))

    # ----------------------------------------------- 품목지수/전년비 ----
    raw_col = {name: get_column_letter(2 + j) for j, name in enumerate(vol.columns)}
    src = {label: C.PRODUCT_MAP[label] for label in prod_cols}

    ws = wb.create_sheet("품목지수")
    ws["A1"] = "날짜"
    for j, label in enumerate(prod_cols):
        ws.cell(row=1, column=2 + j, value=label)
    for d in master:
        r = pos[d]
        ws.cell(row=r, column=1, value=d.to_pydatetime()).number_format = "yyyy-mm"
        for j, label in enumerate(prod_cols):
            col = raw_col[src[label]]
            ws.cell(row=r, column=2 + j,
                    value=f'=IF(원자료_수출물량!{col}{r}="","",원자료_수출물량!{col}{r})'
                    ).number_format = "0.00"
    for cell in ws[1]:
        cell.font = headfont
        cell.fill = head
    ws.freeze_panes = "B2"
    ws.column_dimensions["A"].width = 11

    ws = wb.create_sheet("품목_전년비")
    ws["A1"] = "날짜"
    for j, label in enumerate(prod_cols):
        ws.cell(row=1, column=2 + j, value=label)
    for d in master:
        r = pos[d]
        ws.cell(row=r, column=1, value=d.to_pydatetime()).number_format = "yyyy-mm"
        for j, label in enumerate(prod_cols):
            col = get_column_letter(2 + j)
            v = ("" if r - 12 < first else
                 f'=IF(OR(품목지수!{col}{r}="",품목지수!{col}{r - 12}=""),"",'
                 f'(품목지수!{col}{r}/품목지수!{col}{r - 12}-1)*100)')
            c = ws.cell(row=r, column=2 + j, value=v or None)
            c.number_format = "+0.0;-0.0;0.0"
    for cell in ws[1]:
        cell.font = headfont
        cell.fill = head
    ws.freeze_panes = "B2"
    ws.column_dimensions["A"].width = 11

    # ---------------------------------------------------------- 리포트 ----
    # 아래 서식(글꼴, 크기, 열너비, 행높이, 확대율)은 사용자가 엑셀에서 직접
    # 잡아놓은 것을 옮긴 값이다. 전년비 두 열은 굵게, 전월비는 8pt 로 줄여
    # 무엇이 본문이고 무엇이 보조인지 눈으로 구분되게 한 것이므로 임의로
    # 바꾸지 말 것. 다른 시트는 손대지 않은 엑셀 기본값 그대로 둔다.
    RFONT = "나눔스퀘어"
    # 4글자 품목은 좁게 잡아 머리글이 두 줄로 쪼개지게 한다 (석유/화학).
    # 9행 높이 38.25 가 그 두 줄을 전제로 한 값이므로 같이 움직여야 한다.
    RW = {"날짜": 9.0, "이차전지": 5.0, "석유제품": 5.125, "석유화학": 5.125,
          "철강제품": 5.125, "반도체": 7.125, "평판DP": 7.125, "무선통신": 5.0,
          "가전": 6.75, "일반기계": 4.875, "자동차": 6.625,
          "실적 전년비": 5.25, "실적 전월비": 5.5, "전망 전년비": 5.625,
          "전망 전월비": 5.625, "격차": 5.875}
    RBODY = {"실적 전년비": (8, True), "실적 전월비": (8, False),
             "전망 전년비": (10, True), "전망 전월비": (8, False)}
    ws = wb.create_sheet("리포트")
    shown = list(master[-min(C.TABLE_MONTHS, len(master)):])
    ncol = len(prod_cols) + 6

    ws["A1"] = "전산업생산 실적 대 전망"
    ws["A1"].font = Font(name=RFONT, size=14, bold=True, color=GREEN)
    # 2행은 비워 둔 얇은 간격(높이 9). 작성일은 3행.
    ws["A3"] = f"작성일 {dt.date.today():%Y-%m-%d}, 단위 %"
    ws["A3"].font = Font(name=RFONT, size=11, color=INK)

    # 평균은 4~5행에 2열씩 두 묶음으로. 라벨은 아래 6행.
    for i, (label, n) in enumerate(C.AVG_WINDOWS.items()):
        row, col = 4 + i % 2, 5 + (i // 2) * 3
        c = ws.cell(row=row, column=col, value=label)
        c.font = Font(name=RFONT, size=10)
        v = ws.cell(row=row, column=col + 1,
                    value=f"=AVERAGE(OFFSET(데이터!$D$1,"
                          f"MATCH({BIG},데이터!$D:$D)-{n},0,{n},1))")
        v.number_format = pct2
        v.font = Font(name=RFONT, size=10, bold=True)

    ws["A6"] = "전산업 전년비 평균"
    ws["A6"].font = Font(name=RFONT, size=10, bold=True)

    ws["A7"] = ('=IF(ISNUMBER(기울기),"전망(E) = 수출물량 브릿지: 생산 전년비 = "'
                '&TEXT(절편,"0.0")&" + "&TEXT(기울기,"0.00")&" x 수출 전년비"'
                '&"  (표본 "&TEXT(표본수,"0")&"개월, R2="&TEXT(결정계수,"0.00")&")."'
                '&"  편향창 "&TEXT(편향창,"0")&"개월."'
                '&"  예측구간(±)은 데이터 시트 N열.","회귀 불가")')
    ws["A7"].font = Font(name=RFONT, size=10, color=INK)
    ws["A7"].alignment = Alignment(wrap_text=True, vertical="top")
    ws.merge_cells(start_row=7, start_column=1, end_row=7, end_column=ncol)
    hdr = 9
    titles = (["날짜"] + prod_cols
              + ["실적 전년비", "실적 전월비", "전망 전년비",
                 "전망 전월비", "격차"])
    for j, t in enumerate(titles):
        c = ws.cell(row=hdr, column=1 + j, value=t)
        c.font = Font(name=RFONT, size=9 if t == "실적 전월비" else 10,
                      bold=True, color="FFFFFF")
        c.fill = head
        c.alignment = Alignment(horizontal="center", wrap_text=True)

    link = {"실적 전년비": "D", "실적 전월비": "Q", "전망 전년비": "L",
            "전망 전월비": "R", "격차": "S"}
    for i, d in enumerate(shown):
        r, sr = hdr + 1 + i, pos[d]
        est = fm is not None and d == fm and pd.isna(R["all_ind"].loc[d, "실적"])
        ws.cell(row=r, column=1,
                value=f'=TEXT(데이터!A{sr},"yyyy.mm")&IF(ISNUMBER(데이터!$D${sr}),"","  (E)")')
        for j, label in enumerate(prod_cols):
            col = get_column_letter(2 + j)
            c = ws.cell(row=r, column=2 + j, value=f"=품목_전년비!{col}{sr}")
            c.number_format = "+0.0;-0.0;0.0"
            c.font = Font(name=RFONT, size=10)
        for j, t in enumerate(titles[1 + len(prod_cols):]):
            c = ws.cell(row=r, column=2 + len(prod_cols) + j,
                        value=f"=데이터!{link[t]}{sr}")
            c.number_format = pct2
            size, strong = RBODY.get(t, (10, False))
            c.font = Font(name=RFONT, size=size, bold=strong)
        ws.cell(row=r, column=1).font = Font(name=RFONT, size=10)
        if est:
            for j in range(2, 2 + len(prod_cols)):
                ws.cell(row=r, column=j).font = Font(name=RFONT, size=10, color=INK)

    # 표 아래 한 줄 비우고 요약, 그 바로 밑에 코멘트. 각각 한 덩어리로 병합해
    # 그냥 타이핑하면 되도록 한다. deep 은 쓰는 칸의 줄 수.
    tail = hdr + len(shown)
    r = tail + 2
    for label, deep in (("요약", 9), ("코멘트", 3)):
        ws.cell(row=r, column=1, value=label).font = Font(
            name=RFONT, size=10, bold=True)
        ws.cell(row=r + 1, column=1).fill = fill
        ws.cell(row=r + 1, column=1).alignment = Alignment(
            wrap_text=True, vertical="top")
        ws.merge_cells(start_row=r + 1, start_column=1,
                       end_row=r + deep, end_column=ncol)
        r += deep + 1

    ws.sheet_view.zoomScale = 130
    ws.freeze_panes = None
    for label, w in RW.items():
        if label in titles:
            ws.column_dimensions[get_column_letter(titles.index(label) + 1)].width = w
    for row, h in ((1, 18.75), (2, 9.0), (3, 15.0), (7, 30.0), (hdr, 38.25)):
        ws.row_dimensions[row].height = h

    # ------------------------------------------------------ 전망 기록 ----
    ws = wb.create_sheet("전망기록")
    ws.append(list(log.columns))
    for _, row in log.iterrows():
        ws.append([row[c].to_pydatetime() if c == "target_month"
                   else (None if pd.isna(row[c]) else
                         (bool(row[c]) if c in ("in_band", "ex_ante")
                          else row[c]))
                   for c in log.columns])
    ci = {c: get_column_letter(i + 1) for i, c in enumerate(log.columns)}
    for r in range(2, len(log) + 2):
        ws[f"{ci['target_month']}{r}"].number_format = "yyyy-mm"
        # 오차와 적중은 기록된 전망과 나중에 들어온 실적의 관계이므로 수식
        ws[f"{ci['error_level']}{r}"] = (
            f"=IF(AND(ISNUMBER({ci['proj_level']}{r}),"
            f"ISNUMBER({ci['actual_level']}{r})),"
            f"{ci['proj_level']}{r}-{ci['actual_level']}{r},\"\")")
        ws[f"{ci['error_yoy']}{r}"] = (
            f"=IF(AND(ISNUMBER({ci['proj_yoy']}{r}),"
            f"ISNUMBER({ci['actual_yoy']}{r})),"
            f"{ci['proj_yoy']}{r}-{ci['actual_yoy']}{r},\"\")")
        ws[f"{ci['in_band']}{r}"] = (
            f"=IF(ISNUMBER({ci['actual_yoy']}{r}),"
            f"AND({ci['actual_yoy']}{r}>={ci['proj_lo_yoy']}{r},"
            f"{ci['actual_yoy']}{r}<={ci['proj_hi_yoy']}{r}),\"\")")
    ws["A" + str(len(log) + 3)] = (
        "전망값은 기록된 그대로 둡니다(봉인). 오차와 적중만 수식으로 다시 계산됩니다.")
    ws["A" + str(len(log) + 3)].font = grey
    for cell in ws[1]:
        cell.font = headfont
        cell.fill = head
    ws.freeze_panes = "B2"

    # -------------------------------------------------------- 검증 ----
    ws = wb.create_sheet("검증_월별")
    ws.append(["월", "전망", "실적", "오차", "구간", "적중"])
    for i, (d, row) in enumerate(bt.iterrows()):
        r = i + 2
        ws.cell(row=r, column=1, value=d.to_pydatetime()).number_format = "yyyy-mm"
        ws.cell(row=r, column=2, value=round(float(row["전망"]), 4))
        ws.cell(row=r, column=3, value=round(float(row["실적"]), 4))
        ws.cell(row=r, column=4, value=f"=B{r}-C{r}").number_format = pct2
        ws.cell(row=r, column=5, value=round(float(row["구간"]), 4))
        ws.cell(row=r, column=6, value=f"=IF(ABS(D{r})<=E{r},1,0)")
    for cell in ws[1]:
        cell.font = headfont
        cell.fill = head
    ws.freeze_panes = "B2"
    ws.column_dimensions["A"].width = 11
    bl = len(bt) + 1

    ws = wb.create_sheet("검증")
    ws["A1"] = "사전검증: M월 '이전' 데이터만으로 적합해 M월을 예측"
    ws["A1"].font = Font(bold=True, size=13, color=GREEN)
    ws["A2"] = ("전망과 구간은 매월 다시 적합해야 해 파이썬이 계산합니다"
                "(검증_월별 B열과 E열). 오차와 적중, 아래 요약은 전부 수식입니다.")
    ws["A2"].font = grey
    ws.append([])
    ws.append(["구간", "표본", "적중률", "평균절대오차", "편향", "평균구간폭"])
    for cell in ws[4]:
        cell.font = headfont
        cell.fill = head

    D, E, F = f"검증_월별!$D$2:$D${bl}", f"검증_월별!$E$2:$E${bl}", f"검증_월별!$F$2:$F${bl}"
    A = f"검증_월별!$A$2:$A${bl}"

    def since(y):
        cond = f'({A}>=DATE({y},1,1))'
        n = f"SUMPRODUCT(--{cond})"
        return [f"=SUMPRODUCT(--{cond})",
                f"=SUMPRODUCT({cond}*{F})/{n}",
                f"=SUMPRODUCT({cond}*ABS({D}))/{n}",
                f"=SUMPRODUCT({cond}*{D})/{n}",
                f"=SUMPRODUCT({cond}*{E})/{n}"]

    def tail_n(n):
        def rng(col):
            return (f"OFFSET(검증_월별!${col}${bl},{1 - n},0,{n},1)")
        return [f"=COUNT({rng('F')})",
                f"=AVERAGE({rng('F')})",
                f"=SUMPRODUCT(ABS({rng('D')}))/{n}",
                f"=AVERAGE({rng('D')})",
                f"=AVERAGE({rng('E')})"]

    blocks = [("전체", [f"=COUNT({F})", f"=AVERAGE({F})",
                        f"=SUMPRODUCT(ABS({D}))/COUNT({D})",
                        f"=AVERAGE({D})", f"=AVERAGE({E})"])]
    blocks += [("2010년 이후", since(2010)), ("2020년 이후", since(2020))]
    blocks += [("최근 36개월", tail_n(36)), ("최근 12개월", tail_n(12))]
    for i, (label, fs) in enumerate(blocks):
        r = 5 + i
        ws.cell(row=r, column=1, value=label).font = bold
        for j, formula in enumerate(fs):
            c = ws.cell(row=r, column=2 + j, value=formula)
            c.number_format = "0" if j == 0 else ("0.0%" if j == 1 else "0.000")
    ws["A11"] = ("적중률이 신뢰수준보다 높은 것은 의도한 것입니다. 잔차 표준오차는 "
                 "표본 안에서 재지만 편향보정은 표본 밖 오차를 줄이기 때문입니다.")
    ws["A11"].font = grey
    ws.column_dimensions["A"].width = 14
    for j in "BCDEF":
        ws.column_dimensions[j].width = 13

    wb.calculation.fullCalcOnLoad = True
    order = ["리포트", "설정", "데이터", "회귀", "품목_전년비", "품목지수",
             "원자료_수출물량", "전망기록", "검증", "검증_월별"]
    wb._sheets = [wb[n] for n in order]
    wb.save(path)
    return path


# --------------------------------------------------------------- 실행 ----

def main() -> None:
    print("=" * 60)
    print("전산업생산 리포트")
    print("=" * 60)

    R = build()
    print(f"[데이터] {R['prod'].index.min():%Y-%m} ~ {R['prod'].index.max():%Y-%m}"
          f"  ({len(R['prod'])}개월)")
    print(f"[데이터] 최신 실적 {pd.Timestamp(R['last_actual']):%Y-%m}")

    log = update_projection_log(R)
    bt = backtest()

    s = backtest_summary(bt)
    if len(s):
        a = s.iloc[0]
        print(f"[검증] 사전검증 {int(a['표본'])}개월: 적중률 {a['적중률']:.1%}, "
              f"평균절대오차 {a['평균절대오차']:.2f}%p, 편향 {a['편향']:+.2f}%p")

    path = write_excel(R, log, bt)
    print(f"[완료] {path}")
    print("=" * 60)


if __name__ == "__main__":
    main()
