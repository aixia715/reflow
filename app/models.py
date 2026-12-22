from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import secrets
import sqlite3

from app.auth import hash_password, normalize_username, session_days
from app.bom import Part, part_from, part_of, validate_version_name
from app.csv_import import CsvEntry


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------- 板型库 ----------

def _compat_version_id(conn, board_name, pcb_version, bom_version) -> int:
    """旧测试用的三元组 → 板型 + 版本。版本名能解析成 Vn 就用它，否则用 V1。"""
    board_type = get_board_type_by_name(conn, board_name)
    if board_type is None:
        type_id = conn.execute(
            "INSERT INTO board_types(name) VALUES(?)", (board_name,)
        ).lastrowid
    else:
        type_id = board_type["id"]
    version_name = "V1"
    for raw in (pcb_version, bom_version):
        text = str(raw or "").strip()
        if len(text) >= 2 and text[0] in "vV" and text[1:].isdigit() and int(text[1:]) >= 1:
            version_name = "V" + str(int(text[1:]))
            break
    row = conn.execute(
        "SELECT id FROM board_type_versions WHERE board_type_id=? AND version_name=?",
        (type_id, version_name),
    ).fetchone()
    if row:
        if pcb_version:
            conn.execute(
                "UPDATE board_type_versions SET pcb_label=? WHERE id=?",
                (pcb_version, row["id"]),
            )
        return row["id"]
    return conn.execute(
        "INSERT INTO board_type_versions(board_type_id,version_name,pcb_label)"
        " VALUES(?,?,?)",
        (type_id, version_name, pcb_version or ""),
    ).lastrowid


def create_bom_version(conn, board_name, pcb_version, bom_version, entries,
                       *, owner_user_id=None) -> None:
    """兼容旧测试：记下该板型版本的待复制初始 BOM，真正落库在 create_board。"""
    del owner_user_id
    version_id = _compat_version_id(conn, board_name, pcb_version, bom_version)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS compat_initial ("
        " version_id INTEGER, reference TEXT, value TEXT, model TEXT,"
        " PRIMARY KEY(version_id, reference))"
    )
    conn.execute("DELETE FROM compat_initial WHERE version_id=?", (version_id,))
    rows = []
    for entry in entries:
        part = _entry_part(entry) if not isinstance(entry, CsvEntry) else entry.as_part()
        if isinstance(entry, CsvEntry) and not entry.model and entry.value:
            part = part_from(entry.value, "")
        ref = entry.reference if hasattr(entry, "reference") else entry[0]
        rows.append((version_id, ref, part.value, part.model))
    conn.executemany(
        "INSERT INTO compat_initial(version_id,reference,value,model) VALUES(?,?,?,?)",
        rows,
    )
    conn.commit()


def list_bom_versions(conn) -> list:
    del conn
    return []


def get_bom_version_row(conn, board_name, pcb_version, bom_version):
    del conn, board_name, pcb_version, bom_version
    return None


def get_bom_version(conn, version_id):
    del conn, version_id
    return None


def ensure_bom_version(conn, board_name, pcb_version, bom_version, owner_user_id):
    del conn, board_name, pcb_version, bom_version, owner_user_id
    return 0


def create_board_type(conn, name: str) -> int:
    name = (name or "").strip()
    if not name:
        raise ValueError("板型名称不能为空")
    try:
        cur = conn.execute("INSERT INTO board_types(name) VALUES(?)", (name,))
    except sqlite3.IntegrityError as exc:
        raise ValueError("板型名称已存在") from exc
    conn.commit()
    return cur.lastrowid


def list_board_types(conn) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM board_types ORDER BY name").fetchall()


def get_board_type(conn, type_id: int):
    return conn.execute("SELECT * FROM board_types WHERE id=?", (type_id,)).fetchone()


def get_board_type_by_name(conn, name: str):
    return conn.execute("SELECT * FROM board_types WHERE name=?", (name,)).fetchone()


def create_version(conn, board_type_id: int, version_name: str, pcb_label: str = "") -> int:
    err = validate_version_name(version_name)
    if err:
        raise ValueError(err)
    if get_board_type(conn, board_type_id) is None:
        raise ValueError("板型不存在")
    try:
        cur = conn.execute(
            "INSERT INTO board_type_versions(board_type_id,version_name,pcb_label)"
            " VALUES(?,?,?)",
            (board_type_id, version_name.strip(), (pcb_label or "").strip()),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError("该板型下已有这个版本") from exc
    conn.commit()
    return cur.lastrowid


def get_version(conn, version_id: int):
    return conn.execute(
        """SELECT v.*, t.name AS board_type_name
           FROM board_type_versions v
           JOIN board_types t ON t.id = v.board_type_id
           WHERE v.id=?""",
        (version_id,),
    ).fetchone()


def list_versions(conn, board_type_id: int | None = None) -> list[sqlite3.Row]:
    sql = """SELECT v.*, t.name AS board_type_name,
                    (SELECT COUNT(*) FROM boards b WHERE b.version_id=v.id) AS board_count
             FROM board_type_versions v
             JOIN board_types t ON t.id = v.board_type_id"""
    args: list = []
    if board_type_id is not None:
        sql += " WHERE v.board_type_id=?"
        args.append(board_type_id)
    sql += " ORDER BY t.name, CAST(SUBSTR(v.version_name, 2) AS INTEGER)"
    return conn.execute(sql, args).fetchall()


def update_version_files(conn, version_id: int, *, dsn_path=None, brd_path=None,
                         pcb_label=None, non_physical=None, commit: bool = True) -> None:
    row = get_version(conn, version_id)
    if row is None:
        raise ValueError("版本不存在")
    conn.execute(
        """UPDATE board_type_versions
              SET dsn_path=COALESCE(?, dsn_path),
                  brd_path=COALESCE(?, brd_path),
                  pcb_label=COALESCE(?, pcb_label),
                  non_physical_json=COALESCE(?, non_physical_json)
            WHERE id=?""",
        (
            dsn_path, brd_path, pcb_label,
            None if non_physical is None else json.dumps(list(non_physical), ensure_ascii=False),
            version_id,
        ),
    )
    if commit:
        conn.commit()


def boards_for_version(conn, version_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM boards WHERE version_id=? ORDER BY name", (version_id,)
    ).fetchall()


def version_board_count(conn, version_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) AS n FROM boards WHERE version_id=?", (version_id,)
    ).fetchone()["n"]


def type_board_count(conn, type_id: int) -> int:
    return conn.execute(
        """SELECT COUNT(*) AS n FROM boards b
           JOIN board_type_versions v ON v.id=b.version_id
           WHERE v.board_type_id=?""",
        (type_id,),
    ).fetchone()["n"]


def delete_version(conn, version_id: int) -> None:
    if version_board_count(conn, version_id):
        raise ValueError("仍有单板引用该版本，不能删除")
    conn.execute("DELETE FROM board_type_versions WHERE id=?", (version_id,))
    conn.commit()


def delete_board_type(conn, type_id: int) -> None:
    if type_board_count(conn, type_id):
        raise ValueError("仍有单板引用该板型，不能删除")
    conn.execute("DELETE FROM board_type_versions WHERE board_type_id=?", (type_id,))
    conn.execute("DELETE FROM board_types WHERE id=?", (type_id,))
    conn.commit()


def get_setting(conn, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return default if row is None else row["value"]


def set_setting(conn, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings(key,value) VALUES(?,?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
    conn.commit()


def non_physical_prefixes(conn) -> list[str]:
    raw = get_setting(conn, "non_physical_prefixes", "[]")
    try:
        items = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return [str(x) for x in items if str(x).strip()]


# ---------- 初始 BOM ----------

def _entry_part(entry) -> Part:
    if isinstance(entry, CsvEntry):
        return entry.as_part()
    if isinstance(entry, Part):
        return entry
    if isinstance(entry, dict):
        return part_from(entry.get("value"), entry.get("model"))
    raise TypeError("无法识别的 BOM 条目")


def write_initial_bom(conn, board_id: int, entries, *, commit: bool = True) -> None:
    conn.execute("DELETE FROM initial_bom WHERE board_id=?", (board_id,))
    rows = []
    for entry in entries:
        if isinstance(entry, CsvEntry):
            rows.append((board_id, entry.reference, entry.value, entry.model))
        elif isinstance(entry, tuple) and len(entry) == 2:
            part = part_of(entry[1])
            rows.append((board_id, entry[0], part.value, part.model))
        else:
            part = _entry_part(entry)
            ref = entry.reference if hasattr(entry, "reference") else entry["reference"]
            rows.append((board_id, ref, part.value, part.model))
    conn.executemany(
        "INSERT INTO initial_bom(board_id,reference,value,model) VALUES(?,?,?,?)",
        rows,
    )
    if commit:
        conn.commit()


def get_initial_bom(conn, board_id, *unused) -> dict[str, Part]:
    """按单板读取初始 BOM。旧的三元组签名已废弃；若传入旧参数则返回空。"""
    if unused:
        # 旧签名：按板型/版本找第一块板
        boards = conn.execute(
            """SELECT b.id FROM boards b
               JOIN board_type_versions v ON v.id=b.version_id
               JOIN board_types t ON t.id=v.board_type_id
               WHERE t.name=? ORDER BY b.id LIMIT 1""",
            (board_id,),
        ).fetchall()
        if not boards:
            try:
                rows = conn.execute(
                    "SELECT reference, value, model FROM compat_initial"
                ).fetchall()
                return {r["reference"]: Part(r["value"] or "", r["model"] or "") for r in rows}
            except sqlite3.OperationalError:
                return {}
        board_id = boards[0]["id"]
    rows = conn.execute(
        "SELECT reference, value, model FROM initial_bom WHERE board_id=?",
        (board_id,),
    )
    return {r["reference"]: Part(r["value"] or "", r["model"] or "") for r in rows}


def update_initial_bom(conn, board_id, reference, part, *, commit: bool = True) -> None:
    """修正根节点初始 BOM 的某位号（part=None 表示删除该位号）。"""
    if part is None:
        conn.execute(
            "DELETE FROM initial_bom WHERE board_id=? AND reference=?",
            (board_id, reference),
        )
    else:
        parsed = part_of(part)
        conn.execute(
            "INSERT INTO initial_bom(board_id,reference,value,model) VALUES(?,?,?,?)"
            " ON CONFLICT(board_id,reference) DO UPDATE SET value=excluded.value, model=excluded.model",
            (board_id, reference, parsed.value, parsed.model),
        )
    if commit:
        conn.commit()


class BomVersionError(Exception):
    """兼容旧名：版本页已删除，保留以免残留引用直接崩掉。"""


class BomRevisionError(Exception):
    def __init__(self, username: str):
        self.username = username
        super().__init__(f"已被 {username} 修改，请刷新")


class NodeRevisionError(Exception):
    """nodes.revision 与提交时带上的值不一致。不写库。"""

    def __init__(self, username: str):
        self.username = username
        super().__init__(f"已被 {username} 修改，请刷新")


class WriteAborted(Exception):
    """事务里发现还不能写（例如下游冲突还没选）。调用方负责提示，库保持原样。"""


def _actor_label(conn, user_id) -> str:
    """revised_by 为空、或用户行已经不在时，用「其他人」。"""
    if not user_id:
        return "其他人"
    row = conn.execute(
        "SELECT username FROM users WHERE id=?", (user_id,)
    ).fetchone()
    if row is None or not row["username"]:
        return "其他人"
    return row["username"]


def normalized_bom_part(reference: str, op: str, value: str | None, model: str | None = None):
    """落库前归一数值列。返回 (Part 或 None, fix 文案)。"""
    if op == "remove":
        return None, ""
    from app.component_lint import lint_part
    fixed, issues = lint_part(reference, value or "")
    fix = next((issue.message for issue in issues if issue.level == "fix"), "")
    return part_from(fixed, model), fix


def _root_node(conn, board_id):
    return conn.execute(
        "SELECT * FROM nodes WHERE board_id=? AND parent_id IS NULL", (board_id,)
    ).fetchone()


def latest_initial_correction(conn, root_node_id):
    return None


# ---------- 单板 & 节点 ----------

_BOARD_SELECT = """
SELECT b.id, b.name, b.version_id, b.mode, b.notes,
       t.id AS board_type_id, t.name AS board_type_name,
       v.version_name, v.pcb_label, v.dsn_path, v.brd_path, v.non_physical_json,
       t.name AS board_name, v.pcb_label AS pcb_version,
       v.version_name AS bom_version, b.name AS board_uid
  FROM boards b
  JOIN board_type_versions v ON v.id = b.version_id
  JOIN board_types t ON t.id = v.board_type_id
"""


def create_board(
    conn, name, version_id, mode="value", board_uid=None, *,
    owner_user_id: int | None = None, notes: str = "",
    board_name=None, pcb_version=None, bom_version=None,
) -> int:
    """新建单板：建板行 + 根节点（已提交）+ 空工作区草稿。返回 board_id。

    旧测试若仍传 board_name/pcb/bom/uid，把 uid 或 name 当作单板名称。
    """
    del board_name, pcb_version, bom_version
    # 旧签名 create_board(conn, board_name, pcb, bom, uid)
    if board_uid is not None:
        version_id = _compat_version_id(conn, name, version_id, mode)
        name = board_uid
        mode = "value"
    board_name_value = (name or board_uid or "").strip()
    if not board_name_value:
        raise ValueError("单板名称不能为空")
    if mode not in ("value", "model"):
        raise ValueError("模式只能是数值模式或型号模式")
    if get_version(conn, int(version_id)) is None:
        raise ValueError("版本不存在")
    version_id = int(version_id)
    try:
        cur = conn.execute(
            "INSERT INTO boards(name,version_id,mode,notes) VALUES(?,?,?,?)",
            (board_name_value, version_id, mode, notes or ""),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError(f"单板名称 “{board_name_value}” 已存在") from exc
    board_id = cur.lastrowid
    now = _now()
    root = conn.execute(
        "INSERT INTO nodes(board_id,parent_id,message,created_at,is_committed,committed_at)"
        " VALUES(?,?,?,?,1,?)",
        (board_id, None, "初始 BOM", now, now),
    ).lastrowid
    conn.execute(
        "INSERT INTO nodes(board_id,parent_id,message,created_at,is_committed,committed_at)"
        " VALUES(?,?,?,?,0,NULL)",
        (board_id, root, "", now),
    )
    if owner_user_id is not None:
        conn.execute(
            "INSERT INTO board_members(board_id,user_id,role,created_at) VALUES(?,?,?,?)",
            (board_id, owner_user_id, "owner", now),
        )
    pending = []
    try:
        pending = conn.execute(
            "SELECT reference, value, model FROM compat_initial WHERE version_id=?",
            (version_id,),
        ).fetchall()
    except sqlite3.OperationalError:
        pending = []
    if pending:
        conn.executemany(
            "INSERT INTO initial_bom(board_id,reference,value,model) VALUES(?,?,?,?)",
            [(board_id, r["reference"], r["value"], r["model"]) for r in pending],
        )
    conn.commit()
    return board_id


def get_board(conn, board_id) -> sqlite3.Row | None:
    return conn.execute(
        _BOARD_SELECT + " WHERE b.id=?", (board_id,)
    ).fetchone()


def board_name_taken(conn, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM boards WHERE name=? LIMIT 1", ((name or "").strip(),)
    ).fetchone() is not None


def set_board_mode(conn, board_id: int, mode: str, *, commit: bool = True) -> None:
    if mode not in ("value", "model"):
        raise ValueError("模式只能是数值模式或型号模式")
    conn.execute("UPDATE boards SET mode=? WHERE id=?", (mode, board_id))
    if commit:
        conn.commit()


def set_board_notes(conn, board_id: int, notes: str, *, commit: bool = True) -> None:
    conn.execute("UPDATE boards SET notes=? WHERE id=?", (notes or "", board_id))
    if commit:
        conn.commit()


def set_node_schematic(conn, node_id: int, storage_path: str, *, commit: bool = True) -> None:
    conn.execute(
        "INSERT INTO node_schematics(node_id,storage_path) VALUES(?,?)"
        " ON CONFLICT(node_id) DO UPDATE SET storage_path=excluded.storage_path",
        (node_id, storage_path),
    )
    if commit:
        conn.commit()


def get_node_schematic(conn, node_id: int):
    return conn.execute(
        "SELECT * FROM node_schematics WHERE node_id=?", (node_id,)
    ).fetchone()


def list_nodes(conn, board_id) -> list[sqlite3.Row]:
    """按 id 升序返回该单板所有节点（线性链，含工作区草稿）。"""
    return conn.execute(
        "SELECT * FROM nodes WHERE board_id=? ORDER BY id", (board_id,)
    ).fetchall()


def get_node(conn, node_id) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM nodes WHERE id=?", (node_id,)).fetchone()


def bump_revision(conn, node_id, expected, user_id) -> bool:
    """版本号对得上才加一。返回是否更新到一行。不提交，由调用方放进同一个事务。"""
    cur = conn.execute(
        """UPDATE nodes
              SET revision = revision + 1, revised_by = ?
            WHERE id = ? AND revision = ?""",
        (user_id, node_id, int(expected)),
    )
    return cur.rowcount == 1


def guarded_write(conn, user_id, locks, fn) -> None:
    """先按 locks 里的 (node_id, expected_revision) 条件加版本号，再执行 fn。

    fn 里的写必须 commit=False。全部 bump 成功才 commit；有一个对不上，
    或 fn 抛 WriteAborted，就 rollback，changeset 保持调用前的样子。
    同一个节点出现多次时只锁第一次。
    """
    unique: list[tuple[int, int]] = []
    seen: set[int] = set()
    for node_id, expected in locks:
        node_id = int(node_id)
        if node_id in seen:
            continue
        seen.add(node_id)
        unique.append((node_id, int(expected)))
    try:
        for node_id, expected in unique:
            if not bump_revision(conn, node_id, expected, user_id):
                fresh = get_node(conn, node_id)
                who = fresh["revised_by"] if fresh is not None else None
                raise NodeRevisionError(_actor_label(conn, who))
        fn()
        conn.commit()
    except (NodeRevisionError, WriteAborted):
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        raise


def all_committed_nodes(conn) -> list[sqlite3.Row]:
    """全库已提交节点的 (id, board_id)，供哈希解析枚举。"""
    return conn.execute(
        "SELECT id, board_id FROM nodes WHERE is_committed=1"
    ).fetchall()


# ---------- changeset ----------

def set_change(conn, node_id, reference, op, part, *, commit: bool = True) -> None:
    """新增或覆盖某节点对某位号的显式操作（UNIQUE(node_id,reference) upsert）。

    commit=False 时留给外层事务，和乐观锁的版本号加一一起提交。
    """
    parsed = None if part is None or op == "remove" else part_of(part)
    value = None if parsed is None else parsed.value
    model = None if parsed is None else parsed.model
    conn.execute(
        "INSERT INTO node_changes(node_id,reference,op,value,model) VALUES(?,?,?,?,?)"
        " ON CONFLICT(node_id,reference) DO UPDATE SET op=excluded.op,"
        " value=excluded.value, model=excluded.model",
        (node_id, reference, op, value, model),
    )
    if commit:
        conn.commit()


def delete_change(conn, node_id, reference, *, commit: bool = True) -> None:
    conn.execute(
        "DELETE FROM node_changes WHERE node_id=? AND reference=?", (node_id, reference)
    )
    if commit:
        conn.commit()


def clear_changes(conn, node_id, *, commit: bool = True) -> int:
    """清空某节点的整个 changeset，返回删掉的条数（一键撤销草稿全部修改用）。"""
    cur = conn.execute("DELETE FROM node_changes WHERE node_id=?", (node_id,))
    if commit:
        conn.commit()
    return cur.rowcount


def delete_node(conn, node_id, *, commit: bool = True) -> list[str]:
    """物理删除一个节点：把它的子节点重接到它的父节点，再删其 changeset、附件、节点行本身。
    线性链中至多一个子节点；草稿也按子节点重接（4-A）。

    被删节点自身的历史审计日志**重挂到父节点而非删除**（append-only）：受
    `edit_log.node_id NOT NULL` + 外键所限不能悬挂，重挂到父节点后与同样挂在父节点的
    `delete_node` 事件相邻，仍可追溯。审计的「删除事件 / 传播日志」由 propagation 层负责，
    这里只做结构删除。根节点不可删（无父节点），调用前应已校验，这里再 fail-fast。

    返回被删节点附件的 storage_path 列表（供调用方删除磁盘文件）。"""
    node = get_node(conn, node_id)
    assert node["parent_id"] is not None, "不能删除根节点（无父节点）"
    parent_id = node["parent_id"]
    paths = [r["storage_path"] for r in conn.execute(
        "SELECT storage_path FROM node_attachments WHERE node_id=?", (node_id,)
    ).fetchall()]
    conn.execute(
        "UPDATE nodes SET parent_id=? WHERE parent_id=?", (parent_id, node_id)
    )
    conn.execute("DELETE FROM node_changes WHERE node_id=?", (node_id,))
    conn.execute("DELETE FROM node_attachments WHERE node_id=?", (node_id,))
    conn.execute("DELETE FROM node_schematics WHERE node_id=?", (node_id,))
    conn.execute("UPDATE edit_log SET node_id=? WHERE node_id=?", (parent_id, node_id))
    conn.execute("DELETE FROM nodes WHERE id=?", (node_id,))
    if commit:
        conn.commit()
    return paths


def get_changeset(conn, node_id) -> list[dict]:
    rows = conn.execute(
        "SELECT reference, op, value, model FROM node_changes WHERE node_id=? ORDER BY id",
        (node_id,),
    )
    return [{
        "reference": r["reference"], "op": r["op"],
        "value": r["value"] or "", "model": r["model"] or "",
        "part": None if r["op"] == "remove" else Part(r["value"] or "", r["model"] or "").label(),
    } for r in rows]


def node_summaries(conn, board_id) -> dict[int, list[dict]]:
    """每个节点的 changeset 摘要 {node_id: [{'reference','op'}, ...]}（节点内按写入顺序）。"""
    rows = conn.execute(
        "SELECT n.id AS node_id, c.reference, c.op FROM nodes n"
        " LEFT JOIN node_changes c ON c.node_id = n.id"
        " WHERE n.board_id = ? ORDER BY n.id, c.id",
        (board_id,),
    ).fetchall()
    out: dict[int, list[dict]] = {}
    for r in rows:
        out.setdefault(r["node_id"], [])
        if r["reference"] is not None:
            out[r["node_id"]].append({"reference": r["reference"], "op": r["op"]})
    return out


def get_change(conn, node_id, reference) -> dict | None:
    r = conn.execute(
        "SELECT reference, op, value, model FROM node_changes WHERE node_id=? AND reference=?",
        (node_id, reference),
    ).fetchone()
    if r is None:
        return None
    return {
        "reference": r["reference"], "op": r["op"],
        "value": r["value"] or "", "model": r["model"] or "",
        "part": None if r["op"] == "remove" else Part(r["value"] or "", r["model"] or "").label(),
    }


def list_sibling_boards(conn, board_id) -> list[sqlite3.Row]:
    """同板型 + 版本下的全部单板（含自身），供跨板对比。"""
    board = get_board(conn, board_id)
    if board is None:
        return []
    return conn.execute(
        _BOARD_SELECT + " WHERE b.version_id=? ORDER BY b.name",
        (board["version_id"],),
    ).fetchall()


def board_chain_nodes(conn, board_id) -> list[sqlite3.Row]:
    """按链序（根 → 工作区草稿）返回该单板全部节点。"""
    return _ancestry(conn, workspace_node(conn, board_id)["id"])


def latest_committed_node_id(conn, board_id) -> int:
    """链末最新已提交节点 id（= 工作区草稿的父节点；无提交时为根节点）。"""
    return workspace_node(conn, board_id)["parent_id"]


def board_uid_exists(conn, board_name, pcb_version, bom_version, board_uid) -> bool:
    """单板名称全局唯一。旧参数保留以免调用点立刻炸掉。"""
    del board_name, pcb_version, bom_version
    return board_name_taken(conn, board_uid)


def delete_board(conn, board_id) -> list[str]:
    """删除单板及其节点、changeset、审计日志、硬更改（级联）。返回被删图片 filename。"""
    node_ids = [r["id"] for r in conn.execute(
        "SELECT id FROM nodes WHERE board_id=?", (board_id,)
    ).fetchall()]
    if node_ids:
        ph = ",".join("?" * len(node_ids))
        conn.execute(f"DELETE FROM edit_log WHERE node_id IN ({ph})", node_ids)
        conn.execute(f"DELETE FROM node_changes WHERE node_id IN ({ph})", node_ids)
        conn.execute(f"DELETE FROM node_attachments WHERE node_id IN ({ph})", node_ids)
        conn.execute("DELETE FROM node_schematics WHERE node_id IN ({ph})".format(ph=ph), node_ids)
        conn.execute("DELETE FROM nodes WHERE board_id=?", (board_id,))
    hc_ids = [r["id"] for r in conn.execute(
        "SELECT id FROM hard_changes WHERE board_id=?", (board_id,)
    ).fetchall()]
    filenames: list[str] = []
    if hc_ids:
        ph = ",".join("?" * len(hc_ids))
        filenames = [r["filename"] for r in conn.execute(
            f"SELECT filename FROM hard_change_images WHERE hard_change_id IN ({ph})",
            hc_ids,
        ).fetchall()]
        conn.execute(f"DELETE FROM hard_change_images WHERE hard_change_id IN ({ph})", hc_ids)
        conn.execute("DELETE FROM hard_changes WHERE board_id=?", (board_id,))
    conn.execute("DELETE FROM initial_bom WHERE board_id=?", (board_id,))
    conn.execute("DELETE FROM boards WHERE id=?", (board_id,))
    conn.commit()
    return filenames


def rename_board_uid(conn, board_id, new) -> None:
    """重命名单板名称。全局重名抛 ValueError。"""
    row = get_board(conn, board_id)
    if row is None:
        raise ValueError("单板不存在")
    new = (new or "").strip()
    if new == row["name"]:
        return
    if board_name_taken(conn, new):
        raise ValueError(f"单板名称「{new}」已存在")
    conn.execute("UPDATE boards SET name=? WHERE id=?", (new, board_id))
    conn.commit()


def commit_workspace(conn, board_id, message, description="", *, commit: bool = True) -> int:
    """把工作区草稿翻成正式节点，新开空草稿，返回被提交节点 id。
    message=标题/提交说明，description=长文本说明，二者同时落到被提交节点行。"""
    draft = conn.execute(
        "SELECT * FROM nodes WHERE board_id=? AND is_committed=0 ORDER BY id DESC LIMIT 1",
        (board_id,),
    ).fetchone()
    now = _now()
    conn.execute(
        "UPDATE nodes SET is_committed=1, committed_at=?, message=?, description=? WHERE id=?",
        (now, message, description, draft["id"]),
    )
    conn.execute(
        "INSERT INTO nodes(board_id,parent_id,message,created_at,is_committed,committed_at)"
        " VALUES(?,?,?,?,0,NULL)",
        (board_id, draft["id"], "", now),
    )
    if commit:
        conn.commit()
    return draft["id"]


def insert_node_after(conn, parent_id, committed_at, message="", description="",
                       *, commit: bool = True) -> int:
    """在 parent_id 之后插入一个已提交节点，把 parent 原来的直接子节点改挂到新节点。

    用于「在此节点后插入变更节点」：新节点 committed_at 由调用方给定（须落在
    上一节点之后、下一节点之前，校验见 validation.validate_insert_time）。返回新节点 id。
    """
    parent = get_node(conn, parent_id)
    old_child = conn.execute(
        "SELECT id FROM nodes WHERE parent_id=?", (parent_id,)
    ).fetchone()
    new_id = conn.execute(
        "INSERT INTO nodes(board_id,parent_id,message,description,created_at,is_committed,committed_at)"
        " VALUES(?,?,?,?,?,1,?)",
        (parent["board_id"], parent_id, message, description, _now(), committed_at),
    ).lastrowid
    if old_child is not None:
        conn.execute(
            "UPDATE nodes SET parent_id=? WHERE id=?", (new_id, old_child["id"])
        )
    if commit:
        conn.commit()
    return new_id


def update_node_info(conn, node_id, message, description, *, commit: bool = True) -> None:
    """更新节点的标题（提交说明）与长文本说明。不改 BOM 内容，不记审计日志。"""
    conn.execute(
        "UPDATE nodes SET message=?, description=? WHERE id=?",
        (message, description, node_id),
    )
    if commit:
        conn.commit()


def workspace_node(conn, board_id) -> sqlite3.Row:
    return conn.execute(
        "SELECT * FROM nodes WHERE board_id=? AND is_committed=0 ORDER BY id DESC LIMIT 1",
        (board_id,),
    ).fetchone()


def list_board_log(conn, board_id, reference=None, node_id=None) -> list[sqlite3.Row]:
    """单板全链审计日志（带节点说明和操作人登录名），可按位号模糊/节点过滤，最新在前。

    停用账号仍联得到 username：用户只停用不删除。actor_user_id 为空时 actor_username 为 NULL。
    """
    sql = ("SELECT l.*, n.message AS node_message, n.is_committed AS node_committed,"
           " u.username AS actor_username"
           " FROM edit_log l JOIN nodes n ON n.id = l.node_id"
           " LEFT JOIN users u ON u.id = l.actor_user_id"
           " WHERE n.board_id = ?")
    args: list = [board_id]
    if reference:
        sql += " AND l.reference LIKE ?"
        args.append(f"%{reference}%")
    if node_id:
        sql += " AND l.node_id = ?"
        args.append(node_id)
    sql += " ORDER BY l.id DESC"
    return conn.execute(sql, args).fetchall()


def _ancestry(conn, node_id) -> list[sqlite3.Row]:
    """从根到 node_id（含）的节点行列表。"""
    chain: list[sqlite3.Row] = []
    cur = get_node(conn, node_id)
    while cur is not None:
        chain.append(cur)
        cur = get_node(conn, cur["parent_id"]) if cur["parent_id"] else None
    chain.reverse()
    return chain


def get_chain(conn, node_id) -> tuple[dict[str, str], list[list[dict]]]:
    """返回 (该单板初始 BOM, 从根到 node_id 每节点的 changeset 列表)。"""
    ancestry = _ancestry(conn, node_id)
    board = get_board(conn, ancestry[0]["board_id"])
    initial = get_initial_bom(conn, board["id"])
    chain = [get_changeset(conn, n["id"]) for n in ancestry]
    return initial, chain


# ---------- 硬更改 ----------

def create_hard_change(conn, board_id, title, description, occurred_at, images) -> int:
    """新建硬更改 + 附图。images: [(存盘名, 原始名), ...]，按序写 sort_order。返回 id。"""
    now = _now()
    hc_id = conn.execute(
        "INSERT INTO hard_changes(board_id,title,description,occurred_at,created_at)"
        " VALUES(?,?,?,?,?)",
        (board_id, title, description, occurred_at, now),
    ).lastrowid
    for i, (fn, orig) in enumerate(images):
        conn.execute(
            "INSERT INTO hard_change_images"
            "(hard_change_id,filename,original_name,sort_order,created_at)"
            " VALUES(?,?,?,?,?)",
            (hc_id, fn, orig, i, now),
        )
    conn.commit()
    return hc_id


def get_hard_change(conn, hc_id) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM hard_changes WHERE id=?", (hc_id,)).fetchone()


def list_hard_changes(conn, board_id) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM hard_changes WHERE board_id=? ORDER BY occurred_at, id",
        (board_id,),
    ).fetchall()


def all_hard_changes(conn) -> list[sqlite3.Row]:
    """全库硬更改的 (id, board_id)，供哈希解析枚举。"""
    return conn.execute("SELECT id, board_id FROM hard_changes").fetchall()


def list_hard_change_images(conn, hc_id) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM hard_change_images WHERE hard_change_id=? ORDER BY sort_order, id",
        (hc_id,),
    ).fetchall()


def update_hard_change(conn, hc_id, title, description, occurred_at) -> None:
    conn.execute(
        "UPDATE hard_changes SET title=?, description=?, occurred_at=? WHERE id=?",
        (title, description, occurred_at, hc_id),
    )
    conn.commit()


def add_hard_change_images(conn, hc_id, images) -> None:
    """追加附图，sort_order 接续现有最大值。images: [(存盘名, 原始名), ...]。"""
    now = _now()
    start = conn.execute(
        "SELECT COALESCE(MAX(sort_order)+1, 0) AS n FROM hard_change_images"
        " WHERE hard_change_id=?",
        (hc_id,),
    ).fetchone()["n"]
    for i, (fn, orig) in enumerate(images):
        conn.execute(
            "INSERT INTO hard_change_images"
            "(hard_change_id,filename,original_name,sort_order,created_at)"
            " VALUES(?,?,?,?,?)",
            (hc_id, fn, orig, start + i, now),
        )
    conn.commit()


def delete_hard_change_images(conn, image_ids) -> list[str]:
    """按图片 id 删除行，返回被删的 filename 列表（供删盘）。"""
    if not image_ids:
        return []
    ph = ",".join("?" * len(image_ids))
    rows = conn.execute(
        f"SELECT filename FROM hard_change_images WHERE id IN ({ph})", image_ids
    ).fetchall()
    conn.execute(f"DELETE FROM hard_change_images WHERE id IN ({ph})", image_ids)
    conn.commit()
    return [r["filename"] for r in rows]


def delete_hard_change(conn, hc_id) -> list[str]:
    """删除硬更改及其附图行，返回被删的 filename 列表（供删盘）。"""
    rows = conn.execute(
        "SELECT filename FROM hard_change_images WHERE hard_change_id=?", (hc_id,)
    ).fetchall()
    conn.execute("DELETE FROM hard_change_images WHERE hard_change_id=?", (hc_id,))
    conn.execute("DELETE FROM hard_changes WHERE id=?", (hc_id,))
    conn.commit()
    return [r["filename"] for r in rows]


# ---------- 节点附件 ----------

def add_node_attachment(conn, node_id, filename, storage_path, *, commit: bool = True) -> int:
    """记录一个附件元数据（不写文件，文件由 storage 层负责）。返回新行 id。"""
    cur = conn.execute(
        "INSERT INTO node_attachments(node_id,filename,storage_path,created_at)"
        " VALUES(?,?,?,?)",
        (node_id, filename, storage_path, _now()),
    )
    if commit:
        conn.commit()
    return cur.lastrowid


def list_node_attachments(conn, node_id) -> list[sqlite3.Row]:
    """按上传顺序返回某节点的附件元数据。"""
    return conn.execute(
        "SELECT * FROM node_attachments WHERE node_id=? ORDER BY id", (node_id,)
    ).fetchall()


def get_node_attachment(conn, attachment_id) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM node_attachments WHERE id=?", (attachment_id,)
    ).fetchone()


def delete_node_attachment(conn, attachment_id, *, commit: bool = True) -> str | None:
    """删除一个附件行，返回其 storage_path（供刷盘）；不存在返回 None。"""
    row = get_node_attachment(conn, attachment_id)
    if row is None:
        return None
    conn.execute("DELETE FROM node_attachments WHERE id=?", (attachment_id,))
    if commit:
        conn.commit()
    return row["storage_path"]


def board_attachment_paths(conn, board_id) -> list[str]:
    """单板下所有节点附件的 storage_path（供删单板时刷盘）。"""
    return [r["storage_path"] for r in conn.execute(
        "SELECT a.storage_path FROM node_attachments a"
        " JOIN nodes n ON n.id = a.node_id"
        " WHERE n.board_id=? ORDER BY a.id",
        (board_id,)
    ).fetchall()]


def node_ids_with_attachments(conn, board_id) -> set[int]:
    """该单板下含有附件的节点 id 集合（供状态图卡片标记回形针，避免逐节点查询）。"""
    return {r["node_id"] for r in conn.execute(
        "SELECT DISTINCT a.node_id FROM node_attachments a"
        " JOIN nodes n ON n.id = a.node_id"
        " WHERE n.board_id=?",
        (board_id,)
    ).fetchall()}


def board_attachment_paths_by_name(conn, board_name) -> list[str]:
    """板型名称下所有节点附件的 storage_path。旧「单板名称」在 v1.0 对应板型。"""
    return [r["storage_path"] for r in conn.execute(
        "SELECT a.storage_path FROM node_attachments a"
        " JOIN nodes n ON n.id = a.node_id"
        " JOIN boards b ON b.id = n.board_id"
        " JOIN board_type_versions v ON v.id = b.version_id"
        " JOIN board_types t ON t.id = v.board_type_id"
        " WHERE t.name=? OR b.name=? ORDER BY a.id",
        (board_name, board_name)
    ).fetchall()]


# ---------- 账号、会话、无主单板 ----------

# sqlite3.Connection 不能挂属性，也不能做弱引用。用 id 记「这次查找有没有顺延」，
# 中间件马上读走。查找一开始会覆盖，避免连接对象被回收后 id 复用到旧标记。
_session_slid: dict[int, bool] = {}


def session_was_slid(conn) -> bool:
    return _session_slid.pop(id(conn), False)

def create_user(conn, username: str, password: str, is_admin: bool) -> int:
    """创建用户。库为空时只允许系统管理员，避免出现没人能进管理、旧板也没人领。

    第一个用户创建成功后立刻认领当时还没有 owner 的单板。
    """
    name = normalize_username(username)
    if len(password) < 8:
        raise ValueError("密码至少 8 位")
    count = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
    if count == 0 and not is_admin:
        raise ValueError("第一个账号必须是系统管理员")
    cur = conn.execute(
        "INSERT INTO users(username,password_hash,is_admin,created_at) VALUES(?,?,?,?)",
        (name, hash_password(password), 1 if is_admin else 0, _now()),
    )
    user_id = cur.lastrowid
    if count == 0:
        assign_boards_without_owner(conn, user_id)
    conn.commit()
    return user_id


def get_user_by_username(conn, username: str) -> sqlite3.Row | None:
    """按规范化后的登录名查找。格式不合法时返回 None，而不是抛给登录页。"""
    try:
        name = normalize_username(username)
    except ValueError:
        return None
    return conn.execute(
        "SELECT * FROM users WHERE username=?", (name,)
    ).fetchone()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(conn, user_id: int, days: int = 14) -> str:
    """签发会话。返回 cookie 原文，库里只存 sha256。"""
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires = (now + timedelta(days=days)).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO sessions(user_id,token_hash,created_at,expires_at) VALUES(?,?,?,?)",
        (user_id, _token_hash(token), _now(), expires),
    )
    conn.commit()
    return token


def user_by_session_token(conn, token: str) -> sqlite3.Row | None:
    """用 cookie 原文换用户。过期、已停用、找不到都返回 None。

    距 expires_at 不足一半窗口时顺延。比较用与 `_now()` 相同的 UTC 字符串，
    秒精度、固定偏移，字符串序即时间序。    顺延与否用 session_was_slid(conn) 读，中间件据此决定要不要重写 cookie。
    """
    _session_slid[id(conn)] = False
    if not token:
        return None
    row = conn.execute(
        "SELECT u.id, u.username, u.password_hash, u.is_admin, u.disabled_at, u.created_at,"
        " s.id AS session_id, s.expires_at"
        " FROM sessions s JOIN users u ON u.id = s.user_id"
        " WHERE s.token_hash=?",
        (_token_hash(token),),
    ).fetchone()
    if row is None or row["expires_at"] <= _now() or row["disabled_at"]:
        return None
    now = datetime.now(timezone.utc)
    expires = datetime.fromisoformat(row["expires_at"])
    window = timedelta(days=session_days())
    if expires - now < window / 2:
        new_exp = (now + window).isoformat(timespec="seconds")
        conn.execute(
            "UPDATE sessions SET expires_at=? WHERE id=?",
            (new_exp, row["session_id"]),
        )
        conn.commit()
        _session_slid[id(conn)] = True
    return row


def delete_session(conn, token: str) -> None:
    conn.execute("DELETE FROM sessions WHERE token_hash=?", (_token_hash(token),))
    conn.commit()


def delete_sessions_for_user(conn, user_id: int) -> None:
    conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    conn.commit()


def update_password(conn, user_id: int, password: str, *, keep_token: str | None = None) -> None:
    """更新密码哈希。keep_token 保留这一次请求的会话，其余删掉；不传则全部作废。"""
    if len(password) < 8:
        raise ValueError("密码至少 8 位")
    conn.execute(
        "UPDATE users SET password_hash=? WHERE id=?",
        (hash_password(password), user_id),
    )
    if keep_token is None:
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    else:
        conn.execute(
            "DELETE FROM sessions WHERE user_id=? AND token_hash!=?",
            (user_id, _token_hash(keep_token)),
        )
    conn.commit()


def assign_boards_without_owner(conn, user_id: int) -> int:
    """给还没有 owner 行的单板插一行 owner。已有 owner 的不动。返回认领块数。"""
    before = conn.execute(
        "SELECT COUNT(*) AS n FROM board_members WHERE role='owner'"
    ).fetchone()["n"]
    conn.execute(
        "INSERT INTO board_members(board_id,user_id,role,created_at)"
        " SELECT id, ?, 'owner', ? FROM boards b"
        " WHERE NOT EXISTS ("
        "   SELECT 1 FROM board_members m WHERE m.board_id=b.id AND m.role='owner'"
        " )",
        (user_id, _now()),
    )
    conn.commit()
    after = conn.execute(
        "SELECT COUNT(*) AS n FROM board_members WHERE role='owner'"
    ).fetchone()["n"]
    return after - before


def backfill_owners_if_unassigned(conn) -> int:
    """任何单板都还没有 owner 时，把全部无主单板认领给最早的未停用管理员。

    只要已经有一块板有了 owner，就什么都不做，避免启动过程把别人的板领走。
    """
    if conn.execute(
        "SELECT 1 FROM board_members WHERE role='owner' LIMIT 1"
    ).fetchone():
        return 0
    admin = _first_enabled_admin(conn)
    if admin is None:
        return 0
    return assign_boards_without_owner(conn, admin)


def _first_enabled_admin(conn) -> int | None:
    row = conn.execute(
        "SELECT id FROM users WHERE is_admin=1 AND disabled_at IS NULL ORDER BY id LIMIT 1"
    ).fetchone()
    return row["id"] if row else None


def assign_bom_versions_without_owner(conn, user_id: int) -> int:
    del conn, user_id
    return 0


def backfill_bom_version_owners(conn) -> int:
    del conn
    return 0


def load_membership(conn, user_id: int, board_id: int) -> str | None:
    row = conn.execute(
        "SELECT role FROM board_members WHERE board_id=? AND user_id=?",
        (board_id, user_id),
    ).fetchone()
    return row["role"] if row else None


def board_owner_username(conn, board_id: int) -> str | None:
    row = conn.execute(
        """SELECT u.username FROM board_members m
           JOIN users u ON u.id=m.user_id
           WHERE m.board_id=? AND m.role='owner'""",
        (board_id,),
    ).fetchone()
    return row["username"] if row else None


def visible_board_ids(conn, user_id: int) -> set[int]:
    rows = conn.execute(
        "SELECT board_id FROM board_members WHERE user_id=?", (user_id,)
    ).fetchall()
    return {r["board_id"] for r in rows}


def list_visible_boards(conn, user_id: int) -> list[sqlite3.Row]:
    """这个用户至少是 viewer 的单板，带上他在这块板上的角色。"""
    return conn.execute(
        """SELECT b.id, b.name, b.version_id, b.mode, b.notes,
                  t.id AS board_type_id, t.name AS board_type_name,
                  v.version_name, v.pcb_label, v.dsn_path, v.brd_path, v.non_physical_json,
                  t.name AS board_name, v.pcb_label AS pcb_version,
                  v.version_name AS bom_version, b.name AS board_uid, m.role
             FROM boards b
             JOIN board_type_versions v ON v.id = b.version_id
             JOIN board_types t ON t.id = v.board_type_id
             JOIN board_members m ON m.board_id=b.id AND m.user_id=?
            ORDER BY t.name, v.version_name, b.name""",
        (user_id,),
    ).fetchall()


def list_version_choices(conn, user_id: int) -> list[sqlite3.Row]:
    del user_id
    return list_versions(conn)


def boards_in_scope(conn, *, board_name: str, pcb_version: str | None = None,
                    bom_version: str | None = None) -> list[sqlite3.Row]:
    sql = _BOARD_SELECT + " WHERE t.name=?"
    params: list = [board_name]
    if pcb_version is not None:
        sql += " AND v.pcb_label=?"
        params.append(pcb_version)
    if bom_version is not None:
        sql += " AND v.version_name=?"
        params.append(bom_version)
    sql += " ORDER BY v.version_name, b.name"
    return conn.execute(sql, params).fetchall()


def user_owns_all(conn, user_id: int, *, board_name: str,
                  pcb_version: str | None = None,
                  bom_version: str | None = None) -> bool:
    """范围内每一块单板都是这个用户的 owner。一块都没有时为假。"""
    boards = boards_in_scope(
        conn, board_name=board_name, pcb_version=pcb_version, bom_version=bom_version)
    if not boards:
        return False
    for board in boards:
        if load_membership(conn, user_id, board["id"]) != "owner":
            return False
    return True


def list_members(conn, board_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT u.id AS id, u.username, u.disabled_at, m.role, m.created_at
           FROM board_members m JOIN users u ON u.id=m.user_id
           WHERE m.board_id=?
           ORDER BY CASE m.role WHEN 'owner' THEN 0 WHEN 'editor' THEN 1 ELSE 2 END,
                    u.username""",
        (board_id,),
    ).fetchall()


def add_member(conn, board_id: int, username: str, role: str) -> None:
    """把已有用户加为 editor 或 viewer。找不到、已停用、已是成员都抛 ValueError。"""
    if role not in ("editor", "viewer"):
        raise ValueError("只能添加为可编辑或只读")
    user = get_user_by_username(conn, username)
    if user is None:
        raise ValueError("没有这个用户")
    if user["disabled_at"]:
        raise ValueError("该账号已停用")
    existing = load_membership(conn, user["id"], board_id)
    if existing:
        raise ValueError("已经是这块单板的成员")
    conn.execute(
        "INSERT INTO board_members(board_id,user_id,role,created_at) VALUES(?,?,?,?)",
        (board_id, user["id"], role, _now()),
    )
    conn.commit()


def set_member_role(conn, board_id: int, user_id: int, role: str) -> None:
    """只在 editor 与 viewer 之间改。不能改 owner 那一行。"""
    if role not in ("editor", "viewer"):
        raise ValueError("角色只能是可编辑或只读")
    current = load_membership(conn, user_id, board_id)
    if current is None:
        raise ValueError("不是这块单板的成员")
    if current == "owner":
        raise ValueError("不能修改所有者的角色，请使用转让")
    conn.execute(
        "UPDATE board_members SET role=? WHERE board_id=? AND user_id=?",
        (role, board_id, user_id),
    )
    conn.commit()


def remove_member(conn, board_id: int, user_id: int) -> None:
    current = load_membership(conn, user_id, board_id)
    if current is None:
        raise ValueError("不是这块单板的成员")
    if current == "owner":
        raise ValueError("不能移除所有者")
    conn.execute(
        "DELETE FROM board_members WHERE board_id=? AND user_id=?",
        (board_id, user_id),
    )
    conn.commit()


def transfer_ownership(conn, board_id: int, from_user_id: int, to_user_id: int) -> None:
    """同一事务：原所有者降为 editor，目标成员升为 owner。

    先降级再升级，否则部分唯一索引会在中间态看到两名 owner。
    目标必须已是本板成员且未停用。
    """
    if from_user_id == to_user_id:
        raise ValueError("不能转让给自己")
    if load_membership(conn, from_user_id, board_id) != "owner":
        raise ValueError("只有所有者能转让")
    target_role = load_membership(conn, to_user_id, board_id)
    if target_role is None:
        raise ValueError("对方还不是这块单板的成员")
    target = conn.execute(
        "SELECT disabled_at FROM users WHERE id=?", (to_user_id,)
    ).fetchone()
    if target is None or target["disabled_at"]:
        raise ValueError("不能转给已停用的账号")
    try:
        # 先降级再升级，部分唯一索引才不会在中间态看到两名 owner。
        conn.execute(
            "UPDATE board_members SET role='editor' WHERE board_id=? AND user_id=? AND role='owner'",
            (board_id, from_user_id),
        )
        conn.execute(
            "UPDATE board_members SET role='owner' WHERE board_id=? AND user_id=?",
            (board_id, to_user_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# ---------- 网页用户管理（阶段 3）----------

_admin_log = logging.getLogger("reflow.admin")


def list_users(conn) -> list[sqlite3.Row]:
    """全部账号。不选出密码哈希，避免管理页把它渲染出去。"""
    return conn.execute(
        "SELECT id, username, is_admin, disabled_at, created_at FROM users ORDER BY username"
    ).fetchall()


def count_enabled_admins(conn) -> int:
    return conn.execute(
        "SELECT COUNT(*) AS n FROM users WHERE disabled_at IS NULL AND is_admin=1"
    ).fetchone()["n"]


def list_boards_with_disabled_owner(conn) -> list[sqlite3.Row]:
    """所有者已停用的单板。只有名称和登录名，不读 changeset，也不读初始 BOM。"""
    return conn.execute(
        """SELECT b.id, t.name AS board_name, v.pcb_label AS pcb_version,
                  v.version_name AS bom_version, b.name AS board_uid,
                  u.username AS owner_username
           FROM boards b
           JOIN board_type_versions v ON v.id=b.version_id
           JOIN board_types t ON t.id=v.board_type_id
           JOIN board_members m ON m.board_id=b.id AND m.role='owner'
           JOIN users u ON u.id=m.user_id
           WHERE u.disabled_at IS NOT NULL
           ORDER BY t.name, v.version_name, b.name"""
    ).fetchall()


def list_bom_versions_with_disabled_owner(conn) -> list[sqlite3.Row]:
    del conn
    return []


def _enabled_admin(conn, actor_id: int):
    actor = conn.execute(
        "SELECT is_admin, disabled_at FROM users WHERE id=?", (actor_id,)
    ).fetchone()
    if actor is None or not actor["is_admin"] or actor["disabled_at"]:
        raise ValueError("只有系统管理员能执行这个操作")
    return actor


def disable_user(conn, actor_id: int, target_id: int) -> None:
    """停用账号并吊销其全部会话。

    拒绝：操作者不是未停用的系统管理员；目标是最后一位仍可登录的系统管理员；
    停用自己。
    """
    _enabled_admin(conn, actor_id)
    target = conn.execute(
        "SELECT is_admin, disabled_at, username FROM users WHERE id=?", (target_id,)
    ).fetchone()
    if target is None:
        raise ValueError("没有这个用户")
    if target["disabled_at"]:
        raise ValueError("该账号已经停用")
    if target["is_admin"] and count_enabled_admins(conn) <= 1:
        raise ValueError("不能停用最后一位系统管理员")
    if actor_id == target_id:
        raise ValueError("不能停用自己")
    conn.execute("UPDATE users SET disabled_at=? WHERE id=?", (_now(), target_id))
    delete_sessions_for_user(conn, target_id)


def enable_user(conn, target_id: int) -> None:
    """重新启用。不恢复旧会话，对方要用密码再登录一次。"""
    row = conn.execute("SELECT id FROM users WHERE id=?", (target_id,)).fetchone()
    if row is None:
        raise ValueError("没有这个用户")
    conn.execute("UPDATE users SET disabled_at=NULL WHERE id=?", (target_id,))
    conn.commit()


def set_password(conn, target_id: int, password: str) -> None:
    """重置密码并吊销该用户的全部会话。自己改密仍走保留当前会话的那条路径。"""
    row = conn.execute("SELECT id FROM users WHERE id=?", (target_id,)).fetchone()
    if row is None:
        raise ValueError("没有这个用户")
    update_password(conn, target_id, password)


def set_user_admin(conn, actor_id: int, target_id: int, is_admin: bool) -> None:
    """更改系统管理员身份。不改单板成员，也不吊销会话。

    拒绝：操作者不是未停用的系统管理员；取消自己的管理员身份；
    取消最后一位仍可登录的系统管理员。已停用账号可以改，
    「最后一位」只数 disabled_at 为空的管理员。
    """
    _enabled_admin(conn, actor_id)
    target = conn.execute(
        "SELECT is_admin, disabled_at FROM users WHERE id=?", (target_id,)
    ).fetchone()
    if target is None:
        raise ValueError("没有这个用户")
    want = 1 if is_admin else 0
    if target["is_admin"] == want:
        raise ValueError("已经是系统管理员" if is_admin else "已经不是系统管理员")
    if not is_admin:
        if target["is_admin"] and not target["disabled_at"] and count_enabled_admins(conn) <= 1:
            raise ValueError("不能取消最后一位系统管理员")
        if actor_id == target_id:
            raise ValueError("不能取消自己的管理员身份")
    conn.execute("UPDATE users SET is_admin=? WHERE id=?", (want, target_id))
    conn.commit()
    _admin_log.info(
        "变更管理员 actor=%s target=%s is_admin=%s",
        actor_id, target_id, want,
    )


def _active_user_for_transfer(conn, username: str):
    user = get_user_by_username(conn, username)
    if user is None:
        raise ValueError("没有这个用户")
    if user["disabled_at"]:
        raise ValueError("不能转给已停用的账号")
    return user


def _log_force_transfer(actor_id: int, kind: str, object_id: int, new_user_id: int) -> None:
    """不写 edit_log，也不记录 BOM 内容。"""
    _admin_log.info(
        "强制转让 actor=%s kind=%s object=%s new_user=%s",
        actor_id, kind, object_id, new_user_id,
    )


def force_transfer_board(conn, actor_id: int, board_id: int, new_username: str) -> None:
    """管理员把单板转给另一名未停用用户。新用户成为 owner，原 owner 降为 editor。

    不读取 changeset，不返回 BOM。新用户原先不是成员时补一行 owner。
    """
    _enabled_admin(conn, actor_id)
    if get_board(conn, board_id) is None:
        raise ValueError("单板不存在")
    new_user = _active_user_for_transfer(conn, new_username)
    owner = conn.execute(
        "SELECT user_id FROM board_members WHERE board_id=? AND role='owner'",
        (board_id,),
    ).fetchone()
    if owner is None:
        raise ValueError("这块单板没有所有者")
    if owner["user_id"] == new_user["id"]:
        raise ValueError("对方已经是所有者")
    try:
        # 先降级再升级，部分唯一索引才不会在中间态看到两名 owner。
        conn.execute(
            "UPDATE board_members SET role='editor' WHERE board_id=? AND user_id=? AND role='owner'",
            (board_id, owner["user_id"]),
        )
        if load_membership(conn, new_user["id"], board_id):
            conn.execute(
                "UPDATE board_members SET role='owner' WHERE board_id=? AND user_id=?",
                (board_id, new_user["id"]),
            )
        else:
            conn.execute(
                "INSERT INTO board_members(board_id,user_id,role,created_at) VALUES(?,?,?,?)",
                (board_id, new_user["id"], "owner", _now()),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    _log_force_transfer(actor_id, "单板", board_id, new_user["id"])


