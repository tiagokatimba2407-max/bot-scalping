import os, time, threading, json, math, hmac, hashlib
import urllib.request, urllib.parse, urllib.error
from datetime import datetime, date
from flask import Flask, render_template_string, jsonify

app = Flask(__name__)
FAPI = "https://fapi.binance.com"
API_KEY = os.environ.get("BINANCE_API_KEY", "")
API_SECRET = os.environ.get("BINANCE_API_SECRET", "")
MAX_POSITIONS = 5
COINS = ["BTCUSDT","ETHUSDT","SOLUSDT","BNBUSDT","XRPUSDT","DOGEUSDT",
         "ADAUSDT","AVAXUSDT","LINKUSDT","LTCUSDT","NEARUSDT","ARBUSDT",
         "SUIUSDT","ATOMUSDT","FILUSDT"]
# estrategia: (multiplicador do TP, tempo maximo em segundos)
STRATEGIES = {"TENDENCIA": (1.8, 900), "MOMENTUM": (1.5, 900),
              "REVERSAO": (1.2, 900), "ROMPIMENTO": (1.7, 900),
              "VOLUME": (1.4, 900)}

def http(method, path, params=None, signed=False):
    params = dict(params or {})
    headers = {}
    if signed:
        params["timestamp"] = int(time.time() * 1000)
        params["recvWindow"] = 10000
        qs = urllib.parse.urlencode(params)
        params["signature"] = hmac.new(API_SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest()
        headers["X-MBX-APIKEY"] = API_KEY
    qs = urllib.parse.urlencode(params)
    url = FAPI + path + ("?" + qs if qs else "")
    req = urllib.request.Request(url, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise Exception(f"Binance {e.code}: {e.read().decode()[:200]}")

def ema(vals, n):
    k = 2 / (n + 1)
    e = vals[0]
    for v in vals[1:]:
        e = v * k + e * (1 - k)
    return e

def rsi(closes, n=14):
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i-1]
        gains.append(max(d, 0)); losses.append(max(-d, 0))
    ag = sum(gains[-n:]) / n; al = sum(losses[-n:]) / n
    if al == 0: return 100.0
    return 100 - 100 / (1 + ag / al)

class Bot:
    def __init__(self):
        self.mode = "TESTE"
        self.running = False
        self.test_balance = 1000.0
        self.real_balance = 0.0
        self.daily_pnl = 0.0
        self.day = date.today()
        self.consec_losses = 0
        self.history = []
        self.dataset = []
        self.positions = []
        self.last_error = ""
        self.filters = {}
        self.scan_index = 0
        self.last_scan = 0

    @property
    def balance(self):
        return self.real_balance if self.mode == "REAL" else self.test_balance

    def leverage(self, atr, score):
        if atr < 0.3 and score >= 80: return 20
        if atr < 0.5: return 10
        if atr < 0.8: return 5
        if atr < 1.5: return 3
        return 1

    def load_filters(self):
        if self.filters: return
        info = http("GET", "/fapi/v1/exchangeInfo")
        for s in info["symbols"]:
            f = {x["filterType"]: x for x in s["filters"]}
            if "LOT_SIZE" in f and "PRICE_FILTER" in f:
                self.filters[s["symbol"]] = (float(f["LOT_SIZE"]["stepSize"]),
                                              float(f["PRICE_FILTER"]["tickSize"]),
                                              float(f.get("MIN_NOTIONAL", {}).get("notional", 5)))

    def analyse(self, c, k):
        closes = [float(x[4]) for x in k]
        highs = [float(x[2]) for x in k]
        lows = [float(x[3]) for x in k]
        vols = [float(x[5]) for x in k]
        price = closes[-1]
        trs = [max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1]))
               for i in range(1, len(k))]
        atr = (sum(trs[-14:]) / 14) / price * 100
        e9, e21 = ema(closes, 9), ema(closes, 21)
        r = rsi(closes)
        mom = (price / closes[-6] - 1) * 100
        vol_ratio = vols[-1] / (sum(vols[-21:-1]) / 20) if sum(vols[-21:-1]) else 1
        ema_diff = (e9 - e21) / price * 100
        trend_dir = "LONG" if e9 >= e21 else "SHORT"
        sgn = 1 if trend_dir == "LONG" else -1
        hi20, lo20 = max(highs[-21:-1]), min(lows[-21:-1])
        options = []
        # TENDENCIA: EMA afastadas + RSI a favor
        s = 50 + max(-25, min(25, sgn * ema_diff * 250)) + max(-15, min(15, sgn * (r - 50) * 0.4))
        options.append(("TENDENCIA", trend_dir, s))
        # MOMENTUM: movimento forte nos ultimos 5 min + volume
        m_dir = "LONG" if mom >= 0 else "SHORT"
        s = 50 + max(-30, min(30, abs(mom) * 60)) + max(0, min(15, (vol_ratio - 1) * 7))
        if m_dir != trend_dir: s -= 10
        options.append(("MOMENTUM", m_dir, s))
        # REVERSAO: RSI em extremo, entra contra
        if r <= 35:
            options.append(("REVERSAO", "LONG", 50 + (35 - r) * 1.5))
        elif r >= 65:
            options.append(("REVERSAO", "SHORT", 50 + (r - 65) * 1.5))
        # ROMPIMENTO: preco a furar maximo/minimo de 20 min com volume
        if price >= hi20 and vol_ratio > 1.2:
            options.append(("ROMPIMENTO", "LONG", 65 + min(25, (vol_ratio - 1) * 12)))
        elif price <= lo20 and vol_ratio > 1.2:
            options.append(("ROMPIMENTO", "SHORT", 65 + min(25, (vol_ratio - 1) * 12)))
        # VOLUME: pico de volume com direcao do momentum
        if vol_ratio > 1.8:
            options.append(("VOLUME", m_dir, 55 + min(35, (vol_ratio - 1.8) * 15) + min(10, abs(mom) * 30)))
        strategy, direction, score = max(options, key=lambda x: x[2])
        score = max(0, min(100, score))
        return {"symbol": c, "score": score, "atr": atr,
                "lev": self.leverage(atr, score), "price": price,
                "direction": direction, "strategy": strategy,
                "rsi": round(r, 2), "mom": round(mom, 4),
                "vol_ratio": round(vol_ratio, 3), "ema_diff": round(ema_diff, 4)}

    def scan(self):
        open_symbols = {p["symbol"] for p in self.positions}
        batch = [COINS[(self.scan_index + i) % len(COINS)] for i in range(5)]
        self.scan_index = (self.scan_index + 5) % len(COINS)
        results = []
        for c in batch:
            if c in open_symbols:
                continue
            try:
                k = http("GET", "/fapi/v1/klines", {"symbol": c, "interval": "1m", "limit": 50})
            except Exception as e:
                if "429" in str(e):
                    raise
                continue
            results.append(self.analyse(c, k))
        results.sort(key=lambda x: x["score"], reverse=True)
        return results

    def prices_now(self):
        d = http("GET", "/fapi/v1/ticker/price")
        return {x["symbol"]: float(x["price"]) for x in d}

    def open_position(self, coin):
        entry = coin["price"]
        tp_mult, max_time = STRATEGIES[coin["strategy"]]
        sl_frac = max(coin["atr"] / 100, 0.003)
        tp_frac = sl_frac * tp_mult + 0.0008
        sgn = 1 if coin["direction"] == "LONG" else -1
        sl = entry * (1 - sgn * sl_frac)
        tp = entry * (1 + sgn * tp_frac)
        risk = self.balance * 0.005
        notional = min(risk / (sl_frac + 0.0008), self.balance * 0.15 * coin["lev"])
        qty = notional / entry
        if self.mode == "REAL":
            self.load_filters()
            step, tick, min_notional = self.filters[coin["symbol"]]
            qty = math.floor(qty / step) * step
            if qty * entry < min_notional:
                raise Exception("Valor abaixo do minimo da Binance para " + coin["symbol"])
            sl = round(sl / tick) * tick
            tp = round(tp / tick) * tick
            try:
                http("POST", "/fapi/v1/marginType",
                     {"symbol": coin["symbol"], "marginType": "ISOLATED"}, signed=True)
            except Exception:
                pass
            http("POST", "/fapi/v1/leverage",
                 {"symbol": coin["symbol"], "leverage": coin["lev"]}, signed=True)
            side = "BUY" if sgn == 1 else "SELL"
            close_side = "SELL" if sgn == 1 else "BUY"
            order = http("POST", "/fapi/v1/order",
                         {"symbol": coin["symbol"], "side": side, "type": "MARKET",
                          "quantity": f"{qty:.8f}".rstrip("0").rstrip(".")}, signed=True)
            entry = float(order.get("avgPrice") or entry)
            for typ, px in [("STOP_MARKET", sl), ("TAKE_PROFIT_MARKET", tp)]:
                http("POST", "/fapi/v1/order",
                     {"symbol": coin["symbol"], "side": close_side, "type": typ,
                      "stopPrice": f"{px:.8f}".rstrip("0").rstrip("."),
                      "closePosition": "true", "workingType": "MARK_PRICE"}, signed=True)
            notional = qty * entry
        pos = {"symbol": coin["symbol"], "direction": coin["direction"],
               "strategy": coin["strategy"], "max_time": max_time,
               "lev": coin["lev"], "entry": entry, "sl": sl, "tp": tp,
               "qty": qty, "notional": notional, "opened": time.time(),
               "score": round(coin["score"], 1), "atr": round(coin["atr"], 4),
               "rsi": coin["rsi"], "mom": coin["mom"],
               "vol_ratio": coin["vol_ratio"], "ema_diff": coin["ema_diff"],
               "hour": datetime.now().hour, "last_check": 0}
        self.positions.append(pos)
        print("ABRIU", self.mode, pos, flush=True)

    def close_position(self, p, exit_price, reason):
        sgn = 1 if p["direction"] == "LONG" else -1
        if self.mode == "REAL":
            time.sleep(2)
            inc = http("GET", "/fapi/v1/income",
                       {"symbol": p["symbol"], "limit": 20,
                        "startTime": int(p["opened"] * 1000) - 5000}, signed=True)
            pnl = sum(float(i["income"]) for i in inc
                      if i["incomeType"] in ("REALIZED_PNL", "COMMISSION"))
            try:
                http("DELETE", "/fapi/v1/allOpenOrders", {"symbol": p["symbol"]}, signed=True)
            except Exception:
                pass
            self.refresh_real_balance()
        else:
            pnl = sgn * (exit_price - p["entry"]) / p["entry"] * p["notional"]
            pnl -= p["notional"] * 0.0004 * 2
            self.test_balance += pnl
        self.daily_pnl += pnl
        win = pnl > 0
        self.consec_losses = 0 if win else self.consec_losses + 1
        self.history.append({
            "time": datetime.now().strftime("%H:%M:%S"),
            "symbol": p["symbol"].replace("USDT", "/USDT") + " " + p["direction"] + " " + p["strategy"],
            "lev": p["lev"],
            "result": ("WIN" if win else "LOSS") + " " + reason,
            "pnl": round(pnl, 2)
        })
        self.dataset.append({
            "symbol": p["symbol"], "direction": p["direction"], "strategy": p["strategy"],
            "lev": p["lev"], "score": p["score"], "atr": p["atr"], "rsi": p["rsi"],
            "mom": p["mom"], "vol_ratio": p["vol_ratio"], "ema_diff": p["ema_diff"],
            "hour": p["hour"], "duration_s": int(time.time() - p["opened"]),
            "reason": reason, "win": 1 if win else 0, "pnl": round(pnl, 2)
        })
        print("FECHOU", p["symbol"], p["strategy"], reason, round(pnl, 2), flush=True)
        if p in self.positions:
            self.positions.remove(p)

    def refresh_real_balance(self):
        acc = http("GET", "/fapi/v2/account", signed=True)
        self.real_balance = float(acc["totalWalletBalance"])

    def monitor(self, p, price):
        sgn = 1 if p["direction"] == "LONG" else -1
        if self.mode == "REAL":
            if time.time() - p["last_check"] >= 10:
                p["last_check"] = time.time()
                pos = http("GET", "/fapi/v2/positionRisk", {"symbol": p["symbol"]}, signed=True)
                amt = float(pos[0]["positionAmt"]) if pos else 0
                if amt == 0:
                    self.close_position(p, price, "TP/SL")
                    return True
        else:
            if sgn * (price - p["tp"]) >= 0:
                self.close_position(p, p["tp"], "TP"); return True
            if sgn * (p["sl"] - price) >= 0:
                self.close_position(p, p["sl"], "SL"); return True
        if time.time() - p["opened"] > p["max_time"]:
            if self.mode == "REAL":
                side = "SELL" if sgn == 1 else "BUY"
                http("POST", "/fapi/v1/order",
                     {"symbol": p["symbol"], "side": side, "type": "MARKET",
                      "closePosition": "true"}, signed=True)
            self.close_position(p, price, "TEMPO")
            return True
        return False

    def loop(self):
        while self.running:
            try:
                if date.today() != self.day:
                    self.day = date.today(); self.daily_pnl = 0.0
                if self.positions:
                    prices = self.prices_now()
                    for p in list(self.positions):
                        if p["symbol"] in prices:
                            self.monitor(p, prices[p["symbol"]])
                if len(self.positions) >= MAX_POSITIONS:
                    time.sleep(2)
                    continue
                if self.daily_pnl < -self.balance * 0.03:
                    if self.positions:
                        time.sleep(2)
                        continue
                    self.running = False
                    self.last_error = "Parou: limite de perda diaria de 3%"
                    break
                if self.consec_losses >= 3:
                    time.sleep(300)
                    self.consec_losses = 0
                    continue
                if time.time() - self.last_scan < 7:
                    time.sleep(2)
                    continue
                self.last_scan = time.time()
                candidates = self.scan()
                self.last_error = ""
                if candidates:
                    best = candidates[0]
                    print("SCAN", best["symbol"], round(best["score"], 1), best["strategy"],
                          best["direction"], "ATR", round(best["atr"], 3),
                          "abertas", len(self.positions), flush=True)
                for coin in candidates:
                    if len(self.positions) >= MAX_POSITIONS:
                        break
                    same_dir = sum(1 for p in self.positions if p["direction"] == coin["direction"])
                    used = {p["strategy"] for p in self.positions}
                    if (coin["score"] >= 80 and same_dir < 3
                            and coin["strategy"] not in used and coin["atr"] >= 0.12):
                        self.open_position(coin)
                time.sleep(2)
            except Exception as e:
                self.last_error = str(e)
                print("ERRO", e, flush=True)
                time.sleep(60 if "429" in str(e) else 30)

bot = Bot()

HTML = """
<h1>SCALPING AI BOT</h1>
<p>Saldo: <b id="bal">--</b> | Modo: <b id="mode">TESTE</b> | Status: <b id="st">PARADO</b></p>
<button onclick="fetch('/start')" style="background:green;color:white;padding:15px;font-size:18px">LIGAR BOT</button>
<button onclick="fetch('/stop')" style="background:red;color:white;padding:15px;font-size:18px">DESLIGAR</button>
<button onclick="fetch('/toggle')" style="background:orange;padding:15px;font-size:18px">TESTE / REAL</button>
<p id="pos"></p><p id="err" style="color:red"></p>
<h2>Historico</h2><div id="hist"></div>
<script>
setInterval(async()=>{
 let d = await (await fetch('/history')).json();
 document.getElementById('bal').innerText='$'+d.balance.toFixed(2);
 document.getElementById('mode').innerText=d.mode;
 document.getElementById('st').innerText=d.running?'A CORRER':'PARADO';
 document.getElementById('pos').innerText=d.positions.length?d.positions.map(p=>'Aberto: '+p.symbol+' '+p.direction+' '+p.strategy+' '+p.lev+'x entrada '+p.entry+' TP '+p.tp.toFixed(4)+' SL '+p.sl.toFixed(4)).join(' | '):'Sem posicao aberta';
 document.getElementById('err').innerText=d.error||'';
 document.getElementById('hist').innerHTML=d.history.map(h=>`<p>${h.time} ${h.symbol} ${h.lev}x ${h.result} $${h.pnl}</p>`).join('');
},2000);
</script>
"""

@app.route('/')
def index(): return render_template_string(HTML)

@app.route('/start')
def start():
    if not bot.running:
        bot.running = True
        threading.Thread(target=bot.loop, daemon=True).start()
    return "ok"

@app.route('/stop')
def stop():
    bot.running = False
    return "ok"

@app.route('/toggle')
def toggle():
    if bot.positions:
        bot.last_error = "Fecha as posicoes abertas antes de trocar de modo"
        return "ok"
    if bot.mode == "TESTE":
        if not API_KEY or not API_SECRET:
            bot.last_error = "REAL bloqueado: faltam BINANCE_API_KEY e BINANCE_API_SECRET no Render"
            return "ok"
        try:
            bot.refresh_real_balance()
        except Exception as e:
            bot.last_error = "REAL bloqueado: " + str(e)
            return "ok"
        bot.mode = "REAL"
    else:
        bot.mode = "TESTE"
    bot.running = False
    bot.daily_pnl = 0.0
    bot.consec_losses = 0
    return "ok"

@app.route('/history')
def history():
    return jsonify(balance=bot.balance, running=bot.running, mode=bot.mode,
                   history=bot.history[-20:], positions=bot.positions, error=bot.last_error)

@app.route('/dataset')
def dataset():
    return jsonify(total=len(bot.dataset), trades=bot.dataset)

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 10000)))
