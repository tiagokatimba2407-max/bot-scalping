import os, time, random, threading, ccxt
exchange = ccxt.binance({'enableRateLimit': True})
exchange.urls['api']['public'] = 'https://data-api.binance.vision/api/v3'
exchange.options['defaultType'] = 'spot'
exchange.options['fetchMarkets'] = {'types': ['spot']}
from datetime import datetime
from flask import Flask, render_template_string, jsonify

app = Flask(__name__)

class Bot:
    def __init__(self):
        self.mode = "TESTE"
        self.running = False
        self.balance = 1000.0
        self.daily_pnl = 0.0
        self.consec_losses = 0
        self.history = []

    def leverage(self, atr):
        if atr < 0.3: return 20
        if atr < 0.8: return 10
        if atr < 1.5: return 5
        return 1

    def scan(self):
        coins = ["BTC/USDT","ETH/USDT","SOL/USDT","BNB/USDT","XRP/USDT","DOGE/USDT"]
        best = {"symbol":"BTC","score":0,"price":0,"atr":0.5}
        for c in coins:
            try:
                o = exchange.fetch_ohlcv(c, "1m", limit=20)
                closes = [x[4] for x in o]
                price = closes[-1]
                ema9 = sum(closes[-9:])/9
                ema21 = sum(closes[-21:])/21 if len(closes)>=21 else sum(closes)/len(closes)
                gains = [max(closes[i]-closes[i-1],0) for i in range(1,len(closes))]
                losses = [max(closes[i-1]-closes[i],0) for i in range(1,len(closes))]
                avg_gain = sum(gains[-14:])/14
                avg_loss = sum(losses[-14:])/14 or 0.0001
                rsi = 100 - (100/(1+avg_gain/avg_loss))
                score = 50
                if ema9 > ema21: score += 20
                else: score -= 20
                if 45 < rsi < 65: score += 15
                elif rsi > 75 or rsi < 25: score -= 15
                atr = (max(closes[-14:])-min(closes[-14:]))/price*100
                if score > best["score"]:
                    best = {"symbol":c.split("/")[0],"score":score,"price":price,"atr":atr}
            except Exception as e:
                    print("ERRO SCAN", c, e, flush=True)
                    continue
        return best
    def loop(self):
        self.running = True
        while self.running:
            if self.daily_pnl < -self.balance * 0.03:
                self.running = False
                break
            if self.consec_losses >= 3:
                time.sleep(30)
                self.consec_losses = 0
                continue
            coin = self.scan()
            coin["lev"] = self.leverage(coin.get("atr", 0.5))
            if coin["score"] >= 65:
                risk = self.balance * 0.01
                win = random.random() > 0.45
                pnl = risk * 2 if win else -risk
                self.balance += pnl
                self.daily_pnl += pnl
                self.consec_losses = 0 if win else self.consec_losses + 1
                self.history.append({
                    "time": datetime.now().strftime("%H:%M:%S"),
                    "symbol": coin["symbol"],
                    "lev": coin["lev"],
                    "result": "WIN" if win else "LOSS",
                    "pnl": round(pnl, 2)
                })
            time.sleep(5)

bot = Bot()

HTML = """
<h1>SCALPING AI BOT</h1>
<p>Saldo: <b id="bal">--</b> | Modo: <b id="mode">TESTE</b> | Status: <b id="st">PARADO</b></p>
<button onclick="fetch('/start')" style="background:green;color:white;padding:15px;font-size:18px">LIGAR BOT</button>
<button onclick="fetch('/stop')" style="background:red;color:white;padding:15px;font-size:18px">DESLIGAR</button>
<button onclick="fetch('/toggle')" style="background:orange;padding:15px;font-size:18px">TESTE / REAL</button>
<h2>Historico</h2><div id="hist"></div>
<script>
setInterval(async()=>{
 let d = await (await fetch('/history')).json();
 document.getElementById('bal').innerText='$'+d.balance.toFixed(2);
 document.getElementById('mode').innerText=d.mode;
 document.getElementById('st').innerText=d.running?'A CORRER':'PARADO';
 document.getElementById('hist').innerHTML=d.history.map(h=>`<p>${h.time} ${h.symbol} ${h.lev}x ${h.result} $${h.pnl}</p>`).join('');
},2000);
</script>
"""

@app.route('/')
def index(): return render_template_string(HTML)

@app.route('/start')
def start():
    if not bot.running:
        threading.Thread(target=bot.loop, daemon=True).start()
    return "ok"

@app.route('/stop')
def stop():
    bot.running = False
    return "ok"

@app.route('/toggle')
def toggle():
    bot.mode = "REAL" if bot.mode == "TESTE" else "TESTE"
    bot.running = False
    return "ok"

@app.route('/history')
def history():
    return jsonify(balance=bot.balance, running=bot.running, mode=bot.mode, history=bot.history[-20:])

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 10000)))
