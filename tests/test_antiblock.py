"""Anti-bloqueio leve: cache, retry 429, dedup download, rate-limit por IP."""

from __future__ import annotations

import subprocess

import yt_dlp
from fastapi import HTTPException

from app import yt
from app.main import _check_rate_limit, clear_rate_limit_store
from tests.helpers import make_fake_popen, make_fake_ydl, make_raw


def test_info_cache_hit_avoids_second_extraction(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(payload=make_raw(), captured=captured),
    )
    url = "https://www.youtube.com/watch?v=abc12345678"
    yt.get_info(url)
    yt.get_info(url)
    assert len(captured["calls"]) == 1


def test_info_retries_on_429_then_succeeds(monkeypatch):
    captured = {}

    def payload(url):
        if len(captured["calls"]) == 1:
            raise yt_dlp.utils.DownloadError("HTTP Error 429: Too Many Requests")
        return make_raw()

    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(payload=payload, captured=captured),
    )
    info = yt.get_info("https://www.youtube.com/watch?v=abc12345678")
    assert info["id"] == "abc123"
    assert len(captured["calls"]) == 2


def test_yt_dlp_opts_include_retries(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(payload=make_raw(), captured=captured),
    )
    yt.get_info("https://www.youtube.com/watch?v=abc12345678")
    opts = captured["opts"]
    assert opts.get("retries") == 1
    assert opts.get("fragment_retries") == 3


def test_rate_limit_blocks_after_limit():
    clear_rate_limit_store()
    for _ in range(5):
        _check_rate_limit("1.2.3.4", "info", limit=5, window=60)
    try:
        _check_rate_limit("1.2.3.4", "info", limit=5, window=60)
    except HTTPException as e:
        assert e.status_code == 429
    else:
        raise AssertionError("deveria limitar")


def test_download_reuses_cached_info(monkeypatch, client, ffmpeg_available):
    captured = {}
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(payload=make_raw(), captured=captured),
    )
    monkeypatch.setattr(
        subprocess,
        "Popen",
        make_fake_popen(
            data=b"x" * 70000,
            returncode=0,
            pid=1,
            poll_mode="omit",
            kill_returncode=None,
        ),
    )
    url = "https://www.youtube.com/watch?v=abc12345678"
    r1 = client.get("/api/info", params={"url": url})
    assert r1.status_code == 200
    r2 = client.get("/api/download", params={"url": url, "format_id": "22"})
    assert r2.status_code == 200
    assert len(captured["calls"]) == 1


def test_validate_accepts_port_and_uppercase():
    assert yt.validate_youtube_url("https://www.youtube.com:443/watch?v=abc12345678")
    assert yt.validate_youtube_url("https://WWW.YOUTUBE.COM/watch?v=abc12345678")


def test_cache_returns_copy_not_reference(monkeypatch):
    monkeypatch.setattr("yt_dlp.YoutubeDL", make_fake_ydl(payload=make_raw()))
    url = "https://www.youtube.com/watch?v=abc12345678"
    a = yt.get_info(url)
    a["title"] = "MUTADO"
    assert yt.get_info(url)["title"] != "MUTADO"


def test_cache_bounded_maxsize(monkeypatch):
    def payload(url):
        raw = make_raw()
        raw["id"] = url.rsplit("v=", 1)[-1]
        return raw

    monkeypatch.setattr("yt_dlp.YoutubeDL", make_fake_ydl(payload=payload))
    monkeypatch.setattr(yt, "_INFO_MAXSIZE", 5)
    for i in range(10):
        yt.get_info(f"https://www.youtube.com/watch?v=vid{i:08d}")
    assert len(yt._INFO_CACHE) <= 5


def test_security_headers_present(client):
    r = client.get("/")
    assert r.headers.get("X-Content-Type-Options") == "nosniff"
    assert "Content-Security-Policy" in r.headers


def test_info_generic_error_on_network(monkeypatch, client):
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(
            exc=yt_dlp.utils.DownloadError("unable to download webpage: http://secret-internal")
        ),
    )
    r = client.get("/api/info", params={"url": "https://www.youtube.com/watch?v=abc12345678"})
    assert r.status_code == 502
    assert "secret-internal" not in r.json()["detail"]
