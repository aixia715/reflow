"""BOM 版本层已从 v1.0 移除。根节点改为可直接编辑。"""

from tests.helpers import create_board, ensure_library


def test_root_node_is_editable(client):
    ensure_library(client)
    response = create_board(client, name="ROOT1", csv="位号,数值,型号\nR1,10k,\n")
    board_id = int(response.headers["location"].split("?")[0].rsplit("/", 1)[-1])
    from app.main import get_conn
    from app import models
    root = models.list_nodes(get_conn(), board_id)[0]
    page = client.get(f"/board/{board_id}/node/{root['id']}")
    assert page.status_code == 200
    assert "修订" in page.text
    edited = client.post(
        f"/board/{board_id}/node/{root['id']}/edit",
        data={"reference": "R1", "op": "modify", "value": "22k", "model": ""},
    )
    assert edited.status_code == 200
    bom = models.get_chain(get_conn(), root["id"])
    from app.bom_engine import fold_bom
    assert fold_bom(*bom)["R1"].value == "22k"


def test_bom_version_page_is_gone(client):
    assert client.get("/bom-version/1").status_code == 404
