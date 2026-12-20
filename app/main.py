from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app import yt

log = logging.getLogger("yt_downloader")
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

app = FastAPI(title="YT Downloader")

# Rate-limit em memória por IP: protege o IP contra rajadas que disparam
# 429 no YouTube. Leve e sem dependências (suficiente p/ Docker single-node).
# Bound por _RATE_MAXKEYS + purga de expirados; OrderedDict mantém os hits
# recentes no fim para evicção FIFO do mais antigo.
_RATE_STORE: OrderedDict[tuple[str, str], list[float]] = OrderedDict()
_RATE_LIMITS = {"info": 20, "download": 10}
_RATE_WINDOW_S = 60
_RATE_MAXKEYS = 5000

# Cap de downloads concorrentes (fase de setup do pipeline).
# 503 com Retry-After quando lotado — protege CPU/banda do single-node.
_DOWNLOAD_SEM = threading.Semaphore(3)
_INFO_TIMEOUT = 30

_CHUNK_SIZE = 64 * 1024
_PROBE_WAIT_S = 5
_STREAM_WAIT_S = 10
_TITLE_TIMEOUT_S = 15
_DEFAULT_TITLE = "video"
_STDERR_TAIL_BYTES = 2048
# O googlevideo às vezes devolve URLs assinadas que respondem 403 Forbidden
# (intermitente, mais com o player client visionos). Cada tentativa faz uma
# extração nova (novas URLs) antes de enviar os headers ao cliente.
_DOWNLOAD_ATTEMPTS = 3
_DOWNLOAD_RETRY_DELAY_S = 0.5


def clear_rate_limit_store() -> None:
    _RATE_STORE.clear()


def _check_rate_limit(
    ip: str,
    endpoint: str,
    limit: int,
    window: int = _RATE_WINDOW_S,
    url: str = "",
) -> None:
    now = time.monotonic()
    key = (ip or "unknown", endpoint)
    hits = [t for t in _RATE_STORE.get(key, []) if now - t < window]
    if len(hits) >= limit:
        retry_after = int(window - (now - hits[0])) + 1
        _RATE_STORE[key] = hits
        _RATE_STORE.move_to_end(key)
        log.warning("rate limit exceeded ip=%s endpoint=%s url=%s", key[0], endpoint, url)
        raise HTTPException(
            status_code=429,
            detail="Muitas requisições, tente novamente",
            headers={"Retry-After": str(retry_after)},
        )
    hits.append(now)
    _RATE_STORE[key] = hits
    _RATE_STORE.move_to_end(key)
    # Purga chaves expiradas + cap com evicção do mais antigo.
    if len(_RATE_STORE) > _RATE_MAXKEYS:
        for k in list(_RATE_STORE.keys()):
            if len(_RATE_STORE) <= _RATE_MAXKEYS:
                break
            v = _RATE_STORE.get(k)
            if not v or now - v[-1] >= window:
                _RATE_STORE.pop(k, None)
        while len(_RATE_STORE) > _RATE_MAXKEYS:
            _RATE_STORE.popitem(last=False)


def _maybe_rate_limit(request: Request, endpoint: str) -> None:
    # Flag explícita app.state.testing (conftest seta em testes).
    if getattr(app.state, "testing", False):
        return
    ip = request.client.host if request.client else "unknown"
    url = request.query_params.get("url", "")
    _check_rate_limit(ip, endpoint, _RATE_LIMITS[endpoint], url=url)


def _safe_terminate(proc: subprocess.Popen) -> None:
    """Kill and reap subprocess. Idempotent, never raises.

    Usado quando detectamos falha antes/durante streaming — garante que o
    processo filho não vire órfão, mesmo que ``wait()`` timeout.
    """
    try:
        proc.kill()
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.wait(timeout=5)
    except Exception:  # noqa: BLE001
        pass


def _terminate_pair(yt_proc: subprocess.Popen | None, ff_proc: subprocess.Popen | None) -> None:
    """Termina (kill + reap) ambos os processos, se existirem. Idempotente."""
    if yt_proc is not None:
        _safe_terminate(yt_proc)
    if ff_proc is not None:
        _safe_terminate(ff_proc)


async def _terminate_pair_async(
    yt_proc: subprocess.Popen | None, ff_proc: subprocess.Popen | None
) -> None:
    """Versão async de ``_terminate_pair``: roda kill/wait fora do event loop.

    Se o próprio ``await`` for cancelado (ex.: ``CancelledError``), cai para o
    fallback síncrono para não deixar processos órfãos.
    """
    try:
        await asyncio.to_thread(_terminate_pair, yt_proc, ff_proc)
    except BaseException:  # noqa: BLE001 - fallback de cleanup em cancelamento
        _terminate_pair(yt_proc, ff_proc)


async def _wait_proc_brief(proc: subprocess.Popen, timeout: float = 2.0) -> None:
    """Espera curta (fora do event loop) pelo processo; nunca levanta.

    Usado só em caminho de falha: dá tempo de o yt-dlp escrever o erro real
    no stderr antes de logarmos o tail e matarmos o processo.
    """
    try:
        await asyncio.to_thread(proc.wait, timeout)
    except subprocess.TimeoutExpired:
        pass


def _close_streams(yt_proc: subprocess.Popen | None, ff_proc: subprocess.Popen | None) -> None:
    """Fecha ``stdout`` de ambos os processos de forma idempotente e segura."""
    for proc in (ff_proc, yt_proc):
        if proc is None:
            continue
        stdout = getattr(proc, "stdout", None)
        if stdout is None:
            continue
        try:
            stdout.close()
        except Exception:  # noqa: BLE001
            pass


def _close_stderr_files(stderr_files: tuple | None) -> None:
    """Fecha os arquivos temporários de stderr (idempotente, nunca levanta)."""
    if not stderr_files:
        return
    for stderr_file in stderr_files:
        if stderr_file is None:
            continue
        try:
            stderr_file.close()
        except Exception:  # noqa: BLE001
            pass


def _read_stderr_tail(stderr_file, limit: int = _STDERR_TAIL_BYTES) -> bytes:
    """Lê apenas os últimos ``limit`` bytes de um arquivo de stderr."""
    if stderr_file is None:
        return b""
    try:
        flush = getattr(stderr_file, "flush", None)
        if flush is not None:
            flush()
        stderr_file.seek(0, os.SEEK_END)
        size = stderr_file.tell()
        stderr_file.seek(max(0, size - limit))
        data = stderr_file.read(limit)
    except Exception:  # noqa: BLE001
        return b""
    if isinstance(data, bytes):
        return data
    if isinstance(data, str):
        return data.encode("utf-8", errors="replace")
    return b""


def _log_stderr_tails(label: str, stderr_files: tuple | None) -> None:
    """Loga no servidor o tail (~2KB) do stderr de yt-dlp/ffmpeg; nunca vai ao cliente."""
    if not stderr_files:
        return
    for name, stderr_file in zip(("yt-dlp", "ffmpeg"), stderr_files):
        tail = _read_stderr_tail(stderr_file)
        if tail:
            log.warning(
                "%s: %s stderr tail: %s",
                label,
                name,
                tail.decode("utf-8", errors="replace"),
            )


def _release_download_sem() -> None:
    try:
        _DOWNLOAD_SEM.release()
    except Exception:  # noqa: BLE001
        pass


@app.middleware("http")
async def _security_headers(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    csp = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com "
        "https://code.iconify.design; "
        "style-src 'self' 'unsafe-inline' https:; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' https: data:; "
        "connect-src 'self' https://api.iconify.design https://api.unisvg.com "
        "https://api.simplesvg.com; "
        "frame-ancestors 'self'"
    )
    resp.headers.setdefault("Content-Security-Policy", csp)
    return resp


def _spawn_pipeline(
    yt_cmd: list[str], ff_cmd: list[str]
) -> tuple[subprocess.Popen, subprocess.Popen, tuple]:
    """Abre yt-dlp (stdout) e ffmpeg (stdin=yt-dlp stdout) com stderr em temp files.

    Executa em thread (chamado via ``asyncio.to_thread``). Falhas de spawn
    encerram/fecham tudo antes de propagar (OSError → 500 antes dos headers).
    """
    yt_err = tempfile.TemporaryFile()
    ff_err = tempfile.TemporaryFile()
    stderr_files = (yt_err, ff_err)
    yt_proc: subprocess.Popen | None = None
    ff_proc: subprocess.Popen | None = None
    try:
        # yt-dlp: stdout=PIPE conecta ao stdin do ffmpeg; stdin fechado.
        yt_proc = subprocess.Popen(
            yt_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=yt_err,
        )
        if yt_proc.stdout is None:
            raise HTTPException(status_code=500, detail="Falha interna ao abrir stream")
        # ffmpeg: stdin=yt-dlp stdout, stdout=PIPE para nosso reader.
        ff_proc = subprocess.Popen(
            ff_cmd,
            stdin=yt_proc.stdout,
            stdout=subprocess.PIPE,
            stderr=ff_err,
        )
        # Pipeline clássico: após passar yt_proc.stdout como stdin do ffmpeg,
        # fechar no pai. Se não fechar, o pai mantém o write-end aberto e
        # yt-dlp não recebe SIGPIPE quando ffmpeg termina (causa órfão/hang).
        # O yt_proc.stdout.close() aqui não afeta o pipe já passado ao ffmpeg.
        yt_proc.stdout.close()
        if ff_proc.stdout is None:
            raise HTTPException(status_code=500, detail="Falha interna ao abrir stream")
        return yt_proc, ff_proc, stderr_files
    except OSError as e:
        log.exception("failed to spawn download subprocess")
        _terminate_pair(yt_proc, ff_proc)
        _close_streams(yt_proc, ff_proc)
        _close_stderr_files(stderr_files)
        raise HTTPException(status_code=500, detail="Falha ao iniciar download") from e
    except BaseException:
        _terminate_pair(yt_proc, ff_proc)
        _close_streams(yt_proc, ff_proc)
        _close_stderr_files(stderr_files)
        raise


async def _fail_probe(
    yt_proc: subprocess.Popen,
    ff_proc: subprocess.Popen,
    stderr_files: tuple | None,
    *,
    label: str,
    detail: str,
    wait_yt: bool = False,
) -> None:
    """Termina a pipeline, loga o tail do stderr e levanta 502 (sempre)."""
    if wait_yt:
        await _wait_proc_brief(yt_proc)
    await _terminate_pair_async(yt_proc, ff_proc)
    _log_stderr_tails(label, stderr_files)
    raise HTTPException(status_code=502, detail=detail)


async def _probe_first_chunk(
    ff_proc: subprocess.Popen,
    yt_proc: subprocess.Popen,
    yt_cmd: list[str],
    ff_cmd: list[str],
    stderr_files: tuple | None = None,
) -> bytes:
    """Lê o 1º chunk antes dos headers e aplica os fail-fasts da pipeline.

    1. ``read`` falhou → 502.
    2. stdout vazio → ``wait`` curto; timeout ou rc zero/não-zero → 502.
    3. chunk parcial (<64KB) com ffmpeg saindo rc!=0 (ou timeout) → 502.
    """
    try:
        first_chunk: bytes = await asyncio.to_thread(ff_proc.stdout.read, _CHUNK_SIZE)
    except Exception:  # noqa: BLE001
        log.exception("failed reading first chunk from subprocess")
        await _fail_probe(
            yt_proc,
            ff_proc,
            stderr_files,
            label="first chunk read failed",
            detail="Falha ao ler stream",
        )

    if not first_chunk:
        # wait() bloqueante curto (via to_thread): detecta falha ANTES dos
        # headers. Se a pipeline morrer na largada, stdout será vazio; mesmo
        # rc==0 é falha (200 vazio é inaceitável) ⇒ 502 antes dos headers.
        try:
            rc = await asyncio.to_thread(ff_proc.wait, _PROBE_WAIT_S)
        except subprocess.TimeoutExpired:
            log.warning(
                "ffmpeg hung with empty output: yt_cmd=%s ff_cmd=%s",
                yt_cmd,
                ff_cmd,
            )
            await _fail_probe(
                yt_proc,
                ff_proc,
                stderr_files,
                label="ffmpeg timeout (empty output)",
                detail="Download falhou (timeout)",
            )
        log.warning(
            "ffmpeg produced empty output: rc=%s yt_cmd=%s ff_cmd=%s",
            rc,
            yt_cmd,
            ff_cmd,
        )
        await _fail_probe(
            yt_proc,
            ff_proc,
            stderr_files,
            label="empty first chunk",
            detail="Download falhou",
            wait_yt=True,
        )

    # Fail-fast para header parcial inválido: ffmpeg pode escrever alguns
    # bytes (ex: "ftyp" header) e sair com rc!=0 (codec incompatível,
    # muxer error). first_chunk não-vazio NÃO implica sucesso.
    #
    # Race guard: poll() imediatamente após read() pode retornar None
    # mesmo com stdout fechado (pipe fechado mas processo ainda não
    # reaped pelo kernel). Para output <64KB usamos wait(5) para obter o
    # rc real. Se rc!=0, 502 antes dos headers evita 200 corrompido.
    if len(first_chunk) < _CHUNK_SIZE:
        try:
            ff_rc = await asyncio.to_thread(ff_proc.wait, _PROBE_WAIT_S)
        except subprocess.TimeoutExpired:
            log.warning(
                "ffmpeg hung after %d bytes: yt_cmd=%s ff_cmd=%s",
                len(first_chunk),
                yt_cmd,
                ff_cmd,
            )
            await _fail_probe(
                yt_proc,
                ff_proc,
                stderr_files,
                label="ffmpeg timeout (partial output)",
                detail="Download falhou (timeout)",
            )
        if ff_rc != 0:
            log.warning(
                "ffmpeg exited with rc=%s after %d bytes: yt_cmd=%s ff_cmd=%s",
                ff_rc,
                len(first_chunk),
                yt_cmd,
                ff_cmd,
            )
            await _fail_probe(
                yt_proc,
                ff_proc,
                stderr_files,
                label="ffmpeg exited non-zero",
                detail="Download falhou (formato inválido)",
                wait_yt=True,
            )
    return first_chunk


def _stream_chunks(
    yt_proc: subprocess.Popen,
    ff_proc: subprocess.Popen,
    first_chunk: bytes,
    stderr_files: tuple | None,
    url: str,
) -> Iterator[bytes]:
    """Generator sync — Starlette executa em threadpool automaticamente.

    Observação de contrato: após o 1º chunk, se a pipeline falhar
    mid-stream, o status HTTP 200 já foi enviado — não há como retroagir.
    O ``finally`` loga os returncodes para troubleshooting, mas o cliente
    vê download truncado (trade-off intencional vs. buffering total, que
    mataria streaming).
    """
    try:
        if first_chunk:
            yield first_chunk
        while True:
            chunk = ff_proc.stdout.read(_CHUNK_SIZE)
            if not chunk:
                break
            yield chunk
    finally:
        _cleanup_stream(yt_proc, ff_proc, stderr_files, url)


def _cleanup_stream(
    yt_proc: subprocess.Popen,
    ff_proc: subprocess.Popen,
    stderr_files: tuple | None,
    url: str,
) -> None:
    """Limpeza do generator (roda em threadpool): semáforo, pipes, waits, stderr."""
    _release_download_sem()
    _close_streams(yt_proc, ff_proc)
    for name, proc in (("ffmpeg", ff_proc), ("yt-dlp", yt_proc)):
        try:
            proc.wait(timeout=_STREAM_WAIT_S)
        except subprocess.TimeoutExpired:
            log.warning(
                "%s did not exit in %ss, killing pid=%s",
                name,
                _STREAM_WAIT_S,
                proc.pid,
            )
            _safe_terminate(proc)
    if ff_proc.returncode not in (0, None) or yt_proc.returncode not in (0, None):
        log.warning(
            "pipeline exited non-zero during stream: ffmpeg_rc=%s yt_rc=%s url=%s",
            ff_proc.returncode,
            yt_proc.returncode,
            url,
        )
        _log_stderr_tails("stream failed", stderr_files)
    _close_stderr_files(stderr_files)


# Observação de contrato: ``Query(..., min_length=8)`` faz o FastAPI retornar
# 422 (Unprocessable Entity) automaticamente para URLs vazias ou curtas demais,
# antes mesmo de entrar no handler. Não sobrescrevemos esse comportamento.
@app.get("/api/info")
async def api_info(request: Request, url: str = Query(..., min_length=8)) -> dict:
    _maybe_rate_limit(request, "info")
    # Validação rápida (síncrona) antes de despachar para a thread pool:
    # evita custo de to_thread para URLs inválidas óbvias.
    try:
        yt.validate_youtube_url(url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    try:
        # Timeout global — não segurar thread do pool por minutos.
        info = await asyncio.wait_for(asyncio.to_thread(yt.get_info, url), timeout=_INFO_TIMEOUT)
    except TimeoutError as e:
        raise HTTPException(status_code=504, detail="Tempo esgotado ao ler YouTube") from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    # Ordem crítica: VideoNotFoundError (domínio) ANTES de LookupError (base).
    # LookupError genérico inclui KeyError/IndexError de bugs internos — esses
    # devem resultar 500, não 404.
    except yt.VideoNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except PermissionError as e:
        raise HTTPException(status_code=451, detail=str(e)) from e
    except yt.BotCheckError as e:
        log.warning("info blocked by YouTube bot check url=%s", url)
        raise HTTPException(
            status_code=503,
            detail=str(e),
            headers={"Retry-After": "60"},
        ) from e
    except ConnectionError as e:
        # Detalhe genérico (upstream já logado em yt.get_info).
        log.warning("info failed (rede/429) url=%s", url)
        raise HTTPException(status_code=502, detail="Falha ao ler YouTube") from e
    except yt.FfmpegMissingError as e:
        log.warning("info failed: ffmpeg missing url=%s", url)
        raise HTTPException(status_code=500, detail=str(e)) from e
    except RuntimeError as e:
        log.exception("info failed: runtime")
        raise HTTPException(status_code=500, detail="Erro interno") from e
    except LookupError as e:
        # Bug interno (KeyError/IndexError) — não expor detalhe ao cliente.
        log.exception("info failed: unexpected LookupError")
        raise HTTPException(status_code=500, detail="Erro interno") from e
    except Exception as e:  # noqa: BLE001
        log.exception("info failed")
        raise HTTPException(status_code=500, detail="Erro interno") from e
    return info


@app.get("/api/download")
async def api_download(
    request: Request,
    url: str = Query(..., min_length=8),
    format_id: str = Query(..., min_length=1, max_length=32),
    audio_only: bool = False,
) -> StreamingResponse:
    """Streaming de mídia (vídeo/áudio) via pipeline subprocess → ``StreamingResponse``.

    Pipeline:
    1. ``build_download_command`` valida URL + format_id (síncrono, rápido).
    2. ``get_info`` via ``to_thread`` obtém o título para o filename seguro.
    3. ``Popen`` yt-dlp com ``-o -`` (stdout) → pipe → ``Popen`` ffmpeg com
       ``pipe:0``/``pipe:1`` (remux MKV→MP4 para vídeo, transcode M4A→MP3
       para áudio). O generator lê do stdout do ffmpeg em chunks.
    4. ``StreamingResponse`` retorna attachment com Content-Disposition.

    Por que dois processos?
    - yt-dlp ``--extract-audio`` com ``-o -`` não funciona: escreve o stream
      bruto (M4A/AAC) em stdout, ignorando o pós-processo.
    - yt-dlp merge com ``-o -`` produz Matroska por default, não MP4.
    - ffmpeg resolve ambos: remux ``-c copy -f mp4`` (vídeo) e transcode
      ``-f mp3`` (áudio).

    Erros:
    - ``ValueError`` (URL/format_id inválidos) → 400.
    - ``FfmpegMissingError`` (ffmpeg ausente) → 500 com a mensagem original.
    - ``RuntimeError`` genérico → 500 ``Erro interno``.
    - ``get_info`` falha → filename default (não bloqueia o download).
    """
    _maybe_rate_limit(request, "download")
    # Recusa rápida sob lotação (evita acumular ffmpeg/CPU).
    if not _DOWNLOAD_SEM.acquire(blocking=False):
        raise HTTPException(
            status_code=503,
            detail="Servidor ocupado, tente novamente",
            headers={"Retry-After": "10"},
        )
    yt_proc: subprocess.Popen | None = None
    ff_proc: subprocess.Popen | None = None
    stderr_files: tuple | None = None
    try:
        try:
            yt_cmd = yt.build_download_command(url, format_id, audio_only)
            ff_cmd = yt.build_ffmpeg_command(audio_only)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except yt.FfmpegMissingError as e:
            log.warning("download failed: ffmpeg missing url=%s", url)
            raise HTTPException(status_code=500, detail=str(e)) from e
        except RuntimeError as e:
            log.exception("download failed: runtime")
            raise HTTPException(status_code=500, detail="Erro interno") from e
        except Exception as e:  # noqa: BLE001
            log.exception("download failed: unexpected build error")
            raise HTTPException(status_code=500, detail="Erro interno") from e
        # get_info serve apenas para obter o título como filename legível.
        # Falha aqui NÃO deve bloquear o download — usa título default.
        # Timeout curto; cache (TTL definido em yt.get_info) faz a maioria
        # acertar sem rede.
        try:
            info = await asyncio.wait_for(
                asyncio.to_thread(yt.get_info, url), timeout=_TITLE_TIMEOUT_S
            )
        except Exception:  # noqa: BLE001
            log.warning(
                "get_info failed for download filename, using default url=%s",
                url,
                exc_info=True,
            )
            info = {"title": _DEFAULT_TITLE}
        title = info.get("title", _DEFAULT_TITLE) if isinstance(info, dict) else _DEFAULT_TITLE
        safe = yt.sanitize_filename(title)
        ext = "mp3" if audio_only else "mp4"
        filename = f"{safe}.{ext}"

        # Pipeline: yt-dlp (stdout) → ffmpeg (stdout → nosso reader).
        # Abrir AMBOS os Popen ANTES de montar o StreamingResponse: se falhar no
        # start (OSError / binário ausente), retornamos 5xx antes dos headers,
        # evitando status 200 truncado.
        #
        # Retry pré-headers: o googlevideo às vezes devolve URLs assinadas que
        # respondem 403 Forbidden (o yt-dlp então sai com "ffmpeg exited with
        # code 8" e stdout vazio). Como nada foi enviado ao cliente ainda, uma
        # nova tentativa (extração nova → novas URLs) é transparente.
        for attempt in range(1, _DOWNLOAD_ATTEMPTS + 1):
            try:
                yt_proc, ff_proc, stderr_files = await asyncio.to_thread(
                    _spawn_pipeline, yt_cmd, ff_cmd
                )
                first_chunk = await _probe_first_chunk(
                    ff_proc, yt_proc, yt_cmd, ff_cmd, stderr_files
                )
                break
            except HTTPException as e:
                await _terminate_pair_async(yt_proc, ff_proc)
                _close_streams(yt_proc, ff_proc)
                _close_stderr_files(stderr_files)
                yt_proc = None
                ff_proc = None
                stderr_files = None
                if e.status_code != 502 or attempt >= _DOWNLOAD_ATTEMPTS:
                    raise
                log.warning(
                    "download attempt %d/%d failed (%s); retrying url=%s",
                    attempt,
                    _DOWNLOAD_ATTEMPTS,
                    e.detail,
                    url,
                )
                if not yt.TESTING:
                    await asyncio.sleep(_DOWNLOAD_RETRY_DELAY_S * attempt)
    except BaseException:
        # Cobre cancelamento assíncrono (CancelledError) e erros antes do
        # StreamingResponse: encerra/fecha tudo e libera o semáforo antes de
        # re-raise. _safe_terminate/_close_* são idempotentes.
        try:
            await _terminate_pair_async(yt_proc, ff_proc)
        finally:
            _close_streams(yt_proc, ff_proc)
            _close_stderr_files(stderr_files)
            _release_download_sem()
        raise

    media_type = "audio/mpeg" if audio_only else "video/mp4"
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}

    def _iter() -> Iterator[bytes]:
        yield from _stream_chunks(yt_proc, ff_proc, first_chunk, stderr_files, url)

    return StreamingResponse(_iter(), media_type=media_type, headers=headers)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@app.get("/")
async def root() -> FileResponse:
    index = STATIC_DIR / "index.html"
    if not index.exists():
        raise HTTPException(
            status_code=500, detail="Frontend ainda não construído (static/index.html ausente)"
        )
    return FileResponse(index)


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
