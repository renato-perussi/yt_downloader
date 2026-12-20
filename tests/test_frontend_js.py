"""Testes de comportamento do JS de frontend executando Node (sem deps npm).

- ``static/app-core.js`` é um UMD: no Node, ``require()`` devolve os helpers puros.
- ``static/theme.js`` é um IIFE que depende de DOM: carregamos com ``node:vm`` e
  stubs mínimos de ``window``/``document``/``localStorage``/``matchMedia``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from app.yt import validate_youtube_url

ROOT = Path(__file__).resolve().parent.parent
STATIC_ROOT = ROOT / "static"
APP_CORE = STATIC_ROOT / "app-core.js"
THEME_JS = STATIC_ROOT / "theme.js"


def _node() -> str:
    node = shutil.which("node")
    assert node, "node não encontrado no PATH (necessário para os testes de comportamento JS)"
    return node


def _run_js(script: str) -> object:
    """Roda ``node -e <script>`` e devolve o JSON impresso em stdout."""
    proc = subprocess.run(
        [_node(), "-e", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"node falhou (rc={proc.returncode}):\n{proc.stderr}\n--- script ---\n{script}"
        )
    stdout = proc.stdout.strip()
    assert stdout, "script Node não imprimiu resultado"
    return json.loads(stdout)


def _run_core(body: str) -> object:
    """Executa ``body`` com ``core = require(static/app-core.js)`` e retorna o JSON."""
    script = (
        f"const core = require({json.dumps(str(APP_CORE))});\n"
        "const result = (() => {\n"
        f"{body}\n"
        "})();\n"
        "process.stdout.write(JSON.stringify(result));"
    )
    return _run_js(script)


def test_format_views_handles_empty_values_and_pt_br_compaction():
    result = _run_core(
        """
        return {
          nullValue: core.formatViews(null),
          undefinedValue: core.formatViews(undefined),
          empty: core.formatViews(""),
          zero: core.formatViews(0),
          one: core.formatViews(1),
          thousand: core.formatViews(1200),
          millions: core.formatViews(2500000),
        };
        """
    )
    assert result == {
        "nullValue": "",
        "undefinedValue": "",
        "empty": "",
        "zero": "0 visualizações",
        "one": "1 visualização",
        "thousand": "1,2 mil visualizações",
        "millions": "2,5 mi de visualizações",
    }


def test_parse_height_and_video_quality_names_use_smaller_side_for_vertical():
    result = _run_core(
        """
        return {
          vertical: core.parseHeight("2160x3840"),
          landscape: core.parseHeight("1920x1080"),
          multiplication: core.parseHeight("1280×720"),
          suffixed: core.parseHeight("720p"),
          missing: core.parseHeight(null),
          verticalName: core.videoQualityName({ resolution: "2160x3840" }),
          fullHd: core.videoQualityName({ resolution: "1920x1080" }),
          hd: core.videoQualityName({ resolution: "720p" }),
          qhd: core.videoQualityName({ resolution: "2560x1440" }),
          unknown: core.videoQualityName({}),
        };
        """
    )
    assert result == {
        "vertical": 2160,
        "landscape": 1080,
        "multiplication": 720,
        "suffixed": 720,
        "missing": -1,
        "verticalName": "2160p 4K",
        "fullHd": "1080p Full HD",
        "hd": "720p HD",
        "qhd": "1440p QHD",
        "unknown": "?",
    }
    assert "3840p" not in result["verticalName"]


def test_quality_label_video_falls_back_to_mp4_and_audio_uses_mp3_tier():
    result = _run_core(
        """
        return {
          videoNoExt: core.qualityLabel(
            { resolution: "1920x1080", filesize: 1048576 },
            "video"
          ),
          audio128: core.qualityLabel({ abr: 128, filesize: 5 * 1048576 }, "audio"),
          tierHigh: core.audioTierLabel(128),
          tierMedium: core.audioTierLabel(80),
          tierLow: core.audioTierLabel(32),
          sizeMissing: core.fmtSize(null),
        };
        """
    )
    # O rótulo de áudio atual mostra a faixa (Alta/Média/Baixa) + MP3, não o bitrate.
    assert result == {
        "videoNoExt": "1080p Full HD · MP4 · ~1,0 MB",
        "audio128": "Alta · MP3 · ~5,0 MB",
        "tierHigh": "Alta",
        "tierMedium": "Média",
        "tierLow": "Baixa",
        "sizeMissing": "—",
    }


def test_normalize_youtube_url_adds_scheme_only_for_youtube_hosts():
    result = _run_core(
        """
        return {
          bareWatch: core.normalizeYouTubeUrl("youtube.com/watch?v=abc123"),
          httpsShort: core.normalizeYouTubeUrl("https://youtu.be/abc123"),
          padded: core.normalizeYouTubeUrl("  https://youtu.be/abc123  "),
          foreign: core.normalizeYouTubeUrl("https://vimeo.com/watch?v=abc"),
          lookalike: core.normalizeYouTubeUrl("youtube.com.evil.com/watch?v=abc"),
          javascript: core.normalizeYouTubeUrl("javascript:alert(1)"),
          bareIsValid: core.isYouTubeUrl(core.normalizeYouTubeUrl("youtube.com/watch?v=abc123")),
          lookalikeIsValid: core.isYouTubeUrl(
            core.normalizeYouTubeUrl("youtube.com.evil.com/watch?v=abc")
          ),
        };
        """
    )
    assert result == {
        "bareWatch": "https://youtube.com/watch?v=abc123",
        "httpsShort": "https://youtu.be/abc123",
        "padded": "https://youtu.be/abc123",
        "foreign": "https://vimeo.com/watch?v=abc",
        "lookalike": "youtube.com.evil.com/watch?v=abc",
        "javascript": "javascript:alert(1)",
        "bareIsValid": True,
        "lookalikeIsValid": False,
    }


URL_PARITY_VECTORS: list[tuple[str, bool]] = [
    # válidos
    ("https://www.youtube.com/watch?v=abc12345678", True),
    ("https://youtube.com/watch?v=abc12345678", True),
    ("https://m.youtube.com/watch?v=abc12345678", True),
    ("https://www.youtube.com/watch?v=abc12345678&t=10s", True),
    ("https://www.youtube.com/watch?v=abc12345678&list=PL123", True),
    ("http://www.youtube.com/watch?v=abc12345678", True),
    ("https://WWW.YOUTUBE.COM/watch?v=abc12345678", True),
    ("https://youtu.be/abc12345678", True),
    ("https://www.youtu.be/abc12345678", True),
    ("https://youtu.be/abc12345678?si=xyz", True),
    ("https://www.youtube.com/shorts/abc12345678", True),
    ("https://www.youtube.com/embed/abc12345678", True),
    # inválidos
    ("", False),
    ("   ", False),
    ("not a url", False),
    ("youtube.com/watch?v=abc12345678", False),
    ("https://vimeo.com/12345678", False),
    ("https://youtube.com.evil.com/watch?v=abc12345678", False),
    ("https://evil-youtube.com/watch?v=abc12345678", False),
    ("https://music.youtube.com/watch?v=abc12345678", False),
    ("https://youtube.com/watch", False),
    ("https://youtube.com/watch?v=", False),
    ("https://youtube.com/watch?v=%20", False),
    ("javascript:alert(1)", False),
    ("https://youtu.be/", False),
    ("https://youtu.be/ab", False),
    ("https://www.youtube.com/channel/abc12345678", False),
]


def test_youtube_url_validation_parity_between_js_and_python():
    """``isYouTubeUrl`` (app-core.js) e ``validate_youtube_url`` (app/yt.py) concordam."""
    urls = [url for url, _ in URL_PARITY_VECTORS]
    js_results = _run_core(f"return {json.dumps(urls)}.map((url) => core.isYouTubeUrl(url));")
    assert len(js_results) == len(URL_PARITY_VECTORS)

    for (url, expected), js_ok in zip(URL_PARITY_VECTORS, js_results, strict=True):
        try:
            validate_youtube_url(url)
            py_ok = True
        except ValueError:
            py_ok = False
        assert js_ok == expected, f"JS divergiu do esperado para {url!r}: {js_ok}"
        assert py_ok == expected, f"Python divergiu do esperado para {url!r}: {py_ok}"
        assert js_ok == py_ok, f"Paridade JS/Python quebrou para {url!r}"


def test_sort_by_quality_orders_video_by_height_and_audio_by_bitrate():
    result = _run_core(
        """
        const video = [
          { resolution: "1280x720", filesize: 100 },
          { resolution: "2160x3840", filesize: 200 },
          { resolution: "1920x1080", filesize: 50 },
          { resolution: null, filesize: 999 },
          { resolution: "1920x1080", filesize: 80 },
        ].sort((a, b) => core.sortByQuality(a, b, "video"));
        const audio = [
          { abr: 64, filesize: 10 },
          { abr: 128, filesize: 10 },
          { abr: null, filesize: 999 },
          { abr: 192, filesize: 10 },
          { abr: 128, filesize: 20 },
        ].sort((a, b) => core.sortByQuality(a, b, "audio"));
        return {
          videoHeights: video.map((f) => core.parseHeight(f.resolution)),
          videoSizes: video.map((f) => f.filesize),
          audioBitrates: audio.map((f) => f.abr),
          audioSizes: audio.map((f) => f.filesize),
        };
        """
    )
    assert result == {
        "videoHeights": [2160, 1080, 1080, 720, -1],
        "videoSizes": [200, 80, 50, 100, 999],
        "audioBitrates": [192, 128, 128, 64, None],
        "audioSizes": [10, 20, 10, 10, 999],
    }


def test_error_message_handles_string_list_and_fallbacks():
    result = _run_core(
        """
        return {
          string: core.errorMessage({ detail: "Vídeo privado" }),
          list: core.errorMessage({
            detail: [{ msg: "Campo obrigatório" }, { msg: "Outro erro" }],
          }),
          emptyList: core.errorMessage({ detail: [] }, "X"),
          listWithoutMsg: core.errorMessage({ detail: [{}] }, "X"),
          emptyDetail: core.errorMessage({ detail: "" }, "X"),
          emptyObject: core.errorMessage({}, "X"),
          nullData: core.errorMessage(null, "X"),
          defaultFallback: core.errorMessage(null),
        };
        """
    )
    assert result == {
        "string": "Vídeo privado",
        "list": "Campo obrigatório · Outro erro",
        "emptyList": "X",
        "listWithoutMsg": "X",
        "emptyDetail": "X",
        "emptyObject": "X",
        "nullData": "X",
        "defaultFallback": "Falha ao buscar",
    }


# ---------------------------------------------------------------------------
# theme.js (IIFE dependente de DOM) — harness node:vm com stubs realistas
# ---------------------------------------------------------------------------

_THEME_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const THEME_PATH = __THEME_PATH__;

function makeClassList(initial) {
  const items = new Set(initial || []);
  return {
    add: function (name) { items.add(name); },
    remove: function (name) { items.delete(name); },
    contains: function (name) { return items.has(name); },
    toggle: function (name, force) {
      if (force === undefined) {
        if (items.has(name)) { items.delete(name); return false; }
        items.add(name); return true;
      }
      if (force) { items.add(name); return true; }
      items.delete(name); return false;
    },
  };
}

function makeAttrElement(initialAttrs) {
  return {
    attrs: Object.assign({}, initialAttrs),
    setAttribute: function (name, value) { this.attrs[name] = String(value); },
    getAttribute: function (name) {
      return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
    },
    removeAttribute: function (name) { delete this.attrs[name]; },
  };
}

function loadTheme(opts) {
  opts = opts || {};
  const stored = new Map();
  if (Object.prototype.hasOwnProperty.call(opts, "saved")) stored.set("theme", opts.saved);
  const storageThrows = !!opts.storageThrows;
  const storage = {
    getItem: function (key) {
      if (storageThrows) throw new Error("localStorage bloqueado");
      return stored.has(key) ? stored.get(key) : null;
    },
    setItem: function (key, value) {
      if (storageThrows) throw new Error("localStorage bloqueado");
      stored.set(key, String(value));
    },
  };

  const toggleListeners = [];
  const toggleEl = makeAttrElement({ "aria-checked": "false" });
  toggleEl.addEventListener = function (type, fn) {
    if (type === "click") toggleListeners.push(fn);
  };
  const iconEl = makeAttrElement({ href: "#i-sun" });
  const root = { classList: makeClassList(opts.rootClasses || ["scroll-smooth"]) };

  let readyHandler = null;
  const documentStub = {
    readyState: opts.readyState || "complete",
    documentElement: root,
    getElementById: function (id) {
      return id === "theme-toggle" ? toggleEl : null;
    },
    querySelector: function (selector) {
      return selector === "#theme-icon use" ? iconEl : null;
    },
    addEventListener: function (type, fn) {
      if (type === "DOMContentLoaded") readyHandler = fn;
    },
  };

  const mqListeners = [];
  const mq = {
    media: "(prefers-color-scheme: dark)",
    matches: !!opts.systemDark,
  };
  function registerMqChange(fn) { mqListeners.push(fn); }
  if (opts.legacyMatchMedia) {
    mq.addListener = registerMqChange;
  } else {
    mq.addEventListener = function (type, fn) {
      if (type === "change") registerMqChange(fn);
    };
  }
  mq.emit = function (matches) {
    this.matches = !!matches;
    const event = { matches: !!matches, media: this.media };
    mqListeners.slice().forEach(function (fn) { fn(event); });
  };

  const sandbox = {
    window: { matchMedia: function () { return mq; } },
    document: documentStub,
    localStorage: storage,
    console: console,
  };
  vm.runInNewContext(fs.readFileSync(THEME_PATH, "utf8"), sandbox, { filename: "theme.js" });

  return {
    mq: mq,
    isDark: function () { return root.classList.contains("dark"); },
    click: function () { toggleListeners.slice().forEach(function (fn) { fn(); }); },
    fireReady: function () { if (readyHandler) readyHandler(); },
    hasClickHandler: function () { return toggleListeners.length > 0; },
    saved: function () { return stored.has("theme") ? stored.get("theme") : null; },
    snapshot: function () {
      return {
        dark: root.classList.contains("dark"),
        ariaChecked: toggleEl.getAttribute("aria-checked"),
        iconHref: iconEl.getAttribute("href"),
        saved: stored.has("theme") ? stored.get("theme") : null,
      };
    },
  };
}
"""


def _run_theme(body: str) -> object:
    harness = _THEME_HARNESS.replace("__THEME_PATH__", json.dumps(str(THEME_JS)))
    # ``body`` retorna o valor; encapsulamos em IIFE para isolar consts entre cenários.
    script = (
        f"{harness}\n"
        "const result = (() => {\n"
        f"{body}\n"
        "})();\n"
        "process.stdout.write(JSON.stringify(result));"
    )
    return _run_js(script)


def test_theme_first_visit_with_dark_system_applies_dark_without_persisting():
    result = _run_theme("const h = loadTheme({ systemDark: true }); return h.snapshot();")
    assert result == {
        "dark": True,
        "ariaChecked": "true",
        "iconHref": "#i-moon",
        "saved": None,
    }


def test_theme_first_visit_with_light_system_stays_light():
    result = _run_theme("const h = loadTheme({ systemDark: false }); return h.snapshot();")
    assert result == {
        "dark": False,
        "ariaChecked": "false",
        "iconHref": "#i-sun",
        "saved": None,
    }


def test_theme_saved_light_overrides_dark_system():
    result = _run_theme(
        "const h = loadTheme({ systemDark: true, saved: 'light' }); return h.snapshot();"
    )
    assert result == {
        "dark": False,
        "ariaChecked": "false",
        "iconHref": "#i-sun",
        "saved": "light",
    }


def test_theme_saved_dark_overrides_light_system():
    result = _run_theme(
        "const h = loadTheme({ systemDark: false, saved: 'dark' }); return h.snapshot();"
    )
    assert result == {
        "dark": True,
        "ariaChecked": "true",
        "iconHref": "#i-moon",
        "saved": "dark",
    }


def test_theme_invalid_saved_value_falls_back_to_system():
    result = _run_theme(
        "const h = loadTheme({ systemDark: true, saved: 'purple' }); return h.snapshot();"
    )
    assert result["dark"] is True
    assert result["ariaChecked"] == "true"
    assert result["iconHref"] == "#i-moon"


def test_theme_toggle_persists_and_updates_class_aria_and_icon():
    result = _run_theme(
        """
        const h = loadTheme({ systemDark: false });
        const before = h.snapshot();
        h.click();
        const afterFirst = h.snapshot();
        h.click();
        const afterSecond = h.snapshot();
        return { before, afterFirst, afterSecond };
        """
    )
    assert result == {
        "before": {
            "dark": False,
            "ariaChecked": "false",
            "iconHref": "#i-sun",
            "saved": None,
        },
        "afterFirst": {
            "dark": True,
            "ariaChecked": "true",
            "iconHref": "#i-moon",
            "saved": "dark",
        },
        "afterSecond": {
            "dark": False,
            "ariaChecked": "false",
            "iconHref": "#i-sun",
            "saved": "light",
        },
    }


def test_theme_does_not_break_when_local_storage_throws():
    result = _run_theme(
        """
        const h = loadTheme({ systemDark: false, storageThrows: true });
        const loaded = h.snapshot();
        h.click();
        const afterClick = h.snapshot();
        h.mq.emit(false);
        const afterSystemChange = h.snapshot();
        return { loaded, afterClick, afterSystemChange };
        """
    )
    assert result == {
        "loaded": {
            "dark": False,
            "ariaChecked": "false",
            "iconHref": "#i-sun",
            "saved": None,
        },
        "afterClick": {
            "dark": True,
            "ariaChecked": "true",
            "iconHref": "#i-moon",
            "saved": None,
        },
        "afterSystemChange": {
            "dark": False,
            "ariaChecked": "false",
            "iconHref": "#i-sun",
            "saved": None,
        },
    }


def test_theme_follows_system_change_without_saved_preference():
    result = _run_theme(
        """
        const h = loadTheme({ systemDark: false });
        const initial = h.snapshot();
        h.mq.emit(true);
        const dark = h.snapshot();
        h.mq.emit(false);
        const light = h.snapshot();
        return { initial, dark, light };
        """
    )
    assert result == {
        "initial": {
            "dark": False,
            "ariaChecked": "false",
            "iconHref": "#i-sun",
            "saved": None,
        },
        "dark": {
            "dark": True,
            "ariaChecked": "true",
            "iconHref": "#i-moon",
            "saved": None,
        },
        "light": {
            "dark": False,
            "ariaChecked": "false",
            "iconHref": "#i-sun",
            "saved": None,
        },
    }


def test_theme_ignores_system_change_when_user_chose_a_theme():
    result = _run_theme(
        """
        const forcedLight = loadTheme({ systemDark: false, saved: "light" });
        forcedLight.mq.emit(true);
        const forcedDark = loadTheme({ systemDark: true, saved: "dark" });
        forcedDark.mq.emit(false);
        return {
          forcedLight: forcedLight.snapshot(),
          forcedDark: forcedDark.snapshot(),
        };
        """
    )
    assert result == {
        "forcedLight": {
            "dark": False,
            "ariaChecked": "false",
            "iconHref": "#i-sun",
            "saved": "light",
        },
        "forcedDark": {
            "dark": True,
            "ariaChecked": "true",
            "iconHref": "#i-moon",
            "saved": "dark",
        },
    }


def test_theme_defers_toggle_sync_and_listener_until_dom_content_loaded():
    result = _run_theme(
        """
        const h = loadTheme({ systemDark: true, readyState: "loading" });
        const beforeReady = { ...h.snapshot(), hasClickHandler: h.hasClickHandler() };
        h.fireReady();
        const afterReady = { ...h.snapshot(), hasClickHandler: h.hasClickHandler() };
        h.click();
        const afterClick = h.snapshot();
        return { beforeReady, afterReady, afterClick };
        """
    )
    assert result == {
        "beforeReady": {
            "dark": True,
            "ariaChecked": "false",
            "iconHref": "#i-sun",
            "saved": None,
            "hasClickHandler": False,
        },
        "afterReady": {
            "dark": True,
            "ariaChecked": "true",
            "iconHref": "#i-moon",
            "saved": None,
            "hasClickHandler": True,
        },
        "afterClick": {
            "dark": False,
            "ariaChecked": "false",
            "iconHref": "#i-sun",
            "saved": "light",
        },
    }


def test_theme_supports_legacy_match_media_add_listener():
    result = _run_theme(
        """
        const h = loadTheme({ systemDark: false, legacyMatchMedia: true });
        h.mq.emit(true);
        const dark = h.snapshot();
        h.mq.emit(false);
        const light = h.snapshot();
        return { dark, light };
        """
    )
    assert result == {
        "dark": {
            "dark": True,
            "ariaChecked": "true",
            "iconHref": "#i-moon",
            "saved": None,
        },
        "light": {
            "dark": False,
            "ariaChecked": "false",
            "iconHref": "#i-sun",
            "saved": None,
        },
    }
