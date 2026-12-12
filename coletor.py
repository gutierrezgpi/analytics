"""Analytics simples para sites estáticos: recebe as visitas e mostra o painel.

Rotas:
    POST /coletar   recebe uma visita enviada pelo snippet do site
    GET  /          painel (protegido por senha)

Variáveis de ambiente:
    ANALYTICS_SENHA    senha do painel (sem ela, o painel fica desligado)
    ANALYTICS_ORIGEM   site autorizado a enviar visitas, ex.: https://www.exemplo.com
                       (sem ela, a coleta fica desligada)
"""
import hmac
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from flask import Flask, Response, abort, render_template, request

BASE_DIR = Path(__file__).resolve().parent

# O servidor pode rodar em outro fuso (geralmente UTC). Gravamos no horário de Brasília para
# que "visitas por dia" siga o dia daqui (UTC-3 fixo: não há horário de verão).
BRASILIA = timezone(timedelta(hours=-3))

# Identificadores de clique criados por redes de anúncios. São únicos por pessoa
# ou clique, então são descartados para não guardar nada que identifique alguém.
PARAMETROS_IGNORADOS = {
    "fbclid", "gclid", "gbraid", "wbraid", "dclid", "msclkid", "ttclid", "twclid",
    "li_fat_id", "igshid", "yclid", "mc_eid",
}

PERIODOS = (7, 30, 90)  # opções de dias no painel
LIMITE_LINHAS = 20      # máximo de linhas em cada tabela do painel
MESES_GUARDADOS = 12    # visitas mais antigas que isso são apagadas

ESQUEMA = """
CREATE TABLE IF NOT EXISTS visita (
    id           INTEGER PRIMARY KEY,
    quando       TEXT NOT NULL,             -- 'AAAA-MM-DD HH:MM:SS', horário de Brasília
    pagina       TEXT NOT NULL,             -- só o caminho, ex.: /produto/
    referrer     TEXT NOT NULL DEFAULT '',  -- de onde veio, sem os parâmetros
    utm_source   TEXT NOT NULL DEFAULT '',
    utm_medium   TEXT NOT NULL DEFAULT '',
    utm_campaign TEXT NOT NULL DEFAULT '',
    utm_content  TEXT NOT NULL DEFAULT '',
    parametros   TEXT NOT NULL DEFAULT '{}', -- todos os parâmetros GET, em JSON
    tela         TEXT NOT NULL DEFAULT ''   -- ex.: 1920x1080
);
CREATE INDEX IF NOT EXISTS ix_visita_quando ON visita (quando);
"""

app = Flask(__name__)
app.config.update(
    BANCO=BASE_DIR / "dados" / "visitas.db3",
    ORIGEM=os.environ.get("ANALYTICS_ORIGEM", ""),
    SENHA=os.environ.get("ANALYTICS_SENHA", ""),
    MAX_CONTENT_LENGTH=8 * 1024,  # uma visita tem poucas centenas de bytes
)


# ----- Banco -----

def conectar():
    """Abre o banco, criando a pasta e a tabela no primeiro uso."""
    banco = Path(app.config["BANCO"])
    banco.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(banco)
    conn.row_factory = sqlite3.Row
    conn.executescript(ESQUEMA)
    return conn


def apagar_antigas(conn):
    """Apaga as visitas vencidas. Roda a cada visita gravada e ao abrir o painel."""
    agora = datetime.now(BRASILIA).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        "DELETE FROM visita WHERE quando < datetime(?, ?)",
        (agora, f"-{MESES_GUARDADOS} months"),
    )


# ----- Limpeza do que chega do navegador -----

def texto(valor, limite=200):
    """Aceita só texto, sem espaços nas pontas e com tamanho limitado."""
    return valor.strip()[:limite] if isinstance(valor, str) else ""


def limpar_pagina(valor):
    """Só o caminho; /index.html e / contam como a mesma página."""
    pagina = re.split(r"[?#]", texto(valor), maxsplit=1)[0]
    return re.sub(r"/index\.html$", "/", pagina)


def limpar_referrer(valor):
    """Guarda site e caminho, sem parâmetros (podem conter dados pessoais)."""
    try:
        url = urlsplit(texto(valor, 2000))
        site = url.hostname or ""
    except ValueError:  # endereço malformado
        return ""
    return (site + url.path.rstrip("/"))[:200] if site else ""


def ler_parametros(valor):
    """'?utm_source=x&a=1' -> {'utm_source': 'x', 'a': '1'}, sem IDs de clique."""
    pares = parse_qsl(texto(valor, 2000).lstrip("?"))
    parametros = {}
    for chave, conteudo in pares[:30]:
        chave = texto(chave, 50).lower()
        if chave and chave not in PARAMETROS_IGNORADOS:
            parametros[chave] = texto(conteudo)
    return parametros


# ----- Coleta -----

@app.post("/coletar")
def coletar():
    if not app.config["ORIGEM"]:
        abort(503, "Coleta desligada: defina a variável ANALYTICS_ORIGEM.")
    # Só grava visitas do site configurado.
    if request.headers.get("Origin") != app.config["ORIGEM"]:
        abort(403)

    # force=True: o snippet envia como text/plain, o que evita a requisição extra
    # de verificação do CORS (OPTIONS) a cada visita.
    dados = request.get_json(force=True, silent=True)
    if not isinstance(dados, dict):
        abort(400)

    pagina = limpar_pagina(dados.get("pagina"))
    if not pagina.startswith("/"):
        abort(400)

    parametros = ler_parametros(dados.get("parametros"))
    tela = texto(dados.get("tela"))
    if not re.fullmatch(r"[0-9]{1,5}x[0-9]{1,5}", tela):
        tela = ""

    # O IP e o navegador (User-Agent) não são lidos nem gravados.
    with closing(conectar()) as conn, conn:
        apagar_antigas(conn)
        conn.execute(
            """
            INSERT INTO visita
                (quando, pagina, referrer, utm_source, utm_medium, utm_campaign,
                 utm_content, parametros, tela)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                datetime.now(BRASILIA).strftime("%Y-%m-%d %H:%M:%S"),
                pagina,
                limpar_referrer(dados.get("referrer")),
                parametros.get("utm_source", ""),
                parametros.get("utm_medium", ""),
                parametros.get("utm_campaign", ""),
                parametros.get("utm_content", ""),
                json.dumps(parametros, ensure_ascii=False),
                tela,
            ),
        )
    return "", 204


@app.after_request
def cabecalhos(resposta):
    """Libera o CORS só na coleta e só para a origem configurada."""
    if request.endpoint == "coletar":
        resposta.headers["Vary"] = "Origin"
        if app.config["ORIGEM"] and request.headers.get("Origin") == app.config["ORIGEM"]:
            resposta.headers["Access-Control-Allow-Origin"] = app.config["ORIGEM"]
            resposta.headers["Access-Control-Allow-Headers"] = "Content-Type"
    elif request.endpoint == "painel":
        resposta.headers["Cache-Control"] = "no-store"
    return resposta


# ----- Painel -----

def exigir_senha():
    """Senha pelo próprio navegador (HTTP Basic): não precisa de cookie nem login."""
    senha = app.config["SENHA"]
    if not senha:
        abort(503, "Painel desligado: defina a variável ANALYTICS_SENHA.")
    informada = (request.authorization.password or "") if request.authorization else ""
    if not hmac.compare_digest(informada.encode(), senha.encode()):
        abort(Response(
            "Informe a senha do painel.", 401,
            {"WWW-Authenticate": 'Basic realm="Analytics", charset="UTF-8"'},
        ))


def contar_por(conn, colunas, inicio):
    """Visitas agrupadas. `colunas` vem só do código abaixo, nunca do usuário."""
    return conn.execute(
        f"""
        SELECT {colunas}, COUNT(*) AS visitas
        FROM visita
        WHERE quando >= ?
        GROUP BY {colunas}
        ORDER BY visitas DESC, {colunas}
        LIMIT {LIMITE_LINHAS}
        """,
        (inicio,),
    ).fetchall()


@app.get("/")
def painel():
    exigir_senha()

    dias = request.args.get("dias", type=int)
    if dias not in PERIODOS:
        dias = 30
    hoje = datetime.now(BRASILIA).date()
    inicio = hoje - timedelta(days=dias - 1)

    with closing(conectar()) as conn, conn:
        apagar_antigas(conn)
        contagem = dict(conn.execute(
            "SELECT date(quando), COUNT(*) FROM visita WHERE quando >= ? GROUP BY 1",
            (inicio.isoformat(),),
        ).fetchall())
        paginas = contar_por(conn, "pagina", inicio.isoformat())
        referrers = contar_por(conn, "referrer", inicio.isoformat())
        campanhas = contar_por(
            conn, "utm_source, utm_medium, utm_campaign, utm_content", inicio.isoformat())

    # Inclui os dias sem visita, para o gráfico não esconder os buracos.
    por_dia = []
    for n in range(dias):
        dia = inicio + timedelta(days=n)
        por_dia.append({"dia": dia.strftime("%d/%m"), "visitas": contagem.get(dia.isoformat(), 0)})

    return render_template(
        "painel.html",
        dias=dias,
        periodos=PERIODOS,
        por_dia=por_dia,
        total=sum(d["visitas"] for d in por_dia),
        hoje=por_dia[-1]["visitas"],
        maximo=max(d["visitas"] for d in por_dia),
        paginas=paginas,
        referrers=referrers,
        campanhas=campanhas,
    )
