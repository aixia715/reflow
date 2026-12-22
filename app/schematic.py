"""按状态生成原理图：读版本源 DSN，叠该节点折叠 BOM，写入节点副本。"""

from __future__ import annotations

import json
import os

from app import dsn, models, storage
from app.bom_engine import fold_bom


def version_dsn_abspath(version) -> str:
    if not version or not version["dsn_path"]:
        raise dsn.DsnError("该版本还没有原理图")
    return os.path.join(storage.upload_dir(), version["dsn_path"])


def node_dsn_relpath(board_id: int, node_id: int) -> str:
    return f"boards/{board_id}/nodes/{node_id}.dsn"


def node_dsn_abspath(board_id: int, node_id: int) -> str:
    return os.path.join(storage.upload_dir(), node_dsn_relpath(board_id, node_id))


def non_physical_set(version) -> set[str]:
    try:
        items = json.loads(version["non_physical_json"] or "[]")
    except json.JSONDecodeError:
        items = []
    return {str(x) for x in items}


def folded_bom(conn, node_id: int):
    initial, chain = models.get_chain(conn, node_id)
    return fold_bom(initial, chain)


def generate_node(conn, node_id: int, *, commit: bool = True) -> str:
    """为已提交节点生成原理图。失败抛 DsnError，调用方负责回滚事务。"""
    node = models.get_node(conn, node_id)
    if node is None:
        raise dsn.DsnError("节点不存在")
    board = models.get_board(conn, node["board_id"])
    version = models.get_version(conn, board["version_id"])
    source = version_dsn_abspath(version)
    dest_rel = node_dsn_relpath(board["id"], node_id)
    dest = os.path.join(storage.upload_dir(), dest_rel)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    bom = folded_bom(conn, node_id)
    dsn.generate_schematic(
        source, dest, bom,
        mode=board["mode"],
        non_physical=non_physical_set(version),
    )
    models.set_node_schematic(conn, node_id, dest_rel, commit=commit)
    return dest_rel


def generate_committed_nodes(conn, board_id: int, *, commit: bool = True) -> None:
    for node in models.list_nodes(conn, board_id):
        if node["is_committed"]:
            generate_node(conn, node["id"], commit=False)
    if commit:
        conn.commit()


def generate_all_for_version(conn, version_id: int, *, commit: bool = True) -> tuple[int, int]:
    """重生成该版本下所有单板的全部已提交节点。返回 (板数, 节点数)。"""
    boards = models.boards_for_version(conn, version_id)
    nodes = 0
    for board in boards:
        for node in models.list_nodes(conn, board["id"]):
            if node["is_committed"]:
                generate_node(conn, node["id"], commit=False)
                nodes += 1
    if commit:
        conn.commit()
    return len(boards), nodes


def validate_bom_against_schematic(conn, board_id: int, bom) -> None:
    board = models.get_board(conn, board_id)
    version = models.get_version(conn, board["version_id"])
    schematic = dsn.read_schematic(version_dsn_abspath(version))
    dsn.overlay_plan(
        schematic, bom, mode=board["mode"], non_physical=non_physical_set(version),
    )
