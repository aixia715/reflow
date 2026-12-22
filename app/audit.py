import sqlite3
from app.bom import format_part, part_of
from app.models import _now


def _log_text(raw) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        return raw
    part = part_of(raw)
    return None if part is None else format_part(part)


def record_edit(
    conn: sqlite3.Connection, node_id: int, reference: str,
    old_part, new_part,
    op: str, source: str, note: str | None = None,
    *, actor_user_id: int | None = None,
    commit: bool = True,
) -> None:
    """追加一条审计记录，永不覆盖。source: 'direct' | 'propagated'。

    actor_user_id 只能用关键字传入，已有按位置传 note 的调用不用改。
    不传时列为 NULL，日志页显示「（升级前）」。
    commit=False 时不提交，让调用方把几块板的审计放进同一个事务。
    """
    conn.execute(
        "INSERT INTO edit_log(node_id,reference,old_part,new_part,op,source,created_at,note,actor_user_id)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (node_id, reference, _log_text(old_part), _log_text(new_part),
         op, source, _now(), note, actor_user_id),
    )
    if commit:
        conn.commit()


def list_log(conn, node_id: int | None = None) -> list[sqlite3.Row]:
    if node_id is None:
        return conn.execute("SELECT * FROM edit_log ORDER BY id").fetchall()
    return conn.execute(
        "SELECT * FROM edit_log WHERE node_id=? ORDER BY id", (node_id,)
    ).fetchall()
