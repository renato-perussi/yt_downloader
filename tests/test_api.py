import subprocess
import time

import pytest

from app import main, yt
from tests.helpers import (
    make_info,
    make_partial_header_popen,
    make_pipeline_popen,
    make_race_popen,
    make_stdout,
    make_timeout_popen,
    make_tracking_popen,
    raising,
)

EXPECTED_CSP = {
    "default-src": "'self'",
    "script-src": "'self'",
    "style-src": "'self'",
    "font-src": "'self'",
    "img-src": "'self' https: data:",
    "connect-src": "'self'",
    "base-uri": "'self'",
    "form-action": "'self'",
    "object-src": "'none'",
    "frame-ancestors": "'self'",
}

_FORBIDDEN_CSP_HOSTS = (
    "cdn.tailwindcss.com",
    "code.iconify.design",
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "api.iconify.design",
    "unpkg.com",
)


def _parse_csp(header: str) -> dict[str, str]:
    """Converte o header CSP em ``{diretiva: valor normalizado}``."""
    directives: dict[str, str] = {}
    for raw_directive in header.split(";"):
        part = raw_directive.strip()
        if not part:
            continue
        name, _, value = part.partition(" ")
        directives[name.strip().lower()] = " ".join(value.split())
    return directives


def _assert_csp(response, label: str = "") -> None:
    suffix = f" ({label})" if label else ""
    csp = response.headers.get("Content-Security-Policy")
    assert csp, f"Content-Security-Policy ausente{suffix}"
    assert _parse_csp(csp) == EXPECTED_CSP, f"CSP divergente{suffix}: {csp}"
    # Frontend 100% local: sem CDNs externos nem scripts/estilos inline.
    assert "'unsafe-inline'" not in csp
    assert "'unsafe-eval'" not in csp
    for host in _FORBIDDEN_CSP_HOSTS:
        assert host not in csp, host


def test_root_serves_html(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]


def test_info_ok_mocked(monkeypatch, client):
    """Mocka yt.get_info (não asyncio.to_thread) para exercitar o caminho real."""

    def fake_get_info(url):
        return make_info()

    monkeypatch.setattr(yt, "get_info", fake_get_info)
    r = client.get("/api/info", params={"url": "https://www.youtube.com/watch?v=abc12345678"})
    assert r.status_code == 200
    assert r.json()["id"] == "x"


def test_info_rejects_bad_url(client):
    r = client.get("/api/info", params={"url": "https://vimeo.com/1"})
    assert r.status_code == 400


@pytest.mark.parametrize(
    ("exception", "expected_status"),
    [
        (yt.VideoNotFoundError("Vídeo privado"), 404),
        (yt.VideoNotFoundError("Vídeo indisponível"), 404),
        (PermissionError("Restrição de idade"), 451),
        (yt.BotCheckError("YouTube bloqueou a requisição (verificação anti-bot)."), 503),
        (ConnectionError("Falha de rede"), 502),
        (RuntimeError("falha inesperada"), 500),
        (KeyError("bug interno"), 500),  # LookupError genérico vira 500
    ],
    ids=[
        "video-not-found-private",
        "video-not-found-unavailable",
        "age-restricted",
        "bot-check",
        "connection-error",
        "runtime-error",
        "keyerror-bug",
    ],
)
def test_info_error_mapping(monkeypatch, client, exception, expected_status):
    def fake_get_info(url):
        raise exception

    monkeypatch.setattr(yt, "get_info", fake_get_info)
    r = client.get("/api/info", params={"url": "https://www.youtube.com/watch?v=abc12345678"})
    assert r.status_code == expected_status
    assert "detail" in r.json()


def test_info_bot_check_returns_503_with_retry_after(monkeypatch, client):
    """Bot challenge: 503 + Retry-After with a message that is not age-related."""

    def fake_get_info(url):
        raise yt.BotCheckError(
            "YouTube bloqueou a requisição (verificação anti-bot). "
            "Tente novamente mais tarde ou use outra rede."
        )

    monkeypatch.setattr(yt, "get_info", fake_get_info)
    r = client.get("/api/info", params={"url": "https://www.youtube.com/watch?v=abc12345678"})
    assert r.status_code == 503
    assert "anti-bot" in r.json()["detail"]
    assert "idade" not in r.json()["detail"].lower()
    assert r.headers.get("Retry-After")


def test_info_passes_raw_url_with_whitespace_to_get_info(monkeypatch, client):
    """get_info recebe a URL crua do query param (com espaços); o strip é interno."""
    captured = {}

    def fake_get_info(url):
        captured["url"] = url
        return make_info()

    monkeypatch.setattr(yt, "get_info", fake_get_info)
    r = client.get(
        "/api/info",
        params={"url": "  https://www.youtube.com/watch?v=abc12345678  "},
    )
    assert r.status_code == 200
    # get_info recebe a URL (pode ter whitespace; yt.get_info faz strip interno)
    assert captured["url"] == "  https://www.youtube.com/watch?v=abc12345678  "


def test_info_short_url_returns_422(client):
    """Query(min_length=8) retorna 422 para URLs curtas demais."""
    r = client.get("/api/info", params={"url": "https"})
    assert r.status_code == 422


# --- download streaming ---


def test_download_rejects_bad_format_id(client):
    """format_id com caractere inválido → 400 (ValueError do build_download_command)."""
    r = client.get(
        "/api/download",
        params={
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "format_id": "bad id!",
        },
    )
    assert r.status_code == 400
    assert "detail" in r.json()


def test_download_rejects_non_youtube_url(client):
    r = client.get(
        "/api/download",
        params={
            "url": "https://vimeo.com/12345678",
            "format_id": "22",
        },
    )
    assert r.status_code == 400


def test_download_requires_format_id(client):
    """format_id é obrigatório (Query required)."""
    r = client.get(
        "/api/download",
        params={"url": "https://www.youtube.com/watch?v=abc12345678"},
    )
    assert r.status_code == 422


def test_download_streams_video_mocked(monkeypatch, client, ffmpeg_available):
    """Mocka Popen + get_info para validar contrato de streaming (bytes + headers)."""
    monkeypatch.setattr(
        subprocess, "Popen", make_pipeline_popen(b"chunk-0chunk-1chunk-2", returncode=0)
    )
    monkeypatch.setattr(
        yt,
        "get_info",
        lambda url: make_info(id="abc12345678", title="Meu Vídeo: teste"),
    )
    r = client.get(
        "/api/download",
        params={
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "format_id": "22",
        },
    )
    assert r.status_code == 200
    assert r.content == b"chunk-0chunk-1chunk-2"
    assert r.headers["content-type"] == "video/mp4"
    cd = r.headers["content-disposition"]
    assert "attachment" in cd
    assert "Meu Vdeo teste.mp4" in cd


def test_download_streams_audio_mocked(monkeypatch, client, ffmpeg_available):
    """audio_only=True → media_type audio/mpeg, extensão .mp3."""
    monkeypatch.setattr(subprocess, "Popen", make_pipeline_popen(b"audio-bytes"))
    monkeypatch.setattr(
        yt,
        "get_info",
        lambda url: make_info(id="abc12345678", title="Musica Top"),
    )
    r = client.get(
        "/api/download",
        params={
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "format_id": "140",
            "audio_only": "true",
        },
    )
    assert r.status_code == 200
    assert r.content == b"audio-bytes"
    assert r.headers["content-type"] == "audio/mpeg"
    assert "Musica Top.mp3" in r.headers["content-disposition"]


def test_download_ffmpeg_missing_returns_500(monkeypatch, client):
    """FfmpegMissingError de ensure_ffmpeg → 500 com a mensagem original."""
    monkeypatch.setattr(yt.shutil, "which", lambda name: None)
    r = client.get(
        "/api/download",
        params={
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "format_id": "22",
        },
    )
    assert r.status_code == 500
    assert r.json()["detail"] == "ffmpeg não encontrado. Instale com: sudo apt install ffmpeg"


def test_download_info_failure_uses_default_filename(monkeypatch, client, ffmpeg_available):
    """Se get_info falha, filename default 'video.mp4' (download não é bloqueado)."""
    monkeypatch.setattr(subprocess, "Popen", make_pipeline_popen(b"ok"))
    monkeypatch.setattr(yt, "get_info", raising(ConnectionError("fail")))
    r = client.get(
        "/api/download",
        params={
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "format_id": "22",
        },
    )
    assert r.status_code == 200
    assert "video.mp4" in r.headers["content-disposition"]


# --- fix round 1: fail-fast antes dos headers + cleanup robusto ---


def test_download_popen_oserror_returns_500_before_headers(monkeypatch, client, ffmpeg_available):
    """Popen raising OSError (ex.: binário ausente) → 500 ANTES dos headers.

    Sem esse fix, o endpoint retornaria 200 e truncaria no meio — cliente não
    distinguiria de download incompleto.
    """
    monkeypatch.setattr(subprocess, "Popen", raising(OSError(2, "No such file or directory")))
    monkeypatch.setattr(yt, "get_info", lambda url: make_info(title="T"))
    r = client.get(
        "/api/download",
        params={
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "format_id": "22",
        },
    )
    assert r.status_code == 500
    assert "detail" in r.json()


def test_download_subprocess_dies_before_first_chunk_returns_502(
    monkeypatch, client, ffmpeg_available
):
    """Pipeline morre na largada com stdout vazio → 502 ANTES dos headers.

    yt-dlp pode sair com rc!=0 imediatamente (formato indisponível, DRM, etc.).
    O endpoint faz ``await to_thread(proc.wait, 5)`` para obter o rc real.
    rc != 0 ⇒ 502 antes dos headers.
    """
    monkeypatch.setattr(subprocess, "Popen", make_pipeline_popen(b"", returncode=1))
    monkeypatch.setattr(yt, "get_info", lambda url: make_info(title="T"))
    r = client.get(
        "/api/download",
        params={
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "format_id": "22",
        },
    )
    assert r.status_code == 502
    assert "detail" in r.json()


def test_download_empty_stdout_wait_nonzero_returns_502(monkeypatch, client, ffmpeg_available):
    """Regressão F1: pipe fechado + wait()=1 ⇒ 502 (não 200 vazio).

    Cenário: ffmpeg fecha stdout antes de ``waitpid()`` atualizar.
    Agora usa ``wait()`` diretamente para obter o rc real.
    """
    monkeypatch.setattr(subprocess, "Popen", make_race_popen(returncode=1, pid=55555))
    monkeypatch.setattr(yt, "get_info", lambda url: make_info(title="T"))
    r = client.get(
        "/api/download",
        params={
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "format_id": "22",
        },
    )
    assert r.status_code == 502
    assert "detail" in r.json()


def test_download_ffmpeg_exits_with_partial_header_returns_502(
    monkeypatch, client, ffmpeg_available
):
    """Regressão: ffmpeg escreve header parcial (ftyp...) e sai rc=1 ⇒ 502, não 200.

    Cenário: ffmpeg encontra codec incompatível, escreve alguns bytes de header
    (ex: "ftyp" MP4 box) e sai com rc!=0. Sem fail-fast, first_chunk não-vazio
    faria o endpoint retornar 200 com arquivo corrompido. Com fail-fast, para
    output <64KB, o endpoint faz wait(5) para obter o rc real e retorna 502.
    """
    partial_header = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2"  # 20 bytes
    monkeypatch.setattr(subprocess, "Popen", make_partial_header_popen(partial_header))
    monkeypatch.setattr(yt, "get_info", lambda url: make_info(title="T"))
    r = client.get(
        "/api/download",
        params={
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "format_id": "22",
        },
    )
    assert r.status_code == 502, "Expected 502 for partial header with rc!=0"
    assert "detail" in r.json()


def test_download_ffmpeg_poll_none_wait_nonzero_returns_502(monkeypatch, client, ffmpeg_available):
    """Race guard: poll()=None (stdout fechado, proc não reaped) + wait()=1 ⇒ 502.

    Cenário real: pipe fechado pelo ffmpeg mas ``waitpid()`` não atualizou ainda.
    Sem race guard, poll() retornaria None ⇒ endpoint retornaria 200 com arquivo
    corrompido. Agora, para output <64KB, usa wait(5) para obter o rc real.
    """
    partial_header = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00"  # 16 bytes
    monkeypatch.setattr(
        subprocess,
        "Popen",
        make_race_popen(partial_header, returncode=None, pid=88888),
    )
    monkeypatch.setattr(yt, "get_info", lambda url: make_info(title="T"))
    r = client.get(
        "/api/download",
        params={
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "format_id": "22",
        },
    )
    assert r.status_code == 502, "Expected 502 when poll()=None but wait()=1"
    assert "detail" in r.json()


def test_download_subprocess_timeout_triggers_kill_and_logs_warning(
    monkeypatch, client, caplog, ffmpeg_available
):
    """wait(timeout=10) estoura → kill() + re-wait + log warning. Evita órfão."""
    captured_instances: list = []
    # Dados >= 64KB para NÃO entrar no fail-fast do header parcial
    # (que usa wait(5) para output < 64KB). Este teste exercita o timeout
    # no finally do generator (wait(10) após streaming completo).
    payload = b"x" * (64 * 1024 + 10)  # 64KB + 10 bytes
    monkeypatch.setattr(subprocess, "Popen", make_timeout_popen(payload, captured_instances))
    monkeypatch.setattr(yt, "get_info", lambda url: make_info(title="T"))
    with caplog.at_level("WARNING", logger="yt_downloader"):
        r = client.get(
            "/api/download",
            params={
                "url": "https://www.youtube.com/watch?v=abc12345678",
                "format_id": "22",
            },
        )
    assert r.status_code == 200
    assert r.content == payload
    # F3: assert kill() foi efetivamente chamado na instância capturada
    assert captured_instances, "fake de timeout deve ter sido instanciado"
    fake = captured_instances[0]
    assert fake.killed is True, "kill() deve ser chamado após wait() timeout"
    # Log warning com pid deve ter sido emitido
    msgs = [rec.getMessage() for rec in caplog.records]
    assert any("killing pid=99999" in m for m in msgs), msgs


# --- pipeline fix: containers corretos (MP4/MKV e M4A/MP3) ---


def test_download_pipeline_creates_two_popen_calls(monkeypatch, client, ffmpeg_available):
    """Endpoint cria yt-dlp + ffmpeg (2 Popen calls, não 1)."""
    popen_calls: list[list] = []
    monkeypatch.setattr(subprocess, "Popen", make_tracking_popen(popen_calls, data=b"ok"))
    monkeypatch.setattr(yt, "get_info", lambda url: make_info(title="T"))
    r = client.get(
        "/api/download",
        params={
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "format_id": "22",
        },
    )
    assert r.status_code == 200
    assert len(popen_calls) == 2, f"Expected 2 Popen calls, got {len(popen_calls)}"
    # 1ª chamada: yt-dlp
    yt_cmd = popen_calls[0]
    assert "yt_dlp" in " ".join(yt_cmd)
    # 2ª chamada: ffmpeg com pipe:0 input
    ff_cmd = popen_calls[1]
    assert ff_cmd[0] == "ffmpeg"
    assert "pipe:0" in ff_cmd
    assert "pipe:1" in ff_cmd


def test_download_pipeline_audio_uses_ffmpeg_mp3(monkeypatch, client, ffmpeg_available):
    """audio_only=True → ffmpeg transcode para MP3."""
    popen_calls: list[list] = []
    monkeypatch.setattr(subprocess, "Popen", make_tracking_popen(popen_calls, data=b"mp3data"))
    monkeypatch.setattr(yt, "get_info", lambda url: make_info(title="T"))
    r = client.get(
        "/api/download",
        params={
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "format_id": "140",
            "audio_only": "true",
        },
    )
    assert r.status_code == 200
    ff_cmd = popen_calls[1]
    assert "mp3" in ff_cmd
    assert "-vn" in ff_cmd


def test_health_returns_ok(client):
    """Sonda de monitoramento (uptime/Docker) precisa de 200, não 404."""
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


# --- runtime error mapping ---


def test_info_generic_runtime_error_returns_erro_interno(monkeypatch, client):
    monkeypatch.setattr(yt, "get_info", raising(RuntimeError("detalhe sensível")))
    r = client.get("/api/info", params={"url": "https://www.youtube.com/watch?v=abc12345678"})
    assert r.status_code == 500
    assert r.json()["detail"] == "Erro interno"


def test_info_ffmpeg_missing_exposes_detail(monkeypatch, client):
    exc = yt.FfmpegMissingError("ffmpeg não encontrado. Instale com: sudo apt install ffmpeg")
    monkeypatch.setattr(yt, "get_info", raising(exc))
    r = client.get("/api/info", params={"url": "https://www.youtube.com/watch?v=abc12345678"})
    assert r.status_code == 500
    assert r.json()["detail"] == str(exc)


def test_info_timeout_returns_504(monkeypatch, client):
    def slow_get_info(url):
        time.sleep(0.3)
        return make_info()

    monkeypatch.setattr(main, "_INFO_TIMEOUT", 0.05)
    monkeypatch.setattr(yt, "get_info", slow_get_info)
    r = client.get("/api/info", params={"url": "https://www.youtube.com/watch?v=abc12345678"})
    assert r.status_code == 504
    assert r.json()["detail"] == "Tempo esgotado ao ler YouTube"


# --- download regressions: vazio, semáforo, stderr ---


def test_download_bot_check_error_uses_default_filename(monkeypatch, client, ffmpeg_available):
    monkeypatch.setattr(subprocess, "Popen", make_pipeline_popen(b"ok"))
    monkeypatch.setattr(yt, "get_info", raising(yt.BotCheckError("verificação anti-bot")))
    r = client.get(
        "/api/download",
        params={
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "format_id": "22",
        },
    )
    assert r.status_code == 200
    assert "video.mp4" in r.headers["content-disposition"]


def test_download_empty_stdout_rc0_returns_502(monkeypatch, client, ffmpeg_available):
    """Regressão: stdout vazio com rc==0 não pode virar 200 vazio."""
    monkeypatch.setattr(subprocess, "Popen", make_pipeline_popen(b"", returncode=0))
    monkeypatch.setattr(yt, "get_info", lambda url: make_info(title="T"))
    r = client.get(
        "/api/download",
        params={
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "format_id": "22",
        },
    )
    assert r.status_code == 502
    assert "detail" in r.json()


def _flaky_pipeline_popen(data: bytes = b"ok", fail_attempts: int = 1):
    """Fake Popen: as ``fail_attempts`` primeiras tentativas (2 Popen cada) falham.

    Simula o 403 intermitente do googlevideo: yt-dlp+ffmpeg saem sem dados e
    a tentativa seguinte (extração nova) funciona.
    """
    state = {"calls": 0}

    class FakePopen:
        def __init__(self, cmd, *args, **kwargs):
            state["calls"] += 1
            attempt_idx = (state["calls"] - 1) // 2
            ok = attempt_idx >= fail_attempts
            self.returncode = 0 if ok else 1
            self.pid = 9000 + state["calls"]
            self.stdout = make_stdout(data if ok else b"")

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            self.returncode = -9

    return FakePopen, state


def test_download_retries_transient_pipeline_failure_before_headers(
    monkeypatch, client, ffmpeg_available, caplog
):
    """Falha transitória (stdout vazio antes dos headers) → nova extração → 200."""
    fake, state = _flaky_pipeline_popen(b"video-bytes", fail_attempts=1)
    monkeypatch.setattr(subprocess, "Popen", fake)
    monkeypatch.setattr(yt, "get_info", lambda url: make_info(title="T"))
    with caplog.at_level("WARNING", logger="yt_downloader"):
        r = client.get(
            "/api/download",
            params={
                "url": "https://www.youtube.com/watch?v=abc12345678",
                "format_id": "160",
            },
        )
    assert r.status_code == 200
    assert r.content == b"video-bytes"
    assert state["calls"] == 4, "2 Popen por tentativa × 2 tentativas"
    assert any("download attempt 1/3 failed" in rec.getMessage() for rec in caplog.records)


def test_download_gives_502_after_all_retries_and_releases_semaphore(
    monkeypatch, client, ffmpeg_available
):
    fake, state = _flaky_pipeline_popen(b"", fail_attempts=99)
    monkeypatch.setattr(subprocess, "Popen", fake)
    monkeypatch.setattr(yt, "get_info", lambda url: make_info(title="T"))
    r = client.get(
        "/api/download",
        params={
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "format_id": "160",
        },
    )
    assert r.status_code == 502
    assert r.json()["detail"] == "Download falhou"
    assert state["calls"] == 6, "3 tentativas × 2 Popen"
    assert _semaphore_slots_available()


def _semaphore_slots_available(count: int = 3) -> bool:
    acquired = 0
    try:
        for _ in range(count):
            if not main._DOWNLOAD_SEM.acquire(blocking=False):
                return False
            acquired += 1
        return True
    finally:
        for _ in range(acquired):
            main._DOWNLOAD_SEM.release()


@pytest.mark.parametrize(
    "exc",
    [RuntimeError("falha inesperada"), Exception("falha inesperada")],
    ids=["runtime", "unexpected"],
)
def test_download_build_ffmpeg_error_releases_semaphore(monkeypatch, client, ffmpeg_available, exc):
    monkeypatch.setattr(yt, "build_ffmpeg_command", raising(exc))
    r = client.get(
        "/api/download",
        params={
            "url": "https://www.youtube.com/watch?v=abc12345678",
            "format_id": "22",
        },
    )
    assert r.status_code == 500
    assert r.json()["detail"] == "Erro interno"
    assert _semaphore_slots_available()


def test_download_invalid_requests_do_not_exhaust_semaphore(client):
    assert _semaphore_slots_available()
    for _ in range(3):
        r = client.get(
            "/api/download",
            params={
                "url": "https://www.youtube.com/watch?v=abc12345678",
                "format_id": "bad id!",
            },
        )
        assert r.status_code == 400
    assert _semaphore_slots_available()


def test_download_returns_503_when_semaphore_saturated(client):
    acquired = 0
    try:
        while acquired < 3 and main._DOWNLOAD_SEM.acquire(blocking=False):
            acquired += 1
        assert acquired == 3
        r = client.get(
            "/api/download",
            params={
                "url": "https://www.youtube.com/watch?v=abc12345678",
                "format_id": "22",
            },
        )
    finally:
        for _ in range(acquired):
            main._DOWNLOAD_SEM.release()
    assert r.status_code == 503
    assert r.headers.get("Retry-After") == "10"
    assert "detail" in r.json()


def _make_stderr_writing_popen(message: bytes, returncode: int = 1):
    """Fake Popen que escreve ``message`` no kwarg stderr e falha na largada."""

    class FakePopen:
        def __init__(self, cmd, *args, **kwargs):
            self.returncode = returncode
            self.pid = 4242
            self.killed = False
            self.stdout = make_stdout(b"")
            stderr = kwargs.get("stderr")
            if stderr is not None:
                stderr.write(message)

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            self.killed = True
            self.returncode = -9

    return FakePopen


def test_download_failure_logs_stderr_tail_not_exposed(
    monkeypatch, client, caplog, ffmpeg_available
):
    monkeypatch.setattr(
        subprocess, "Popen", _make_stderr_writing_popen(b"ERRO-YTDLP", returncode=1)
    )
    monkeypatch.setattr(yt, "get_info", lambda url: make_info(title="T"))
    with caplog.at_level("WARNING", logger="yt_downloader"):
        r = client.get(
            "/api/download",
            params={
                "url": "https://www.youtube.com/watch?v=abc12345678",
                "format_id": "22",
            },
        )
    assert r.status_code == 502
    assert "ERRO-YTDLP" not in r.text
    msgs = [rec.getMessage() for rec in caplog.records]
    assert any("ERRO-YTDLP" in m for m in msgs), msgs


# --- segurança / estáticos ---


def test_security_headers_and_csp_without_unpkg(client):
    r = client.get("/health")
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert r.headers["Referrer-Policy"] == "no-referrer"
    _assert_csp(r, "/health")


@pytest.mark.parametrize(
    ("path", "expected_status"),
    [
        ("/health", 200),
        ("/", 200),
        ("/static/app.js", 200),
        ("/static/app-core.js", 200),
        ("/static/tailwind.css", 200),
        ("/static/styles.css", 200),
        ("/api/info?url=https%3A%2F%2Fvimeo.com%2F12345678", 400),
        ("/api/info?url=x", 422),
    ],
    ids=[
        "health",
        "index",
        "app-js",
        "app-core-js",
        "tailwind-css",
        "styles-css",
        "error-400-invalid-host",
        "error-422-short-url",
    ],
)
def test_csp_directives_complete_on_success_and_error_responses(client, path, expected_status):
    """CSP completa (conjunto exato de diretivas) em HTML, assets e erros."""
    r = client.get(path)
    assert r.status_code == expected_status, path
    _assert_csp(r, path)


def test_static_assets_are_served(client):
    """Assets do frontend servidos pelo mount /static com content-type correto."""
    expected_types = {
        "index.html": "text/html",
        "app.js": "javascript",
        "app-core.js": "javascript",
        "styles.css": "text/css",
        "tailwind.css": "text/css",
        "theme.js": "javascript",
    }
    for asset, expected_type in expected_types.items():
        r = client.get(f"/static/{asset}")
        assert r.status_code == 200, asset
        assert r.content, asset
        assert expected_type in r.headers["content-type"], (asset, r.headers["content-type"])


def test_root_without_index_returns_500(monkeypatch, client, tmp_path):
    monkeypatch.setattr(main, "STATIC_DIR", tmp_path)
    r = client.get("/")
    assert r.status_code == 500
    assert "index.html" in r.json()["detail"]
