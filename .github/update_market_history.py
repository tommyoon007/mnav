import json
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from html import unescape

import requests


# =========================================================
# PATHS & CONFIGS
# =========================================================

DATA_FILE = Path("data.json")
HISTORY_FILE = Path("history.json")

STRATEGY_HOME_URL = "https://www.strategy.com/"
STRATEGY_BTC_URL = "https://www.strategy.com/btc"
STRATEGY_LEDGER_URL = "https://www.strategy.com/ledger"
STRATEGY_SHARES_URL = "https://www.strategy.com/shares"

SEC_XBRL_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK0001050446.json"

YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/MSTR?range=1d&interval=1d"
YAHOO_URL_ALT = "https://query2.finance.yahoo.com/v8/finance/chart/MSTR?range=1d&interval=1d"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
}

SEC_HEADERS = {
    "User-Agent": "MNAV-Dashboard/11.0 (contact@mnav.app)",
    "Accept": "application/json",
}

# Strategy.com 대시보드 공개 JSON API (인증 없음). update_data.py 와 같은 출처를 쓴다.
STRATEGY_API_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; MNAV-Dashboard/12.0)",
    "Accept": "application/json",
    "Origin": "https://www.strategy.com",
}
STRATEGY_MSTR_API = "https://api.strategy.com/btc/mstrKpiData"
STRATEGY_BTC_API = "https://api.strategy.com/btc/bitcoinKpis"

FIELDS = (
    "btcHoldings",
    "adso",
    "fdso",
    "usdAssetsUsdB",
    "debtUsdB",
    "preferredUsdB",
)

DATA_VERSION = 2
NOTES = (
    "btcHoldings / ADSO / FDSO / USD Assets / Debt / Preferred 는 Strategy.com 대시보드 "
    "(주간 8-K 로 갱신) 기준. USD Assets = USD Reserve + USD Cash."
)

TIMEOUT = 25
SESSION = requests.Session()
SESSION.headers.update(HEADERS)


# =========================================================
# UTILS
# =========================================================

def load_json(path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as error:
        print(f"WARNING: Failed to read {path}: {error}")
        return default


def save_json(path, data):
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8"
    )


def clean_text(text):
    if text is None:
        return ""
    text = unescape(str(text))
    text = text.replace("\xa0", " ").replace("\u202f", " ").replace("\u2009", " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def html_to_text(html):
    html = re.sub(r"<script\b[^>]*>.*?</script>", " ", html, flags=re.I | re.S)
    html = re.sub(r"<style\b[^>]*>.*?</style>", " ", html, flags=re.I | re.S)
    html = re.sub(r"<[^>]+>", " ", html)
    return clean_text(html)


def number_from_text(value):
    if value is None:
        return None
    match = re.search(r"-?\d+(?:,\d{3})*(?:\.\d+)?", str(value))
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except Exception:
        return None


def fetch_page(url, headers=None):
    res = SESSION.get(url, headers=headers, timeout=TIMEOUT)
    res.raise_for_status()
    return res.text


def fetch_json(url, headers=None):
    res = SESSION.get(url, headers=headers, timeout=TIMEOUT)
    res.raise_for_status()
    return res.json()


def find_number_near_label(text, labels, window=500):
    if not text:
        return None
    lower_text = text.lower()
    for label in labels:
        label_lower = label.lower()
        start = 0
        while True:
            pos = lower_text.find(label_lower, start)
            if pos < 0:
                break
            fragment = text[pos: pos + window]
            matches = re.findall(r"(?<![\w.])\$?\s*-?\d+(?:,\d{3})*(?:\.\d+)?(?![\w.])", fragment)
            for raw in matches:
                val = number_from_text(raw)
                if val is not None:
                    return val
            start = pos + len(label)
    return None


# =========================================================
# CAPITAL DATA (STRATEGY.COM & SEC FALLBACK)
# =========================================================

def to_number(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    cleaned = str(value).replace(",", "").replace("$", "").strip()
    try:
        return float(cleaned)
    except ValueError:
        return None


def valid_fundamentals(data):
    """6개 값이 모두 숫자이고 현실적인 범위 안에 있는지 본다."""
    try:
        btc = float(data["btcHoldings"])
        adso = float(data["adso"])
        fdso = float(data["fdso"])
        usd = float(data["usdAssetsUsdB"])
        debt = float(data["debtUsdB"])
        pref = float(data["preferredUsdB"])
    except (KeyError, TypeError, ValueError):
        return False
    return (
        500_000 < btc < 2_000_000
        and 200 < adso < 800
        and 200 < fdso < 800
        and 0 <= usd < 200
        and 0 <= debt < 200
        and 0 <= pref < 200
    )


def fetch_strategy_api():
    """api.strategy.com JSON 에서 6개 값을 가져온다 (update_data.py 와 같은 계산)."""
    mstr_rows = fetch_json(STRATEGY_MSTR_API, headers=STRATEGY_API_HEADERS)
    if isinstance(mstr_rows, dict):
        mstr_rows = [mstr_rows]
    mstr = next((row for row in mstr_rows if row.get("company") == "MSTR"), None)
    if not mstr:
        raise RuntimeError("mstrKpiData 에 MSTR 행이 없습니다")

    btc_body = fetch_json(STRATEGY_BTC_API, headers=STRATEGY_API_HEADERS)
    btc = btc_body.get("results", btc_body) if isinstance(btc_body, dict) else {}

    debt_m = to_number(mstr.get("debt"))
    pref_m = to_number(mstr.get("pref"))
    usd_assets_m = to_number(mstr.get("usdAssets"))
    usd_reserve_m = to_number(mstr.get("usdReserve"))
    usd_cash_m = to_number(mstr.get("usdCash"))

    btc_holdings = to_number(btc.get("btcHoldings"))
    sats_per_share = to_number(btc.get("satsPerShare"))
    net_btc_per_share_usd = to_number(btc.get("netBtcPerShareUsd"))
    net_btc_reserve_usd = to_number(btc.get("netBtcReserve"))

    missing = [
        name for name, value in (
            ("debt", debt_m),
            ("pref", pref_m),
            ("usdAssets", usd_assets_m),
            ("btcHoldings", btc_holdings),
            ("satsPerShare", sats_per_share),
            ("netBtcPerShareUsd", net_btc_per_share_usd),
            ("netBtcReserve", net_btc_reserve_usd),
        ) if value is None
    ]
    if missing:
        raise RuntimeError("Strategy API 응답에 값이 없습니다: " + ", ".join(missing))
    if not sats_per_share or not net_btc_per_share_usd:
        raise RuntimeError("Strategy API 의 주당 지표가 0 입니다")

    # 주식수 역산 (update_data.py 와 동일)
    #   sats/share       = btcHoldings / ADSO(M) * 100
    #   net BTC/share($) = netBtcReserve / FDSO(M) / 1e6
    adso_m = btc_holdings * 100 / sats_per_share
    fdso_m = net_btc_reserve_usd / net_btc_per_share_usd / 1e6

    timestamp = btc.get("timestamp") if isinstance(btc, dict) else None
    as_of = str(timestamp)[:10] if timestamp else datetime.now(timezone.utc).strftime("%Y-%m-%d")

    return {
        "btcHoldings": int(round(btc_holdings)),
        "adso": round(adso_m, 3),
        "fdso": round(fdso_m, 3),
        "usdAssetsUsdB": round(usd_assets_m / 1000, 3),
        "debtUsdB": round(debt_m / 1000, 3),
        "preferredUsdB": round(pref_m / 1000, 3),
        "usdReserveUsdB": round((usd_reserve_m or 0) / 1000, 3),
        "usdCashUsdB": round((usd_cash_m or 0) / 1000, 3),
        "source": "Strategy.com API",
        "asOf": as_of,
    }


def get_strategy_data():
    """api.strategy.com JSON 에서 기초 데이터를 가져온다.

    예전에는 www.strategy.com/ledger HTML 을 스크레이프했는데, 이 페이지가 403 을
    돌려주면서 오래된 SEC XBRL 폴백 값(fdso 303.986 등)으로 data.json 을 덮어썼다.
    이제 update_data.py 와 같은 api.strategy.com JSON 을 쓴다.
    """
    data = fetch_strategy_api()
    if not valid_fundamentals(data):
        raise RuntimeError("Strategy API 값이 검증 범위를 벗어났습니다")
    return data


def get_sec_xbrl_fallback(existing):
    try:
        facts = fetch_json(SEC_XBRL_URL, headers=SEC_HEADERS)
        us_gaap = facts.get("facts", {}).get("us-gaap", {})

        # Basic Shares (ADSO)
        shares_units = us_gaap.get("CommonStockSharesOutstanding", {}).get("units", {}).get("shares", [])
        adso_val = None
        if shares_units:
            latest = max(shares_units, key=lambda x: x.get("filed", ""))
            raw_val = latest.get("val")
            if raw_val:
                adso_val = round(raw_val / 1_000_000, 3) if raw_val > 10000 else round(raw_val, 3)

        # Diluted Shares (FDSO)
        diluted_units = us_gaap.get("WeightedAverageNumberOfDilutedSharesOutstanding", {}).get("units", {}).get("shares", [])
        fdso_val = None
        if diluted_units:
            latest_d = max(diluted_units, key=lambda x: x.get("filed", ""))
            raw_d = latest_d.get("val")
            if raw_d:
                fdso_val = round(raw_d / 1_000_000, 3) if raw_d > 10000 else round(raw_d, 3)

        return {
            "btcHoldings": existing.get("btcHoldings") or 855000,
            "adso": adso_val or existing.get("adso") or 480.293,
            "fdso": fdso_val or existing.get("fdso") or 454.682,
            "usdAssetsUsdB": existing.get("usdAssetsUsdB") or 4.738,
            "debtUsdB": existing.get("debtUsdB") or 6.714,
            "preferredUsdB": existing.get("preferredUsdB") or 11.241,
            "source": "SEC XBRL API Fallback",
            "asOf": datetime.now(timezone.utc).strftime("%Y-%m-%d")
        }
    except Exception as e:
        print(f"WARNING: SEC XBRL Fallback failed: {e}")
        return existing


def merge_company_data(existing, fresh):
    """기존 data.json 의 다른 필드(dataVersion·last8K·updatedAt 등)를 보존하며 새 값만 반영한다."""
    data = dict(existing) if isinstance(existing, dict) else {}
    previous = {key: data.get(key) for key in FIELDS}
    for key in FIELDS:
        data[key] = fresh[key]
    for key in ("usdReserveUsdB", "usdCashUsdB"):
        if fresh.get(key) is not None:
            data[key] = fresh[key]

    now = datetime.now(timezone.utc).isoformat()
    values_changed = any(
        previous.get(key) is None or abs(float(previous[key]) - float(data[key])) > 1e-9
        for key in FIELDS
    )
    # updatedAt 은 '숫자가 실제로 바뀐 시각'만 기록한다 (update_data.py 와 동일한 규칙).
    if values_changed or not data.get("updatedAt"):
        data["updatedAt"] = now
    if not data.get("asOf"):
        data["asOf"] = fresh.get("asOf") or now[:10]
    if values_changed or "Strategy.com API" not in str(data.get("source", "")):
        data["source"] = fresh.get("source") or "Strategy.com API"
    data["dataVersion"] = DATA_VERSION
    if not data.get("notes"):
        data["notes"] = NOTES

    ordered = {}
    for key in FIELDS:
        ordered[key] = data[key]
    for key in (
        "usdReserveUsdB", "usdCashUsdB",
        "asOf", "updatedAt", "dataVersion", "source", "last8K", "notes",
    ):
        if key in data:
            ordered[key] = data[key]
    for key, value in data.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


def update_company_data():
    existing = load_json(DATA_FILE, {})
    if not isinstance(existing, dict):
        existing = {}
    try:
        fresh = get_strategy_data()
    except Exception as e:
        print(f"WARNING: Strategy.com failed: {e}")
    else:
        data = merge_company_data(existing, fresh)
        save_json(DATA_FILE, data)
        return data

    # 새 값을 받지 못했을 때 이미 유효한 data.json 이 있으면 절대 덮어쓰지 않는다.
    # (예전에는 SEC XBRL 폴백의 낡은 fdso 303.986 으로 유효한 값을 덮어썼다.)
    if valid_fundamentals(existing):
        print("WARNING: 새 기초데이터를 못 받아 기존 data.json 값을 그대로 유지합니다.")
        return existing

    sec_data = get_sec_xbrl_fallback(existing)
    save_json(DATA_FILE, sec_data)
    return sec_data


# =========================================================
# MARKET PRICES
# =========================================================

def get_btc_price():
    endpoints = [
        "https://api.coinbase.com/v2/prices/spot?currency=USD",
        "https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT",
        "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=usd"
    ]
    for url in endpoints:
        try:
            res = fetch_json(url)
            if "data" in res:
                return float(res["data"]["amount"])
            if "price" in res:
                return float(res["price"])
            if "bitcoin" in res:
                return float(res["bitcoin"]["usd"])
        except Exception:
            continue
    raise RuntimeError("Failed to fetch BTC price")


def get_mstr_price():
    for url in [YAHOO_URL, YAHOO_URL_ALT]:
        try:
            data = fetch_json(url)
            return float(data["chart"]["result"][0]["meta"]["regularMarketPrice"])
        except Exception:
            continue
    raise RuntimeError("Failed to fetch MSTR price")


# =========================================================
# MAIN EXECUTION
# =========================================================

def main():
    print("Running MSTR Market History Update...")
    company = update_company_data()
    
    btc = get_btc_price()
    mstr = get_mstr_price()

    holdings = float(company["btcHoldings"])
    fdso_shares = float(company["fdso"]) * 1_000_000
    usd_assets = float(company["usdAssetsUsdB"]) * 1_000_000_000
    debt = float(company["debtUsdB"]) * 1_000_000_000
    preferred = float(company["preferredUsdB"]) * 1_000_000_000

    btc_val = holdings * btc
    gross_bps = btc_val / fdso_shares
    net_reserve = btc_val + usd_assets - debt - preferred
    net_bps = net_reserve / fdso_shares
    btc_per_share = holdings / fdso_shares
    mnav = mstr / net_bps

    now = datetime.now(timezone.utc)
    date_key = now.strftime("%Y-%m-%d")

    history = load_json(HISTORY_FILE, [])
    history = [i for i in history if isinstance(i, dict) and i.get("date") != date_key]

    record = {
        "date": date_key,
        "timestamp": now.isoformat(),
        "btc": round(btc, 2),
        "mstr": round(mstr, 2),
        "btcValueUsd": round(btc_val, 2),
        "grossBpsUsd": round(gross_bps, 4),
        "netBpsUsd": round(net_bps, 4),
        "btcPerShare": round(btc_per_share, 10),
        "mnav": round(mnav, 4),
        "adso": company.get("adso"),
        "fdso": company.get("fdso"),
        "capitalDataSource": company.get("source"),
        "capitalDataDate": company.get("asOf")
    }

    history.append(record)
    history.sort(key=lambda x: x.get("date", ""))
    save_json(HISTORY_FILE, history)
    print(f"Successfully updated history.json for {date_key} (mNAV: {mnav:.4f}, ADSO: {company.get('adso')}, FDSO: {company.get('fdso')})")


if __name__ == "__main__":
    main()
