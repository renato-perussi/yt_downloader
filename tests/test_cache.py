"""Cache de get_info: chave canônica, TTL, limite, purga e deepcopy."""

from __future__ import annotations

import pytest

from app import yt
from tests.helpers import make_fake_ydl, make_info, make_raw


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/watch?v=abc12345678",
        "https://www.youtube.com/watch?v=abc12345678&si=xyz",
        "https://m.youtube.com/watch?v=abc12345678&t=10s",
        "https://youtu.be/abc12345678",
        "https://youtu.be/abc12345678?t=42",
        "https://www.youtube.com/shorts/abc12345678",
        "https://www.youtube.com/embed/abc12345678",
    ],
)
def test_cache_key_canonicalizes_accepted_variants(url):
    assert yt._cache_key(url) == "https://www.youtube.com/watch?v=abc12345678"


def test_cache_hit_across_url_variants_extracts_once(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(payload=make_raw(), captured=captured),
    )
    info1 = yt.get_info("https://www.youtube.com/watch?v=abc12345678&si=xyz")
    info2 = yt.get_info("https://youtu.be/abc12345678")
    info3 = yt.get_info("https://www.youtube.com/shorts/abc12345678")
    assert len(captured["calls"]) == 1
    assert info1 == info2 == info3
    assert list(yt._INFO_CACHE) == ["https://www.youtube.com/watch?v=abc12345678"]


def test_cache_different_ids_do_not_collide(monkeypatch):
    captured = {}

    def payload(url):
        raw = make_raw()
        raw["id"] = url.rsplit("=", 1)[-1]
        return raw

    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(payload=payload, captured=captured),
    )
    a = yt.get_info("https://www.youtube.com/watch?v=aaaaaaaaaaa")
    b = yt.get_info("https://www.youtube.com/watch?v=bbbbbbbbbbb")
    assert a["id"] == "aaaaaaaaaaa"
    assert b["id"] == "bbbbbbbbbbb"
    assert len(captured["calls"]) == 2
    assert len(yt._INFO_CACHE) == 2


def test_cache_ttl_hit_then_miss_and_removal(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(yt.time, "monotonic", lambda: now[0])
    key = yt._cache_key("https://www.youtube.com/watch?v=abc12345678")
    yt._cache_set(key, make_info())
    now[0] += yt._INFO_TTL - 0.1
    assert yt._cache_get(key) == make_info()
    now[0] += 0.1
    assert yt._cache_get(key) is None
    assert key not in yt._INFO_CACHE


def test_get_info_reextracts_after_ttl(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(yt.time, "monotonic", lambda: now[0])
    captured = {}
    monkeypatch.setattr(
        "yt_dlp.YoutubeDL",
        make_fake_ydl(payload=make_raw(), captured=captured),
    )
    url = "https://www.youtube.com/watch?v=abc12345678"
    yt.get_info(url)
    now[0] += yt._INFO_TTL
    yt.get_info(url)
    assert len(captured["calls"]) == 2


def test_cache_purges_expired_entries_when_full(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(yt.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(yt, "_INFO_MAXSIZE", 2)
    yt._cache_set("a", make_info(id="a"))
    now[0] = 10.0
    yt._cache_set("b", make_info(id="b"))
    now[0] = yt._INFO_TTL + 5  # "a" expirou (exp=900); "b" ainda vale (exp=910)
    yt._cache_set("c", make_info(id="c"))
    assert "a" not in yt._INFO_CACHE
    assert set(yt._INFO_CACHE) == {"b", "c"}


def test_cache_evicts_oldest_fifo_when_full_without_expired(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(yt.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(yt, "_INFO_MAXSIZE", 2)
    yt._cache_set("a", make_info(id="a"))
    now[0] = 1.0
    yt._cache_set("b", make_info(id="b"))
    now[0] = 2.0
    yt._cache_set("c", make_info(id="c"))
    assert set(yt._INFO_CACHE) == {"b", "c"}
    assert [entry[1]["id"] for entry in yt._INFO_CACHE.values()] == ["b", "c"]


def test_cache_set_and_get_deepcopy(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(yt.time, "monotonic", lambda: now[0])
    payload = make_info(formats=[{"format_id": "22"}])
    yt._cache_set("k", payload)
    payload["title"] = "MUTADO"
    payload["formats"].append({"format_id": "hack"})
    got = yt._cache_get("k")
    assert got["title"] == "T"
    assert got["formats"] == [{"format_id": "22"}]
    got["formats"].clear()
    assert yt._cache_get("k")["formats"] == [{"format_id": "22"}]
