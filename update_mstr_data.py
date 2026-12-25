import json
import re
import urllib.request

# Strategy.com 공개 JSON API (update_data.py / update_market_history.py 와 같은 출처).
# 예전에는 CoinGecko companies/public_treasury/bitcoin 을 썼는데, 37일 넘게
# 845,050 BTC 에서 멈춰 있어 낡은 값만 가져왔다.
BTC_API = "https://api.strategy.com/btc/bitcoinKpis"
MSTR_API = "https://api.strategy.com/btc/mstrKpiData"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; MNAV-Dashboard/12.0)",
    "Accept": "application/json",
    "Origin": "https://www.strategy.com",
}

DEFAULT_DATA_KEYS = (
    "btcHoldings",
    "adso",
    "fdso",
    "usdAssetsUsdB",
    "debtUsdB",
    "preferredUsdB",
)


def fetch_json(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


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


def fetch_strategy_fundamentals():
    btc_body = fetch_json(BTC_API)
    btc = btc_body.get("results", btc_body) if isinstance(btc_body, dict) else {}

    mstr_rows = fetch_json(MSTR_API)
    if isinstance(mstr_rows, dict):
        mstr_rows = [mstr_rows]
    mstr = next((row for row in mstr_rows if row.get("company") == "MSTR"), None)
    if not mstr:
        raise RuntimeError("mstrKpiData 에 MSTR 행이 없습니다")

    btc_holdings = to_number(btc.get("btcHoldings"))
    sats_per_share = to_number(btc.get("satsPerShare"))
    net_btc_per_share_usd = to_number(btc.get("netBtcPerShareUsd"))
    net_btc_reserve_usd = to_number(btc.get("netBtcReserve"))
    usd_assets_m = to_number(mstr.get("usdAssets"))
    debt_m = to_number(mstr.get("debt"))
    pref_m = to_number(mstr.get("pref"))

    missing = [
        name for name, value in (
            ("btcHoldings", btc_holdings),
            ("satsPerShare", sats_per_share),
            ("netBtcPerShareUsd", net_btc_per_share_usd),
            ("netBtcReserve", net_btc_reserve_usd),
            ("usdAssets", usd_assets_m),
            ("debt", debt_m),
            ("pref", pref_m),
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

    return {
        "btcHoldings": int(round(btc_holdings)),
        "adso": round(adso_m, 3),
        "fdso": round(fdso_m, 3),
        "usdAssetsUsdB": round(usd_assets_m / 1000, 3),
        "debtUsdB": round(debt_m / 1000, 3),
        "preferredUsdB": round(pref_m / 1000, 3),
    }


def replace_default_value(content, key, number):
    pattern = r"(?<![A-Za-z0-9_])(" + key + r":\s*)\d+(?:\.\d+)?"
    new_content, count = re.subn(pattern, lambda m: m.group(1) + str(number), content, count=1)
    if count == 0:
        print(f"WARNING: script.js 에서 {key} 를 찾지 못했습니다.")
    return new_content


def main():
    try:
        values = fetch_strategy_fundamentals()
        print(
            f"현재 MSTR BTC 보유량: {values['btcHoldings']} "
            f"(ADSO {values['adso']}, FDSO {values['fdso']})"
        )

        with open("script.js", "r", encoding="utf-8") as f:
            content = f.read()

        new_content = content
        for key in DEFAULT_DATA_KEYS:
            new_content = replace_default_value(new_content, key, values[key])

        if new_content == content:
            print("변경 사항이 없어 script.js 를 그대로 둡니다.")
            return

        with open("script.js", "w", encoding="utf-8") as f:
            f.write(new_content)
        print("script.js 파일 자동 업데이트 완료!")
    except Exception as e:
        print(f"데이터 업데이트 중 오류 발생: {e}")


if __name__ == "__main__":
    main()
