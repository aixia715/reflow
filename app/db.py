import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS board_types (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    name  TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS board_type_versions (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    board_type_id      INTEGER NOT NULL REFERENCES board_types(id),
    version_name       TEXT NOT NULL,
    pcb_label          TEXT NOT NULL DEFAULT '',
    dsn_path           TEXT,
    brd_path           TEXT,
    non_physical_json  TEXT NOT NULL DEFAULT '[]',
    UNIQUE(board_type_id, version_name)
);

CREATE TABLE IF NOT EXISTS boards (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    version_id  INTEGER NOT NULL REFERENCES board_type_versions(id),
    mode        TEXT NOT NULL CHECK(mode IN ('value','model')),
    notes       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS initial_bom (
    board_id    INTEGER NOT NULL REFERENCES boards(id),
    reference   TEXT NOT NULL,
    value       TEXT NOT NULL DEFAULT '',
    model       TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (board_id, reference)
);

CREATE TABLE IF NOT EXISTS nodes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    board_id     INTEGER NOT NULL REFERENCES boards(id),
    parent_id    INTEGER REFERENCES nodes(id),
    message      TEXT NOT NULL DEFAULT '',
    description  TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    is_committed INTEGER NOT NULL DEFAULT 0,
    committed_at TEXT,
    revision     INTEGER NOT NULL DEFAULT 0,
    revised_by   INTEGER REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS node_changes (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id   INTEGER NOT NULL REFERENCES nodes(id),
    reference TEXT NOT NULL,
    op        TEXT NOT NULL CHECK(op IN ('add','modify','remove')),
    value     TEXT,
    model     TEXT,
    UNIQUE(node_id, reference)
);

CREATE TABLE IF NOT EXISTS node_schematics (
    node_id      INTEGER PRIMARY KEY REFERENCES nodes(id),
    storage_path TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS edit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id    INTEGER NOT NULL REFERENCES nodes(id),
    reference  TEXT NOT NULL,
    old_part   TEXT,
    new_part   TEXT,
    op         TEXT NOT NULL,
    source     TEXT NOT NULL CHECK(source IN ('direct','propagated')),
    created_at TEXT NOT NULL,
    note       TEXT,
    actor_user_id INTEGER REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS hard_changes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    board_id    INTEGER NOT NULL REFERENCES boards(id),
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    occurred_at TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hard_change_images (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    hard_change_id INTEGER NOT NULL REFERENCES hard_changes(id),
    filename       TEXT NOT NULL,
    original_name  TEXT,
    sort_order     INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS node_attachments (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id      INTEGER NOT NULL REFERENCES nodes(id),
    filename     TEXT NOT NULL,
    storage_path TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    is_admin      INTEGER NOT NULL DEFAULT 0,
    disabled_at   TEXT,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    token_hash   TEXT NOT NULL UNIQUE,
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS board_members (
    board_id   INTEGER NOT NULL REFERENCES boards(id) ON DELETE CASCADE,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    role       TEXT NOT NULL CHECK(role IN ('owner','editor','viewer')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (board_id, user_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS board_one_owner
    ON board_members(board_id) WHERE role = 'owner';

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def connect(path: str = "reflow.sqlite") -> sqlite3.Connection:
    # timeout=5 即 busy timeout：别人持有写锁时最多等 5 秒，而不是立刻 database is locked
    conn = sqlite3.connect(path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # 内存库不支持 WAL，SQLite 会保持 memory，这里不因此失败
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(conn: sqlite3.Connection, *, assign_version_owners: bool = True) -> None:
    """建 v1.0 表。不迁移旧库数据：旧表名对不上时由部署方清库重建。

    assign_version_owners 保留给旧调用点，v1.0 已无 BOM 版本负责人。
    """
    del assign_version_owners
    # users 必须先于带外键的 nodes / edit_log
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            username      TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            is_admin      INTEGER NOT NULL DEFAULT 0,
            disabled_at   TEXT,
            created_at    TEXT NOT NULL
        );
        """
    )
    conn.executescript(SCHEMA)
    from app.models import backfill_owners_if_unassigned
    backfill_owners_if_unassigned(conn)
    conn.commit()
