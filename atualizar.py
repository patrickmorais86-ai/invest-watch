"""Busca preços e fundamentos (Yahoo Finance), calcula indicadores, grava dados.json e cria alertas."""
import json, math, os, re, sys, urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import pandas as pd

SP = ZoneInfo("America/Sao_Paulo")

# Premissas do preço máximo (podem ser alteradas aqui)
K_BR, G_BR = 0.15, 0.05     # retorno exigido e crescimento dos dividendos (Brasil)
MARGEM = 0.15               # margem de segurança
Y_PADRAO = 6.12             # juro Moody's Aaa em 23/12/2026 (%), usado se o FRED falhar
DY_FII, PL_FII, PVP_FII = 0.07, 10, 1.0   # FIIs: dividendos mínimos, P/L e P/VP máximos
G_EXT = {"MSFT": 12, "AAPL": 8, "NVDA": 15, "V": 10, "AMZN": 12}  # crescimento anual assumido (%)

def teto_brasil(dpa):
    """Gordon: D x (1+g) / (k-g), com margem de segurança."""
    return None if not dpa or dpa <= 0 else dpa * (1 + G_BR) / (K_BR - G_BR) * (1 - MARGEM)

def teto_exterior(lpa, g, y):
    """Graham revisada: LPA x (8,5+2g) x 4,4/Y, com margem de segurança."""
    return None if not lpa or lpa <= 0 else lpa * (8.5 + 2 * g) * 4.4 / y * (1 - MARGEM)

def teto_fii(dpa, vpa, lpa=None):
    """Maior preço que atende P/VP, dividendos e P/L (este só quando há dado)."""
    if not dpa or dpa <= 0 or not vpa or vpa <= 0:
        return None
    limites = [vpa * PVP_FII, dpa / DY_FII]
    if lpa and lpa > 0:
        limites.append(lpa * PL_FII)
    return min(limites)

def juro_aaa():
    try:
        with urllib.request.urlopen("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DAAA", timeout=20) as r:
            linhas = r.read().decode().strip().splitlines()[1:]
        for linha in reversed(linhas):
            data, v = linha.split(",")[:2]
            if num(v) and 2 < float(v) < 12:
                return float(v), data
    except Exception as e:
        print("FRED indisponível:", e)
    return Y_PADRAO, "2026-12-23"

def ressalvas(r):
    """Sinais nos números de que a queda pode ter motivo além do gráfico."""
    s, f = [], r.get("fund") or {}
    velas = (r.get("semanal") or {}).get("candles") or []
    if velas:
        topo = max(v[1] for v in velas[-52:])
        if topo and r["preco"] <= topo * 0.75:
            s.append(f"caiu {1 - r['preco'] / topo:.0%} desde a máxima de 52 semanas")
    mm = (r.get("diario") or {}).get("mm200")
    if mm and r["preco"] < mm:
        s.append("está abaixo da média de 200 dias")
    testes = [("crescLucro", lambda v: v < -0.10, "lucro em queda"), ("crescReceita", lambda v: v < -0.05, "receita em queda"),
              ("margem", lambda v: v < 0, "prejuízo"), ("payout", lambda v: v > 1, "distribui mais do que lucra"),
              ("divida", lambda v: v > 200, "dívida alta"), ("score", lambda v: v < 60, "nota de fundamentos baixa")]
    s += [texto for campo, ruim, texto in testes if f.get(campo) is not None and ruim(f[campo])]
    if r.get("tipo") == "fii":
        if r.get("pvp") and r["pvp"] < 0.8:
            s.append("desconto grande sobre o patrimônio")
        if r.get("dy") and r["dy"] > 0.15:
            s.append("rendimento alto demais, pode não se repetir")
    return s

def avaliar(r):
    """Ponto de aporte = preço até o máximo E estocástico semanal abaixo de 20 ou reversão."""
    teto = r.get("teto")
    barato = teto is not None and r["preco"] <= teto
    tecnico = r["sinal"] in ("entrada", "atencao")
    if teto is None:
        motivo = "ETF não tem cálculo automático" if r.get("tipo") == "etf" else "sem dados para calcular o preço máximo"
    elif not barato:
        motivo = "preço acima do máximo"
    elif not tecnico:
        motivo = "preço bom, mas sem sinal do estocástico semanal"
    else:
        motivo = "preço até o máximo e " + ("reversão confirmada" if r["sinal"] == "entrada" else "estocástico semanal abaixo de 20")
    r["ressalvas"] = ressalvas(r)
    if barato and tecnico and r["ressalvas"]:
        motivo = "compra com ressalvas: " + ", ".join(r["ressalvas"]) + ". Veja o motivo da queda antes"
    r["aporte"], r["motivo"] = barato and tecnico, motivo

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
        "candles": [[round(float(x), 2) for x in v] for v in df[["Open", "High", "Low", "Close"]].tail(120).values],
        "serie21": serie(medias[21]), "serie50": serie(medias[50]),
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
        "crescReceita": rec, "crescLucro": luc, "dy": dy, "payout": payout, "divida": None if fin else divida,
    }

def baixar(a, agora, y):
    import yfinance as yf
    acao = yf.Ticker(a["t"] + ".SA")
    df = acao.history(period="7y", auto_adjust=False).dropna(subset=["Open", "High", "Low", "Close"])
    if df.empty:
        raise RuntimeError("sem histórico")
    df.index = df.index.tz_localize(None).normalize()
    w = semanal(df, agora)
    r = {
        "t": a["t"], "n": a["n"], "bdr": "origem" in a,
        "tipo": a.get("tipo") or ("bdr" if "origem" in a else "acao"),
        "data": df.index[-1].strftime("%d/%m/%Y"), "preco": float(df.Close.iloc[-1]),
        "var": float(df.Close.iloc[-1] / df.Close.iloc[-2] - 1) if len(df) > 1 else None,
        "diario": bloco(df), "semanal": bloco(w), "sinal": sinal(w),
        "semana": w.index[-1].strftime("%d/%m/%Y") if len(w) else None,
        "fund": None, "teto": None, "conta": None,
    }
    try:  # falha nos fundamentos não derruba o preço
        base = yf.Ticker(a["origem"]) if "origem" in a else acao
        info = base.info
        div = base.dividends
        preco_base = num(info.get("currentPrice")) or num(info.get("previousClose"))
        dy = None
        if preco_base:
            dy = float(div[div.index >= pd.Timestamp.now(tz=div.index.tz) - timedelta(days=365)].sum()) / preco_base if len(div) else 0.0
        if a["n"] == a["t"]:
            r["n"] = info.get("shortName") or info.get("longName") or a["t"]
        if r["tipo"] in ("acao", "bdr"):
            r["fund"] = fundamentos(info, dy, "origem" in a)
        if r["tipo"] == "etf":
            pass
        elif r["tipo"] == "fii":
            preco_base = preco_base or r["preco"]
            pagos = div[div.index >= pd.Timestamp.now(tz=div.index.tz) - timedelta(days=365)] if len(div) else div
            dpa = float(pagos.sum()) if len(div) else None
            vpa = num(a.get("vpa")) or num(info.get("bookValue"))
            if not vpa or not 0.5 < r["preco"] / vpa < 1.8:  # descarta valor patrimonial implausível
                vpa = None
            lpa = num(info.get("trailingEps"))
            lpa = lpa if lpa and lpa > 0 else None
            r["dpa"], r["dy"] = dpa, (dpa / r["preco"] if dpa else None)
            r["pvp"] = r["preco"] / vpa if vpa else None
            r["pl"] = r["preco"] / lpa if lpa else None
            r["teto"] = teto_fii(dpa, vpa, lpa)
            if r["teto"]:
                r["conta"] = f"FII: menor entre valor patrimonial R$ {vpa:.2f} (P/VP 1), R$ {dpa:.2f} / {DY_FII:.2f} (dividendos 7%)" + (
                    f" e R$ {lpa:.2f} x {PL_FII} (P/L 10)" if lpa else ". P/L sem dado, não verificado")
            else:
                r["conta"] = "Falta o valor patrimonial ou o histórico de dividendos na fonte"
        elif "origem" in a:
            lpa, g = num(info.get("trailingEps")), a.get("g", G_EXT.get(a["origem"], 8))
            teto_us = teto_exterior(lpa, g, y)
            if teto_us and preco_base:  # converte pela relação entre o BDR e a ação original
                r["teto"] = r["preco"] * teto_us / preco_base
                r["conta"] = f"Graham: LPA US$ {lpa:.2f} x (8,5 + 2x{g}) x 4,4 / {y:.2f} x {1-MARGEM:.2f} = US$ {teto_us:.2f}, convertido para o BDR"
        elif dy:
            dpa = dy * preco_base
            r["teto"] = teto_brasil(dpa)
            r["conta"] = f"Gordon: R$ {dpa:.2f} x {1+G_BR:.2f} / ({K_BR:.2f} - {G_BR:.2f}) x {1-MARGEM:.2f}"
            if dy < 0.04:
                r["conta"] += ". Atenção: paga poucos dividendos, o modelo tende a subestimar"
            elif dy > 0.10:
                r["conta"] += ". Atenção: dividendos muito altos podem não se repetir"
    except Exception as e:
        print("Fundamentos", a["t"], e)
    if a.get("teto"):  # preço máximo definido manualmente em ativos.json
        r["teto"], r["conta"] = float(a["teto"]), "Definido manualmente em ativos.json"
    avaliar(r)
    return r

def github(metodo, caminho, corpo=None):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}{caminho}",
        data=json.dumps(corpo).encode() if corpo else None, method=metodo,
        headers={"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"], "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req) as resp:
        return json.load(resp)

def alertar(ativos):
    """Abre um aviso ao entrar no ponto de aporte; comenta e fecha ao sair."""
    if not os.environ.get("GITHUB_TOKEN"):
        return
    abertos = {i["title"]: i["number"] for i in github("GET", "/issues?state=open&per_page=100")}
    dono = os.environ["GITHUB_REPOSITORY"].split("/")[0]
    for a in ativos:
        if a.get("antigo") or a.get("teto") is None:
            continue
        titulo = f"Ponto de aporte: {a['t']}"
        texto = f"@{dono} {a['t']}: preço R$ {a['preco']:.2f}, máximo R$ {a['teto']:.2f}. {a['motivo'][:1].upper() + a['motivo'][1:]}."
        if a["aporte"] and titulo not in abertos:
            github("POST", "/issues", {"title": titulo, "body": texto + " Não é ordem de compra: confira antes."})
        elif not a["aporte"] and titulo in abertos:
            n = abertos[titulo]
            github("POST", f"/issues/{n}/comments", {"body": "Esperar para aportar. " + texto})
            github("PATCH", f"/issues/{n}", {"state": "closed"})

def alertar_swing(ativos):
    """Swing: avisa quando o %K semanal fica abaixo de 20 (entrada) ou acima de 70 (saída)."""
    if not os.environ.get("GITHUB_TOKEN"):
        return
    abertos = {i["title"]: i["number"] for i in github("GET", "/issues?state=open&per_page=100")}
    dono = os.environ["GITHUB_REPOSITORY"].split("/")[0]
    for a in ativos:
        k = a.get("semanal", {}).get("k")
        if a.get("antigo") or k is None or a.get("tipo") == "fii":
            continue
        for nome, ativo in (("entrada", k < 20), ("saída", k > 70)):
            titulo = f"Swing {nome}: {a['t']}"
            if ativo and titulo not in abertos:
                github("POST", "/issues", {"title": titulo, "body":
                    f"@{dono} {a['t']}: %K semanal {k:.1f}, preço R$ {a['preco']:.2f}. Confira antes de operar."})
            elif not ativo and titulo in abertos:
                github("PATCH", f"/issues/{abertos[titulo]}", {"state": "closed"})

def pedidos():
    """Pedidos abertos pelo dono do repositório: 'Adicionar: XXXX3' ou 'Remover: XXXX3'."""
    if not os.environ.get("GITHUB_TOKEN"):
        return []
    dono = os.environ["GITHUB_REPOSITORY"].split("/")[0].lower()
    saida = []
    for i in reversed(github("GET", "/issues?state=open&per_page=100")):
        m = re.fullmatch(r"(Adicionar|Remover): ([A-Z0-9]{4}\d{1,2})", i["title"].strip())
        if m and i["user"]["login"].lower() == dono and "pull_request" not in i:
            saida.append((i["number"], m[1], m[2], i.get("body") or ""))
    return saida

def aplicar(lista, fila):
    for _, acao, t, corpo in fila:
        if acao == "Remover":
            lista = [a for a in lista if a["t"] != t]
        elif all(a["t"] != t for a in lista):
            tipo = re.search(r"tipo=(acao|bdr|fii|etf)", corpo)
            novo = {"t": t, "n": t, "tipo": tipo[1] if tipo else "acao"}
            origem = re.search(r"origem=([A-Z.\-]{1,8})", corpo)
            if novo["tipo"] == "bdr" and origem:
                novo["origem"] = origem[1]
            lista.append(novo)
    return lista

def responder(fila, obtidos):
    for numero, acao, t, _ in fila:
        ok = acao == "Remover" or t in obtidos
        texto = ("Removido." if acao == "Remover" else "Adicionado." if ok
                 else "Não encontrei cotações para esse código. Confira e peça de novo.")
        github("POST", f"/issues/{numero}/comments", {"body": texto})
        github("PATCH", f"/issues/{numero}", {"state": "closed"})

def main():
    agora = datetime.now(SP)
    lista = json.load(open("ativos.json", encoding="utf-8"))
    try:
        fila = pedidos()
    except Exception as e:
        print("Pedidos não lidos:", e)
        fila = []
    lista = aplicar(lista, fila)
    try:
        antigos = {a["t"]: a for a in json.load(open("dados.json", encoding="utf-8"))["ativos"]}
    except (OSError, ValueError, KeyError):
        antigos = {}
    saida, falhas = [], []
    y, y_data = juro_aaa()
    for a in lista:
        try:
            saida.append(baixar(a, agora, y))
        except Exception as e:
            print("ERRO", a["t"], e)
            falhas.append(a["t"])
            if a["t"] in antigos:
                saida.append({**antigos[a["t"]], "antigo": True})
    if len(falhas) == len(lista):
        sys.exit("Nenhum ativo atualizado. dados.json não foi alterado.")
    obtidos = {a["t"] for a in saida}
    if fila:  # guarda a lista nova; código sem cotação não entra
        novos = {p[2] for p in fila if p[1] == "Adicionar"}
        lista = [a for a in lista if a["t"] not in novos or a["t"] in obtidos]
        with open("ativos.json", "w", encoding="utf-8") as f:
            f.write("[\n" + ",\n".join(" " + json.dumps(a, ensure_ascii=False) for a in lista) + "\n]\n")
    with open("dados.json", "w", encoding="utf-8") as f:
        json.dump({"atualizado": agora.strftime("%d/%m/%Y %H:%M"), "falhas": falhas, "juro": y, "juroData": y_data, "ativos": saida},
                  f, ensure_ascii=False, allow_nan=False)
    try:
        alertar(saida)
        alertar_swing(saida)
    except Exception as e:
        print("Alertas não enviados:", e)
    if fila:
        responder(fila, obtidos)

if __name__ == "__main__":
    main()
