"""旧的整组/版本重命名路由已移除。"""


def test_old_rename_routes_gone(client):
    assert client.post("/board-group/rename", data={"board_name": "B", "new_name": "C"}).status_code == 404
    assert client.post("/pcb-version/rename", data={"board_name": "B", "pcb_version": "v1", "new_name": "v2"}).status_code == 404
    assert client.post("/bom-version/rename", data={"board_name": "B", "pcb_version": "v1", "bom_version": "bomA", "new_name": "bomB"}).status_code == 404
