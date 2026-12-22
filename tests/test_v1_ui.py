"""v1.0 界面：板型库、双列 BOM、原理图/PCB 下载。"""
from playwright.sync_api import Page, expect

from tests.helpers import create_board, ensure_library
from tests.helpers import auth_httpx


def test_admin_library_page(page: Page, live_server):
    page.goto(live_server + "/admin/library")
    expect(page.locator("h1")).to_contain_text("板型库")
    expect(page.locator("body")).to_contain_text("非实物位号前缀")


def test_node_page_shows_dual_columns_and_downloads(page: Page, live_server):
    with auth_httpx(live_server, follow_redirects=False) as client:
        ensure_library(client)
        created = create_board(
            client, name="UI-V1", csv="位号,数值,型号\nR1,10k,RC0603\n")
        assert created.status_code == 303, created.text
        board_id = created.headers["location"].split("?")[0].rsplit("/", 1)[-1]
    page.goto(f"{live_server}/board/{board_id}")
    page.locator("a.tl-card", has_text="初始状态").click()
    expect(page.locator("table.bom thead")).to_contain_text("数值")
    expect(page.locator("table.bom thead")).to_contain_text("型号")
    expect(page.locator("table.bom")).to_contain_text("RC0603")
    page.locator(".topnav-menu-btn").click()
    expect(page.locator(".topnav-actions a", has_text="原理图")).to_be_visible()
    expect(page.locator(".topnav-actions a", has_text="PCB")).to_be_visible()
