"""Contratos do frontend estático (HTML/CSS/JS) sem fragilidade de substring solta.

Comportamento puro de JS (app-core.js e theme.js) é coberto em
tests/test_frontend_js.py executando Node; aqui ficam os contratos de marcação,
ordem de carregamento, acessibilidade e presença dos tokens/regras no CSS.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

STATIC_ROOT = Path(__file__).resolve().parent.parent / "static"


class _IndexParser(HTMLParser):
    """Coleta elementos, ids, classes, scripts, links e <use> do index.html."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[dict[str, object]] = []
        self.by_id: dict[str, dict[str, object]] = {}
        self.scripts: list[dict[str, object]] = []
        self.links: list[dict[str, object]] = []
        self.symbols: set[str] = set()
        self.uses: list[str] = []
        self.class_tokens: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_map = {name: (value if value is not None else "") for name, value in attrs}
        node: dict[str, object] = {"tag": tag, "attrs": attrs_map}
        self.elements.append(node)
        node_id = attrs_map.get("id")
        if node_id:
            self.by_id[node_id] = node
        classes = attrs_map.get("class", "")
        self.class_tokens.update(classes.split())
        if tag == "script":
            self.scripts.append(node)
        elif tag == "link":
            self.links.append(node)
        elif tag == "symbol" and node_id:
            self.symbols.add(node_id)
        elif tag == "use":
            self.uses.append(attrs_map.get("href", ""))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)


def _read(name: str) -> str:
    return (STATIC_ROOT / name).read_text(encoding="utf-8")


def _parse_index() -> tuple[_IndexParser, str]:
    html = _read("index.html")
    parser = _IndexParser()
    parser.feed(html)
    parser.close()
    return parser, html


def _node(parser: _IndexParser, node_id: str) -> dict[str, object]:
    assert node_id in parser.by_id, f"#{node_id} ausente no index.html"
    return parser.by_id[node_id]


def _classes(node: dict[str, object]) -> set[str]:
    attrs = node["attrs"]
    assert isinstance(attrs, dict)
    return set(str(attrs.get("class", "")).split())


def _attrs(node: dict[str, object]) -> dict[str, str]:
    attrs = node["attrs"]
    assert isinstance(attrs, dict)
    return attrs


def _first_element(parser: _IndexParser, tag: str) -> dict[str, object]:
    for node in parser.elements:
        if node["tag"] == tag:
            return node
    raise AssertionError(f"<{tag}> ausente no index.html")


def _css_block(css: str, marker: str) -> str:
    """Extrai o bloco ``marker { ... }`` real (chaves balanceadas)."""
    idx = css.find(marker)
    assert idx != -1, f"bloco CSS ausente: {marker}"
    start = css.find("{", idx)
    assert start != -1, f"bloco CSS sem '{{': {marker}"
    depth = 0
    for pos in range(start, len(css)):
        char = css[pos]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return css[idx : pos + 1]
    raise AssertionError(f"bloco CSS não fechado: {marker}")


def _css_escape_class(token: str) -> str:
    """Escapa um token de classe como ele aparece no Tailwind compilado."""
    return "".join(ch if re.match(r"[A-Za-z0-9_-]", ch) else f"\\{ch}" for ch in token)


def _class_exists(token: str, tailwind: str, styles: str) -> bool:
    if re.search(rf"\.{re.escape(token)}(?![\w-])", styles):
        return True
    return f".{_css_escape_class(token)}" in tailwind


# Classes estáticas no HTML/JS que não viram seletor CSS (hooks/órfãos).
# Mantido mínimo de propósito: crescer aqui exige justificativa.
_STATIC_CLASS_ALLOWLIST = {"theme-toggle-icon"}


def _js_class_tokens(source: str) -> set[str]:
    """Extrai apenas literais estáticos de class de app.js/app-core.js.

    Deliberadamente conservador: não tenta interpretar classes montadas por
    template/interpolação. Cobre ``className = "..."`` (incluindo ternário com
    dois literais), ``classList.add/remove/toggle("...")`` e
    ``setAttribute("class", ...)`` com trechos literais.
    """
    tokens: set[str] = set()
    for match in re.finditer(r'classList\.(?:add|remove|toggle)\(\s*"([^"]+)"', source):
        tokens.update(match.group(1).split())
    for match in re.finditer(r'className\s*=\s*"([^"]*)"', source):
        tokens.update(match.group(1).split())
    for match in re.finditer(r'className\s*=\s*\w+\s*\?\s*"([^"]*)"\s*:\s*"([^"]*)"', source):
        tokens.update(match.group(1).split())
        tokens.update(match.group(2).split())
    for match in re.finditer(r'setAttribute\(\s*"class"\s*,\s*(?:`([^`]*)`|"([^"]*)")', source):
        literal = match.group(1) if match.group(1) is not None else match.group(2)
        literal = re.sub(r"\$\{[^}]*\}", " ", literal)
        tokens.update(literal.split())
    return tokens


# ---------------------------------------------------------------------------
# Hooks, assets e marcação
# ---------------------------------------------------------------------------


def test_frontend_hooks_exist():
    parser, _ = _parse_index()
    js = _read("app.js")
    core = _read("app-core.js")
    required_ids = [
        "search-form",
        "url-input",
        "fetch-btn",
        "status",
        "hero",
        "result",
        "result-skeleton",
        "result-content",
        "title",
        "meta",
        "thumb",
        "thumb-fallback",
        "type-select",
        "quality-select",
        "quality-hint",
        "quality-badge",
        "download-btn",
        "download-status",
        "theme-toggle",
        "theme-icon",
    ]
    for node_id in required_ids:
        assert node_id in parser.by_id, f"#{node_id} ausente no index.html"

    # Formatação usa campos <select> reais (type-select e quality-select).
    assert _node(parser, "type-select")["tag"] == "select"
    assert _node(parser, "quality-select")["tag"] == "select"

    # Classes do design system presentes na marcação.
    for cls in (
        "gradient-swirl",
        "tracing-beam",
        "card-glow",
        "theme-toggle",
        "text-transition",
        "boxed-container",
        "extended-border-top",
        "corner-accent",
        "hero-badge",
        "fade-in-up",
    ):
        assert cls in parser.class_tokens, cls

    assert "/api/info" in js
    assert "/api/download" in js
    assert "window.YTApp" in js and "qualityLabel" in js
    assert "isYouTubeUrl" in core and "normalizeYouTubeUrl" in core
    assert "dockHero" in js and "hero.dataset.docked" in js


def test_index_html_references_static_assets():
    parser, _ = _parse_index()
    links = {_attrs(node).get("href") for node in parser.links}
    scripts = {_attrs(node).get("src") for node in parser.scripts}
    assert "/static/tailwind.css" in links
    assert "/static/styles.css" in links
    assert "/static/theme.js" in scripts
    assert "/static/app-core.js" in scripts
    assert "/static/app.js" in scripts
    # CSP não permite script inline: todo <script> precisa de src.
    assert all(_attrs(node).get("src") for node in parser.scripts)


def test_script_order_loads_theme_then_app_core_then_app():
    parser, _ = _parse_index()
    srcs = [_attrs(node).get("src") for node in parser.scripts]
    assert srcs == ["/static/theme.js", "/static/app-core.js", "/static/app.js"]
    assert srcs.index("/static/app-core.js") < srcs.index("/static/app.js")


def test_header_chip_uses_valid_tailwind_variant():
    """Regressão: variante arbitrária malformada deixava o chip sempre hidden."""
    parser, html = _parse_index()
    assert "min-[420px]:inline-flex" in parser.class_tokens
    assert "min-[420px:inline-flex]" not in html


def test_theme_respects_prefers_color_scheme_on_first_visit():
    """Sem tema salvo, o tema inicial segue o SO; dark não pode ficar fixo no HTML."""
    parser, _ = _parse_index()
    root = _first_element(parser, "html")
    assert "dark" not in _classes(root)
    assert "scroll-smooth" in _classes(root)
    # Ícone inicial é o sol (tema claro); o JS troca para #i-moon no dark.
    assert parser.uses and parser.uses[0] == "#i-sun"
    assert {"i-moon", "i-sun"} <= parser.symbols
    theme_js = _read("theme.js")
    assert "prefers-color-scheme" in theme_js
    assert "localStorage" in theme_js
    assert "addEventListener" in theme_js


def test_theme_toggle_is_accessible_neutral_switch():
    parser, _ = _parse_index()
    css = _read("styles.css")
    toggle = _node(parser, "theme-toggle")
    attrs = _attrs(toggle)
    assert toggle["tag"] == "button"
    assert attrs.get("type") == "button"
    assert attrs.get("role") == "switch"
    assert attrs.get("aria-checked") == "false"
    assert attrs.get("aria-label")
    assert "theme-toggle" in _classes(toggle)
    # Trilho neutro: remove o gradiente azul/amarelo do toggle do DS.
    assert "#87ceeb" not in css
    assert "#ffd700" not in css
    assert ".theme-toggle {" in css
    assert ".theme-toggle-thumb {" in css


def test_reduced_motion_support_with_visible_fallback():
    """prefers-reduced-motion desliga animações sem sumir com o hero."""
    css = _read("styles.css")
    block = _css_block(css, "@media (prefers-reduced-motion: reduce)")
    assert ".fade-in-up" in block
    assert re.search(r"animation:\s*none", block)
    assert re.search(r"opacity:\s*1", block)
    assert re.search(r"scroll-behavior:\s*auto", block)


def test_light_grid_pattern_uses_dark_class_not_dead_light_rule():
    css = _read("styles.css")
    assert not re.search(r"\.light\s+\.grid-pattern", css)
    assert re.search(r"\.dark\s+\.grid-pattern\s*\{", css)
    block = _css_block(css, ".dark .grid-pattern")
    assert "background-image" in block


def test_status_regions_are_live_and_download_status_has_no_empty_hidden():
    parser, html = _parse_index()
    status = _node(parser, "status")
    download_status = _node(parser, "download-status")
    for node in (status, download_status):
        attrs = _attrs(node)
        assert attrs.get("role") == "status"
        assert attrs.get("aria-live") == "polite"
    # O espaçamento é condicionado ao conteúdo via CSS (:not(:empty)), não
    # pela variante Tailwind empty:hidden (removida por esconder o status vazio).
    assert "empty:hidden" not in html
    assert "empty:hidden" not in _classes(download_status)
    css = _read("styles.css")
    assert "#download-status:not(:empty)" in css
    assert "#status:not(:empty)" in css


def test_search_uses_form_and_client_side_youtube_validation():
    parser, _ = _parse_index()
    js = _read("app.js")
    core = _read("app-core.js")
    form = _node(parser, "search-form")
    assert form["tag"] == "form"
    attrs = _attrs(form)
    assert attrs.get("role") == "search"
    assert "novalidate" in attrs

    url_input = _node(parser, "url-input")
    input_attrs = _attrs(url_input)
    assert input_attrs.get("type") == "url"
    assert input_attrs.get("aria-describedby") == "status"
    assert input_attrs.get("aria-label")

    assert "isYouTubeUrl" in js
    assert "normalizeYouTubeUrl" in js
    assert "aria-invalid" in js
    assert "function isYouTubeUrl" in core


def test_quality_hint_and_truncation_safe_labels():
    parser, html = _parse_index()
    js = _read("app.js")
    select = _node(parser, "quality-select")
    assert _attrs(select).get("aria-describedby") == "quality-hint"
    assert "quality-hint" in parser.by_id
    assert "~ = tamanho aproximado" in html
    assert "quality-badge" in parser.by_id
    assert "★ Recomendada" in html
    assert "quality-hint" in js
    assert "quality-badge" in js
    # Opções vêm do yt-dlp: rótulo entra via textContent, nunca innerHTML.
    assert "opt.textContent = label" in js
    assert "opt.innerHTML" not in js
    # "Recomendada" não pode ficar dentro da <option> (trunca no mobile).
    assert "★ Recomendada" not in js


def test_download_button_disabled_when_no_formats():
    parser, _ = _parse_index()
    js = _read("app.js")
    button = _node(parser, "download-btn")
    assert "disabled" in _attrs(button)
    assert re.search(r"btn\.disabled\s*=\s*!items\.length", js)
    assert "downloadPending" in js


def test_download_does_not_navigate_away_on_error():
    """Download não pode usar window.location.href (erro JSON destruiria a UI)."""
    js = _read("app.js")
    assert "window.location.href" not in js
    assert "dl-frame" in js
    assert re.search(r'target\s*=\s*"_blank"', js)
    assert re.search(r'rel\s*=\s*"noopener"', js)
    assert "frame.hidden = true" in js
    assert 'frame.setAttribute("aria-hidden", "true")' in js


def test_result_focus_and_scroll_into_view():
    js = _read("app.js")
    assert re.search(r'setAttribute\("tabindex",\s*"-1"\)', js)
    assert "scrollIntoView" in js
    assert 'block: "start"' in js
    assert "heading.focus({ preventScroll: true })" in js
    assert "prefers-reduced-motion" in js


def test_light_theme_contrast_tokens_and_placeholder():
    parser, _ = _parse_index()
    js = _read("app.js")
    assert "text-[#be123c]" in parser.class_tokens
    assert "dark:text-[#ff005e]" in parser.class_tokens
    assert "text-[#be123c] dark:text-[#ff005e]" in js
    input_node = _node(parser, "url-input")
    assert "placeholder-neutral-500" in _classes(input_node)
    assert "dark:placeholder-neutral-400" in _classes(input_node)


def test_search_input_has_white_background_and_no_focus_ring():
    parser, html = _parse_index()
    url_input = _node(parser, "url-input")
    classes = _classes(url_input)
    assert "bg-white" in classes
    assert "dark:bg-neutral-900" in classes
    assert "bg-neutral-50" not in classes
    assert not any(cls.startswith("focus:") for cls in classes)
    assert "focus:ring-1" not in html


def test_focus_visible_global_styling():
    css = _read("styles.css")
    rule = _css_block(css, "input:focus-visible")
    assert "outline: 2px solid var(--accent-ink)" in rule
    assert "outline-offset: 2px" in rule
    for selector in ("button:focus-visible", "a:focus-visible", "select:focus-visible"):
        assert selector in css
    title_rule = _css_block(css, "#title:focus")
    assert re.search(r"outline:\s*none", title_rule)


def test_assets_are_local_without_cdn_dependencies():
    parser, html = _parse_index()
    links = {_attrs(node).get("href") for node in parser.links}
    assert "/static/tailwind.css" in links
    for bad in (
        "cdn.tailwindcss.com",
        "code.iconify.design",
        "fonts.googleapis.com",
        "api.iconify.design",
    ):
        assert bad not in html, bad
    assert "data-icon" not in html
    tailwind = _read("tailwind.css")
    assert f".{_css_escape_class('rounded-2xl')}" in tailwind
    assert f".{_css_escape_class('min-h-[calc(100vh-4rem)]')}" in tailwind


def test_styles_are_local_with_self_hosted_font():
    css = _read("styles.css")
    assert len(re.findall(r"@font-face\s*\{", css)) >= 2
    assert "fonts.googleapis.com" not in css
    assert "font-family: 'Inter'" in css
    fonts = list((STATIC_ROOT / "fonts").glob("*.woff2"))
    assert fonts, "fonte Inter self-hosted ausente em static/fonts"
    assert all(f.stat().st_size > 0 for f in fonts)


# ---------------------------------------------------------------------------
# CSS: design system, hero sem overflow, anim-delay
# ---------------------------------------------------------------------------


def test_frame_matches_design_system_bleed():
    css = _read("styles.css")
    root = _css_block(css, ":root {")
    assert "--accent: #ff005e;" in root
    assert "--accent-ink: #be123c;" in root
    assert "--accent-line: rgba(255, 0, 94, 0.5);" in root

    top = _css_block(css, ".extended-border-top {")
    for rule in ("left: -100vw;", "right: -100vw;", "height: 1px;", "var(--accent-line)"):
        assert rule in top, rule
    left = _css_block(css, ".extended-border-left {")
    for rule in ("top: -100vh;", "bottom: -100vh;", "width: 1px;", "var(--accent-line)"):
        assert rule in left, rule

    corner = _css_block(css, ".corner-accent {")
    assert "width: 20px;" in corner
    assert "height: 20px;" in corner
    for corner_side in (".corner-tl", ".corner-tr", ".corner-bl", ".corner-br"):
        assert re.search(rf"{re.escape(corner_side)}\s*\{{", css)


def test_hero_uses_height_tokens_without_viewport_overflow():
    parser, _ = _parse_index()
    css = _read("styles.css")
    assert _classes(_node(parser, "hero")) >= {"min-h-[calc(100vh-4rem)]"}
    root = _css_block(css, ":root {")
    assert "--header-h: 4rem;" in root
    assert "--hero-pad-y: 4rem;" in root
    assert "--hero-pad-y: 5rem;" in _css_block(css, "@media (min-width: 640px)")
    assert "--hero-pad-y: 8rem;" in _css_block(css, "@media (min-width: 768px)")

    hero_rule = _css_block(css, '#hero:not([data-docked="1"])')
    assert "min-height: calc(100vh - var(--header-h) - var(--hero-pad-y));" in hero_rule
    supports = _css_block(css, "@supports (height: 100svh)")
    assert "min-height: calc(100svh - var(--header-h) - var(--hero-pad-y));" in supports
    docked = _css_block(css, '#hero[data-docked="1"] {')
    assert "min-height: 0;" in docked


def test_animation_delay_utilities_use_anim_prefix():
    parser, _ = _parse_index()
    css = _read("styles.css")
    for token in ("anim-delay-100", "anim-delay-200", "anim-delay-300"):
        assert token in parser.class_tokens, token
        assert f".{token} {{" in css, token
    # Nenhum token/classe antiga .delay-* deve sobrar no HTML/CSS.
    assert not any(token.startswith("delay-") for token in parser.class_tokens)
    assert not re.search(r"\.delay-\d", css)


def test_new_search_button_removed():
    parser, html = _parse_index()
    js = _read("app.js")
    core = _read("app-core.js")
    assert "new-search-btn" not in html
    assert "new-search-btn" not in parser.class_tokens
    assert "new-search-btn" not in parser.by_id
    assert "new-search-btn" not in js
    assert "new-search-btn" not in core


def test_result_skeleton_loading_state():
    parser, _ = _parse_index()
    js = _read("app.js")
    skeleton = _node(parser, "result-skeleton")
    assert _attrs(skeleton).get("aria-hidden") == "true"
    assert "hidden" in _classes(skeleton)
    assert "animate-pulse" in parser.class_tokens
    assert "result-content" in parser.by_id
    assert "setResultLoading" in js
    assert "result-skeleton" in js
    assert "result-content" in js
    assert "aria-busy" in js


def test_quality_badge_marks_recommended_option():
    parser, html = _parse_index()
    js = _read("app.js")
    assert "quality-badge" in parser.by_id
    assert "★ Recomendada" in html
    assert "quality-badge" in js
    assert "syncQualityBadge" in js
    assert re.search(r'\(\s*i === 0\s*\?\s*"★ "\s*:\s*""\s*\)', js)


def test_icons_are_inline_sprite_not_cdn():
    parser, _ = _parse_index()
    js = _read("app.js")
    assert {"i-moon", "i-sun", "i-image-off", "i-user", "i-clock", "i-eye", "i-calendar"} <= (
        parser.symbols
    )
    assert parser.uses and all(href.startswith("#") for href in parser.uses)
    assert "data-icon" not in js
    assert "lucide:" not in js


# ---------------------------------------------------------------------------
# Drift do Tailwind: classes estáticas usadas no HTML/JS precisam existir no CSS
# ---------------------------------------------------------------------------


def test_static_class_tokens_exist_in_compiled_css():
    """Evita classe usada na UI que o Tailwind compilado não gerou.

    Tokens do HTML (``class="..."``) e literais estáticos do JS
    (``className``/``classList``/``setAttribute("class", ...)``) devem existir
    em ``static/tailwind.css`` (escapado) ou em ``static/styles.css`` (classes
    custom). Classes montadas dinamicamente ficam fora da extração; o único
    órfão estático conhecido é ``theme-toggle-icon`` (o SVG é estilizado por
    ``.theme-toggle-thumb svg``, não pela classe), mantido em allowlist.
    """
    parser, _ = _parse_index()
    tailwind = _read("tailwind.css")
    styles = _read("styles.css")
    js_tokens = _js_class_tokens(_read("app.js")) | _js_class_tokens(_read("app-core.js"))

    missing_html = sorted(
        token
        for token in parser.class_tokens
        if token not in _STATIC_CLASS_ALLOWLIST and not _class_exists(token, tailwind, styles)
    )
    missing_js = sorted(token for token in js_tokens if not _class_exists(token, tailwind, styles))
    assert missing_html == [], f"classes do HTML sem regra CSS: {missing_html}"
    assert missing_js == [], f"classes do JS sem regra CSS: {missing_js}"
    # Allowlist não pode crescer sem revisão explícita.
    assert _STATIC_CLASS_ALLOWLIST == {"theme-toggle-icon"}


def test_hero_subtitle_balances_wrap():
    parser, _ = _parse_index()
    subs = [el for el in parser.elements if "hero-sub" in str(el["attrs"].get("class", "")).split()]
    assert len(subs) == 1
    assert "text-balance" in _classes(subs[0])
