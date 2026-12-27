#!/usr/bin/env python3
"""
이동평균선(SMA) 데이터 생성 — ma.json

ma.html 이 실시간 가격으로 이동평균선을 다시 계산할 수 있도록,
"확정된 봉" 기준의 재료만 저장한다.

- Yahoo Finance 차트 API 에서 BTC-USD 의 일봉(1d)·주봉(1wk) 10년치를 받아온다.
  (BTC 주봉은 580·600주선 계산을 위해 12년치를 받는다)
  (period1/period2 를 직접 지정하지 않으면 Yahoo 가 장기 구간에서 월봉으로 낮춰 버리므로 반드시 지정한다)
- 일봉선·MSTR 이평선은 화면에서 쓰지 않는다 (2026-12-07 사용자 요청). 일봉은 마지막 확정 종가와
  기준일만 남기고 SMA 는 저장하지 않으며, MSTR 은 ma.json 에서 뺀다.
- 기간(N)마다 확정 봉 N-1개의 종가 합(prevSum)과, 확정 봉만 쓴 N기간 SMA(closedSma)를 저장한다.
- ma.html: 실시간 SMA = (prevSum + 실시간가) / N , 이격도 = (실시간가 - 실시간SMA) / 실시간SMA * 100
- 진행 중인 봉(오늘 일봉, 이번 주 주봉)은 확정 봉에서 제외한다. 그 자리는 실시간가가 대신한다.
"""

import csv
import io
import json
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import requests

# =========================================================
# CONFIG
# =========================================================

MA_FILE = Path("ma.json")

SYMBOLS = [
    ("BTC-USD", "비트코인 (BTC-USD)"),
]

# BTC 는 주봉선만 쓴다. 일봉선(150일·300일 등)은 2026-12-07 사용자 요청으로 뺐다.
WEEKLY_PERIODS = [50, 100, 120, 150, 200, 300, 333, 350, 365, 380, 400, 425, 433, 450, 463, 480, 500, 524, 607, 618]

# 580·600주선은 BTC-USD 에만 둔다. 600주(약 11.5년)를 채우려면 10년치로는 부족해서
# BTC 주봉만 더 긴 기간(12년 + 여유)을 받는다.
SYMBOL_WEEKLY_PERIODS = {"BTC-USD": [580, 600]}
# 607·618주선(약 11년 8개월 ~ 11년 10개월 · 델타 프라이스 자리)까지 618주를 채울 만큼 받아야 한다.
# BTC-USD 주봉은 2014-09 이전이 없어 12년이면 639주로 충분하다.
SYMBOL_WEEKLY_YEARS = {"BTC-USD": 12}

RANGE_YEARS = 10
# 주봉 창을 10년에 딱 맞추면 확정 주봉이 521주만 남아 524주선을 못 채운다. 석 달치를 더 받아 둔다.
WEEKLY_PAD_DAYS = 90
TIMEOUT = 30
RETRIES = 3

# MVRV Z-Score (Explore21 공개 API, CC BY 4.0) — 실패해도 이평선 갱신은 계속한다.
MVRV_URL = "https://data.explore21.com/v1/metrics/bitcoin-mvrv-z-score"
MVRV_TIMEOUT = 20
MVRV_SLOPE_DAYS = 5
MVRV_DEFAULT_SLOPE = 3.0e-5
# 날짜별 Z-Score 를 ma.json 에 누적 보관한다 (화면에는 최근 30일만 숫자로 표시).
# Explore21 이 전체 일봉 히스토리를 주므로 첫 실행부터 30일치를 채울 수 있다.
MVRV_HISTORY_SHOW = 30
MVRV_HISTORY_KEEP = 90
MVRV_HISTORY_LOWS = [
    {"label": "2015", "z": -0.57},
    {"label": "2018", "z": -0.47},
    {"label": "2022", "z": -0.34},
]

# 공포·탐욕 지수 (무료 공개 API) — 한쪽이 실패해도 다른 쪽·이평선 갱신은 계속한다.
CMC_FNG_URL = "https://api.coinmarketcap.com/data-api/v3/fear-greed/chart"
ALT_FNG_URL = "https://api.alternative.me/fng/?limit=2"
FNG_TIMEOUT = 20
FNG_LABELS = {
    "extreme fear": "극단적 공포",
    "fear": "공포",
    "neutral": "중립",
    "greed": "탐욕",
    "extreme greed": "극단적 탐욕",
}

# BTC 변동성 지수 (Deribit DVOL, 1D) — 무료·키 불필요, 표시 전용 참고. 실패해도 이평선 갱신은 계속한다.
#   DVOL = Deribit BTC 옵션 내재변동성 지수(연환산 %). 2021-03-24 부터 전체 이력을 받아
#   5단계 구간(매우 낮음 <40 / 낮음 40~45 / 보통 45~65 / 높음 65~80 / 극단 ≥80)과
#   최근 1년·전체 기간 백분위를 계산한다. 45·65·80 경계는 DVOL 백테스트 구간과 같다.
DVOL_URL = "https://www.deribit.com/api/v2/public/get_volatility_index_data"
DVOL_TIMEOUT = 30
DVOL_START = "2021-01-01"   # DVOL 데이터 시작(2021-03-24) 전부터 요청해 전체 이력을 받는다
DVOL_PAGE_LIMIT = 10        # 1회 최대 1000개 → continuation 으로 과거를 이어 받는다 (약 3회)
DVOL_YEAR_DAYS = 365
DVOL_ZONES = [
    {"level": 1, "key": "veryLow", "label": "매우 낮음", "min": None, "max": 40, "range": "<40"},
    {"level": 2, "key": "low", "label": "낮음", "min": 40, "max": 45, "range": "40~45"},
    {"level": 3, "key": "normal", "label": "보통", "min": 45, "max": 65, "range": "45~65"},
    {"level": 4, "key": "high", "label": "높음", "min": 65, "max": 80, "range": "65~80"},
    {"level": 5, "key": "extreme", "label": "극단", "min": 80, "max": None, "range": "≥80"},
]

# 델타 프라이스 (Delta Price, BGeometrics 변형) — 실패해도 이평선 갱신은 계속한다.
#   Delta Price = Realized Price − AVG(Realized Price)
#   AVG(Realized Price) = 2010-07-18 부터 그날까지 일별 실현가격의 단순 누적 평균
#   (2026-12-12 사용자 지시로 기존 원형 산식 'Delta Cap ÷ 유통량'에서 교체)
# 실현가격·누적 평균은 Explore21 무료 API(CC BY 4.0)의 일별 realized_price_usd 한 계열만 쓴다.
# 값과 평균을 같은 계열에서 뽑아야 화면에서 '실현가격 − 누적평균 = 델타 프라이스'가 정확히 맞는다.
# 유통량은 Blockchain.com 공개 API.
DELTA_HISTORY_URL = "https://data.explore21.com/v1/metrics/bitcoin-realized-price"
DELTA_SUPPLY_URL = "https://api.blockchain.info/q/totalbc"
DELTA_TIMEOUT = 60
# 누적 평균 시작일. Explore21 실현가격은 2011-08-18 부터 있으므로 그 앞 396일은 0 으로 더해진다.
# (실현가격이 0 에 가깝던 시기라 값 영향이 거의 없다. 델타 프라이스 #1 의 평균 시가총액 기준일과 같다)
DELTA_START_DATE = "2010-07-18"
# 전체 히스토리를 못 받았을 때 굴릴 기준점.
# 2026-12-12 전체 재계산값: 실현가격 $50,922.80 · 누적 평균 $12,860.34 → 델타 프라이스 $38,062.46
# (BitBeacon 델타 프라이스 #2 2026-12-12 $38,066 과 $3.54 차이 — 역산 대조 완료)
DELTA_SEED = {
    "date": "2026-12-12",
    "avgRealizedPrice": 12860.34,
    "days": 5992,
}

# BTC 펀딩비·레버리지 (표시 전용 참고 · 점수 미반영) — 실패해도 이평선 갱신은 계속한다.
#   - 펀딩비 : OKX 8h 확정 이력(최근 ~96일) + 현재(미정산) 예상 → 실패 시 Deribit → Hyperliquid
#   - OI·L/S : Binance 공개 아카이브 S3 일별 metrics zip(D-1 시도 → 미게시면 D-2) → 실패 시 OKX Rubik → Hyperliquid
#              (Binance REST API·Bybit API 는 미국 IP(GitHub Actions)에서 451/403 으로 막혀 쓰지 않는다)
#   - 구간 경계 : 2020~ Binance 8h 펀딩 '일 합계(24h = 8h×3)' 분포의 정적 분위수. 역방향이다 —
#     펀딩이 높을수록 롱 과열(1), 낮거나 음수일수록 항복/바닥 체크(5).
FUNDING_OKX_HISTORY_URL = "https://www.okx.com/api/v5/public/funding-rate-history"
FUNDING_OKX_CURRENT_URL = "https://www.okx.com/api/v5/public/funding-rate"
FUNDING_OKX_INST = "BTC-USDT-SWAP"
FUNDING_DERIBIT_URL = "https://www.deribit.com/api/v2/public/get_funding_rate_history"
FUNDING_DERIBIT_INSTRUMENT = "BTC-PERPETUAL"
FUNDING_HYPERLIQUID_URL = "https://api.hyperliquid.xyz/info"
FUNDING_BINANCE_METRICS_URL = (
    "https://data.binance.vision/data/futures/um/daily/metrics/BTCUSDT/BTCUSDT-metrics-{date}.zip"
)
FUNDING_OKX_OI_URL = "https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-history"
FUNDING_OKX_LSR_URL = "https://www.okx.com/api/v5/rubik/stat/contracts/long-short-account-ratio"
FUNDING_TIMEOUT = 25
FUNDING_PCTILE_DAYS = 90       # 90일 백분위 = 최근 90일(8h 정산 270개)의 24h 합 분포에서 현재값 이하 비율
FUNDING_CHG7_EVENTS = 21       # 7일 = 8h 정산 21회 합
FUNDING_OI_HISTORY_KEEP = 60   # 7일 OI 변화 계산용 OI 이력 보관 일수
FUNDING_ZONES = [
    {"level": 1, "key": "extremeLong", "label": "극단 롱과열", "min": 0.134, "max": None, "range": "≥+0.134"},
    {"level": 2, "key": "long", "label": "롱과열", "min": 0.030, "max": 0.134, "range": "+0.030~"},
    {"level": 3, "key": "neutral", "label": "중립", "min": 0.008, "max": 0.030, "range": "+0.008~"},
    {"level": 4, "key": "short", "label": "숏 우위", "min": -0.010, "max": 0.008, "range": "−0.010~"},
    {"level": 5, "key": "capitulation", "label": "항복/바닥", "min": None, "max": -0.010, "range": "<−0.010"},
]
FUNDING_ZONE_SCALE = (
    "극단 롱과열 ≥+0.134 / 롱과열 +0.030~0.134 / 중립 +0.008~0.030 / "
    "숏 우위 −0.010~+0.008 / 항복·바닥 <−0.010 (%/일)"
)
FUNDING_BAND_NOTE = (
    "구간 경계 = 2020~ Binance 8h 펀딩 일 합계 분포 정적 분위수 "
    "(p5 −0.010 / p25 +0.008 / p50 +0.022 / p75 +0.030 / p95 +0.134 %/일)"
)
# OI 7일 변화 계산용 씨앗 (Binance S3 metrics 의 일별 마지막 OI USD, 2026-11-26~2026-12-26).
# 워크플로가 처음 도는 날 7일 전 OI 가 없어 변화율을 못 내므로 최근 31일치를 넣어 둔다.
FUNDING_OI_SEED = {
    "2026-11-26": 5855249359,
    "2026-11-27": 5892063508,
    "2026-11-28": 5895366278,
    "2026-11-29": 5858480603,
    "2026-11-30": 6369691630,
    "2026-12-01": 6107853424,
    "2026-12-02": 6232511434,
    "2026-12-03": 6222077160,
    "2026-12-04": 5528066568,
    "2026-12-05": 5296489712,
    "2026-12-06": 4940337087,
    "2026-12-07": 5122200051,
    "2026-12-08": 5178243979,
    "2026-12-09": 5182933064,
    "2026-12-10": 5280916192,
    "2026-12-11": 5060185094,
    "2026-12-12": 5065338496,
    "2026-12-13": 5051048756,
    "2026-12-14": 4929293209,
    "2026-12-15": 4864108696,
    "2026-12-16": 4836978603,
    "2026-12-17": 4997988822,
    "2026-12-18": 5000995200,
    "2026-12-19": 5403664846,
    "2026-12-20": 5151155674,
    "2026-12-21": 5254969386,
    "2026-12-22": 5555124834,
    "2026-12-23": 5434732649,
    "2026-12-24": 5451313580,
    "2026-12-25": 5626495093,
    "2026-12-26": 5741553346,
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/plain,*/*",
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)


# =========================================================
# YAHOO CHART
# =========================================================

def fetch_bars(symbol, interval, pad_days=0, years=RANGE_YEARS):
    """Yahoo 차트 API 에서 봉 목록을 받아온다. [{ts, date, close}, ...] (오래된 순)"""
    now = int(time.time())
    period1 = now - int(years * 365.25 * 86400) - pad_days * 86400
    last_error = None

    for attempt in range(RETRIES):
        for host in ("query1", "query2"):
            url = (
                f"https://{host}.finance.yahoo.com/v8/finance/chart/{quote(symbol)}"
                f"?period1={period1}&period2={now}&interval={interval}"
                "&events=history&includeAdjustedClose=true"
            )
            try:
                res = SESSION.get(url, timeout=TIMEOUT)
                res.raise_for_status()
                payload = res.json()

                chart = payload.get("chart") or {}
                result = chart.get("result") or []
                if not result:
                    raise RuntimeError(f"empty chart result: {chart.get('error')}")

                node = result[0]
                timestamps = node.get("timestamp") or []
                quote_node = ((node.get("indicators") or {}).get("quote") or [{}])[0]
                closes = quote_node.get("close") or []
                adj = ((node.get("indicators") or {}).get("adjclose") or [{}])[0].get("adjclose") or []

                bars = []
                for index, (stamp, close) in enumerate(zip(timestamps, closes)):
                    value = close
                    if value is None and index < len(adj):
                        value = adj[index]
                    if value is None:
                        continue
                    try:
                        value = float(value)
                    except (TypeError, ValueError):
                        continue
                    if value <= 0:
                        continue
                    bars.append({
                        "ts": int(stamp),
                        "date": datetime.fromtimestamp(stamp, timezone.utc).date(),
                        "close": value,
                    })

                if len(bars) < 400:
                    raise RuntimeError(f"too few bars: {len(bars)}")

                return bars

            except Exception as error:  # noqa: BLE001 - 어떤 실패든 다음 경로로 넘어간다
                last_error = error
                print(f"  WARNING: {symbol} {interval} {host} 실패: {error}")
                time.sleep(1.0)

    raise RuntimeError(f"{symbol} {interval} 데이터를 받지 못했습니다: {last_error}")


def to_weekly(bars):
    """일봉을 ISO 주 단위로 묶어 주봉을 만든다.

    Yahoo 의 1wk 응답은 같은 주를 두 번(월요일 시작 봉 + 그 주 마지막 봉) 주는 경우가 있어
    주 단위로 중복을 제거하고, 그 주의 가장 마지막 봉 종가를 주봉 종가로 쓴다.
    """
    buckets = {}
    order = []

    for bar in bars:
        year, week, _ = bar["date"].isocalendar()
        key = (year, week)
        if key not in buckets:
            order.append(key)
        buckets[key] = bar

    return [buckets[key] for key in order]


def drop_current_week(bars):
    """진행 중인 이번 주 봉을 확정 봉에서 제외한다."""
    today = datetime.now(timezone.utc).date()
    current = today.isocalendar()[:2]
    return [bar for bar in bars if bar["date"].isocalendar()[:2] != current]


def build_periods(closed_bars, periods):
    """확정 봉 기준 기간별 SMA·이전 (N-1)봉 종가 합을 만든다."""
    result = {}
    count = len(closed_bars)

    for period in periods:
        if count < period:
            result[str(period)] = {
                "available": False,
                "need": period,
                "have": count,
            }
            continue

        window = closed_bars[-period:]
        previous = closed_bars[-(period - 1):] if period > 1 else []
        closed_sma = sum(bar["close"] for bar in window) / period
        prev_sum = sum(bar["close"] for bar in previous)

        result[str(period)] = {
            "available": True,
            # 확정 봉만으로 계산한 값 (마지막 확정 봉까지의 SMA)
            "closedSma": round(closed_sma, 4),
            # 실시간 SMA 계산용: 확정 봉 N-1개 종가 합
            "prevSum": round(prev_sum, 6),
            "from": window[0]["date"].isoformat(),
            "to": window[-1]["date"].isoformat(),
        }

    return result


def build_symbol(symbol, name):
    daily_raw = fetch_bars(symbol, "1d")
    weekly_raw = fetch_bars(
        symbol, "1wk", WEEKLY_PAD_DAYS,
        SYMBOL_WEEKLY_YEARS.get(symbol, RANGE_YEARS),
    )
    weekly_periods = WEEKLY_PERIODS + SYMBOL_WEEKLY_PERIODS.get(symbol, [])

    # 일봉: 진행 중인 오늘 봉은 확정 봉에서 제외
    today = datetime.now(timezone.utc).date()
    closed_daily = [bar for bar in daily_raw if bar["date"] < today]

    # 주봉: Yahoo 1wk 응답을 주 단위로 정리한 뒤 이번 주 봉은 제외
    closed_weekly = drop_current_week(to_weekly(weekly_raw))

    if not closed_daily or not closed_weekly:
        raise RuntimeError(f"{symbol}: 확정 봉이 없습니다")

    last_daily = closed_daily[-1]
    last_weekly = closed_weekly[-1]

    return {
        "name": name,
        "currency": "USD",
        # 마지막 확정 봉 (실시간 시세를 못 받았을 때의 대체 현재가)
        "lastPrice": round(last_daily["close"], 4),
        "lastDailyDate": last_daily["date"].isoformat(),
        "lastWeeklyDate": last_weekly["date"].isoformat(),
        "dailyBars": len(closed_daily),
        "weeklyBars": len(closed_weekly),
        # 일봉선은 화면에서 쓰지 않는다 — 일봉은 마지막 확정 종가·기준일만 남긴다.
        "weekly": build_periods(closed_weekly, weekly_periods),
    }


# =========================================================
# MVRV Z-SCORE
# =========================================================

def estimate_mvrv_slope(rows, days=MVRV_SLOPE_DAYS):
    """최근 days일의 (BTC 종가, Z-Score)로 dZ/dBTC 기울기를 단순 선형회귀로 구한다.

    브라우저가 실시간 BTC 가격만큼 Z-Score 를 밀어 볼 때 쓰는 값이라,
    가격이 오르면 Z 도 오르는 정상 방향의 기울기만 인정한다.
    """
    points = []
    for row in rows[-days:]:
        try:
            price = float(row.get("btc_close_usd"))
            z_score = float(row.get("mvrv_z_score"))
        except (TypeError, ValueError):
            continue
        if price > 0:
            points.append((price, z_score))

    if len(points) < 2:
        return None

    count = len(points)
    mean_x = sum(point[0] for point in points) / count
    mean_y = sum(point[1] for point in points) / count
    var_x = sum((point[0] - mean_x) ** 2 for point in points)
    if var_x <= 0:
        return None

    cov = sum((point[0] - mean_x) * (point[1] - mean_y) for point in points)
    slope = cov / var_x
    if not slope > 0:
        return None
    return slope


def previous_mvrv():
    """기존 ma.json 의 mvrvZ 를 읽어 둔다 (API 장애 시 마지막 정상값 유지용)."""
    try:
        data = json.loads(MA_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("mvrvZ")
    return value if isinstance(value, dict) and value.get("zScore") is not None else None


def previous_mvrv_history():
    """기존 ma.json 에 쌓아 둔 날짜별 Z-Score 기록을 읽는다 (API 가 빠뜨린 날 보존용)."""
    try:
        data = json.loads(MA_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    value = data.get("mvrvZ")
    history = value.get("history") if isinstance(value, dict) else None
    return history if isinstance(history, list) else []


def build_mvrv_history(rows):
    """API 일별 행과 기존 ma.json 기록을 날짜로 합쳐 최근 MVRV_HISTORY_KEEP일을 남긴다.

    같은 날짜는 이번 API 값이 이긴다. API 가 하루를 비워도 기존 기록이 남아
    날짜별 변동이 끊기지 않는다.
    """
    by_date = {}

    for item in previous_mvrv_history():
        if not isinstance(item, dict):
            continue
        try:
            date = str(item.get("date") or "")
            z_score = float(item.get("z"))
        except (TypeError, ValueError):
            continue
        if date:
            by_date[date] = round(z_score, 4)

    for row in rows:
        try:
            date = str(row.get("date") or "")
            z_score = float(row.get("mvrv_z_score"))
        except (TypeError, ValueError):
            continue
        if date:
            by_date[date] = round(z_score, 4)

    ordered = [{"date": date, "z": by_date[date]} for date in sorted(by_date)]
    return ordered[-MVRV_HISTORY_KEEP:]


def build_mvrv():
    """Explore21 MVRV Z-Score 로 mvrvZ 객체를 만든다. 실패하면 None."""
    last_error = None

    for attempt in range(1, RETRIES + 1):
        try:
            res = SESSION.get(MVRV_URL, timeout=MVRV_TIMEOUT)
            res.raise_for_status()
            payload = res.json()

            rows = [
                row for row in (payload.get("data") or [])
                if row.get("mvrv_z_score") is not None and row.get("btc_close_usd")
            ]
            if len(rows) < 2:
                raise RuntimeError("MVRV Z-Score 행이 부족합니다")

            rows.sort(key=lambda row: str(row.get("date")))
            latest = rows[-1]
            z_score = float(latest["mvrv_z_score"])
            btc_close = float(latest["btc_close_usd"])

            slope = estimate_mvrv_slope(rows)
            used_default = slope is None
            if used_default:
                slope = MVRV_DEFAULT_SLOPE

            history = build_mvrv_history(rows)

            return {
                "date": str(latest["date"]),
                "zScore": round(z_score, 4),
                "btcClose": round(btc_close, 2),
                # 날짜별 Z-Score (오래된 순, 최근 90일 보관 — 화면에는 최근 30일)
                "history": history,
                "historyShowDays": MVRV_HISTORY_SHOW,
                # 실시간 BTC 가격 1달러당 Z-Score 변화량 (dZ/dBTC)
                "slope": float(f"{slope:.6g}"),
                "slopeBasis": "기본값" if used_default else f"최근 {MVRV_SLOPE_DAYS}일 회귀",
                # Z = 0 이 되는 가격 = 추정 평균 매수단가(실현가격)
                "realizedPrice": round(btc_close - z_score / slope, 2),
                "historyLows": MVRV_HISTORY_LOWS,
                "source": "Explore21 (CC BY 4.0)",
            }
        except Exception as error:  # noqa: BLE001 - 어떤 실패든 이평선 갱신은 계속한다
            last_error = error
            print(f"  WARNING: MVRV Z-Score 실패 ({attempt}/{RETRIES}): {error}")
            time.sleep(1.0 + attempt)

    print(f"  WARNING: MVRV Z-Score 를 받지 못했습니다: {last_error}")
    return None


# =========================================================
# FEAR & GREED INDEX
# =========================================================

def fng_label(raw):
    """영문 등급을 한국어로 바꾼다 (모르는 문구는 그대로)."""
    key = str(raw or "").strip().lower()
    return FNG_LABELS.get(key, str(raw or "—"))


def fng_item(score, raw_name, stamp):
    """(점수, 영문 등급, 유닉스 시각) → 카드용 항목."""
    try:
        value = int(round(float(score)))
        timestamp = int(stamp)
    except (TypeError, ValueError):
        return None
    return {
        "score": value,
        "label": fng_label(raw_name),
        "raw": raw_name,
        "date": datetime.fromtimestamp(timestamp, timezone.utc).date().isoformat(),
    }


def fetch_fng_cmc():
    """CoinMarketCap 공포·탐욕 지수 (무료 공개 API). 최신값·전일·주전·월전·7일 흐름."""
    now = int(time.time())
    params = {
        "start": now - 7 * 86400,
        "end": now + 86400,
    }
    res = SESSION.get(CMC_FNG_URL, params=params, timeout=FNG_TIMEOUT)
    res.raise_for_status()
    payload = res.json()

    data = payload.get("data") or {}
    rows = data.get("dataList") or []
    if not rows:
        raise RuntimeError("CMC dataList 가 비었습니다")
    rows = sorted(rows, key=lambda row: int(row.get("timestamp") or 0))

    latest_row = rows[-1]
    latest = fng_item(latest_row.get("score"), latest_row.get("name"), latest_row.get("timestamp"))
    if latest is None:
        raise RuntimeError("CMC 최신값이 없습니다")

    history = data.get("historicalValues") or {}

    def history_item(key):
        node = history.get(key) or {}
        return fng_item(node.get("score"), node.get("name"), node.get("timestamp"))

    previous = history_item("yesterday")
    last7 = []
    for row in rows[-7:]:
        item = fng_item(row.get("score"), row.get("name"), row.get("timestamp"))
        if item:
            last7.append({"date": item["date"], "score": item["score"]})

    result = dict(latest)
    result.update({
        "prev": previous,
        "weekAgo": history_item("lastWeek"),
        "monthAgo": history_item("lastMonth"),
        "yearlyHigh": history_item("yearlyHigh"),
        "yearlyLow": history_item("yearlyLow"),
        "last7": last7,
        "source": "CoinMarketCap",
    })
    if previous and previous.get("score") is not None:
        result["change"] = latest["score"] - previous["score"]
    return result


def fetch_fng_alternative():
    """Alternative.me 공포·탐욕 지수 (무료 공개 API) — 최신값과 전일값."""
    res = SESSION.get(ALT_FNG_URL, timeout=FNG_TIMEOUT)
    res.raise_for_status()
    payload = res.json()

    rows = (payload.get("data") or [])[:2]
    items = []
    for row in rows:
        item = fng_item(row.get("value"), row.get("value_classification"), row.get("timestamp"))
        if item:
            items.append(item)
    if not items:
        raise RuntimeError("Alternative.me 값이 없습니다")

    latest = items[0]
    previous = items[1] if len(items) > 1 else None

    result = dict(latest)
    result.update({"prev": previous, "source": "Alternative.me"})
    if previous and previous.get("score") is not None:
        result["change"] = latest["score"] - previous["score"]
    return result


def previous_fear_greed():
    """기존 ma.json 의 fearGreed 를 읽어 둔다 (API 장애 시 마지막 정상값 유지용)."""
    try:
        data = json.loads(MA_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("fearGreed")
    return value if isinstance(value, dict) else None


def build_fear_greed():
    """두 소스의 공포·탐욕 지수를 모아 fearGreed 객체를 만든다. 한쪽만 실패하면 그쪽만 기존값 유지."""
    previous = previous_fear_greed() or {}
    result = {
        "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "scale": "0 극단적 공포 ~ 100 극단적 탐욕",
        "source": "CoinMarketCap · Alternative.me",
    }

    for key, fetcher in (("cmc", fetch_fng_cmc), ("alternative", fetch_fng_alternative)):
        value = None
        for attempt in range(1, RETRIES + 1):
            try:
                value = fetcher()
                break
            except Exception as error:  # noqa: BLE001 - 한 소스 실패가 전체를 막지 않는다
                print(f"  WARNING: 공포·탐욕({key}) 실패 ({attempt}/{RETRIES}): {error}")
                time.sleep(1.0 + attempt)

        if value is None:
            value = previous.get(key)
            if value:
                value = dict(value, carriedOver=True)
                print(f"  기존 ma.json 의 공포·탐욕({key}) 값을 유지합니다.")

        if value:
            result[key] = value

    if not result.get("cmc") and not result.get("alternative"):
        return None
    return result


# =========================================================
# 델타 프라이스 (Realized Price − 누적 평균)
# =========================================================

def previous_delta_price():
    """기존 ma.json 의 deltaPrice 를 읽어 둔다 (누적 평균 이어받기·API 장애 시 유지용)."""
    try:
        data = json.loads(MA_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("deltaPrice")
    return value if isinstance(value, dict) and value.get("deltaPrice") is not None else None


def fetch_delta_history():
    """Explore21 의 일별 실현가격 전체 히스토리 (2011-08-18 ~). [{date, realizedPrice}, ...]"""
    res = SESSION.get(DELTA_HISTORY_URL, timeout=DELTA_TIMEOUT)
    res.raise_for_status()

    rows = []
    for row in (res.json().get("data") or []):
        try:
            date = str(row.get("date") or "")
            value = float(row.get("realized_price_usd"))
        except (TypeError, ValueError):
            continue
        if date and value > 0:
            rows.append({"date": date, "realizedPrice": value})

    if not rows:
        raise RuntimeError("Explore21 실현가격 행이 없습니다")
    rows.sort(key=lambda row: row["date"])
    return rows


def delta_cumulative_average(rows, previous):
    """2010-07-18 부터의 일별 실현가격 누적 평균과 일수를 구한다.

    전체 히스토리를 받았으면 처음부터 다시 계산한다(날마다 다시 돌아도 값이 흔들리지 않는다).
    일부만 받았으면 기존 ma.json(또는 시드)의 누적 평균에서 빠진 날만큼만 굴린다.
    """
    latest_date = rows[-1]["date"]
    complete = len(rows) >= 3000 and rows[0]["date"] <= "2012-01-01"

    if complete:
        try:
            start = datetime.fromisoformat(DELTA_START_DATE).date()
            end = datetime.fromisoformat(latest_date).date()
            days = (end - start).days + 1
        except ValueError:
            days = 0
        if days >= len(rows):
            return sum(row["realizedPrice"] for row in rows) / days, days

    # 부분 히스토리: 기준점에서 받은 날들만큼 하루씩 굴린다.
    base = previous or {}
    if not (base.get("avgRealizedPrice") and base.get("days") and base.get("date")):
        base = DELTA_SEED
    avg = float(base["avgRealizedPrice"])
    days = int(base["days"])
    base_date = str(base["date"])

    for row in rows:
        if row["date"] > base_date:
            avg = (avg * days + row["realizedPrice"]) / (days + 1)
            days += 1

    return avg, days


def fetch_circulating_supply():
    """Blockchain.com 의 유통량(사토시) → BTC. CoinGlass 표기와 같은 소수점까지 나온다."""
    res = SESSION.get(DELTA_SUPPLY_URL, timeout=DELTA_TIMEOUT)
    res.raise_for_status()
    supply = float(str(res.text).strip()) / 1e8
    if not supply > 0:
        raise RuntimeError("유통량이 0 입니다")
    return supply


def build_delta_price():
    """실현가격 − 누적 평균 실현가격으로 Delta Price 를 만든다. 실패하면 None."""
    previous = previous_delta_price()

    rows = None
    last_error = None
    for attempt in range(1, RETRIES + 1):
        try:
            rows = fetch_delta_history()
            break
        except Exception as error:  # noqa: BLE001 - 어떤 실패든 이평선 갱신은 계속한다
            last_error = error
            print(f"  WARNING: 델타 프라이스 Explore21 실패 ({attempt}/{RETRIES}): {error}")
            time.sleep(1.0 + attempt)
    if rows is None:
        print(f"  WARNING: 델타 프라이스 내역을 받지 못했습니다: {last_error}")
        return None

    latest = rows[-1]
    realized_price = latest["realizedPrice"]
    avg_realized_price, days = delta_cumulative_average(rows, previous)
    delta_price = realized_price - avg_realized_price

    supply = None
    try:
        supply = fetch_circulating_supply()
    except Exception as error:  # noqa: BLE001 - 유통량 실패 시 기존 값을 쓴다
        print(f"  WARNING: 델타 프라이스 유통량 실패: {error}")
    if supply is None:
        supply = float(previous.get("supply")) if previous and previous.get("supply") else None
    if supply is None:
        print("  WARNING: 델타 프라이스 유통량을 알 수 없습니다.")
        return None

    return {
        "date": latest["date"],
        # Delta Price = 실현가격 − 누적 평균 실현가격 (음수면 누적 평균 아래)
        "deltaPrice": round(delta_price, 2),
        # Realized Price = 온체인 평균 매수단가 (Explore21 일별 실현가격)
        "realizedPrice": round(realized_price, 2),
        # AVG(Realized Price) = 누적 평균 (2010-07-18 부터 하루도 빠짐없이 나눈 단순 평균)
        "avgRealizedPrice": round(avg_realized_price, 2),
        # 실현시총액 ≈ 실현가격 × 유통량 (실현가격 카드의 '실현시총액 ÷ 유통량' 표기와 맞춘다)
        "realizedCap": round(realized_price * supply, 2),
        "deltaCap": round(delta_price * supply, 2),
        "supply": round(supply, 2),
        "days": days,
        "avgFrom": DELTA_START_DATE,
        "definition": (
            "Delta Price = Realized Price − AVG(Realized Price) · "
            "AVG = 2010-07-18 이후 일별 실현가격 누적 평균 (BGeometrics 변형)"
        ),
        "realizedDefinition": "Realized Price = 실현시총액 ÷ 유통량 (온체인 평균 매수단가)",
        "source": "실현가격 Explore21 (CC BY 4.0) · 유통량 Blockchain.com",
    }


# =========================================================
# BTC 변동성 지수 (Deribit DVOL)
# =========================================================

def previous_dvol():
    """기존 ma.json 의 dvol 을 읽어 둔다 (API 장애 시 마지막 정상값 유지용)."""
    try:
        data = json.loads(MA_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("dvol")
    return value if isinstance(value, dict) and value.get("close") is not None else None


def fetch_dvol_history():
    """Deribit DVOL 일별 종가 전체 이력. [{date, close}, ...] (오래된 순)."""
    start_ms = int(datetime.fromisoformat(DVOL_START).replace(tzinfo=timezone.utc).timestamp() * 1000)
    end_ms = int(time.time() * 1000)
    by_date = {}

    for _ in range(DVOL_PAGE_LIMIT):
        res = SESSION.get(
            DVOL_URL,
            params={
                "currency": "BTC",
                "resolution": "1D",
                "start_timestamp": start_ms,
                "end_timestamp": end_ms,
            },
            timeout=DVOL_TIMEOUT,
        )
        res.raise_for_status()
        payload = res.json()
        if payload.get("error"):
            raise RuntimeError(f"Deribit error: {payload.get('error')}")

        result = payload.get("result") or {}
        rows = result.get("data") or []
        for row in rows:
            try:
                stamp = int(row[0])
                close = float(row[4])
            except (TypeError, ValueError, IndexError):
                continue
            if close <= 0:
                continue
            day = datetime.fromtimestamp(stamp / 1000, timezone.utc).date().isoformat()
            by_date[day] = close

        continuation = result.get("continuation")
        if not rows or not continuation:
            break
        # Deribit 의 continuation 은 다음(과거) 페이지의 end_timestamp 로 그대로 넘긴다.
        # (1을 빼면 경계날 하루가 빠진다)
        end_ms = int(continuation)
        if end_ms <= start_ms:
            break
        time.sleep(0.3)

    if len(by_date) < 30:
        raise RuntimeError(f"DVOL 행이 너무 적습니다: {len(by_date)}")
    return [{"date": day, "close": by_date[day]} for day in sorted(by_date)]


def dvol_zone(value):
    """DVOL 값을 5단계 구간(매우 낮음 <40 / 낮음 40~45 / 보통 45~65 / 높음 65~80 / 극단 ≥80)에 맞춘다."""
    for zone in DVOL_ZONES:
        low, high = zone["min"], zone["max"]
        if (low is None or value >= low) and (high is None or value < high):
            return zone
    return DVOL_ZONES[-1]


def dvol_percentile(values, current):
    """현재값 이하인 날의 비율(%)."""
    if not values:
        return None
    return sum(1 for v in values if v <= current) / len(values) * 100


def build_dvol():
    """Deribit DVOL 로 dvol 객체를 만든다. 실패하면 None."""
    rows = None
    last_error = None
    for attempt in range(1, RETRIES + 1):
        try:
            rows = fetch_dvol_history()
            break
        except Exception as error:  # noqa: BLE001 - 어떤 실패든 이평선 갱신은 계속한다
            last_error = error
            print(f"  WARNING: DVOL 실패 ({attempt}/{RETRIES}): {error}")
            time.sleep(1.0 + attempt)
    if not rows:
        print(f"  WARNING: DVOL 을 받지 못했습니다: {last_error}")
        return None

    latest = rows[-1]
    latest_date = latest["date"]
    close = latest["close"]
    closes = [row["close"] for row in rows]

    # 7일 전: 기준일보다 7일 이상 앞선 날 중 가장 가까운 날(그 날짜의 종가)
    anchor = (datetime.fromisoformat(latest_date) - timedelta(days=7)).date().isoformat()
    ref = None
    for row in rows:
        if row["date"] <= anchor:
            ref = row
        else:
            break
    chg7 = None
    if ref and ref["close"] > 0:
        chg7 = (close / ref["close"] - 1.0) * 100.0

    zone = dvol_zone(close)
    year_values = closes[-DVOL_YEAR_DAYS:]
    prev = rows[-2] if len(rows) > 1 else None

    return {
        "date": latest_date,
        "close": round(close, 1),
        "chg7Pct": round(chg7, 1) if chg7 is not None else None,
        "chg7From": ({"date": ref["date"], "close": round(ref["close"], 1)} if ref else None),
        "pctile1y": round(dvol_percentile(year_values, close), 1),
        "pctileAll": round(dvol_percentile(closes, close), 1),
        "zone": zone["label"],
        "zoneLevel": zone["level"],
        "zoneKey": zone["key"],
        "zoneRange": zone["range"],
        "zoneScale": "매우 낮음 <40 / 낮음 40~45 / 보통 45~65 / 높음 65~80 / 극단 ≥80",
        "prevDate": prev["date"] if prev else None,
        "prevClose": round(prev["close"], 1) if prev else None,
        "historyDays": len(rows),
        "historyFrom": rows[0]["date"],
        "yearHigh": round(max(year_values), 1),
        "yearLow": round(min(year_values), 1),
        "source": "Deribit BTC Volatility Index (DVOL, 1D)",
        "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


# =========================================================
# BTC 펀딩비 · 레버리지 (표시 전용 참고 · 점수 미반영)
# =========================================================

def previous_funding():
    """기존 ma.json 의 funding 을 읽어 둔다 (API 장애 시 마지막 정상값 유지용)."""
    try:
        data = json.loads(MA_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("funding")
    return value if isinstance(value, dict) and value.get("dailyPct") is not None else None


def funding_zone(daily_pct):
    """일 합계 펀딩(%/일)을 역방향 5단계 구간에 맞춘다 (1 극단 롱과열 ~ 5 항복/바닥)."""
    for zone in FUNDING_ZONES:
        low, high = zone["min"], zone["max"]
        if (low is None or daily_pct >= low) and (high is None or daily_pct < high):
            return zone
    return FUNDING_ZONES[-1]


def funding_percentile(values, current):
    """분포에서 current 이하 값의 비율(%)"""
    if not values:
        return None
    return sum(1 for value in values if value <= current) / len(values) * 100.0


def fetch_funding_okx():
    """OKX BTC-USDT-SWAP 8h 확정 펀딩(최근 ~96일) + 현재(미정산) 예상.

    정산 이벤트 [{ts(ms), rate(8h 소수)}] 오래된 순과 현재 예상(rate·fundingTime)을 돌려준다.
    """
    res = SESSION.get(
        FUNDING_OKX_HISTORY_URL,
        params={"instId": FUNDING_OKX_INST, "limit": 400},
        timeout=FUNDING_TIMEOUT,
    )
    res.raise_for_status()
    payload = res.json()
    if str(payload.get("code")) != "0":
        raise RuntimeError(f"OKX error: {payload.get('msg') or payload.get('code')}")

    events = []
    for item in payload.get("data") or []:
        try:
            stamp = int(item["fundingTime"])
            rate = float(item.get("realizedRate") or item.get("fundingRate"))
        except (KeyError, TypeError, ValueError):
            continue
        events.append({"ts": stamp, "rate": rate})
    if len(events) < 30:
        raise RuntimeError(f"OKX 펀딩 이력이 너무 적습니다: {len(events)}")
    events.sort(key=lambda row: row["ts"])

    current = None
    try:
        cur = SESSION.get(
            FUNDING_OKX_CURRENT_URL,
            params={"instId": FUNDING_OKX_INST},
            timeout=FUNDING_TIMEOUT,
        )
        cur.raise_for_status()
        data = cur.json().get("data") or []
        if data:
            current = {
                "rate": float(data[0].get("fundingRate")),
                "fundingTime": int(data[0].get("fundingTime") or 0),
            }
    except Exception as error:  # noqa: BLE001 - 현재 예상치는 없어도 계산은 된다
        print(f"  WARNING: OKX 현재 펀딩 조회 실패(예상치 생략): {error}")

    return events, current


def fetch_funding_deribit():
    """Deribit BTC-PERPETUAL 8h 펀딩(정산 시각 00·08·16 UTC 의 interest_8h). 최근 ~31일."""
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - 32 * 86400 * 1000
    res = SESSION.get(
        FUNDING_DERIBIT_URL,
        params={
            "instrument_name": FUNDING_DERIBIT_INSTRUMENT,
            "start_timestamp": start_ms,
            "end_timestamp": end_ms,
        },
        timeout=FUNDING_TIMEOUT,
    )
    res.raise_for_status()
    payload = res.json()
    if payload.get("error"):
        raise RuntimeError(f"Deribit error: {payload.get('error')}")

    events = {}
    for row in payload.get("result") or []:
        try:
            stamp = int(row["timestamp"])
            rate = float(row["interest_8h"])
        except (KeyError, TypeError, ValueError):
            continue
        moment = datetime.fromtimestamp(stamp / 1000, timezone.utc)
        if moment.minute != 0 or moment.hour not in (0, 8, 16):
            continue
        events[stamp] = rate
    if len(events) < 30:
        raise RuntimeError(f"Deribit 펀딩 이력이 너무 적습니다: {len(events)}")
    return [{"ts": stamp, "rate": events[stamp]} for stamp in sorted(events)], None


def fetch_funding_hyperliquid():
    """Hyperliquid BTC 시간별 펀딩(최근 ~20일)을 8h 정산(00·08·16 UTC) 단위로 합친다."""
    # fundingHistory 는 startTime 이후를 오래된 순으로 최대 500행까지만 준다(시간별 = 약 20.8일).
    start_ms = int(time.time() * 1000) - 20 * 86400 * 1000
    res = SESSION.post(
        FUNDING_HYPERLIQUID_URL,
        json={"type": "fundingHistory", "coin": "BTC", "startTime": start_ms},
        timeout=FUNDING_TIMEOUT,
    )
    res.raise_for_status()
    data = res.json()
    if not isinstance(data, list):
        raise RuntimeError("Hyperliquid fundingHistory 형식 오류")

    buckets = {}
    for row in data:
        try:
            stamp = int(row["time"])
            rate = float(row["fundingRate"])
        except (KeyError, TypeError, ValueError):
            continue
        moment = datetime.fromtimestamp(stamp / 1000, timezone.utc)
        # 00·08·16 UTC 정산 블록의 끝 시각으로 묶는다 (00:00~07:59 → 08:00 정산)
        end_hour = ((moment.hour // 8) + 1) * 8
        midnight = datetime(moment.year, moment.month, moment.day, tzinfo=timezone.utc)
        end_ts = int((midnight + timedelta(hours=end_hour)).timestamp() * 1000)
        buckets[end_ts] = buckets.get(end_ts, 0.0) + rate

    now_ms = int(time.time() * 1000)
    events = [{"ts": stamp, "rate": rate} for stamp, rate in sorted(buckets.items()) if stamp <= now_ms]
    if len(events) < 30:
        raise RuntimeError(f"Hyperliquid 펀딩 이력이 너무 적습니다: {len(events)}")
    return events, None


def fetch_oi_binance(now_utc):
    """Binance 공개 아카이브 S3 일별 metrics zip (D-1 시도 → 미게시(403/404)면 D-2).

    OI(USD)·계좌 롱/숏 비율(5분 값 일 평균)을 돌려준다. Binance REST API 는 미국 IP 에서 451 이다.
    """
    last_error = None
    for days_back in (1, 2):
        day = (now_utc - timedelta(days=days_back)).date().isoformat()
        url = FUNDING_BINANCE_METRICS_URL.format(date=day)
        try:
            res = SESSION.get(url, timeout=FUNDING_TIMEOUT)
        except Exception as error:  # noqa: BLE001
            last_error = error
            continue
        if res.status_code in (403, 404):
            # 주말·휴장일이거나 아직 게시 전 (D+1 06:35~07:20 UTC 게시)
            last_error = RuntimeError(f"HTTP {res.status_code} ({day})")
            continue
        res.raise_for_status()
        try:
            archive = zipfile.ZipFile(io.BytesIO(res.content))
            names = [name for name in archive.namelist() if name.endswith(".csv")]
            if not names:
                raise RuntimeError("metrics CSV 없음")
            text = archive.read(names[0]).decode("utf-8")
        except Exception as error:  # noqa: BLE001
            last_error = error
            continue

        # 파일 안 행 순서가 시간순이 아니고, 그날의 일별 기준행은 create_time 이 00:00:00 인 행이다.
        # (연구 시드(oiHistory)·README의 일별 OI 분포와 같은 기준을 쓰려고 그 행을 우선한다)
        daily_time = ""
        daily_oi_usd = None
        daily_oi_btc = None
        latest_time = ""
        latest_oi_usd = None
        latest_oi_btc = None
        lsr_values = []
        for row in csv.DictReader(io.StringIO(text)):
            stamp = (row.get("create_time") or "").strip()
            try:
                lsr_value = float(row.get("count_long_short_ratio"))
            except (TypeError, ValueError):
                lsr_value = None
            if lsr_value is not None and lsr_value > 0:
                lsr_values.append(lsr_value)
            try:
                oi_usd = float(row.get("sum_open_interest_value"))
            except (TypeError, ValueError):
                oi_usd = None
            try:
                oi_btc = float(row.get("sum_open_interest"))
            except (TypeError, ValueError):
                oi_btc = None
            if stamp.endswith(" 00:00:00") and oi_usd:
                daily_time, daily_oi_usd, daily_oi_btc = stamp, oi_usd, oi_btc
            if stamp >= latest_time and oi_usd:
                latest_time, latest_oi_usd, latest_oi_btc = stamp, oi_usd, oi_btc
        oi_usd = daily_oi_usd or latest_oi_usd
        oi_btc = daily_oi_btc if daily_oi_usd else latest_oi_btc
        if not oi_usd or not lsr_values:
            last_error = RuntimeError(f"metrics 값 없음 ({day})")
            continue
        return {
            "date": day,
            "oiUsd": oi_usd,
            "oiBtc": oi_btc,
            "lsr": round(sum(lsr_values) / len(lsr_values), 2),
            "lsrBasis": "계좌 롱/숏 비율 (5분 값 일 평균)",
            "source": "Binance 공개 아카이브",
        }
    raise RuntimeError(f"Binance metrics zip 없음: {last_error}")


def fetch_oi_okx():
    """OKX Rubik 일별 OI(USD)·계좌 롱/숏 비율 — Binance 아카이브 폴백."""
    res = SESSION.get(
        FUNDING_OKX_OI_URL,
        params={"instId": FUNDING_OKX_INST, "period": "1D", "limit": 100},
        timeout=FUNDING_TIMEOUT,
    )
    res.raise_for_status()
    payload = res.json()
    if str(payload.get("code")) != "0":
        raise RuntimeError(f"OKX Rubik OI error: {payload.get('msg') or payload.get('code')}")

    history = {}
    for row in payload.get("data") or []:
        try:
            stamp = int(row[0])
            oi_usd = float(row[3])
        except (TypeError, ValueError, IndexError):
            continue
        # OKX 일별 통계의 기준일은 UTC+8 자정(= UTC 16:00)이다
        day = (datetime.fromtimestamp(stamp / 1000, timezone.utc) + timedelta(hours=8)).date()
        if oi_usd > 0:
            history[day.isoformat()] = oi_usd
    if not history:
        raise RuntimeError("OKX Rubik OI 값 없음")

    days = sorted(history)
    latest = days[-1]
    oi_usd = history[latest]
    target = (datetime.fromisoformat(latest) - timedelta(days=7)).date()
    ref_days = [day for day in days if day <= target.isoformat()]
    chg7 = None
    if ref_days and (target - datetime.fromisoformat(ref_days[-1]).date()).days <= 3:
        ref = history[ref_days[-1]]
        if ref > 0:
            chg7 = (oi_usd / ref - 1.0) * 100.0

    lsr = None
    try:
        lres = SESSION.get(
            FUNDING_OKX_LSR_URL,
            params={"ccy": "BTC", "period": "1D", "limit": 7},
            timeout=FUNDING_TIMEOUT,
        )
        lres.raise_for_status()
        ldata = lres.json().get("data") or []
        if ldata:
            lsr = float(ldata[0][1])
    except Exception as error:  # noqa: BLE001 - L/S 없이도 카드는 보여 준다
        print(f"  WARNING: OKX 롱/숏 비율 조회 실패(생략): {error}")

    return {
        "date": latest,
        "oiUsd": oi_usd,
        "oiBtc": None,
        "lsr": round(lsr, 2) if lsr else None,
        "lsrBasis": "계좌 롱/숏 비율 (OKX 일별)" if lsr else None,
        "chg7Pct": chg7,
        "source": "OKX Rubik",
    }


def fetch_oi_hyperliquid():
    """Hyperliquid 현재 OI(USD) — 마지막 폴백 (7일 변화·L/S 없음)."""
    res = SESSION.post(
        FUNDING_HYPERLIQUID_URL,
        json={"type": "metaAndAssetCtxs"},
        timeout=FUNDING_TIMEOUT,
    )
    res.raise_for_status()
    payload = res.json()
    if not isinstance(payload, list) or len(payload) != 2:
        raise RuntimeError("Hyperliquid metaAndAssetCtxs 형식 오류")
    universe = (payload[0] or {}).get("universe") or []
    contexts = payload[1] or []
    for index, meta in enumerate(universe):
        if meta.get("name") != "BTC" or index >= len(contexts):
            continue
        ctx = contexts[index]
        try:
            oi_btc = float(ctx.get("openInterest") or 0)
            mark = float(ctx.get("markPx") or 0)
        except (TypeError, ValueError):
            continue
        if oi_btc > 0 and mark > 0:
            return {
                "date": datetime.now(timezone.utc).date().isoformat(),
                "oiUsd": oi_btc * mark,
                "oiBtc": oi_btc,
                "lsr": None,
                "lsrBasis": None,
                "chg7Pct": None,
                "source": "Hyperliquid",
            }
    raise RuntimeError("Hyperliquid BTC 컨텍스트 없음")


def funding_oi_history(previous):
    """OI 7일 변화 계산용 일별 OI(USD) 이력: 시드 + 직전 funding 블록의 oiHistory."""
    history = dict(FUNDING_OI_SEED)
    if isinstance(previous, dict):
        for item in previous.get("oiHistory") or []:
            try:
                day = str(item["date"])
                value = float(item["oiUsd"])
            except (KeyError, TypeError, ValueError):
                continue
            if value > 0:
                history[day] = value
    return history


def funding_oi_chg7(history, day_str, oi_usd):
    """7일 전(없으면 3일 안쪽으로 더 앞선 날) OI 대비 변화율(%)"""
    target = (datetime.fromisoformat(day_str) - timedelta(days=7)).date()
    candidates = sorted(day for day in history if day <= target.isoformat())
    if not candidates:
        return None
    ref_day = candidates[-1]
    if (target - datetime.fromisoformat(ref_day).date()).days > 3:
        return None
    ref = history.get(ref_day)
    if not ref:
        return None
    return (oi_usd / ref - 1.0) * 100.0


def build_funding(previous=None):
    """BTC 펀딩비·레버리지 참고 블록을 만든다.

    펀딩 이력을 어느 출처에서도 못 구하면 None (호출부가 직전 funding 블록을 유지한다).
    OI·L/S 를 못 구하면 직전 블록 값(없으면 시드)을 그대로 둔다.
    """
    events = None
    current = None
    funding_source = None
    last_error = None
    for name, fetcher in (
        ("OKX", fetch_funding_okx),
        ("Deribit", fetch_funding_deribit),
        ("Hyperliquid", fetch_funding_hyperliquid),
    ):
        try:
            events, current = fetcher()
            funding_source = name
            break
        except Exception as error:  # noqa: BLE001 - 다음 폴백으로 넘어간다
            last_error = error
            print(f"  WARNING: 펀딩비 {name} 실패: {error}")
    if not events:
        print(f"  WARNING: 펀딩비를 받지 못했습니다: {last_error}")
        return None

    latest = events[-1]
    latest_date = datetime.fromtimestamp(latest["ts"] / 1000, timezone.utc).date().isoformat()
    first_date = datetime.fromtimestamp(events[0]["ts"] / 1000, timezone.utc).date().isoformat()
    last8h_pct = latest["rate"] * 100.0
    daily_pct = sum(row["rate"] for row in events[-3:]) * 100.0

    # 24h 합(8h×3) 롤링 분포 → 최근 90일(270개) 안에서 현재값 이하 비율
    trailing = [
        sum(row["rate"] for row in events[index - 2:index + 1]) * 100.0
        for index in range(2, len(events))
    ]
    window = trailing[-int(FUNDING_PCTILE_DAYS * 3):]
    pctile = funding_percentile(window, daily_pct)
    chg7 = (
        sum(row["rate"] for row in events[-FUNDING_CHG7_EVENTS:]) * 100.0
        if len(events) >= FUNDING_CHG7_EVENTS else None
    )
    zone = funding_zone(daily_pct)

    # OI · L/S — Binance 아카이브 → OKX Rubik → Hyperliquid
    now_utc = datetime.now(timezone.utc)
    oi_data = None
    oi_source = None
    for name, fetcher in (
        ("Binance", lambda: fetch_oi_binance(now_utc)),
        ("OKX", fetch_oi_okx),
        ("Hyperliquid", fetch_oi_hyperliquid),
    ):
        try:
            oi_data = fetcher()
            oi_source = name
            break
        except Exception as error:  # noqa: BLE001 - 다음 폴백으로 넘어간다
            print(f"  WARNING: OI·L/S {name} 실패: {error}")

    history = funding_oi_history(previous)
    oi_usd = oi_chg7_pct = lsr = oi_date = lsr_basis = None
    if oi_data:
        oi_usd = round(oi_data["oiUsd"], 0)
        oi_date = oi_data["date"]
        lsr = oi_data.get("lsr")
        lsr_basis = oi_data.get("lsrBasis")
        if oi_source == "Binance":
            history[oi_date] = oi_data["oiUsd"]
            oi_chg7_pct = funding_oi_chg7(history, oi_date, oi_data["oiUsd"])
        else:
            oi_chg7_pct = oi_data.get("chg7Pct")
    elif isinstance(previous, dict):
        # OI·L/S 를 못 구하면 직전 블록의 값을 그대로 둔다
        oi_usd = previous.get("oiUsd")
        oi_chg7_pct = previous.get("oiChg7Pct")
        lsr = previous.get("lsr")
        oi_date = previous.get("oiDate")
        lsr_basis = previous.get("lsrBasis")
        oi_source = "이전 값 유지"

    recent = sorted(history.items())[-FUNDING_OI_HISTORY_KEEP:]
    block = {
        "date": latest_date,
        "last8hPct": round(last8h_pct, 4),
        "dailyPct": round(daily_pct, 4),
        "pctile90d": round(pctile, 1) if pctile is not None else None,
        "chg7": round(chg7, 4) if chg7 is not None else None,
        "zone": zone["label"],
        "zoneLevel": zone["level"],
        "zoneKey": zone["key"],
        "zoneRange": zone["range"],
        "zoneScale": FUNDING_ZONE_SCALE,
        "bandNote": FUNDING_BAND_NOTE,
        "oiUsd": oi_usd,
        "oiChg7Pct": round(oi_chg7_pct, 1) if oi_chg7_pct is not None else None,
        "lsr": lsr,
        "lsrBasis": lsr_basis,
        "oiDate": oi_date,
        "oiHistory": [{"date": day, "oiUsd": round(float(value), 0)} for day, value in recent],
        "historyDays": len(events),
        "historyFrom": first_date,
        "source": f"{funding_source} 8h 펀딩 · {oi_source} OI/L/S" if oi_source else f"{funding_source} 8h 펀딩",
        "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if current and current.get("rate") is not None:
        block["current8hPct"] = round(current["rate"] * 100.0, 4)
        if current.get("fundingTime"):
            block["nextFundingAt"] = datetime.fromtimestamp(
                current["fundingTime"] / 1000, timezone.utc
            ).isoformat(timespec="seconds")
    return block


def main():
    generated_at = datetime.now(timezone.utc)
    symbols = {}

    for symbol, name in SYMBOLS:
        print(f"== {symbol} ({name})")
        symbols[symbol] = build_symbol(symbol, name)

    print("== MVRV Z-Score")
    mvrv = build_mvrv()
    if mvrv is None:
        # 일시적인 API 장애로 카드가 비지 않도록 마지막 정상값을 그대로 쓴다.
        mvrv = previous_mvrv()
        if mvrv:
            mvrv = dict(mvrv, carriedOver=True)
            print("  기존 ma.json 의 MVRV Z-Score 값을 유지합니다.")

    print("== 공포·탐욕 지수")
    fear_greed = build_fear_greed()

    print("== DVOL (Deribit BTC 변동성 지수)")
    dvol = build_dvol()
    if dvol is None:
        # 일시적인 API 장애로 카드가 비지 않도록 마지막 정상값을 그대로 쓴다.
        dvol = previous_dvol()
        if dvol:
            dvol = dict(dvol, carriedOver=True)
            print("  기존 ma.json 의 DVOL 값을 유지합니다.")

    print("== 델타 프라이스")
    delta_price = build_delta_price()
    if delta_price is None:
        # 일시적인 API 장애로 카드가 비지 않도록 마지막 정상값을 그대로 쓴다.
        delta_price = previous_delta_price()
        if delta_price:
            delta_price = dict(delta_price, carriedOver=True)
            # 예전 ma.json 에 실현가격이 없으면 실현시총액·유통량으로 채워 둔다.
            if (delta_price.get("realizedPrice") is None
                    and delta_price.get("realizedCap") and delta_price.get("supply")):
                delta_price["realizedPrice"] = round(
                    float(delta_price["realizedCap"]) / float(delta_price["supply"]), 2
                )
            print("  기존 ma.json 의 델타 프라이스 값을 유지합니다.")

    print("== BTC 펀딩비·레버리지 (참고)")
    funding = build_funding(previous_funding())
    if funding is None:
        # 일시적인 API 장애로 카드가 비지 않도록 마지막 정상값을 그대로 쓴다.
        funding = previous_funding()
        if funding:
            funding = dict(funding, carriedOver=True)
            print("  기존 ma.json 의 펀딩비·레버리지 값을 유지합니다.")

    payload = {
        "updatedAt": generated_at.isoformat(timespec="seconds"),
        "source": "Yahoo Finance chart API (BTC-USD 1d / 1wk, 일봉 10년 · 주봉 12년)",
        "note": (
            "prevSum = 확정 봉 N-1개 종가 합. 실시간 SMA = (prevSum + 실시간가) / N. "
            "진행 중인 오늘 일봉·이번 주 주봉은 확정 봉에서 제외."
        ),
        "periods": {
            "weekly": WEEKLY_PERIODS,
            # 종목별 추가 주봉 기간 (BTC-USD 전용 580·600주선)
            "weeklyExtra": SYMBOL_WEEKLY_PERIODS,
        },
        "symbols": symbols,
    }

    if mvrv:
        payload["mvrvZ"] = mvrv

    if fear_greed:
        payload["fearGreed"] = fear_greed

    if dvol:
        payload["dvol"] = dvol

    if delta_price:
        payload["deltaPrice"] = delta_price

    if funding:
        payload["funding"] = funding

    MA_FILE.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    print(f"ma.json 저장 완료 ({MA_FILE.stat().st_size:,} bytes)")
    for symbol, data in symbols.items():
        weekly_sample = data["weekly"].get("365", {})
        print(
            f"  {symbol}: 최근 확정 일봉 {data['lastDailyDate']} ${data['lastPrice']:,.2f} / "
            f"SMA365W ${weekly_sample.get('closedSma', float('nan')):,.2f}"
        )

    if mvrv:
        history = mvrv.get("history") or []
        print(f"  MVRV 기록: {len(history)}일 보관" + (f" ({history[0]['date']} ~ {history[-1]['date']})" if history else ""))

    if mvrv:
        try:
            summary = (
                f"  MVRV Z: {mvrv.get('date')} {mvrv.get('zScore')} @ ${float(mvrv.get('btcClose')):,.2f} / "
                f"slope {mvrv.get('slope')} / 실현가격 ${float(mvrv.get('realizedPrice')):,.2f}"
            )
        except (TypeError, ValueError):
            summary = f"  MVRV Z: {mvrv.get('date')} {mvrv.get('zScore')}"
        print(summary)

    if fear_greed:
        for key, title in (("cmc", "CoinMarketCap"), ("alternative", "Alternative.me")):
            item = fear_greed.get(key)
            if not item:
                print(f"  공포·탐욕 {title}: 없음")
                continue
            print(
                f"  공포·탐욕 {title}: {item.get('score')} ({item.get('label')}) "
                f"@ {item.get('date')} / 전일 {item.get('prev') and item['prev'].get('score')}"
            )

    if dvol:
        print(
            f"  DVOL: {dvol.get('date')} {dvol.get('close')} ({dvol.get('zone')} {dvol.get('zoneLevel')}/5) · "
            f"1년 백분위 {dvol.get('pctile1y')}% · 전체 {dvol.get('pctileAll')}% · "
            f"7일 {dvol.get('chg7Pct')}% · {dvol.get('historyDays')}일 ({dvol.get('historyFrom')}~)"
        )

    if delta_price:
        print(
            f"  델타 프라이스: ${float(delta_price.get('deltaPrice')):,.2f} "
            f"@ {delta_price.get('date')} / 실현가격 ${float(delta_price.get('realizedPrice')):,.2f} "
            f"− 누적평균 ${float(delta_price.get('avgRealizedPrice')):,.2f} "
            f"({float(delta_price.get('days')):,.0f}일)"
        )
        try:
            print(
                f"  실현가격: ${float(delta_price.get('realizedPrice')):,.2f} "
                f"(실현시총액 ${float(delta_price.get('realizedCap')):,.0f} ÷ "
                f"유통량 {float(delta_price.get('supply')):,.0f} BTC)"
            )
        except (TypeError, ValueError):
            pass

    if funding:
        oi_part = "OI —"
        if funding.get("oiUsd") is not None:
            change = funding.get("oiChg7Pct")
            oi_part = (
                f"OI ${float(funding['oiUsd']) / 1e9:.2f}B ({funding.get('oiDate')}) "
                f"7일 {change if change is not None else '—'}%"
            )
        print(
            f"  펀딩비: {funding.get('date')} 8h {funding.get('last8hPct')}% · "
            f"일 합계 {funding.get('dailyPct')}% ({funding.get('zone')} {funding.get('zoneLevel')}/5) · "
            f"90일 백분위 {funding.get('pctile90d')}% · 7일 {funding.get('chg7')}% · "
            f"{oi_part} · L/S {funding.get('lsr')}" +
            (" [이전 값 유지]" if funding.get("carriedOver") else "")
        )


if __name__ == "__main__":
    main()
