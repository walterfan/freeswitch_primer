"""Opt-in Chrome UI smoke. Start the console with synthetic credentials first."""

import os

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("FS_BROWSER_TEST_URL"), reason="browser opt-in unset"
)


def test_local_web_console():
    from playwright.sync_api import sync_playwright

    url = os.environ["FS_BROWSER_TEST_URL"]
    assert url.startswith("http://127.0.0.1:")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("FS_BROWSER_EXECUTABLE"), headless=True
        )
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        page.get_by_label("控制台访问令牌").fill(os.environ["FS_BROWSER_TEST_TOKEN"])
        page.get_by_role("button", name="连接控制台").click()
        page.wait_for_function(
            "() => document.getElementById('auth-panel').classList.contains('hidden')"
        )
        assert page.locator("#create-endpoint").is_enabled()
        assert page.locator("#hangup").is_disabled()
        page.locator("[data-view=scenario]").click()
        for preset in ("basic", "hold", "transfer", "attended", "conference"):
            page.select_option("#preset", preset)
            page.click("#load-preset")
            with page.expect_response("**/api/scenarios/check") as response:
                page.click("#check-scenario")
            assert response.value.status == 200
        page.set_viewport_size({"width": 640, "height": 900})
        page.locator("[data-view=phone]").click()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert not errors
        browser.close()
