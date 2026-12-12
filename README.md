# Analytics simples para sites estáticos

Contador de visitas próprio, em Flask: um script curto no site avisa o servidor, que grava a visita num SQLite e mostra um painel simples, protegido por senha.

```
site --POST /coletar--> coletor.py --> dados/visitas.db3 --> painel em /
```

## O que é guardado

| Campo | Exemplo |
| --- | --- |
| Data e hora (Brasília, UTC-3) | `2026-01-31 14:30:00` |
| Página | `/produto/` |
| Referrer, sem parâmetros | `www.linkedin.com/feed` |
| Parâmetros GET, inclusive UTM | `utm_source=linkedin` |
| Tamanho da tela | `1920x1080` |

**Não** há cookies, e o coletor não lê nem grava IP ou navegador (User-Agent). IDs de clique de anúncios (`fbclid`, `gclid` etc.) são descartados, porque identificam o clique de uma pessoa; a lista está em `PARAMETROS_IGNORADOS`.

Consequências:

- O painel conta **visualizações**, não pessoas: quem recarrega a página conta de novo.
- A UTM só é registrada na página em que a pessoa chegou com ela no endereço.
- Os outros parâmetros GET são guardados como vieram. Não crie links com dados pessoais (ex.: `?email=...`).
- Quem usa bloqueador de rastreamento pode não ser contado.

## Configuração

| Variável de ambiente | Para que serve | Exemplo |
| --- | --- | --- |
| `ANALYTICS_SENHA` | Senha do painel. Sem ela, o painel fica desligado. | `uma-senha-longa` |
| `ANALYTICS_ORIGEM` | Site autorizado a enviar visitas (CORS): protocolo e domínio, sem caminho nem barra no fim. Sem ela, a coleta fica desligada. | `https://www.exemplo.com` |

## Rodar no computador

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:ANALYTICS_SENHA = "uma-senha-para-teste"
$env:ANALYTICS_ORIGEM = "https://www.exemplo.com"
python -m flask --app coletor run --debug
```

O painel fica em `http://localhost:5000/`. O navegador pede usuário e senha: o usuário pode ser qualquer um, só a senha é conferida.

Abrir o site em `localhost` não polui os números: só são gravadas visitas da origem configurada.

### Testes

```powershell
pip install pytest
pytest
```

Usam um banco temporário e não tocam em `dados/`.

## Usar no seu site

1. Hospede o app em qualquer servidor que rode Python (WSGI), com HTTPS e disco persistente. O objeto WSGI é `app`, em `coletor.py`.
2. Defina `ANALYTICS_SENHA` e `ANALYTICS_ORIGEM` no servidor.
3. Em [`snippet.html`](snippet.html), troque o endereço do `fetch` pelo do seu servidor, por exemplo `https://analytics.exemplo.com/coletar`.
4. Cole o snippet antes de `</body>` em cada página que quiser contar.
5. Confira se a política de privacidade do site menciona essa contagem.

Para testar, abra uma página do site com `?utm_source=teste&utm_campaign=teste` no endereço e veja se a visita aparece no painel.

## Backup e limpeza

Tudo fica em `dados/visitas.db3`, criado no primeiro uso; para o backup, copie esse arquivo.

Visitas com mais de 12 meses são apagadas automaticamente. A limpeza roda a cada visita gravada e ao abrir o painel, sem precisar de tarefa agendada. O prazo está em `MESES_GUARDADOS`, no `coletor.py`.

A limpeza não alcança as cópias de backup: apague as antigas para respeitar o mesmo prazo.

## Privacidade e limites

- Só uma origem é aceita, e ela vale para **todas** as páginas daquele domínio. Visitas de outras origens não são gravadas.
- O servidor de hospedagem pode ter seu próprio log de acesso, separado deste banco, com o IP de quem visita. O coletor não controla esse log.
