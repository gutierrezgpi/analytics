"""Testes da coleta e do painel. Usam um banco temporário, nunca o dados/visitas.db3."""
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import coletor  # noqa: E402

ORIGEM = "https://www.exemplo.com"


class Base(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.banco = Path(pasta.name) / "dados" / "teste.db3"
        config = patch.dict(coletor.app.config, BANCO=self.banco, ORIGEM=ORIGEM, SENHA="segredo")
        config.start()
        self.addCleanup(config.stop)
        self.client = coletor.app.test_client()

    def enviar(self, origem=ORIGEM, **dados):
        dados = {"pagina": "/produto/", "referrer": "", "parametros": "", "tela": "1920x1080", **dados}
        headers = {"Origin": origem} if origem else {}
        # text/plain, como o navegador faz com o snippet
        return self.client.post(
            "/coletar", data=json.dumps(dados), headers=headers, content_type="text/plain;charset=UTF-8")

    def visitas(self):
        if not self.banco.exists():
            return []
        with closing(sqlite3.connect(self.banco)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(linha) for linha in conn.execute("SELECT * FROM visita ORDER BY id")]

    def painel(self, url="/", senha="segredo"):
        return self.client.get(url, auth=("qualquer", senha))


class TestColeta(Base):
    def test_grava_visita(self):
        resposta = self.enviar(
            referrer="https://www.linkedin.com/feed/?id=123#x",
            parametros="?utm_source=linkedin&utm_medium=post&utm_campaign=lan%C3%A7amento&utm_content=imagem&ref=abc")
        self.assertEqual(resposta.status_code, 204)
        visita, = self.visitas()
        self.assertEqual(visita["pagina"], "/produto/")
        self.assertEqual(visita["referrer"], "www.linkedin.com/feed")
        self.assertEqual(visita["utm_source"], "linkedin")
        self.assertEqual(visita["utm_medium"], "post")
        self.assertEqual(visita["utm_campaign"], "lançamento")
        self.assertEqual(visita["utm_content"], "imagem")
        self.assertEqual(json.loads(visita["parametros"])["ref"], "abc")
        self.assertEqual(visita["tela"], "1920x1080")

    def test_nao_guarda_ip_nem_navegador(self):
        self.client.post(
            "/coletar", data=json.dumps({"pagina": "/"}),
            headers={"Origin": ORIGEM, "X-Real-IP": "203.0.113.77", "User-Agent": "NavegadorX"},
            environ_base={"REMOTE_ADDR": "198.51.100.88"})
        conteudo = str(self.visitas())
        self.assertIn("'pagina': '/'", conteudo)
        for proibido in ("203.0.113", "198.51.100", "NavegadorX"):
            self.assertNotIn(proibido, conteudo)

    def test_sem_cookies(self):
        self.assertNotIn("Set-Cookie", self.enviar().headers)
        self.assertNotIn("Set-Cookie", self.painel().headers)

    def test_descarta_ids_de_clique(self):
        self.enviar(parametros="?fbclid=a&GCLID=b&utm_source=x")
        self.assertEqual(json.loads(self.visitas()[0]["parametros"]), {"utm_source": "x"})

    def test_index_html_conta_como_a_raiz(self):
        self.enviar(pagina="/produto/index.html")
        self.assertEqual(self.visitas()[0]["pagina"], "/produto/")

    def test_campos_estranhos_nao_quebram(self):
        resposta = self.enviar(referrer="http://[invalido", parametros=123, tela="<b>")
        self.assertEqual(resposta.status_code, 204)
        visita, = self.visitas()
        self.assertEqual((visita["referrer"], visita["parametros"], visita["tela"]), ("", "{}", ""))

    def test_limita_tamanho_dos_textos(self):
        self.enviar(parametros="?utm_source=" + "a" * 1000)
        self.assertEqual(len(self.visitas()[0]["utm_source"]), 200)

    def test_recusa_dados_invalidos(self):
        for corpo in ("", "nao é json", "[]", "{}", '{"pagina": 1}', '{"pagina": "sem-barra"}'):
            with self.subTest(corpo=corpo):
                resposta = self.client.post("/coletar", data=corpo, headers={"Origin": ORIGEM})
                self.assertEqual(resposta.status_code, 400)
        self.assertEqual(self.visitas(), [])

    def test_recusa_corpo_grande(self):
        self.assertEqual(self.enviar(referrer="a" * 9000).status_code, 413)
        self.assertEqual(self.visitas(), [])


class TestCors(Base):
    def test_libera_so_a_origem_certa(self):
        self.assertEqual(self.enviar().headers["Access-Control-Allow-Origin"], ORIGEM)

    def test_recusa_outras_origens(self):
        outras = (None, "null", "https://exemplo.com", "http://www.exemplo.com",
                  "https://www.exemplo.com.outro.com")
        for origem in outras:
            with self.subTest(origem=origem):
                resposta = self.enviar(origem=origem)
                self.assertEqual(resposta.status_code, 403)
                self.assertNotIn("Access-Control-Allow-Origin", resposta.headers)
        self.assertEqual(self.visitas(), [])

    def test_sem_origem_configurada_fica_desligada(self):
        with patch.dict(coletor.app.config, ORIGEM=""):
            for origem in (None, "", ORIGEM):
                with self.subTest(origem=origem):
                    headers = {} if origem is None else {"Origin": origem}
                    resposta = self.client.post("/coletar", data='{"pagina": "/"}', headers=headers)
                    self.assertEqual(resposta.status_code, 503)
                    self.assertNotIn("Access-Control-Allow-Origin", resposta.headers)
        self.assertEqual(self.visitas(), [])

    def test_preflight(self):
        certa = self.client.options("/coletar", headers={"Origin": ORIGEM})
        self.assertEqual(certa.headers["Access-Control-Allow-Origin"], ORIGEM)
        outra = self.client.options("/coletar", headers={"Origin": "https://exemplo.com"})
        self.assertNotIn("Access-Control-Allow-Origin", outra.headers)

    def test_painel_nao_tem_cors(self):
        resposta = self.client.get("/", auth=("x", "segredo"), headers={"Origin": ORIGEM})
        self.assertNotIn("Access-Control-Allow-Origin", resposta.headers)


class TestLimpeza(Base):
    """Visitas com mais de 12 meses são apagadas; as demais ficam."""

    def setUp(self):
        super().setUp()
        agora = datetime.now(coletor.BRASILIA)
        with closing(coletor.conectar()) as conn, conn:
            # 12 meses têm 365 ou 366 dias
            for pagina, dias in (("/vencida", 367), ("/no-prazo", 364)):
                quando = (agora - timedelta(days=dias)).strftime("%Y-%m-%d %H:%M:%S")
                conn.execute("INSERT INTO visita (quando, pagina) VALUES (?, ?)", (quando, pagina))

    def paginas(self):
        return [visita["pagina"] for visita in self.visitas()]

    def test_ao_gravar_uma_visita(self):
        self.assertEqual(self.enviar(pagina="/nova").status_code, 204)
        self.assertEqual(self.paginas(), ["/no-prazo", "/nova"])

    def test_ao_abrir_o_painel(self):
        self.assertEqual(self.painel().status_code, 200)
        self.assertEqual(self.paginas(), ["/no-prazo"])

    def test_senha_errada_nao_apaga(self):
        self.painel(senha="errada")
        self.assertEqual(self.paginas(), ["/vencida", "/no-prazo"])


class TestPainel(Base):
    def test_exige_senha(self):
        self.assertEqual(self.client.get("/").status_code, 401)
        self.assertEqual(self.painel(senha="errada").status_code, 401)
        self.assertEqual(self.painel().status_code, 200)

    def test_sem_senha_configurada_fica_desligado(self):
        with patch.dict(coletor.app.config, SENHA=""):
            self.assertEqual(self.painel(senha="").status_code, 503)

    def test_banco_vazio(self):
        self.assertIn("Nenhuma visita no período", self.painel().text)

    def test_mostra_os_agrupamentos(self):
        self.enviar(parametros="?utm_source=linkedin&utm_campaign=natal")
        self.enviar(pagina="/produto/privacidade.html", referrer="https://google.com/")
        html = self.painel().text
        for esperado in ("/produto/privacidade.html", "google.com", "linkedin", "natal",
                         "(direto ou não informado)", "(sem utm)"):
            self.assertIn(esperado, html)

    def test_campanhas_separam_medium_e_content(self):
        base = "?utm_source=whatsapp&utm_campaign=pesquisa"
        for extra in ("&utm_medium=mensagem&utm_content=texto-a",
                      "&utm_medium=mensagem&utm_content=texto-a",
                      "&utm_medium=mensagem&utm_content=texto-b",
                      ""):
            self.enviar(parametros=base + extra)
        html = "".join(self.painel().text.split())
        for medium, content, visitas in (("mensagem", "texto-a", 2), ("mensagem", "texto-b", 1), ("—", "—", 1)):
            self.assertIn(
                f"<td>whatsapp</td><td>{medium}</td><td>pesquisa</td><td>{content}</td>"
                f'<tdclass="numero">{visitas}</td>', html)

    def test_periodo(self):
        self.enviar(pagina="/recente")
        self.enviar(pagina="/antiga")
        antiga = (datetime.now(coletor.BRASILIA) - timedelta(days=20)).strftime("%Y-%m-%d %H:%M:%S")
        with closing(sqlite3.connect(self.banco)) as conn, conn:
            conn.execute("UPDATE visita SET quando = ? WHERE pagina = '/antiga'", (antiga,))
        self.assertIn("/antiga", self.painel("/?dias=30").text)
        sete = self.painel("/?dias=7").text
        self.assertIn("/recente", sete)
        self.assertNotIn("/antiga", sete)
        self.assertEqual(self.painel("/?dias=abc").status_code, 200)

    def test_escapa_html(self):
        self.enviar(pagina="/<script>alert(1)</script>")
        self.assertNotIn("<script>", self.painel().text)


if __name__ == "__main__":
    unittest.main()
