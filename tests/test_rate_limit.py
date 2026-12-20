import pytest
from fastapi import HTTPException

from app import main, yt
from tests.helpers import make_info


def test_rate_limit_429_via_http_info_with_retry_after(monkeypatch, client):
    # Só app.state.testing desliga o rate-limit; yt.TESTING não deve influir.
    monkeypatch.setattr(main.app.state, "testing", False)
    monkeypatch.setattr(yt, "TESTING", True)
    monkeypatch.setitem(main._RATE_LIMITS, "info", 2)
    monkeypatch.setattr(yt, "get_info", lambda url: make_info())
    params = {"url": "https://www.youtube.com/watch?v=abc12345678"}

    assert client.get("/api/info", params=params).status_code == 200
    assert client.get("/api/info", params=params).status_code == 200
    r = client.get("/api/info", params=params)
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) >= 1
    assert "detail" in r.json()


def test_rate_limit_keys_separate_by_ip_and_endpoint():
    main._check_rate_limit("1.1.1.1", "info", limit=1)
    with pytest.raises(HTTPException) as exc:
        main._check_rate_limit("1.1.1.1", "info", limit=1)
    assert exc.value.status_code == 429
    # Outro IP e outro endpoint têm buckets independentes.
    main._check_rate_limit("2.2.2.2", "info", limit=1)
    main._check_rate_limit("1.1.1.1", "download", limit=1)


def test_rate_limit_window_expires(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(main.time, "monotonic", lambda: now[0])
    main._check_rate_limit("ip", "info", limit=2, window=60)
    main._check_rate_limit("ip", "info", limit=2, window=60)
    with pytest.raises(HTTPException) as exc:
        main._check_rate_limit("ip", "info", limit=2, window=60)
    assert exc.value.status_code == 429
    assert exc.value.headers["Retry-After"] == "61"
    now[0] += 61
    main._check_rate_limit("ip", "info", limit=2, window=60)


def test_rate_limit_purge_and_maxkeys_eviction(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(main.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(main, "_RATE_MAXKEYS", 2)

    # move_to_end: hit na chave antiga a mantém; a mais antiga (b) é evictada.
    main._check_rate_limit("a", "info", limit=10)
    now[0] += 10
    main._check_rate_limit("b", "info", limit=10)
    now[0] += 10
    main._check_rate_limit("a", "info", limit=10)
    now[0] += 1
    main._check_rate_limit("c", "info", limit=10)
    assert set(main._RATE_STORE) == {("a", "info"), ("c", "info")}

    # Acima do cap: chaves expiradas são purgadas antes da evicção.
    main.clear_rate_limit_store()
    now[0] = 2000.0
    main._check_rate_limit("old", "info", limit=10)
    now[0] = 2050.0
    main._check_rate_limit("live", "info", limit=10)
    now[0] = 2061.0
    main._check_rate_limit("new", "info", limit=10)
    assert ("old", "info") not in main._RATE_STORE
    assert ("live", "info") in main._RATE_STORE
    assert ("new", "info") in main._RATE_STORE


def test_rate_limits_contract():
    assert main._RATE_LIMITS == {"info": 20, "download": 10}
    assert main._RATE_WINDOW_S == 60
