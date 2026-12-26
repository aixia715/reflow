"""v1.0 测试问题：双列 lint、复制到草稿、历史节点文案、变更草稿用词。"""

from app import models
from app.main import get_conn
from tests.helpers import create_board, ensure_library


NOTICE = "此处适合更正记错的记录，新的变更项请到“变更草稿”提交。"
MODEL = "CASTH RMK1608-K-B-10R-F"


def _board(client, *, name="FIX1", csv="位号,数值,型号\nR1,10R,\nR2,10k,\n", mode="value"):
    ensure_library(client)
    response = create_board(client, name=name, csv=csv, mode=mode)
    assert response.status_code == 303, response.text
    return int(response.headers["location"].split("?")[0].rsplit("/", 1)[-1])


def _workspace_id(board_id):
    return models.workspace_node(get_conn(), board_id)["id"]


def _commit(client, board_id, message):
    client.post(f"/board/{board_id}/commit", data={"message": message}, follow_redirects=False)
    committed = [n for n in models.list_nodes(get_conn(), board_id)
                 if n["is_committed"] and n["parent_id"] is not None]
    return committed[-1]["id"]


def _edit(client, board_id, node_id, reference, value, model="", op="modify"):
    return client.post(
        f"/board/{board_id}/node/{node_id}/edit",
        data={"reference": reference, "op": op, "value": value, "model": model},
        headers={"HX-Request": "true"},
    )


# ── RFLW-1：异步 lint 只看数值列 ──────────────────────────────────

def test_lint_changes_ignores_model_when_value_is_standard(client):
    """R/C/L 同时有数值和型号时，异步面板不得把「数值 / 型号」当成规格去 lint。"""
    board_id = _board(client, name="LINT1")
    ws = _workspace_id(board_id)
    edited = _edit(client, board_id, ws, "R1", "10R", MODEL)
    assert edited.status_code == 200, edited.text
    src = _commit(client, board_id, "改 R1")
    page = client.get(f"/board/{board_id}/node/{src}")
    assert page.status_code == 200
    assert "已合入修改" in page.text
    linted = client.post(f"/board/{board_id}/node/{src}/lint-changes")
    assert linted.status_code == 200
    assert "R1" in linted.text
    assert "无法识别的规格格式" not in linted.text
    assert "不是标准" not in linted.text
    assert "lint-warn" not in linted.text


def test_lint_changes_still_warns_on_nonstandard_value_with_model(client):
    """型号存在时，非标准数值仍要报 ⚠，且警告文案只含数值本身。"""
    board_id = _board(client, name="LINT2")
    ws = _workspace_id(board_id)
    _edit(client, board_id, ws, "R1", "230R", MODEL)
    src = _commit(client, board_id, "非标准阻值")
    linted = client.post(f"/board/{board_id}/node/{src}/lint-changes")
    assert linted.status_code == 200
    assert "不是标准" in linted.text
    assert "230R" in linted.text
    assert MODEL not in linted.text.split("不是标准", 1)[-1][:80]


# ── RFLW-4：复制到草稿保留数值/型号两列 ──────────────────────────

def test_copy_to_draft_keeps_value_and_model_separate(client):
    board_id = _board(client, name="COPY1")
    ws = _workspace_id(board_id)
    _edit(client, board_id, ws, "R1", "10R", MODEL)
    src = _commit(client, board_id, "改 R1")
    copied = client.post(f"/board/{board_id}/node/{src}/copy-to-draft")
    assert copied.status_code == 200
    draft = models.get_change(get_conn(), _workspace_id(board_id), "R1")
    assert draft["value"] == "10R"
    assert draft["model"] == MODEL
    assert draft["part"] == f"10R / {MODEL}"
    stored = get_conn().execute(
        "SELECT value, model FROM node_changes WHERE node_id=? AND reference=?",
        (_workspace_id(board_id), "R1"),
    ).fetchone()
    assert stored["value"] == "10R"
    assert stored["model"] == MODEL


def test_copy_to_draft_keeps_columns_in_model_mode(client):
    board_id = _board(
        client, name="COPYM",
        csv=f"位号,数值,型号\nR1,10R,{MODEL}\nR2,10k,{MODEL}\n",
        mode="model",
    )
    ws = _workspace_id(board_id)
    edited = _edit(client, board_id, ws, "R1", "22R", MODEL)
    assert edited.status_code == 200, edited.text
    src = _commit(client, board_id, "型号模式改 R1")
    client.post(f"/board/{board_id}/node/{src}/copy-to-draft")
    stored = get_conn().execute(
        "SELECT value, model FROM node_changes WHERE node_id=? AND reference=?",
        (_workspace_id(board_id), "R1"),
    ).fetchone()
    assert stored["value"] == "22R"
    assert stored["model"] == MODEL


def test_conflict_resolve_keeps_value_and_model(client):
    """冲突确认写回时不得把展示用的「数值 / 型号」塞进数值列。"""
    board_id = _board(client, name="CONF1")
    ws = _workspace_id(board_id)
    _edit(client, board_id, ws, "R1", "10R", MODEL)
    first = _commit(client, board_id, "S1")
    ws = _workspace_id(board_id)
    _edit(client, board_id, ws, "R1", "22R", MODEL)
    second = _commit(client, board_id, "S2")
    modal = _edit(client, board_id, first, "R1", "15R", MODEL)
    assert "采用修正值" in modal.text
    resolved = client.post(
        f"/board/{board_id}/node/{first}/resolve",
        data={
            "edit_reference": "R1", "op": "modify",
            "value": "15R", "model": MODEL,
            "downstream_node_id": str(second),
            "reference": "R1", "choice": "keep",
        },
        follow_redirects=False,
    )
    assert resolved.status_code == 303, resolved.text
    stored = get_conn().execute(
        "SELECT value, model FROM node_changes WHERE node_id=? AND reference=?",
        (first, "R1"),
    ).fetchone()
    assert stored["value"] == "15R"
    assert stored["model"] == MODEL


def test_draft_change_row_fill_uses_separate_columns(client):
    """修改面板笔图标必须回填数值和型号两列，不能把展示串塞进数值框。"""
    board_id = _board(client, name="FILL1")
    ws = _workspace_id(board_id)
    _edit(client, board_id, ws, "R1", "10R", MODEL)
    page = client.get(f"/board/{board_id}/node/{ws}").text
    assert f'fill("R1", "modify", "10R", "{MODEL}")' in page
    assert f'fill("R1", "modify", "10R / {MODEL}")' not in page


# ── RFLW-2：历史节点提示文案 ──────────────────────────────────────

def test_committed_node_drops_top_banner_and_uses_short_notice(client):
    board_id = _board(client, name="HIST1")
    ws = _workspace_id(board_id)
    _edit(client, board_id, ws, "R1", "47k")
    committed = _commit(client, board_id, "S1")
    html = client.get(f"/board/{board_id}/node/{committed}").text
    assert "这是已提交的历史节点" not in html
    assert "修正历史记录" not in html
    assert "链接不变但内容会变" not in html
    assert NOTICE in html
    assert "<summary>修订</summary>" in html
    assert "撤销" not in html


def test_root_node_shares_revision_notice(client):
    """根节点与后续历史节点共用 node_detail 模板，修订提示保持一致。"""
    board_id = _board(client, name="ROOT1")
    root = models.list_nodes(get_conn(), board_id)[0]["id"]
    html = client.get(f"/board/{board_id}/node/{root}").text
    assert "这是已提交的历史节点" not in html
    assert NOTICE in html
    assert "<summary>修订</summary>" in html


# ── RFLW-3：用户可见「工作区」改为「变更草稿」 ───────────────────

def test_user_facing_workspace_term_is_change_draft(client):
    board_id = _board(client, name="TERM1")
    graph = client.get(f"/board/{board_id}").text
    assert "变更草稿" in graph
    assert "工作区" not in graph

    draft_id = _workspace_id(board_id)
    draft = client.get(f"/board/{board_id}/node/{draft_id}").text
    assert "变更草稿" in draft
    assert "工作区" not in draft
    assert "<title>变更草稿" in draft or "变更草稿 ·" in draft

    log = client.get(f"/board/{board_id}/log").text
    assert "变更草稿" in log
    assert "工作区" not in log

    root_id = models.list_nodes(get_conn(), board_id)[0]["id"]
    compare = client.get(
        f"/board/{board_id}/compare?left={root_id}&right={draft_id}").text
    assert "变更草稿" in compare
    assert "工作区" not in compare

    ws = _workspace_id(board_id)
    _edit(client, board_id, ws, "R1", "47k")
    committed = _commit(client, board_id, "S1")
    denied = client.post(
        f"/board/{board_id}/node/{committed}/import/preview",
        files={"file": ("c.csv", "位号,数值,型号\nR1,22k,\n".encode(), "text/csv")},
    )
    assert denied.status_code == 400
    assert "只有变更草稿支持导入修改" in denied.text
    assert "工作区" not in denied.text
