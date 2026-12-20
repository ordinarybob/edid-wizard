"""Browser-to-Flask integration, including login, CSP and permission failures."""

from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from tests import browser_workspace
from tests.browser_workspace import DISPLAY, ORIGIN, PORT
from tests.web_helpers import local_client

pytestmark = pytest.mark.e2e


def test_launch_link_login_and_all_required_web_assets(display_page, monkeypatch):
    from edid_wizard.web.app import create_app

    display = display_page
    page = display.page
    page.wait_for_load_state("networkidle")
    app = create_app()
    display.client = local_client(app)
    monkeypatch.setattr(browser_workspace, "DOCUMENT", browser_workspace.DOCUMENT | {"/api/login"})
    failed = []
    page.on("response", lambda res: failed.append(urlsplit(res.url).path) if res.status >= 400 else None)
    page.on("requestfailed", lambda req: failed.append((urlsplit(req.url).path, req.failure)))
    page.add_init_script("""
        window.violations = [];
        document.addEventListener("securitypolicyviolation", e => violations.push(e.violatedDirective));
    """)
    login = page.goto(ORIGIN + "/")
    assert login.status == 200 and page.locator("#login").is_visible()
    assert page.locator("#guided-home").count() == 0
    assert display.client.get("/api/connectors").status_code == 401
    token = app.config["EDID_WIZARD_AUTH_TOKEN"]
    with page.expect_response("**/api/login") as result, page.expect_response("**/static/strings.json") as labels:
        page.evaluate("token => location.hash = 'token=' + encodeURIComponent(token)", token)
    assert result.value.status == 200
    page.locator("#guided-heading-1").wait_for()
    assert page.url == ORIGIN + "/"
    assert token not in page.content()
    assert not page.evaluate("token => [localStorage,sessionStorage].some(s=>JSON.stringify(s).includes(token))", token)
    assert "script-src" in login.headers["content-security-policy"]
    assert page.locator("#persist-status-bar .status-cell").count() == 4
    assert page.locator(".guided-step").evaluate_all("els => els.map(e => e.dataset.step)") == list("12345")
    assert page.locator("#mode-toggle-quick").get_attribute("aria-pressed") == "true"
    assert page.locator("#mode-toggle-expert").get_attribute("aria-pressed") == "false"
    display.read()
    page.locator('#persist-status-bar[data-state-label="loaded_only"]').wait_for()
    assert page.locator("#status-active").inner_text() == "Matches browser copy"
    assert display.bodies("/api/persist-status")[-1]["connector"] == PORT
    assert labels.value.status == 200
    assert page.locator("#status-summary-headline").text_content() == labels.value.json()["loaded_only"]["headline"]
    assert not display.errors
    assert not failed and page.evaluate("violations") == []


@pytest.mark.parametrize(
    ("selector", "operation"),
    [
        ("#mod-dtd-list", "remove_detailed_timing"),
        ("#mod-video-list", "remove_video_mode"),
        ("#mod-audio-list", "remove_audio_format"),
    ],
)
def test_expert_remove_buttons_under_csp(display_page, selector, operation):
    page = display_page.page
    page.evaluate("""() => {
        window.violations = [];
        document.addEventListener("securitypolicyviolation", e => violations.push(e.violatedDirective));
    }""")
    display_page.read()
    page.locator("#mode-toggle-expert").click()
    assert page.locator("#mode-toggle-expert").get_attribute("aria-pressed") == "true"
    assert page.locator("#mode-toggle-quick").get_attribute("aria-pressed") == "false"
    assert page.locator("#mod-persist-btn").is_visible()
    page.locator('#organizer button[data-area="fields"]').click()
    button = page.locator(selector + " button[aria-label^='Remove ']").first
    button.wait_for(state="attached")
    button.evaluate("""el => {
        const section = el.closest(".mod-section");
        const opener = section.querySelector(".mod-section-header");
        if (opener?.getAttribute("aria-expanded") === "false") opener.click();
        const row = el.closest("details");
        if (row) row.open = true;
    }""")
    assert button.get_attribute("onclick") is None
    with page.expect_response("**/api/modify") as response:
        button.click()
    assert response.value.status == 200
    page.locator("#diff-apply-btn").wait_for()
    (step,) = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["type"] == operation
    page.keyboard.press("Escape")
    assert not page.evaluate("EDIDWIZ.workspace.snapshot().data.review.changed")
    assert page.evaluate("violations") == []


@pytest.mark.parametrize("method", ["systemd", "firmware"])
def test_persistence_refusal_is_real_and_never_installs(display_page, monkeypatch, method):
    from edid_wizard import persist, system

    def deny(action):
        assert action == "persist"
        raise PermissionError("Test user")

    def no_install(*args, **kwargs):
        pytest.fail("An unprivileged request reached the installer")

    monkeypatch.setattr(browser_workspace, "DOCUMENT", browser_workspace.DOCUMENT | {"/api/persist"})
    monkeypatch.setattr(system, "require_root", deny)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: DISPLAY)
    loader = image = None
    if method == "firmware":
        loader = object()
        image = SimpleNamespace(target_image_releases=lambda: (("/boot/test.img", "6.1"),))
    monkeypatch.setattr(persist, "preflight_install", lambda *_: (method, loader, image, False))
    monkeypatch.setattr(persist, "preflight_candidate", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(persist, "planned_paths", lambda *_args, **_kwargs: ["/simulated/service"])
    for name in ("install_firmware_edid", "install_udev_override", "install_systemd_override"):
        monkeypatch.setattr(persist, name, no_install)

    page = display_page.page
    display_page.read()
    page.locator('#persist-status-bar[data-state-label="loaded_only"]').wait_for()
    page.evaluate("launchWizard('cap_refresh')")
    page.locator("#wiz-max-hz").fill("120")
    page.locator("#wiz-next").click()
    page.locator("#wiz-review").wait_for()
    page.locator("#wiz-next").click()
    page.locator("#guided-heading-4").click()
    page.locator("#guided-persist-btn").click()
    with page.expect_response("**/api/persist") as preflight:
        page.locator("#persist-check").click()
    assert preflight.value.status == 200
    review = preflight.value.json()
    assert review["planned_paths"] == ["/simulated/service"] and review["recovery_entry"] is False
    page.locator("#persist-confirm").wait_for()
    if method == "firmware":
        assert review["boot_targets"] == ["Rebuild /boot/test.img for Linux 6.1"]
        assert review["boot_targets"][0] in page.locator("#modal-body").inner_text()
        assert page.locator('#modal-body dt:has-text("Bootloader recovery support") + dd').inner_text() == "No"
    else:
        assert review["boot_targets"] == []
    with page.expect_response("**/api/persist") as refused:
        page.locator("#persist-confirm").click()
    assert refused.value.status == 403 and refused.value.json()["needs_sudo"] is True
    plan, sent = display_page.bodies("/api/persist")
    assert plan["dry_run"] and sent["confirm"]
    assert sent["review_sha256"] == review["review_sha256"] and len(sent["review_sha256"]) == 64
    assert sent["method"] == method and plan["connector"] == sent["connector"] == PORT
    assert sent["review_token"] == plan["review_token"] and sent["edid_hex"] == plan["edid_hex"]
    alert = page.get_by_role("alertdialog")
    alert.wait_for()
    assert refused.value.json()["error"] in alert.inner_text()
    alert.locator("summary").click()
    commands = alert.locator("code").all_inner_texts()
    assert any(f"persist {PORT} " in line and "--dry-run" in line for line in commands)
    assert all("--confirm" not in line for line in commands)
