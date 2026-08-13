"""Local Nifty 200 4-hour EMA crossover screener using Angel One SmartAPI."""

from __future__ import annotations

import csv
import time
from collections import defaultdict
from datetime import datetime, timedelta
from io import StringIO

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from SmartApi import SmartConnect
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

load_dotenv()

app = Flask(__name__)
NIFTY200_URL = "https://www.niftyindices.com/IndexConstituent/ind_nifty200list.csv"
SCRIP_MASTER_URL = "https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json"
smart_api_session: SmartConnect | None = None


def http_get(url: str, **kwargs):
    """Retry public files because the Nifty Indices download can be slow."""
    session = requests.Session()
    retry = Retry(total=3, backoff_factor=1, status_forcelist=(429, 500, 502, 503, 504))
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session.get(url, **kwargs)


def angel_login(credentials: dict) -> SmartConnect:
    global smart_api_session
    # Reuse the authenticated local session for auto-refreshes. Restart the app
    # and enter a fresh code only if Angel One expires the session.
    if smart_api_session is not None:
        return smart_api_session
    api_key = str(credentials.get("api_key", "")).strip()
    client_code = str(credentials.get("client_code", "")).strip()
    mpin = str(credentials.get("mpin", "")).strip()
    totp_code = str(credentials.get("totp", "")).strip().replace(" ", "")
    if not api_key or not client_code or not mpin:
        raise RuntimeError("Enter API key, client code, and MPIN on the webpage, then scan again.")
    if not (totp_code.isdigit() and len(totp_code) == 6):
        raise RuntimeError("Enter the current 6-digit authenticator code on the webpage, then scan again.")

    smart_api = SmartConnect(api_key=api_key)
    result = smart_api.generateSession(client_code, mpin, totp_code)
    if not result.get("status"):
        raise RuntimeError(f"Angel One login failed: {result.get('message', result)}")
    smart_api_session = smart_api
    return smart_api_session


def nifty200_symbols() -> set[str]:
    headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.niftyindices.com/"}
    response = http_get(NIFTY200_URL, headers=headers, timeout=(15, 90))
    response.raise_for_status()
    return {row["Symbol"].strip() for row in csv.DictReader(StringIO(response.text)) if row.get("Symbol")}


def current_nse_tokens(symbols: set[str]) -> dict[str, str]:
    master = http_get(SCRIP_MASTER_URL, timeout=90).json()
    mapping = {}
    for item in master:
        segment = str(item.get("exch_seg", "")).lower()
        symbol = str(item.get("symbol", ""))
        if segment in {"nse", "nse_cm"} and symbol.endswith("-EQ"):
            mapping[symbol[:-3]] = str(item["token"])
    return {symbol: mapping[symbol] for symbol in symbols if symbol in mapping}


def ema(values: list[float], period: int) -> list[float]:
    multiplier = 2 / (period + 1)
    result = []
    current = values[0]
    for value in values:
        current = value * multiplier + current * (1 - multiplier)
        result.append(current)
    return result


def four_hour_closes(hourly_rows: list[list]) -> list[tuple[str, float]]:
    """Create TradingView-style Indian session buckets: 09:15–13:15, 13:15–close."""
    buckets: dict[str, list[tuple[datetime, float]]] = defaultdict(list)
    for row in hourly_rows:
        stamp = datetime.fromisoformat(row[0])
        if stamp.weekday() > 4:
            continue
        minutes = stamp.hour * 60 + stamp.minute
        if 555 <= minutes < 795:  # 09:15 to 13:15
            bucket = stamp.strftime("%Y-%m-%d") + " 09:15"
        elif 795 <= minutes <= 930:  # 13:15 to NSE close
            bucket = stamp.strftime("%Y-%m-%d") + " 13:15"
        else:
            continue
        buckets[bucket].append((stamp, float(row[4])))
    return [(bucket, sorted(rows)[-1][1]) for bucket, rows in sorted(buckets.items())]


def live_prices(smart_api: SmartConnect, tokens: list[str]) -> dict[str, float]:
    prices = {}
    for start in range(0, len(tokens), 50):
        result = smart_api.getMarketData("LTP", {"NSE": tokens[start : start + 50]})
        for item in (result.get("data") or {}).get("fetched", []):
            prices[str(item["symbolToken"])] = float(item["ltp"])
        time.sleep(0.4)
    return prices


def scan(credentials: dict) -> dict:
    smart_api = angel_login(credentials)
    symbols = nifty200_symbols()
    token_by_symbol = current_nse_tokens(symbols)
    ltp_by_token = live_prices(smart_api, list(token_by_symbol.values()))
    end = datetime.now()
    start = end - timedelta(days=80)  # enough history for stable 9/26 EMA calculations
    results, errors = [], []

    for number, (symbol, token) in enumerate(sorted(token_by_symbol.items()), start=1):
        params = {
            "exchange": "NSE", "symboltoken": token, "interval": "ONE_HOUR",
            "fromdate": start.strftime("%Y-%m-%d %H:%M"),
            "todate": end.strftime("%Y-%m-%d %H:%M"),
        }
        try:
            response = smart_api.getCandleData(params)
            candles = four_hour_closes(response.get("data") or [])
            if len(candles) < 28:
                errors.append(f"{symbol}: insufficient candles")
                continue
            labels, closes = zip(*candles)
            closes = list(closes)
            # Use a current LTP in the in-progress session candle when Angel provides one.
            if token in ltp_by_token:
                closes[-1] = ltp_by_token[token]
            ema9, ema26 = ema(closes, 9), ema(closes, 26)
            signal = ""
            if ema9[-2] <= ema26[-2] and ema9[-1] > ema26[-1]:
                signal = "Bullish cross"
            elif ema9[-2] >= ema26[-2] and ema9[-1] < ema26[-1]:
                signal = "Bearish cross"
            results.append({
                "symbol": symbol, "price": round(closes[-1], 2), "candle": labels[-1],
                "ema9": round(ema9[-1], 2), "ema26": round(ema26[-1], 2),
                "signal": signal or "No new cross",
            })
        except Exception as error:  # Continue scanning remaining stocks on one failed request.
            errors.append(f"{symbol}: {error}")
        time.sleep(0.36)  # Angel One historical endpoint allows 3 requests/second.

    results.sort(key=lambda row: (row["signal"] == "No new cross", row["symbol"]))
    return {"scanned": len(results), "results": results, "errors": errors[:10], "updated": end.isoformat(timespec="seconds")}


@app.get("/")
def index():
    return render_template("index.html")


@app.post("/api/scan")
def api_scan():
    try:
        return jsonify(scan(request.get_json(silent=True) or {}))
    except Exception as error:
        return jsonify({"error": str(error)}), 400


if __name__ == "__main__":
    app.run(debug=True, port=5000)
