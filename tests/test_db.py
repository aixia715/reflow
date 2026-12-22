from app.db import connect, init_db


def test_init_creates_all_tables():
    conn = connect(":memory:")
    init_db(conn)
    names = {r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}
    assert {"boards", "board_types", "board_type_versions", "initial_bom",
            "nodes", "node_changes", "edit_log"} <= names
    assert "bom_versions" not in names
    assert "boards_hierarchy" not in names


def test_nodes_has_description_column():
    conn = connect(":memory:")
    init_db(conn)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(nodes)")}
    assert "description" in cols
    assert "revision" in cols and "revised_by" in cols


def test_fresh_db_has_edit_log_actor_column():
    conn = connect(":memory:")
    init_db(conn)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(edit_log)")}
    assert "actor_user_id" in cols


def test_row_factory_allows_name_access():
    conn = connect(":memory:")
    init_db(conn)
    conn.execute("INSERT INTO board_types(name) VALUES('T')")
    type_id = conn.execute("SELECT id FROM board_types").fetchone()["id"]
    conn.execute(
        "INSERT INTO board_type_versions(board_type_id,version_name) VALUES(?, 'V1')",
        (type_id,),
    )
    version_id = conn.execute("SELECT id FROM board_type_versions").fetchone()["id"]
    conn.execute(
        "INSERT INTO boards(name,version_id,mode) VALUES('SN1', ?, 'value')",
        (version_id,),
    )
    row = conn.execute("SELECT name FROM boards").fetchone()
    assert row["name"] == "SN1"


def test_init_db_is_idempotent():
    conn = connect(":memory:")
    init_db(conn)
    init_db(conn)
    assert conn.execute("SELECT COUNT(*) AS n FROM board_types").fetchone()["n"] == 0
