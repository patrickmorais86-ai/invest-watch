"""Busca preços e fundamentos (Yahoo Finance), calcula indicadores, grava dados.json e cria alertas."""
import json, math, os, sys, urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import pandas as pd

SP = ZoneInfo("America/Sao_Paulo")

def num(x):
    try:
        x = float(x)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None

def estocastico(df):
    """Estocástico lento 14,3,3."""
    lo, hi = df.Low.rolling(14).min(), df.High.rolling(14).max()
    rapido = 100 * (df.Close - lo) / (hi - lo).replace(0, float("nan"))
    k = rapido.rolling(3).mean()
    return k, k.rolling(3).mean()

def rsi(c, n=14):
    """RSI de Wilder (média inicial simples)."""
    d = c.diff().dropna()
    if len(d) < n:
        return None
    g, p = d.clip(lower=0).tolist(), (-d.clip(upper=0)).tolist()
    mg, mp = sum(g[:n]) / n, sum(p[:n]) / n
    for i in range(n, len(g)):
        mg, mp = (mg * (n - 1) + g[i]) / n, (mp * (n - 1) + p[i]) / n
    return 100.0 if mp == 0 else 100 - 100 / (1 + mg / mp)

def semanal(df, agora):
    """Candles semanais, somente semanas já encerradas (sexta após 18h)."""
    w = df.resample("W-FRI").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}).dropna()
    fechada = [agora >= datetime(i.year, i.month, i.day, 18, tzinfo=SP) for i in w.index]
    return w[fechada]

def bloco(df):
    k, d = estocastico(df)
    medias = {m: df.Close.rolling(m).mean() for m in (21, 50, 200)}
    u = lambda s: num(s.iloc[-1]) if len(s) else None
    serie = lambda s: [None if num(v) is None else round(float(v), 2) for v in s.tail(120)]
    return {
        "k": u(k), "d": u(d), "rsi": num(rsi(df.Close)),
        "mm21": u(medias[21]), "mm50": u(medias[50]), "mm200": u(medias[200]),
        "vol": u(df.Volume), "volMedio": num(df.Volume.tail(20).mean()),
        "datas": [i.strftime("%d/%m/%y") for i in df.index[-120:]],
        "preco": serie(df.Close), "serie21": serie(medias[21]), "serie50": serie(medias[50]),
        "serie200": serie(medias[200]), "serieK": serie(k), "serieD": serie(d),
    }

def sinal(df):
    """'entrada' = sinal técnico confirmado; 'atencao' = sobrevendido sem confirmação."""
    k, d = estocastico(df)
    k, d = k.dropna(), d.dropna()
    if len(d) < 3:
        return "indisponivel"
    a, b, c = k.iloc[-1], k.iloc[-2], k.iloc[-3]
    saiu_da_zona = a >= 20 and (b < 20 or c < 20) and a > d.iloc[-1]
    cruzou = a < 20 and a > d.iloc[-1] and b <= d.iloc[-2]
    if saiu_da_zona or cruzou:
        return "entrada"
    return "atencao" if a < 20 else "nenhum"

def nota(v, ruim, bom):
    """0 a 100 entre o valor ruim e o bom."""
    v = num(v)
    return None if v is None else max(0, min(100, 100 * (v - ruim) / (bom - ruim)))

def media(*xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None

def fundamentos(i, dy, exterior):
    fin = i.get("sector") == "Financial Services"
    pl, pvp, ev = num(i.get("trailingPE")), num(i.get("priceToBook")), num(i.get("enterpriseToEbitda"))
    roe, margem = num(i.get("returnOnEquity")), num(i.get("profitMargins"))
    rec, luc = num(i.get("revenueGrowth")), num(i.get("earningsGrowth"))
    divida, liq = num(i.get("debtToEquity")), num(i.get("currentRatio"))
    fcf, valor, payout = num(i.get("freeCashflow")), num(i.get("marketCap")), num(i.get("payoutRatio"))
    pl = pl if pl and pl > 0 else None
    pvp = pvp if pvp and 0 < pvp < 100 else None
    ev = ev if ev and ev > 0 else None
    fy = None if fin or fcf is None or not valor else fcf / valor
    saude = None if fin else media(nota(divida, 200, 30), nota(liq, 0.8, 2))
    if exterior:
        partes = [
            (25, media(nota(pl, 45, 15), None if fin else nota(ev, 30, 10), nota(fy, 0, 0.06))),
            (20, media(nota(roe, 0.05, 0.30), nota(margem, 0.03, 0.25))),
            (20, media(nota(rec, -0.05, 0.20), nota(luc, -0.10, 0.25))),
            (15, nota(fy, 0, 0.05)),
            (10, saude),
            (10, None),  # vantagem competitiva: avaliação manual
        ]
    else:
        sustent = None if payout is None else (100 if 0 <= payout <= 0.8 else 50 if payout <= 1 else 0)
        partes = [
            (25, media(nota(pl, 25, 7), nota(pvp, 4, 1), None if fin else nota(ev, 14, 5))),
            (20, media(nota(roe, 0.05, 0.22), nota(margem, 0.03, 0.20))),
            (15, media(nota(rec, -0.05, 0.15), nota(luc, -0.15, 0.20))),
            (15, saude),
            (10, None if fin or fcf is None else (100 if fcf > 0 else 0)),
            (10, media(nota(dy, 0, 0.08), sustent)),
            (5, None),  # governança: avaliação manual
        ]
    peso = sum(p for p, v in partes if v is not None)
    total = sum(p * v for p, v in partes if v is not None)
    return {
        "score": round(total / peso) if peso else None, "cobertura": peso,
        "modelo": "Exterior" if exterior else "Brasil", "setor": i.get("sector"),
        "pl": pl, "pvp": pvp, "ev": None if fin else ev, "roe": roe, "margem": margem,
        "crescReceita": rec, "crescLucro": luc, "dy": dy, "payout": payout,
    }

def baixar(a, agora):
    import yfinance as yf
    acao = yf.Ticker(a["t"] + ".SA")
    df = acao.history(period="7y", auto_adjust=False).dropna(subset=["Open", "High", "Low", "Close"])
    if df.empty:
        raise RuntimeError("sem histórico")
    df.index = df.index.tz_localize(None).normalize()
    w = semanal(df, agora)
    r = {
        "t": a["t"], "n": a["n"], "bdr": "origem" in a,
        "data": df.index[-1].strftime("%d/%m/%Y"), "preco": float(df.Close.iloc[-1]),
        "var": float(df.Close.iloc[-1] / df.Close.iloc[-2] - 1) if len(df) > 1 else None,
        "diario": bloco(df), "semanal": bloco(w), "sinal": sinal(w),
        "semana": w.index[-1].strftime("%d/%m/%Y") if len(w) else None,
        "fund": None,
    }
    try:  # falha nos fundamentos não derruba o preço
        base = yf.Ticker(a["origem"]) if "origem" in a else acao
        info = base.info
        div = base.dividends
        preco_base = num(info.get("currentPrice")) or num(info.get("previousClose"))
        dy = None
        if preco_base:
            dy = float(div[div.index >= pd.Timestamp.now(tz=div.index.tz) - timedelta(days=365)].sum()) / preco_base if len(div) else 0.0
        r["fund"] = fundamentos(info, dy, "origem" in a)
    except Exception as e:
        print("Fundamentos", a["t"], e)
    return r

def github(metodo, caminho, corpo=None):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}{caminho}",
        data=json.dumps(corpo).encode() if corpo else None, method=metodo,
        headers={"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"], "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req) as resp:
        return json.load(resp)

def alertar(ativos):
    if not os.environ.get("GITHUB_TOKEN"):
        return
    existentes = {i["title"] for i in github("GET", "/issues?state=all&per_page=100")}
    dono = os.environ["GITHUB_REPOSITORY"].split("/")[0]
    for a in ativos:
        k = a["semanal"]["k"]
        if a.get("antigo") or k is None or a["sinal"] not in ("atencao", "entrada"):
            continue
        tipo = "Sinal confirmado" if a["sinal"] == "entrada" else "Atenção"
        titulo = f"{tipo}: {a['t']} na semana de {a['semana']}"
        if titulo not in existentes:
            github("POST", "/issues", {"title": titulo, "body":
                f"@{dono} Estocástico lento semanal de {a['t']}: %K {k:.1f}. "
                "Não é ordem de compra: confira os fundamentos e o preço."})

def main():
    agora = datetime.now(SP)
    lista = json.load(open("ativos.json", encoding="utf-8"))
    try:
        antigos = {a["t"]: a for a in json.load(open("dados.json", encoding="utf-8"))["ativos"]}
    except (OSError, ValueError, KeyError):
        antigos = {}
    saida, falhas = [], []
    for a in lista:
        try:
            saida.append(baixar(a, agora))
        except Exception as e:
            print("ERRO", a["t"], e)
            falhas.append(a["t"])
            if a["t"] in antigos:
                saida.append({**antigos[a["t"]], "antigo": True})
    if len(falhas) == len(lista):
        sys.exit("Nenhum ativo atualizado. dados.json não foi alterado.")
    with open("dados.json", "w", encoding="utf-8") as f:
        json.dump({"atualizado": agora.strftime("%d/%m/%Y %H:%M"), "falhas": falhas, "ativos": saida},
                  f, ensure_ascii=False, allow_nan=False)
    try:
        alertar(saida)
    except Exception as e:
        print("Alertas não enviados:", e)

if __name__ == "__main__":
    main()
