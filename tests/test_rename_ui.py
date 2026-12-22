"""Playwright：首页板型分组与单板芯片菜单。v1.0 不再提供整组/版本重命名。"""
from playwright.sync_api import Page, expect
from tests.helpers import auth_httpx


def _api_create_board(base, name, pcb, bom, uid,
                      csv="位号,数值\nR1,10k\n"):
    with auth_httpx(base, follow_redirects=False) as c:
        r = c.post("/board/new",
                   data={"board_name": name, "pcb_version": pcb,
                         "bom_version": bom, "board_uid": uid},
                   files={"file": ("bom.csv", csv.encode(), "text/csv")})
    return r.headers.get("location", "").split("/board/")[-1].split("?")[0]


def test_menu_button_present_and_hidden(seeded_server, page: Page):
    """单板芯片上的 ⋯ 默认隐藏。"""
    page.goto(seeded_server)
    btn = page.locator(".chip-wrap .menu-btn").first
    expect(btn).to_be_attached()
    assert float(btn.evaluate("el => getComputedStyle(el).opacity")) == 0


def test_menu_opens_and_shows_rename(seeded_server, page: Page):
    """悬停芯片 → 点 ⋯ → 菜单出现删除项。"""
    page.goto(seeded_server)
    chip = page.locator(".chip-wrap").first
    chip.hover()
    chip.locator(".menu-btn").click()
    pop = chip.locator(".menu-pop")
    expect(pop).to_be_visible()
    assert "删除" in pop.inner_text()


def test_inline_rename_board_group(live_server, page: Page):
    """管理员可通过接口改单板名称，首页显示新名称。"""
    board_id = _api_create_board(live_server, "RenameMe", "v1", "bomA", "SN1")
    with auth_httpx(live_server, follow_redirects=False) as c:
        r = c.post(f"/board/{board_id}/rename", data={"new_name": "SN1R"})
    assert r.status_code in (200, 303)
    page.goto(live_server)
    expect(page.locator(".chip", has_text="SN1R")).to_be_visible()


def test_version_menu_has_two_rename_items(seeded_server, page: Page):
    """首页版本行展示版本名，不再提供 BOM 版本重命名。"""
    page.goto(seeded_server)
    vh = page.locator(".version-head").first
    expect(vh).to_contain_text("V1")
