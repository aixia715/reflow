"""v1.0 核心：双列 BOM、板型库、模式、DSN 叠加、自然排序、时区比较。"""

from datetime import datetime, timezone

from app.bom import Part, natural_sort_key
from app.compare import diff_boms, hard_changes_between
from app.csv_import import parse_bom_csv, parse_change_csv
from app.dsn import (
    generate_schematic, initial_bom_from_schematic, overlay_plan,
    preselect_non_physical, read_schematic, write_fake_dsn, SchematicPart,
)
from tests.helpers import create_board, ensure_library, fake_dsn_bytes


def test_csv_star_value_is_dnp():
    entries, problems = parse_bom_csv("位号,数值,型号\nR1,10k*,\nR2,22k,RC0603\n")
    assert problems == []
    assert [e.reference for e in entries] == ["R2"]


def test_change_csv_chinese_ops():
    entries, problems = parse_change_csv("位号,数值,型号,操作\nR1,10k,,修改\nC9,100nF,,新增\nR2,,,不贴\n")
    assert problems == []
    assert [e.op for e in entries] == ["modify", "add", "remove"]


def test_natural_sort_c1_c2_c10():
    refs = ["C10", "C2", "C1"]
    assert sorted(refs, key=natural_sort_key) == ["C1", "C2", "C10"]


def test_hard_change_naive_datetime_does_not_crash():
    hcs = [{"id": 1, "occurred_at": "2026-06-12T06:30:00", "title": "x"}]
    got = hard_changes_between(
        hcs, "2026-06-11T00:00:00+00:00", "2026-06-13T00:00:00+00:00")
    assert [h["id"] for h in got] == [1]


def test_diff_boms_natural_order():
    left = {"C10": Part("1nF", ""), "C2": Part("2nF", "")}
    right = {"C10": Part("1nF", ""), "C2": Part("3nF", "")}
    rows = diff_boms(left, right)
    assert [r["reference"] for r in rows] == ["C2", "C10"]


def test_fake_dsn_overlay_value_mode(tmp_path):
    src = tmp_path / "src.dsn"
    dst = tmp_path / "out.dsn"
    src.write_bytes(write_fake_dsn([
        SchematicPart("R1", "1k", "OLD"),
        SchematicPart("R2", "2k", "OLD2"),
        SchematicPart("MH1", "", ""),
    ]))
    generate_schematic(
        str(src), str(dst),
        {"R1": Part("10k", "RC0603")},
        mode="value", non_physical={"MH1"},
    )
    parts = read_schematic(str(dst))
    assert parts["R1"].value == "10k"
    assert parts["R1"].model == "RC0603"
    assert parts["R1"].value_visible is True
    assert parts["R1"].model_visible is False
    assert parts["R2"].value.endswith("*")
    assert parts["MH1"].value == ""
    assert parts["R1"].model_color == "blue"


def test_overlay_missing_ref_fails(tmp_path):
    src = tmp_path / "src.dsn"
    src.write_bytes(write_fake_dsn([SchematicPart("R1", "1k", "")]))
    schematic = read_schematic(str(src))
    try:
        overlay_plan(schematic, {"R9": Part("10k", "")}, mode="value", non_physical=set())
        assert False, "should fail"
    except Exception as exc:
        assert "R9" in str(exc)


def test_preselect_empty_value_model():
    schematic = {
        "R1": SchematicPart("R1", "", ""),
        "R2": SchematicPart("R2", "10k", ""),
        "TP1": SchematicPart("TP1", "x", "y"),
    }
    assert preselect_non_physical(schematic, []) == {"R1"}
    assert "TP1" in preselect_non_physical(schematic, ["TP"])


def test_dsn_import_skips_star_and_non_physical():
    schematic = {
        "R1": SchematicPart("R1", "10k*", "M"),
        "R2": SchematicPart("R2", "22k", "N"),
        "MH1": SchematicPart("MH1", "", ""),
    }
    bom = initial_bom_from_schematic(schematic, {"MH1"})
    assert set(bom) == {"R2"}


def test_create_board_and_download_schematic(client):
    ensure_library(client)
    response = create_board(client, name="V1BOARD", csv="位号,数值,型号\nR1,10k,RC\n")
    assert response.status_code == 303, response.text
    board_id = response.headers["location"].split("?")[0].rsplit("/", 1)[-1]
    page = client.get(f"/board/{board_id}")
    assert page.status_code == 200
    node = client.get(f"/board/{board_id}")
    # 根节点可编辑
    html = client.get(response.headers["location"].split("?")[0]).text
    assert "修订" in html or "初始" in html
    root_id = None
    from app.main import get_conn
    from app import models
    nodes = models.list_nodes(get_conn(), int(board_id))
    root_id = nodes[0]["id"]
    dsn = client.get(f"/board/{board_id}/node/{root_id}/schematic")
    assert dsn.status_code == 200
    pcb = client.get(f"/board/{board_id}/pcb")
    assert pcb.status_code == 200


def test_non_admin_cannot_open_library(tmp_path, monkeypatch):
    from tests.helpers import auth_client
    auth_client(tmp_path, monkeypatch)  # 先有管理员
    user = auth_client(tmp_path, monkeypatch, username="bob", password="test-password", is_admin=False)
    assert user.get("/admin/library").status_code == 403
    assert user.get("/board/new").status_code == 403


def test_mode_switch_requires_models(client):
    ensure_library(client)
    response = create_board(client, name="MODE1", csv="位号,数值,型号\nR1,10k,\n", mode="value")
    board_id = response.headers["location"].split("?")[0].rsplit("/", 1)[-1]
    blocked = client.post(f"/board/{board_id}/mode", data={"mode": "model"})
    assert blocked.status_code == 400
    assert "R1" in blocked.text


def test_non_physical_rejected_on_manual_edit(client):
    ensure_library(client)
    from app.main import get_conn
    from app import models
    page = client.get("/admin/library")
    from tests.helpers import _library_ids
    _tid, version_id = _library_ids(page.text, "TestType", "V1")
    client.post(
        f"/admin/library/versions/{version_id}/dsn",
        data={"non_physical": "MH1"},
        follow_redirects=True,
    )
    response = create_board(client, name="NP1", csv="位号,数值,型号\nR1,10k,\n")
    board_id = int(response.headers["location"].split("?")[0].rsplit("/", 1)[-1])
    draft = models.workspace_node(get_conn(), board_id)["id"]
    edited = client.post(
        f"/board/{board_id}/node/{draft}/edit",
        data={"reference": "MH1", "op": "add", "value": "x", "model": ""},
        headers={"HX-Request": "true"},
    )
    assert edited.status_code == 200
    assert "非实物" in edited.text


def test_library_delete_blocked_when_referenced(client):
    ensure_library(client)
    create_board(client, name="KEEP1", csv="位号,数值,型号\nR1,10k,\n")
    from tests.helpers import _library_ids
    page = client.get("/admin/library")
    type_id, version_id = _library_ids(page.text, "TestType", "V1")
    denied_v = client.post(f"/admin/library/versions/{version_id}/delete")
    assert denied_v.status_code == 400
    denied_t = client.post(f"/admin/library/types/{type_id}/delete")
    assert denied_t.status_code == 400


def test_dual_column_bom_table_and_natural_order(client):
    ensure_library(client)
    response = create_board(
        client, name="SORT1",
        csv="位号,数值,型号\nC10,1n,\nC2,2n,\nC1,3n,\n",
    )
    board_id = response.headers["location"].split("?")[0].rsplit("/", 1)[-1]
    from app.main import get_conn
    from app import models
    root = models.list_nodes(get_conn(), int(board_id))[0]["id"]
    html = client.get(f"/board/{board_id}/node/{root}").text
    assert ">数值<" in html and ">型号<" in html
    assert html.index("C1") < html.index("C2") < html.index("C10")
    assert "⬇ PCB" in html and "⬇ 原理图" in html


def test_column_swap_warning_on_change_preview(client):
    ensure_library(client)
    response = create_board(client, name="SWAP1", csv="位号,数值,型号\nR1,10k,\n")
    board_id = int(response.headers["location"].split("?")[0].rsplit("/", 1)[-1])
    from app.main import get_conn
    from app import models
    draft = models.workspace_node(get_conn(), board_id)["id"]
    preview = client.post(
        f"/board/{board_id}/node/{draft}/import/preview",
        files={"file": ("c.csv", "位号,数值,型号\nR1,10k,RC0603\n".encode(), "text/csv")},
    )
    assert preview.status_code == 200
    assert "填反" in preview.text
