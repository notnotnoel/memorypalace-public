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

PAGES = ["/", "/review", "/access", "/quality", "/bus", "/map", "/records", "/latest", "/classes", "/connect", "/sessions", "/forget", "/import", "/drill", "/model"]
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
    page.keyboard.press("Tab")                                                           # Cancel -> Share
    assert page.evaluate("document.activeElement.textContent.trim()") == "Share"
    page.select_option("#to", "public")
    page.keyboard.press("Enter")
    page.wait_for_url(base + f"/record/{ids['priv']}?*")
    assert "Shared" in page.inner_text("#status")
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


def test_sheets_are_clean_and_work_with_the_keyboard(site, page):
    """The forms on the overview open in sheets: axe, first field in focus, Escape closes, focus comes back; and a full add with the keyboard."""
    base = site[0]
    for width in (320, 1280):
        page.set_viewport_size({"width": width, "height": 800})
        page.goto(base + "/")
        for name in ("add-memory", "make-room", "connect-agent", "close-all", "back-up"):
            page.focus(f"[popovertarget={name}].tile")
            page.keyboard.press("Enter")
            page.wait_for_selector(f"#{name}:popover-open")
            page.wait_for_timeout(350)                                                   # the sheet has moved in: axe reads the final colours
            res = Axe().run(page, options={"runOnly": {"type": "tag", "values": TAGS}})
            assert res.violations_count == 0, f"{name} @ {width}: {res.generate_report()[:600]}"
            assert page.evaluate(f"(e => e.scrollWidth <= e.clientWidth + 1)(document.getElementById('{name}'))"), f"{name} scrolls sideways at {width}"
            page.keyboard.press("Escape")
            assert page.evaluate("document.activeElement.getAttribute('popovertarget')") == name
    page.focus("[popovertarget=make-room].tile")
    page.keyboard.press("Enter")
    page.keyboard.type("Projects/Website")
    page.keyboard.press("Enter")
    page.wait_for_url(lambda u: u.startswith(base + "/map?"))
    assert "Projects/Website" in page.inner_text("#main")


def test_light_look_only_and_contrast_matrix(site):
    from palace.server import theme
    assert theme.failures(theme.LIGHT) == []
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_context(color_scheme="dark").new_page()
        pg.goto(site[0] + "/login")
        assert pg.evaluate("getComputedStyle(document.body).backgroundColor") == "rgb(245, 245, 247)"      # Paper, also when the Mac is dark
        b.close()
