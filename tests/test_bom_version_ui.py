"""BOM 版本页已移除；板型库由管理员维护。"""

from playwright.sync_api import expect


def test_admin_can_open_library(page, live_server):
    page.goto(live_server + "/admin/library")
    expect(page.locator("h1")).to_contain_text("板型库")
