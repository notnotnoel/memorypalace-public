"""Dashboard a11y (design §9.7): axe WCAG 2.1 AA at 320/390/1280 px, reflow, text-spacing override, keyboard-only forget + declassify."""
import socket
import threading
import time

import pyotp
import pytest
import uvicorn

pw = pytest.importorskip("playwright.sync_api")
from axe_playwright_python.sync_playwright import Axe  # noqa: E402

from palace.server.app import create_app  # noqa: E402
from tests.conftest import mk  # noqa: E402

PAGES = ["/", "/review", "/access", "/quality", "/bus", "/map", "/records", "/sessions", "/forget", "/import", "/drill"]
TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]
SPACING = "*{line-height:1.5!important;letter-spacing:.12em!important;word-spacing:.16em!important} p{margin-bottom:2em!important}"


@pytest.fixture
def site(P, local):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    ids = {"open": P.retain(mk("x"), "Public note about gardening and tools.", room="Home")["event_id"],
           "priv": P.retain(local, "Private note about money.", room="Home")["event_id"]}
    P.tick()
    srv = uvicorn.Server(uvicorn.Config(create_app(P, {f"127.0.0.1:{port}"}), host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    time.sleep(0.8)
    yield f"http://127.0.0.1:{port}", ids, P
    srv.should_exit = True
    t.join(5)


@pytest.fixture
def page(site):
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.goto(site[0] + "/login")
        pg.fill("#code", pyotp.TOTP(site[2].gate.totp_secret()).now())
        pg.keyboard.press("Enter")
        pg.wait_for_url(site[0] + "/?*")
        yield pg
        b.close()


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_axe_clean_on_every_page(site, page, width):
    page.set_viewport_size({"width": width, "height": 900})
    base, ids, _ = site
    for path in PAGES + [f"/record/{ids['open']}", f"/record/{ids['priv']}", f"/declassify/{ids['priv']}", f"/forget/confirm/{ids['open']}"]:
        page.goto(base + path)
        res = Axe().run(page, options={"runOnly": {"type": "tag", "values": TAGS}})
        assert res.violations_count == 0, f"{path} @ {width}px: {res.generate_report()[:800]}"
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"), f"horizontal scroll at {width}px on {path}"


def test_text_spacing_and_200_percent(site, page):
    base, ids, _ = site
    page.set_viewport_size({"width": 640, "height": 900})        # 1280 px at 200% zoom reflows to a 640 px layout
    for path in ["/", "/records", f"/record/{ids['open']}", "/forget"]:
        page.goto(base + path)
        page.add_style_tag(content=SPACING)
        res = Axe().run(page, options={"runOnly": {"type": "tag", "values": TAGS}})
        assert res.violations_count == 0, path


def test_keyboard_only_forget_and_declassify(site, page):
    base, ids, P = site
    page.goto(base + f"/forget/confirm/{ids['open']}")
    assert page.evaluate("document.activeElement.textContent.trim()") == "Cancel"      # focus starts on the safe choice
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")                                                         # "Forget after 10 minutes"
    page.wait_for_url(base + "/forget?*")
    assert "will be forgotten at" in page.inner_text("#status")
    assert page.locator("#status").get_attribute("role") == "status"
    page.goto(base + f"/declassify/{ids['priv']}")
    assert page.evaluate("document.activeElement.textContent.trim()") == "Cancel"
    page.keyboard.press("Tab")                                                           # Cancel -> Declassify
    assert page.evaluate("document.activeElement.textContent.trim()") == "Declassify"
    page.select_option("#to", "public")
    page.keyboard.press("Enter")
    page.wait_for_url(base + f"/record/{ids['priv']}?*")
    assert "Declassified" in page.inner_text("#status")
    got = P.recall(mk("cloud"), "money")["items"]
    assert [i["kind"] for i in got] == ["event"], [(i["kind"], i["title"], i["band"]) for i in got]


def test_login_error_is_announced(site):
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.goto(site[0] + "/login")
        pg.fill("#code", "000000")
        pg.keyboard.press("Enter")
        pg.wait_for_url(site[0] + "/login?*")
        assert "not accepted" in pg.inner_text("#alert") and pg.locator("#alert").get_attribute("role") == "alert"
        b.close()


def test_dark_theme_axe_clean_and_contrast_matrix(site):
    from palace.server import theme
    assert theme.failures(theme.LIGHT) == [] and theme.failures(theme.DARK) == []          # every token pair, both themes
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(color_scheme="dark")
        pg = ctx.new_page()
        pg.goto(site[0] + "/login")
        pg.fill("#code", pyotp.TOTP(site[2].gate.totp_secret()).now())
        pg.keyboard.press("Enter")
        pg.wait_for_url(site[0] + "/?*")
        for path in ["/", "/review", "/records", "/bus"]:
            pg.goto(site[0] + path)
            res = Axe().run(pg, options={"runOnly": {"type": "tag", "values": TAGS}})
            assert res.violations_count == 0, f"dark {path}: {res.generate_report()[:600]}"
        b.close()
