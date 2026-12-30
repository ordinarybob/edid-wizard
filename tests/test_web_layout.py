"""Test the rendered interface across keyboard, narrow and desktop layouts."""

from __future__ import annotations

import pytest

from tests import browser_workspace

pytestmark = pytest.mark.e2e
browser = browser_workspace.browser
display_page = browser_workspace.display_page


def assert_fits(page):
    outside = page.evaluate("""() => {
        const selectors = ['html','body','#main','#header','#organizer','#center-panel','#left-panel',
            '#right-panel','#mod-actions','#status-bar','#persist-status-bar','#guided-home','dialog[open]',
            'dialog[open] .ew-fields', 'dialog[open] footer', '.ew-axes', '.ew-dialog[open] .ew-error'];
        const nodes = Array.from(document.querySelectorAll(selectors.join(',')));
        return nodes.filter(e=>e.clientWidth>0 && e.scrollWidth>e.clientWidth+2)
            .map(e=>[e.id || e.className || e.tagName, e.scrollWidth, e.clientWidth]);
    }""")
    assert outside == []


def to_expert(screen):
    page = screen.page
    page.locator("#mode-toggle-expert").click()
    screen.read()
    page.locator("#organizer .ew-nav").wait_for()
    return page


def keyboard_focus(page, selector):
    field = page.locator(selector).first
    assert field.is_visible(), selector
    page.keyboard.press("Tab")
    field.focus()
    visible = field.evaluate("""node=>{
        const s = getComputedStyle(node);
        return node === document.activeElement && node.matches(':focus-visible') &&
            s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) >= 2 &&
            s.outlineColor !== 'rgba(0, 0, 0, 0)';
    }""")
    assert visible, selector


def test_every_main_panel_and_dialog_fits(display_page):
    page = display_page.page
    display_page.upload()
    for width, height in [(320, 640), (390, 760), (768, 1024), (980, 650), (981, 700), (1024, 720),
                          (1100, 720), (1366, 768), (1440, 512)]:
        page.set_viewport_size({"width": width, "height": height})
        page.locator("#mode-toggle-quick").click()
        assert page.locator("#guided-home").is_visible()
        for name in ["#left-panel", "#center-panel", "#right-panel"]:
            assert not page.locator(name).is_visible()
        assert_fits(page)
        page.locator("#mode-toggle-expert").click()
        assert not page.locator("#guided-home").is_visible()
        for area in ("extensions", "modes", "timings"):
            page.locator(f'#organizer [data-area="{area}"]').click()
            assert_fits(page)
        page.locator('#organizer [data-operation="program_timing"]:enabled').first.click()
        page.get_by_label("Calculation", exact=True).select_option("manual")
        assert_fits(page)
        limits = page.locator(".ew-dialog[open]").bounding_box()
        assert limits["x"] >= 0 and limits["y"] >= 0
        assert limits["height"] <= height and limits["width"] <= width
        page.keyboard.press("Escape")
        page.locator(".ew-dialog").wait_for(state="detached")


def test_keyboard_outline_and_accordion_state(display_page):
    page = display_page.page
    page.emulate_media(reduced_motion="reduce")
    for item in ("#header-file-menu > summary", "#guided-open-btn", "#guided-connector-select", "#guided-read-btn"):
        keyboard_focus(page, item)
    page.locator("#header-file-menu > summary").click()
    keyboard_focus(page, "#file-label")
    page.keyboard.press("Escape")
    to_expert(display_page)
    keyboard_focus(page, "#connector-select")
    keyboard_focus(page, "#organizer .ew-nav button")
    page.locator('#organizer [data-area="timings"]').click()
    slots = page.locator('#organizer details[data-sec="descriptors"] > summary')
    keyboard_focus(page, '#organizer details[data-sec="descriptors"] > summary')
    parent = slots.locator("..")
    assert not parent.evaluate("el => el.open")
    page.keyboard.press("Enter")
    assert parent.evaluate("el => el.open")
    page.keyboard.press("Space")
    assert not parent.evaluate("el => el.open")
    for item in (
        '#organizer [data-operation="set_base_features"]',
        '#organizer [data-operation="set_monitor_name"]',
        "#mode-toggle-quick",
    ):
        keyboard_focus(page, item)
    assert "Make a change" in page.locator("#mod-write-reason").inner_text()


def test_field_errors_remain_distinct_during_keyboard_focus(display_page):
    page = to_expert(display_page)
    page.locator('#organizer [data-area="extensions"]').click()
    page.locator("#organizer .ew-block-link", has_text="CTA").first.click()
    page.locator("#organizer .ew-record").filter(has_text="HDMI Forum").first.get_by_role(
        "button", name="Edit", exact=True
    ).click()
    dlg = page.locator(".ew-dialog[open]")
    field = dlg.locator('[data-field="dsc_max_chunk_kb"]')
    field.fill("999")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.locator('[data-field="dsc_max_chunk_kb"][aria-invalid="true"]').wait_for()
    keyboard_focus(page, '.ew-dialog[open] [data-field="dsc_max_chunk_kb"]')
    assert field.evaluate("""e => {
        const token = getComputedStyle(e).getPropertyValue('--error').trim();
        const rgb = token.match(/[0-9a-f]{2}/gi).map(v=>parseInt(v,16)).join(', ');
        return getComputedStyle(e).borderColor === 'rgb(' + rgb + ')';
    }""")
    field.fill("6")
    assert field.get_attribute("aria-invalid") is None
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize(("level", "selector", "role"), [
    ("info", "#status-text", "status"), ("warning", "#warning-text", "alert"), ("error", "#warning-text", "alert"),
])
def test_long_messages_keep_their_full_text_and_do_not_hide_the_workspace(display_page, level, selector, role):
    page = to_expert(display_page)
    for width in [320, 1024, 1366]:
        page.set_viewport_size({"width": width, "height": 768})
        message = "Check failed " + "abcde" * 900
        page.evaluate("([text,level])=>EDIDWIZ.workspace.notify(text,level)", [message, level])
        output = page.locator(selector)
        assert output.get_attribute("role") == role
        assert output.get_attribute("title") == message
        assert output.text_content() == message
        assert output.evaluate("e=>e.scrollHeight>e.clientHeight && getComputedStyle(e).overflowY==='auto'")
        assert output.bounding_box()["height"] < 125
        assert_fits(page)


def test_alert_dialog_owns_keyboard_and_honors_theme(display_page):
    page = display_page.page
    page.evaluate("""() => { void EDIDWIZ.workspace.dialog({
        title:'Display recovery failed',message:'Read the saved state again.',error:true
    }); }""")
    modal = page.get_by_role("alertdialog")
    assert modal.is_visible()
    assert modal.evaluate("""dlg=>{
        const h=dlg.querySelector("h2"), s=getComputedStyle(h);
        const hex=s.getPropertyValue('--error').trim();
        const rgb=hex.match(/[0-9a-f]{2}/gi).map(x=>parseInt(x,16)).join(', ');
        return s.color==='rgb('+rgb+')' && Number(s.fontWeight)>=600 &&
            getComputedStyle(dlg,'::backdrop').backgroundColor!=='rgba(0, 0, 0, 0)' &&
            getComputedStyle(dlg).boxShadow!=='none' && dlg.contains(document.activeElement);
    }""")
    keyboard_focus(page, "#modal-close")
    page.keyboard.press("Escape")
    modal.wait_for(state="hidden")
