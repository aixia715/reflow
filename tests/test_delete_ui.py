"""Playwright：单板删除。v1.0 去掉 BOM 版本/整组删除。"""
from playwright.sync_api import Page, expect
from tests.helpers import auth_httpx


def _api_create_board(base: str, board_name: str, pcb: str, bom: str, uid: str,
                      csv_content: str = "位号,数值\nR1,10k\nC1,100nF\n") -> str:
    with auth_httpx(base, follow_redirects=False) as c:
        r = c.post("/board/new",
                   data={"board_name": board_name, "pcb_version": pcb,
                         "bom_version": bom, "board_uid": uid},
                   files={"file": ("bom.csv", csv_content.encode(), "text/csv")})
    loc = r.headers.get("location", "")
    return loc.split("/board/")[-1].split("?")[0]


def _click_accept_and_check(page: Page, btn, gone_text: str, base: str):
    dialog_fired = []

    def handle(d):
        dialog_fired.append(True)
        d.accept()

    page.once("dialog", handle)
    btn.click()
    page.wait_for_timeout(2000)
    assert dialog_fired, f"hx-confirm 弹窗未触发（按钮 hx-delete={btn.get_attribute('hx-delete')!r}）"
    page.goto(base + "/")
    page.wait_for_load_state("networkidle")
    assert gone_text not in page.content(), f"删除后 {gone_text!r} 仍出现在页面"


def test_delete_actions_present_in_menus(seeded_server, page: Page):
    """单板芯片菜单内有删除按钮。"""
    page.goto(seeded_server)
    chip = page.locator(".chip-wrap").first
    chip.hover()
    chip.locator(".menu-btn").click()
    dels = chip.locator(".menu-pop button.del")
    assert dels.count() >= 1


def test_board_delete_cancel_keeps_data(live_server, page: Page):
    board_id = _api_create_board(live_server, "CancelBoard", "v1", "bomCancel", "CN001")
    assert board_id
    page.goto(live_server)
    chip = page.locator(".chip-wrap", has_text="CN001")
    chip.hover()
    chip.locator(".menu-btn").click()
    del_btn = chip.locator("button.del")
    page.once("dialog", lambda d: d.dismiss())
    del_btn.click()
    page.wait_for_timeout(500)
    expect(chip).to_be_visible()


def test_board_delete_confirm_removes_board(live_server, page: Page):
    _api_create_board(live_server, "DelBoard", "v1", "bomDel", "DB002")
    page.goto(live_server)
    chip = page.locator(".chip-wrap", has_text="DB002")
    chip.hover()
    chip.locator(".menu-btn").click()
    del_btn = chip.locator("button.del")
    _click_accept_and_check(page, del_btn, "DB002", live_server)


def test_bom_version_delete_confirm(live_server, page: Page):
    """BOM 版本删除入口已移除。"""
    _api_create_board(live_server, "BomDelBoard", "v1", "bomDel2", "BD002")
    page.goto(live_server)
    assert page.locator("[hx-delete*='bom-version']").count() == 0
    expect(page.locator(".chip", has_text="BD002")).to_be_visible()


def test_board_group_delete_confirm(live_server, page: Page):
    """整组删除入口已移除。"""
    _api_create_board(live_server, "GroupDelBoard", "v1", "bomG", "GD002")
    page.goto(live_server)
    assert page.locator("[hx-delete*='board-group']").count() == 0
    expect(page.locator(".chip", has_text="GD002")).to_be_visible()
