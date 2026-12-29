"""株式ダミー取引API: Claudeが自律的に売買を行うためのローカルサーバー。
使い方: pip install yfinance -> python server.py
"""
import datetime as dt
import json
import re
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    import yfinance as yf
except ImportError:
    sys.exit("yfinance が入っていません。  pip install yfinance  を実行してください。")

PORT = 8765
HERE = Path(__file__).resolve().parent
CACHE = HERE / "cache.json"
PORTFOLIO_FILE = HERE / "portfolio.json"
INITIAL_CASH = 1_000_000
TTL = 60
FX = "JPY=X"
JST = dt.timezone(dt.timedelta(hours=9))
NAMES = {
    "7203": "トヨタ自動車", "6758": "ソニーグループ", "8306": "三菱UFJ FG", "9984": "ソフトバンクG",
    "7974": "任天堂", "9432": "NTT", "8035": "東京エレクトロン", "6861": "キーエンス",
    "9983": "ファーストリテイリング", "7267": "ホンダ", "6501": "日立製作所", "8316": "三井住友FG",
    "4063": "信越化学工業", "8058": "三菱商事", "9433": "KDDI", "6857": "アドバンテスト",
    "7011": "三菱重工業", "2914": "JT", "4502": "武田薬品工業", "6098": "リクルートHD",
}
lock = threading.Lock()
fetched: dict[str, float] = {}


# ── ファイルI/O ──────────────────────────────────────────────────────────────

def load_cache() -> dict:
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_cache():
    try:
        tmp = CACHE.with_suffix(".tmp")
        tmp.write_text(json.dumps(store), encoding="utf-8")
        tmp.replace(CACHE)
    except OSError:
        pass


def _default_portfolio() -> dict:
    return {"initial_cash": INITIAL_CASH, "cash": INITIAL_CASH, "holdings": {}, "trades": []}


def load_portfolio() -> dict:
    try:
        return json.loads(PORTFOLIO_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _default_portfolio()


def save_portfolio(p: dict):
    tmp = PORTFOLIO_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(p, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(PORTFOLIO_FILE)


store = load_cache()
portfolio = load_portfolio()


# ── yfinance取得 ─────────────────────────────────────────────────────────────

def slot(t) -> int | None:
    """JST時刻 → 昼休み除きの分足インデックス (0-329)。範囲外は None。"""
    m = t.hour * 60 + t.minute
    if 540 <= m < 690:
        return m - 540
    if m == 690:
        return 149
    if 750 <= m < 930:
        return m - 600
    if 930 <= m <= 935:
        return 329
    return None


def ok(*v) -> bool:
    return all(x == x and x > 0 for x in v)  # NaN は自分自身と等しくない


def fetch(symbol: str):
    rec = store.setdefault(symbol, {"bars": {}, "close": {}})
    tk = yf.Ticker(symbol)
    today = dt.datetime.now(JST).date()
    first = symbol not in fetched or dt.datetime.fromtimestamp(fetched[symbol], JST).date() != today
    df = tk.history(period="5d" if first else "1d", interval="1m", auto_adjust=False)
    if df is None or df.empty:
        if not rec["bars"]:
            store.pop(symbol, None)
            raise LookupError("データが返ってきませんでした")
        return
    df = df.tz_convert("Asia/Tokyo")
    days: dict = {}
    for t, o, h, l, c, v in zip(df.index, df["Open"], df["High"], df["Low"], df["Close"], df["Volume"]):
        i = slot(t)
        if i is None or not ok(o, h, l, c):
            continue
        o, h, l, c = (round(float(x), 3) for x in (o, h, l, c))
        v = int(v) if v == v else 0
        day = days.setdefault(t.strftime("%Y-%m-%d"), {})
        b = day.get(i)
        day[i] = [i, b[1], max(b[2], h), min(b[3], l), c, b[5] + v] if b else [i, o, h, l, c, v]
    for d, m in days.items():
        new = [m[i] for i in sorted(m)]
        if len(new) >= len(rec["bars"].get(d, [])):
            rec["bars"][d] = new
    if symbol != FX and first:
        dd = tk.history(period="1mo", interval="1d", auto_adjust=False)
        for t, c in zip(dd.index, dd["Close"]):
            if ok(c):
                rec["close"][t.strftime("%Y-%m-%d")] = round(float(c), 3)


def _ensure_fresh(sym: str):
    if time.time() - fetched.get(sym, 0) > TTL:
        try:
            fetch(sym)
            fetched[sym] = time.time()
        except Exception:
            pass


def _latest_price(code: str) -> float | None:
    """store から最新終値を返す。ロック内から呼ぶこと。"""
    sym = code + ".T"
    _ensure_fresh(sym)
    rec = store.get(sym)
    if not rec or not rec["bars"]:
        return None
    today = dt.datetime.now(JST).strftime("%Y-%m-%d")
    bars = rec["bars"].get(today) or list(rec["bars"].values())[-1]
    return bars[-1][4] if bars else None


def _prev_close(code: str) -> float | None:
    sym = code + ".T"
    rec = store.get(sym)
    if not rec or not rec["close"]:
        return None
    today = dt.datetime.now(JST).strftime("%Y-%m-%d")
    for d in sorted(rec["close"], reverse=True):
        if d < today:
            return rec["close"][d]
    return None


# ── HTTPハンドラ ──────────────────────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):

    def _send_json(self, code: int, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(length)) if length else {}

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            body = (HERE / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif u.path == "/api/price":
            self._handle_price(parse_qs(u.query))
        elif u.path == "/api/portfolio":
            self._handle_portfolio()
        elif u.path == "/api/history":
            with lock:
                self._send_json(200, portfolio["trades"])
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        body = self._read_body()
        if u.path == "/api/buy":
            self._handle_trade("buy", body)
        elif u.path == "/api/sell":
            self._handle_trade("sell", body)
        elif u.path == "/api/reset":
            self._handle_reset()
        else:
            self._send_json(404, {"error": "not found"})

    def _handle_price(self, qs: dict):
        raw = qs.get("codes", [""])[0]
        codes = [c for c in raw.split(",") if re.fullmatch(r"[0-9][0-9A-Z]{3}", c)]
        if not 1 <= len(codes) <= 20:
            return self._send_json(400, {"error": "codesは1〜20個の銘柄コードで指定してください"})
        with lock:
            result = {}
            for code in codes:
                price = _latest_price(code)
                pc = _prev_close(code)
                change_pct = round((price - pc) / pc * 100, 2) if price and pc else None
                result[code] = {
                    "name": NAMES.get(code, code),
                    "price": price,
                    "prev_close": pc,
                    "change_pct": change_pct,
                }
            save_cache()
        self._send_json(200, result)

    def _handle_portfolio(self):
        with lock:
            p = portfolio
            holdings_detail = {}
            total_market = 0.0
            for code, h in p["holdings"].items():
                price = _latest_price(code)
                market_val = round(price * h["qty"], 2) if price else None
                cost = round(h["avg_price"] * h["qty"], 2)
                pnl = round(market_val - cost, 2) if market_val is not None else None
                holdings_detail[code] = {
                    "name": NAMES.get(code, code),
                    "qty": h["qty"],
                    "avg_price": h["avg_price"],
                    "current_price": price,
                    "market_value": market_val,
                    "pnl": pnl,
                }
                if market_val:
                    total_market += market_val
            total = round(p["cash"] + total_market, 2)
            pnl_total = round(total - p["initial_cash"], 2)
            self._send_json(200, {
                "cash": p["cash"],
                "holdings": holdings_detail,
                "total_value": total,
                "pnl": pnl_total,
                "pnl_pct": round(pnl_total / p["initial_cash"] * 100, 2),
                "updated": dt.datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S"),
            })

    def _handle_trade(self, action: str, body: dict):
        code = str(body.get("code", ""))
        qty_raw = body.get("qty", 0)
        if not re.fullmatch(r"[0-9][0-9A-Z]{3}", code):
            return self._send_json(400, {"ok": False, "error": "コードが不正です（例: 7203）"})
        try:
            qty = int(qty_raw)
            assert qty > 0
        except (ValueError, TypeError, AssertionError):
            return self._send_json(400, {"ok": False, "error": "qtyは正の整数で指定してください"})

        with lock:
            price = _latest_price(code)
            if price is None:
                return self._send_json(400, {"ok": False, "error": f"{code} の価格を取得できませんでした"})
            total = round(price * qty, 2)
            now = dt.datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S")

            if action == "buy":
                if portfolio["cash"] < total:
                    return self._send_json(400, {
                        "ok": False,
                        "error": f"残高不足（必要: {total:,.0f}円、残高: {portfolio['cash']:,.0f}円）",
                    })
                portfolio["cash"] = round(portfolio["cash"] - total, 2)
                h = portfolio["holdings"].setdefault(code, {"qty": 0, "avg_price": 0.0})
                new_qty = h["qty"] + qty
                h["avg_price"] = round((h["avg_price"] * h["qty"] + price * qty) / new_qty, 3)
                h["qty"] = new_qty

            else:  # sell
                h = portfolio["holdings"].get(code)
                have = h["qty"] if h else 0
                if have < qty:
                    return self._send_json(400, {
                        "ok": False,
                        "error": f"保有株不足（保有: {have}株、売却要求: {qty}株）",
                    })
                h["qty"] -= qty
                if h["qty"] == 0:
                    del portfolio["holdings"][code]
                portfolio["cash"] = round(portfolio["cash"] + total, 2)

            trade = {"time": now, "code": code, "action": action, "qty": qty, "price": price, "total": total}
            portfolio["trades"].append(trade)
            save_portfolio(portfolio)
            save_cache()
            self._send_json(200, {"ok": True, "trade": trade})

    def _handle_reset(self):
        with lock:
            portfolio["cash"] = portfolio["initial_cash"]
            portfolio["holdings"] = {}
            portfolio["trades"] = []
            save_portfolio(portfolio)
        self._send_json(200, {"ok": True})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    if not PORTFOLIO_FILE.exists():
        save_portfolio(portfolio)
        print(f"portfolio.json を作成しました（初期資金: {INITIAL_CASH:,}円）")
    url = f"http://127.0.0.1:{PORT}/"
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"起動しました: {url}\n終わるときは Ctrl+C を押してください。")
    threading.Timer(0.7, webbrowser.open, [url]).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
