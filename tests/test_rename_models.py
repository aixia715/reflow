"""v1.0 单板名称全局唯一，重命名只改这一块板。"""

from app.db import connect, init_db
from app import models
from app.csv_import import CsvEntry


def _board(conn, name="SN1"):
    models.create_bom_version(conn, "T", "电性件", "V1", [CsvEntry("R1", "10k")])
    return models.create_board(conn, "T", "电性件", "V1", name)


def test_rename_board_uid(conn=None):
    c = connect(":memory:")
    init_db(c)
    bid = _board(c, "SN1")
    models.rename_board_uid(c, bid, "SN2")
    assert models.get_board(c, bid)["name"] == "SN2"


def test_rename_board_uid_conflict():
    c = connect(":memory:")
    init_db(c)
    _board(c, "SN1")
    bid = _board(c, "SN2")
    try:
        models.rename_board_uid(c, bid, "SN1")
        assert False
    except ValueError:
        pass
