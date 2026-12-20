"""Factories e fakes compartilhados entre os testes."""

from __future__ import annotations

import subprocess

_UNSET = object()


def make_fake_ydl(payload=None, exc=None, captured=None):
    """Retorna uma classe fake de ``yt_dlp.YoutubeDL`` (context manager).

    ``captured`` (dict opcional) recebe:
    - ``opts``: opções passadas ao construtor;
    - ``url``: última URL passada a ``extract_info``;
    - ``calls``: lista de URLs extraídas, em ordem.

    ``payload`` pode ser um dict ou ``callable(url) -> dict`` (para cenários
    com estado, ex.: retry após 429). Se ``exc`` for definido, ``extract_info``
    levanta essa exceção.
    """
    if captured is None:
        captured = {}

    class FakeYDL:
        def __init__(self, opts=None, *args, **kwargs):
            captured["opts"] = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            captured["url"] = url
            captured.setdefault("calls", []).append(url)
            if exc is not None:
                raise exc
            if callable(payload):
                return payload(url)
            return payload

    return FakeYDL


class FakeStdout:
    """stdout em memória com ``read(size)`` e ``close()``."""

    def __init__(self, data: bytes = b""):
        self._data = data
        self._pos = 0

    def read(self, size: int) -> bytes:
        chunk = self._data[self._pos : self._pos + size]
        self._pos += len(chunk)
        return chunk

    def close(self) -> None:
        pass


def make_stdout(data: bytes = b"") -> FakeStdout:
    return FakeStdout(data)


def make_fake_popen(
    data: bytes = b"",
    returncode: int | None = 0,
    *,
    pid: int = 12345,
    poll_mode: str = "returncode",
    wait_return: int | None = None,
    wait_timeout_once: bool = False,
    kill_returncode: int | None = -9,
    commands: list | None = None,
    instances: list | None = None,
):
    """Retorna uma classe fake de ``subprocess.Popen``.

    - ``poll_mode``: ``"returncode"`` (poll devolve o rc atual), ``"none"``
      (poll sempre None, cenário de race) ou ``"omit"`` (sem método poll).
    - ``wait_return``: rc fixo retornado por ``wait()``; None usa o rc atual.
    - ``wait_timeout_once``: 1ª chamada de ``wait()`` levanta
      ``TimeoutExpired`` e seta rc=-9; chamadas seguintes retornam o rc atual.
    - ``kill_returncode``: rc setado por ``kill()``; None mantém o rc atual.
    - ``commands``: lista onde cada argv é registrado (cópia).
    - ``instances``: lista onde cada instância é registrada.
    """

    class FakePopen:
        def __init__(self, cmd, *args, **kwargs):
            self.returncode = returncode
            self.pid = pid
            self.killed = False
            self._wait_calls = 0
            self.stdout = make_stdout(data)
            if commands is not None:
                commands.append(list(cmd))
            if instances is not None:
                instances.append(self)

        def wait(self, timeout=None):
            self._wait_calls += 1
            if wait_timeout_once and self._wait_calls == 1:
                self.returncode = -9
                raise subprocess.TimeoutExpired(cmd="fake", timeout=timeout)
            if wait_return is not None:
                self.returncode = wait_return
                return wait_return
            return self.returncode

        def kill(self):
            self.killed = True
            if kill_returncode is not None:
                self.returncode = kill_returncode
            return None

    if poll_mode == "returncode":

        def poll(self):
            return self.returncode

        FakePopen.poll = poll
    elif poll_mode == "none":

        def poll(self):
            return None

        FakePopen.poll = poll

    return FakePopen


def make_pipeline_popen(data: bytes, returncode: int = 0):
    """Fake do pipeline yt-dlp | ffmpeg: stdout com ``data`` e rc fixo."""
    return make_fake_popen(data=data, returncode=returncode, pid=12345)


def make_tracking_popen(commands: list, data: bytes = b"ok"):
    """Fake que registra cada argv em ``commands``; stdout com ``data``."""
    return make_fake_popen(
        data=data,
        returncode=0,
        pid=42,
        poll_mode="omit",
        kill_returncode=None,
        commands=commands,
    )


def make_race_popen(data: bytes = b"", *, returncode: int | None = None, pid: int = 88888):
    """Race guard: ``poll()`` retorna None e ``wait()`` resolve o rc para 1."""
    return make_fake_popen(
        data=data,
        returncode=returncode,
        pid=pid,
        poll_mode="none",
        wait_return=1,
    )


def make_partial_header_popen(data: bytes, pid: int = 77777):
    """ffmpeg escreve header parcial e sai rc=1; poll/wait devolvem 1."""
    return make_fake_popen(
        data=data,
        returncode=1,
        pid=pid,
        kill_returncode=None,
    )


def make_timeout_popen(data: bytes, instances: list, pid: int = 99999):
    """wait() estoura na 1ª chamada; kill() marca a instância e seta rc=-9."""
    return make_fake_popen(
        data=data,
        returncode=None,
        pid=pid,
        wait_timeout_once=True,
        instances=instances,
    )


def make_info(**overrides):
    """Dict completo de resposta de ``/api/info``."""
    info = {
        "id": "x",
        "title": "T",
        "channel": "C",
        "duration_sec": 10,
        "duration_str": "0:10",
        "views": 5,
        "upload_date": "20240101",
        "thumbnail": "http://t",
        "formats": [],
    }
    info.update(overrides)
    return info


def make_raw(**overrides):
    """Payload cru do yt-dlp (entrada de ``yt.get_info``)."""
    raw = {
        "id": "abc123",
        "title": "Titulo Teste",
        "channel": "Canal X",
        "duration": 65,
        "view_count": 1000,
        "upload_date": "20240101",
        "thumbnail": "http://img",
        "formats": [],
    }
    raw.update(overrides)
    return raw


def make_format(fid, ext, res, abr, size, kind):
    """Format curado no formato usado por ``yt._curate_formats``."""
    vc = "none" if kind == "audio" else "avc1"
    ac = "none" if kind == "video" else "opus"
    return {
        "format_id": fid,
        "ext": ext,
        "resolution": res,
        "abr": abr,
        "filesize": size,
        "vcodec": vc,
        "acodec": ac,
        "kind": kind,
    }


def raising(exc: BaseException):
    """Retorna função que sempre levanta ``exc`` (para monkeypatch)."""

    def _raise(*args, **kwargs):
        raise exc

    return _raise
