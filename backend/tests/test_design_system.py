"""Design-system guards (X.247): every theme is complete, readable (WCAG AA) and the component CSS stays on tokens.

Pure file checks, no app or network. The token contract is `css/themes/_template.css`: whatever it defines in a
block, every real theme must define in the matching block."""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from app.ui_themes import THEME_DIR, registered_themes

WEB = Path(__file__).parent.parent / "app" / "web"
STYLES = WEB / "styles.css"
PRIMITIVES = WEB / "css" / "tokens.primitive.css"
BLOCK = re.compile(r'\[data-theme="([^"]+)"\](\[data-mode="dark"\])?\s*\{([^}]*)\}')
DECLARATION = re.compile(r"(--[a-z0-9-]+)\s*:\s*([^;]+);")
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def _blocks(path: Path) -> dict[tuple[str, str], dict[str, str]]:
    found = {}
    for name, dark, body in BLOCK.findall(path.read_text(encoding="utf-8")):
        found[(name, "dark" if dark else "light")] = {k: v.strip() for k, v in DECLARATION.findall(body)}
    return found


TEMPLATE = _blocks(THEME_DIR / "_template.css")
THEMES = {name: _blocks(THEME_DIR / f"{name}.css") for name in registered_themes()}
MODES = ("light", "dark")
CELLS = [(name, mode) for name in registered_themes() for mode in MODES]


def _luminance(hex_colour: str) -> float:
    channels = [int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _resolved(name: str, mode: str) -> dict[str, str]:
    """Tokens in effect: the light block, overridden by the dark block in dark mode."""
    tokens = dict(THEMES[name][(name, "light")])
    if mode == "dark":
        tokens.update(THEMES[name][(name, "dark")])
    return tokens


def test_the_contrast_helper_matches_the_published_wcag_extremes():
    assert _contrast("#000000", "#ffffff") == pytest.approx(21.0)
    assert _contrast("#777777", "#888888") < 1.5


def test_the_template_defines_both_modes_so_it_can_serve_as_the_token_contract():
    assert set(TEMPLATE) == {("your-theme", "light"), ("your-theme", "dark")}
    assert len(TEMPLATE[("your-theme", "light")]) > 30


@pytest.mark.parametrize("name,mode", CELLS)
def test_every_theme_defines_every_token_the_template_defines(name, mode):
    required = set(TEMPLATE[("your-theme", mode)])
    missing = required - set(THEMES[name].get((name, mode), {}))
    assert not missing, f"theme {name} ({mode}) is missing: {sorted(missing)}"


@pytest.mark.parametrize("name,mode", CELLS)
def test_every_theme_colour_is_a_six_digit_hex_so_contrast_can_be_checked(name, mode):
    colours = {k: v for k, v in _resolved(name, mode).items() if k.startswith("--color-") and "overlay" not in k}
    bad = {k: v for k, v in colours.items() if not HEX.match(v)}
    assert not bad, f"theme {name} ({mode}) has non-hex colours: {bad}"


# (foreground, background, minimum ratio): body and status text need 4.5:1, borders and the focus ring 3:1 (WCAG 1.4.3, 1.4.11).
TEXT_PAIRS = [
    ("--color-text", bg) for bg in ("--color-bg", "--color-surface", "--color-surface-alt", "--color-accent-soft")
] + [
    ("--color-text-muted", "--color-bg"),
    ("--color-text-muted", "--color-surface"),
    ("--color-text-muted", "--color-surface-alt"),
    ("--color-accent", "--color-bg"),
    ("--color-accent", "--color-surface"),
    ("--color-accent", "--color-accent-soft"),
    ("--color-accent-fg", "--color-accent"),
    ("--color-accent-fg", "--color-accent-hover"),
] + [
    (f"--color-{status}-fg", f"--color-{status}-bg") for status in ("danger", "warning", "success", "info")
] + [
    (f"--color-{status}-fg", "--color-surface") for status in ("danger", "warning", "success", "info")
]
UI_PAIRS = [
    ("--color-border-strong", "--color-surface"),
    ("--color-border-strong", "--color-bg"),
    ("--color-focus", "--color-bg"),
    ("--color-focus", "--color-surface"),
]


@pytest.mark.parametrize("name,mode", CELLS)
def test_every_text_pair_in_every_theme_and_mode_meets_wcag_aa_4_5_to_1(name, mode):
    tokens = _resolved(name, mode)
    failures = {f"{fg} on {bg}": round(_contrast(tokens[fg], tokens[bg]), 2) for fg, bg in TEXT_PAIRS if _contrast(tokens[fg], tokens[bg]) < 4.5}
    assert not failures, f"theme {name} ({mode}) text below 4.5:1: {failures}"


@pytest.mark.parametrize("name,mode", CELLS)
def test_every_border_and_focus_ring_in_every_theme_and_mode_meets_3_to_1(name, mode):
    tokens = _resolved(name, mode)
    failures = {f"{fg} on {bg}": round(_contrast(tokens[fg], tokens[bg]), 2) for fg, bg in UI_PAIRS if _contrast(tokens[fg], tokens[bg]) < 3.0}
    assert not failures, f"theme {name} ({mode}) UI colour below 3:1: {failures}"


def test_component_css_uses_no_raw_colours_and_no_pixel_radii():
    css = STYLES.read_text(encoding="utf-8")
    colours = re.findall(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", css)
    radii = re.findall(r"border(?:-[a-z]+){0,2}-radius\s*:\s*[^;}]*\d+px", css)
    assert not colours, f"raw colours in styles.css: {colours[:5]}"
    assert not radii, f"pixel radii in styles.css: {radii[:5]}"


def test_fixed_pixel_text_sizes_are_reserved_for_mobile_inputs():
    css = STYLES.read_text(encoding="utf-8")
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    for selector, size in re.findall(r"([^{}]+)\{[^{}]*font-size:\s*([0-9.]+)px", css):
        assert size == "16" and set(selector.strip().split(",")) <= {"input", "textarea", "select"}, selector


def test_styles_css_contains_no_byte_order_mark():
    # A BOM before `:root` is read as U+FEFF, so the browser drops the first rule and theme variables stay unset.
    assert b"\xef\xbb\xbf" not in STYLES.read_bytes(), "styles.css contains a UTF-8 BOM (X.229)"


def test_every_semantic_token_the_component_css_uses_is_defined_by_every_theme_or_the_primitives():
    used = set(re.findall(r"var\((--(?:color|font|radius|pad|gap|shadow|line|heading)[a-z0-9-]*)", STYLES.read_text(encoding="utf-8")))
    primitives = {name for name, _ in DECLARATION.findall(PRIMITIVES.read_text(encoding="utf-8"))}
    for name in registered_themes():
        defined = set(THEMES[name][(name, "light")]) | primitives
        assert not used - defined, f"theme {name} lacks tokens used by styles.css: {sorted(used - defined)}"


def test_the_reference_page_offers_every_registered_theme_and_both_modes():
    html = (WEB / "design-system.html").read_text(encoding="utf-8")
    js = (WEB / "design-system.js").read_text(encoding="utf-8")
    listed_in_html = re.findall(r'<option value="([a-z-]+)">', html)
    listed_in_js = re.search(r"const THEMES = \[([^\]]*)\]", js).group(1)
    for name in registered_themes():
        assert f'<link rel="stylesheet" href="/assets/css/themes/{name}.css" />' in html
        assert name in listed_in_html
        assert f'"{name}"' in listed_in_js
    assert {"light", "dark"} <= set(listed_in_html)
    assert set(listed_in_html) <= set(registered_themes()) | {"light", "dark"}


def test_reference_stylesheets_supply_all_primitive_token_values():
    html = (WEB / "design-system.html").read_text(encoding="utf-8")
    linked = re.findall(r'<link rel="stylesheet" href="/assets/([^"]+)"', html)
    available = {key for path in linked for key, _ in DECLARATION.findall((WEB / path).read_text(encoding="utf-8"))}
    required = {key for key, _ in DECLARATION.findall(PRIMITIVES.read_text(encoding="utf-8"))}
    assert required <= available


class _Nesting(HTMLParser):
    """Records each id's ancestors, and every end tag that does not close the innermost open element."""

    VOID = {"area", "br", "col", "hr", "img", "input", "link", "meta", "source", "wbr"}

    def __init__(self):
        super().__init__()
        self.open, self.parents, self.misplaced = [], {}, []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.parents[attrs["id"]] = [css_class for _, css_class in self.open]
        if tag not in self.VOID:
            self.open.append((tag, attrs.get("class") or ""))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if self.open and self.open[-1][0] == tag:
            self.open.pop()
        else:
            self.misplaced.append(f"</{tag}> at line {self.getpos()[0]}")


def test_the_app_page_closes_every_element_in_order_so_the_workspace_stays_in_the_shell():
    # A stray </div> in the header closed `.shell` (min-height:100vh) early and put the workspace a screen down (X.333).
    page = _Nesting()
    page.feed((WEB / "index.html").read_text(encoding="utf-8"))
    assert not page.misplaced
    assert not page.open
    assert page.parents["workspace"] == page.parents["auth-screen"] == ["", "", "shell"]


def test_the_top_bar_wraps_its_controls_instead_of_hiding_them_past_the_window_edge():
    # The controls cannot shrink, so a one-row bar pushed Sign out off screen and a scrolling strip hid it (X.334).
    rules = re.findall(r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", STYLES.read_text(encoding="utf-8"), flags=re.S))
    bar = [
        (selector.strip(), re.sub(r"\s", "", body))
        for selector, body in rules
        if re.search(r"\.(topbar|topbar-end|theme-controls|account)\s*(,|$)", selector.strip())
    ]
    assert any(selector == ".topbar" and "flex-wrap:wrap" in body for selector, body in bar)
    for selector, body in bar:
        assert "nowrap" not in body and "overflow" not in body, selector
        # Nested flex boxes would wrap as one block, or not at all, instead of control by control.
        assert selector == ".topbar" or "display:flex" not in body, selector


def test_the_app_page_and_the_offline_shell_link_every_registered_theme_file():
    index = (WEB / "index.html").read_text(encoding="utf-8")
    shell = (WEB / "sw.js").read_text(encoding="utf-8")
    for name in registered_themes():
        assert f'<link rel="stylesheet" href="/assets/css/themes/{name}.css" />' in index
        assert f'"/assets/css/themes/{name}.css"' in shell
