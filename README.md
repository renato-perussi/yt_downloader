# YT Downloader

![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![Docker Ready](https://img.shields.io/badge/docker-ready-2496ED)
![yt-dlp](https://img.shields.io/badge/yt--dlp-2026.10.26-red)
![Tests](https://img.shields.io/badge/tests-passing-brightgreen)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)

Página web local para colar um link do YouTube, ver detalhes (thumbnail, canal, duração, views, data) e baixar em **MP4** (vídeo) ou **MP3** (áudio). Roda local ou via Docker, com proteções contra rate-limit do YouTube e layout responsivo mobile.

## Sumário

- [Demonstração](#demonstração)
- [Funcionalidades](#funcionalidades)
- [Tecnologias](#tecnologias)
- [Pré-requisitos](#pré-requisitos)
- [Como executar](#como-executar)
- [Como usar](#como-usar)
- [API](#api)
- [Estrutura do projeto](#estrutura-do-projeto)
- [Testes e qualidade](#testes-e-qualidade)
- [Segurança e anti-bloqueio](#segurança-e-anti-bloqueio)
- [Limitações](#limitações)
- [Licença](#licença)

## Demonstração

### Desktop

![Tela inicial](docs/screenshots/hero-desktop.png)

![Resultado da busca](docs/screenshots/resultado-desktop.png)

### Mobile

![Versão mobile](docs/screenshots/resultado-mobile.png)

*Busca de exemplo: [AC/DC – Back In Black (Official 4K Video)](https://www.youtube.com/watch?v=pAgnJDJN4VA)*

## Funcionalidades

- 🔍 **Busca por link** com thumbnail, título, canal, duração, views e data de publicação (em pt-BR)
- 🎬 **Vídeo MP4** com qualidades agrupadas por resolução (melhor → pior, 1 por resolução)
- 🎵 **Áudio MP3** (transcode via ffmpeg) em faixas Alta / Média / Baixa por bitrate
- 🏷️ Tamanhos estimados (`~`) e badge **★ Recomendada** na melhor opção
- 📱 **Responsivo**: layout empilhado no mobile, sem zoom automático do iOS, alvos de toque de 48px
- 🌗 Tema claro/escuro com persistência
- 🛡️ **Anti-bloqueio leve**: cache em memória (15 min), extração única, retry com backoff + jitter, rate-limit por IP

## Tecnologias

| Camada | Stack |
|---|---|
| Backend | FastAPI (async), yt-dlp, ffmpeg (pipe, sem arquivo temporário) |
| Frontend | HTML + Tailwind (CDN), vanilla JS, Lucide/Iconify |
| Infra | Docker (`python:3.12-slim`), `USER app`, `HEALTHCHECK` |
| Qualidade | pytest, ruff |

## Pré-requisitos

- Python 3.12 **ou** Docker
- ffmpeg (só no modo local: `sudo apt install ffmpeg` / `brew install ffmpeg`)

## Como executar

### Local

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements_dev.txt
.venv/bin/uvicorn app.main:app --port 8000
```

Abrir http://localhost:8000

### Docker

```bash
docker build -t yt-downloader .
docker run -d --network host yt-downloader
```

`--network host` é necessário para o container sair pela **mesma rede do host (IPv4 + IPv6)**. A rede bridge padrão do Docker é só IPv4 e, quando o YouTube marca o IPv4 com verificação anti-bot (`Sign in to confirm you're not a bot`), todas as extrações falham dentro do container enquanto no host (via IPv6) funcionam. Com host network a porta 8000 é publicada direto no host (não use `-p`).

Abrir http://localhost:8000

## Como usar

1. Cole o link do vídeo no campo de busca e clique **Buscar**
2. Confira thumbnail, título e badges (canal, duração, views, data)
3. Escolha o **Tipo** (Vídeo ou Áudio MP3) e a **Qualidade**
4. Clique **Download** — o arquivo baixa direto no PC

## API

| Método | Endpoint | Descrição |
|---|---|---|
| `GET` | `/api/info?url=<youtube-url>` | Metadados + formatos agrupados (limite: 20 req/min por IP) |
| `GET` | `/api/download?url=<...>&format_id=<...>&audio_only=<true\|false>` | Stream do download (limite: 10 req/min por IP, máx. 3 simultâneos) |
| `GET` | `/health` | Sonda de monitoramento → `{"status": "ok"}` |
| `GET` | `/` | Interface web |

### Status codes

| Código | Quando ocorre |
|---|---|
| `400` | URL fora dos domínios YouTube aceitos ou `format_id` inválido (validação do handler) |
| `404` | Vídeo não encontrado (`/api/info`) |
| `422` | Query params inválidos (validação automática do FastAPI): `url` ausente ou com menos de 8 caracteres (`Query(min_length=8)`), `format_id` ausente ou fora de 1–32 caracteres, `audio_only` não booleano |
| `429` | Rate-limit por IP (20 req/min em `/api/info`, 10 req/min em `/api/download`) + header `Retry-After` |
| `451` | Restrição de idade/permissão do vídeo (`PermissionError`) |
| `500` | Erro interno, `ffmpeg` ausente ou falha ao iniciar o subprocesso de download |
| `502` | Falha de rede/leitura no YouTube (`/api/info`) ou pipeline de download morto antes do 1º chunk (timeout, `rc != 0`, formato inválido) |
| `503` | Anti-bot do YouTube (`Retry-After: 60`) **ou** servidor ocupado — semáforo de 3 downloads simultâneos (`Retry-After: 10`) |
| `504` | Timeout de 30 s ao consultar o YouTube em `/api/info` |

Respostas de erro seguem o padrão FastAPI (`{"detail": "..."}`). Depois do primeiro chunk o download já respondeu `200`; se a pipeline morrer no meio, o arquivo chega truncado (trade-off do streaming).

## Estrutura do projeto

```
.
├── app/
│   ├── main.py        # FastAPI: /api/info, /api/download, /health, rate-limit, CSP
│   └── yt.py          # yt-dlp: extração, cache TTL, retry/backoff, agrupamento
├── static/
│   ├── index.html     # UI (FormFlow)
│   ├── app.js         # fetch/render, ordenação melhor→pior, badges, dockHero
│   └── styles.css     # tokens do design system + responsivo
├── tests/
│   ├── conftest.py      # fixtures compartilhadas (modo testing, rate-limit, cache)
│   └── test_*.py        # pytest: API, download, antiblock, yt-dlp, frontend, saúde
├── design_system/       # design-system.html: referência visual (fora da imagem Docker)
├── docs/screenshots/    # prints usados neste README (fora da imagem Docker)
├── Dockerfile           # python:3.12-slim + ffmpeg, USER app, HEALTHCHECK
├── .dockerignore        # contexto enxuto: exclui .venv, tests, docs, design_system, caches
├── requirements.txt     # runtime: FastAPI, uvicorn, yt-dlp
├── requirements_dev.txt # -r requirements.txt + ruff, pytest, httpx
├── pyproject.toml       # deps do projeto + ruff + pytest
└── LICENSE              # MIT
```

## Testes e qualidade

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check .
.venv/bin/ruff format --check .
```

Auditoria de código própria com veredito **PASS** antes de cada merge na branch.

## Segurança e anti-bloqueio

- Validação de hostname (só domínios YouTube), erros genéricos (sem vazar stack)
- Cache bounded (500 entradas + TTL + deepcopy), rate-limit por IP com teto de chaves
- Semáforo de 3 downloads simultâneos (`503` + `Retry-After` quando lotado)
- Headers de segurança incluindo CSP; sem cookies e sem conta — nada sai do seu PC além da consulta ao YouTube

## Limitações

- **Vídeo MP4 com áudio Opus**: o YouTube serve vídeo/áudio separados (DASH); o remux (`-c copy`) é rápido e sem perda, mas o MP4 resultante contém áudio Opus, não AAC. **Safari não reproduz Opus em MP4**. Use VLC, Firefox ou Chrome, ou baixe o MP3 separado para máxima compatibilidade.
- **MP4 fragmentado**: downloads usam `-movflags frag_keyframe+empty_moov` para streaming via pipe. Players antigos (Windows Media Player pré-Win10) podem não reconhecer; browsers modernos e VLC funcionam.
- **Transcode MP3**: ~1s de overhead do ffmpeg por download de áudio.
- **Rate-limit do YouTube**: em caso de `429`, aguarde o `Retry-After` e tente de novo; o cache evita reconsultas repetidas.
- **Verificação anti-bot do YouTube**: o YouTube pode responder `Sign in to confirm you're not a bot` para um IP/rede (comum em IPv4 residencial/CGNAT). Todas as *player clients* falham nesse cenário; a saída é sair por outra rota de rede (IPv6 funciona — por isso o Docker roda com `--network host`) ou passar cookies de uma conta logada. O app devolve `503` com a mensagem de anti-bot, separada da restrição de idade (`451`).
- **403 intermitente do googlevideo**: o YouTube às vezes entrega URLs assinadas que respondem `403 Forbidden` (o yt-dlp sai com `ffmpeg exited with code 8` e stdout vazio), mais no player client `visionos` sem runtime JS. O `/api/download` refaz a extração e tenta até 3 vezes antes de enviar os headers; se todas falharem, devolve `502 Download falhou`.

## Licença

Projeto educacional para portfólio, focado em API assíncrona com FastAPI, streaming sob demanda e separação em camadas (web + serviço).

Distribuído sob a [Licença MIT](LICENSE).

> ⚠️ Respeite os Termos de Serviço do YouTube e os direitos autorais. O uso indevido é responsabilidade do usuário final.
