"""已登录的测试客户端。阶段 1 起业务路由要求登录，旧测试代表「已授权的管理员在操作」。"""

import io
import httpx
from fastapi.testclient import TestClient

from app.dsn import SchematicPart, write_fake_dsn

DEFAULT_SCHEMATIC_REFS = (
    [f"R{i}" for i in range(1, 31)]
    + [f"C{i}" for i in range(1, 31)]
    + [f"L{i}" for i in range(1, 11)]
    + ["U1", "U2", "D1", "D2", "Q1", "J1", "Y1", "TP1", "MH1"]
)


def fake_dsn_bytes(refs=None, extra=None) -> bytes:
    parts = {}
    for ref in list(refs or DEFAULT_SCHEMATIC_REFS) + list(extra or []):
        parts[ref] = {"value": "", "model": ""}
    return write_fake_dsn(parts)


def csv_bom(rows: str) -> str:
    """把旧 位号,数值 或新表头的行收成 v1 CSV。"""
    text = rows.strip() + "\n"
    if text.startswith("位号"):
        return text
    lines = ["位号,数值,型号"]
    for line in text.splitlines():
        if not line.strip() or line.lower().startswith("reference"):
            continue
        cols = line.split(",")
        ref = cols[0]
        part = cols[1] if len(cols) > 1 else ""
        lines.append(f"{ref},{part},")
    return "\n".join(lines) + "\n"


def _library_ids(html: str, type_name: str, version_name: str):
    import re
    type_id = None
    version_id = None
    # 按板型块切开，避免多个板型时拿到别人的 id
    blocks = re.split(r'<div class="panel">', html)
    for block in blocks:
        if f">{type_name}<" not in block and f"{type_name}\n" not in block:
            # panel-title 文本：`>B1\n    <span`
            if not re.search(rf'panel-title[^>]*>\s*{re.escape(type_name)}\s*<', block):
                continue
        m = re.search(r'/admin/library/types/(\d+)/versions', block)
        if m:
            type_id = int(m.group(1))
        # 版本行：<b>V1</b> ... /versions/{id}/dsn
        for vm in re.finditer(
            r'<b>(V\d+)</b>.*?/admin/library/versions/(\d+)/dsn',
            block, flags=re.S,
        ):
            if vm.group(1) == version_name:
                version_id = int(vm.group(2))
        if type_id:
            return type_id, version_id
    return type_id, version_id


def ensure_library(client, *, type_name="TestType", version_name="V1",
                   pcb_label="电性件", refs=None):
    """管理员建板型 + 版本 + 假原理图。已存在则复用。返回 version_id。"""
    page = client.get("/admin/library")
    type_id, version_id = _library_ids(page.text, type_name, version_name)
    if version_id:
        return version_id
    if type_id is None:
        client.post("/admin/library/types", data={"name": type_name}, follow_redirects=True)
        page = client.get("/admin/library")
        type_id, version_id = _library_ids(page.text, type_name, version_name)
    if version_id:
        return version_id
    dsn = fake_dsn_bytes(refs)
    client.post(
        f"/admin/library/types/{type_id}/versions",
        data={"version_name": version_name, "pcb_label": pcb_label},
        files={
            "dsn_file": ("board.dsn", dsn, "application/octet-stream"),
            "brd_file": ("board.brd", b"BRD", "application/octet-stream"),
        },
        follow_redirects=True,
    )
    page = client.get("/admin/library")
    _type_id, version_id = _library_ids(page.text, type_name, version_name)
    client.post(
        f"/admin/library/versions/{version_id}/dsn",
        data={},
        follow_redirects=True,
    )
    return version_id


def create_board(client, *, name="SN001", csv="位号,数值,型号\nR1,10k,\n",
                 mode="value", type_name="TestType", version_name="V1"):
    version_id = ensure_library(client, type_name=type_name, version_name=version_name)
    owner_id = 1
    body = csv_bom(csv) if not csv.lstrip("\ufeff").startswith("位号") else csv
    response = client.post(
        "/board/new",
        data={
            "version_id": str(version_id),
            "board_name": name,
            "owner_user_id": str(owner_id),
            "mode": mode,
            "source": "csv",
        },
        files={"file": ("bom.csv", body.encode("utf-8"), "text/csv")},
        follow_redirects=False,
    )
    return response

_SESSIONS: dict[tuple[str, str], dict[str, str]] = {}


def _rewrite_legacy_board_new(client, url, kwargs):
    """旧测试仍 POST 单板名称/PCB/BOM/单板 ID。这里改写成 v1 创建参数。"""
    path = str(url).split("?")[0].rstrip("/")
    if path not in {"/board/new", "/board/new/preview"}:
        return kwargs
    data = dict(kwargs.get("data") or {})
    if "version_id" in data:
        return kwargs
    if "board_uid" not in data and "board_name" not in data and path == "/board/new":
        return kwargs
    lib = client.get("/admin/library")
    if lib.status_code != 200:
        return kwargs
    pcb_label = data.get("pcb_version") or "电性件"
    version_name = "V1"
    for raw in (data.get("pcb_version"), data.get("bom_version")):
        text = str(raw or "").strip()
        if len(text) >= 2 and text[0] in "vV" and text[1:].isdigit() and int(text[1:]) >= 1:
            version_name = "V" + str(int(text[1:]))
            break
    type_name = data.get("board_name") or "TestType"
    version_id = ensure_library(
        client, type_name=type_name, version_name=version_name, pcb_label=pcb_label)
    owner_id = "1"
    files = kwargs.get("files")
    csv_text = ""
    if files and "file" in files:
        raw = files["file"]
        payload = raw[1] if isinstance(raw, tuple) else raw
        if isinstance(payload, bytes):
            csv_text = payload.decode("utf-8")
        else:
            csv_text = str(payload)
        kwargs["files"] = {"file": ("bom.csv", csv_bom(csv_text).encode("utf-8"), "text/csv")}
    kwargs["data"] = {
        "version_id": str(version_id),
        "board_name": data.get("board_uid") or data.get("board_name") or "SN",
        "owner_user_id": owner_id,
        "mode": data.get("mode") or "value",
        "source": "csv",
    }
    return kwargs


class AuthTestClient(TestClient):
    """POST / DELETE 自动带上 CSRF 头，调用点不用手写令牌。"""

    def request(self, method, url, **kwargs):
        if str(method).upper() in {"POST", "PUT", "PATCH", "DELETE"}:
            headers = dict(kwargs.pop("headers", None) or {})
            if not any(k.lower() == "x-csrf-token" for k in headers):
                token = self.cookies.get("reflow_csrf")
                if token:
                    headers["X-CSRF-Token"] = token
            kwargs["headers"] = headers
        if str(method).upper() == "POST":
            kwargs = _rewrite_legacy_board_new(self, url, kwargs)
        # 旧编辑表单只传 part，当作数值
        data = kwargs.get("data")
        if isinstance(data, dict) and "part" in data and "value" not in data:
            data = dict(data)
            data["value"] = data.get("part") or ""
            data.setdefault("model", "")
            kwargs["data"] = data
        return super().request(method, url, **kwargs)


def auth_client(
    tmp_path, monkeypatch, *,
    username="admin", password="test-password", is_admin=True, upload_dir=None,
):
    """建库、确保有这个用户、登录，返回带 CSRF 的 TestClient。"""
    db = tmp_path / "t.sqlite"
    monkeypatch.setenv("REFLOW_DB", str(db))
    monkeypatch.delenv("REFLOW_BOOTSTRAP_USERNAME", raising=False)
    monkeypatch.delenv("REFLOW_BOOTSTRAP_PASSWORD", raising=False)
    if upload_dir is not None:
        monkeypatch.setenv("REFLOW_UPLOAD_DIR", str(upload_dir))
    monkeypatch.setenv("REFLOW_DSN_BACKEND", "fake")
    from app.db import connect, init_db
    from app.models import create_user, get_user_by_username
    conn = connect(str(db))
    init_db(conn)
    if get_user_by_username(conn, username) is None:
        create_user(conn, username, password, is_admin=is_admin)
    conn.close()
    from app.main import create_app
    client = AuthTestClient(create_app())
    client.get("/login")
    response = client.post("/login", data={
        "username": username, "password": password, "next": "/",
    })
    assert response.status_code == 200, response.text
    assert client.cookies.get("reflow_session"), "登录后没有会话 cookie"
    return client


def login_cookies(base_url: str, username="admin", password="test-password") -> dict[str, str]:
    """对已用引导变量造出管理员的 live server 登录，返回 cookie。同一地址复用。"""
    key = (base_url, username)
    cached = _SESSIONS.get(key)
    if cached:
        return dict(cached)
    with httpx.Client(base_url=base_url, follow_redirects=False) as client:
        client.get("/login")
        token = client.cookies.get("reflow_csrf")
        response = client.post("/login", data={
            "username": username, "password": password, "csrf_token": token,
        })
        assert response.status_code == 303, response.text
        jar = {
            "reflow_csrf": client.cookies.get("reflow_csrf"),
            "reflow_session": client.cookies.get("reflow_session"),
        }
    assert jar["reflow_session"], "登录失败"
    _SESSIONS[key] = jar
    return dict(jar)


def playwright_cookies(base_url: str, jar: dict[str, str]) -> list[dict]:
    return [
        {"name": name, "value": value, "url": base_url}
        for name, value in jar.items() if value
    ]


def auth_httpx(base_url: str, **kwargs) -> httpx.Client:
    """带管理员会话和 CSRF 头的 httpx 客户端。follow_redirects 等参数原样传下去。"""
    jar = login_cookies(base_url)
    client = httpx.Client(base_url=base_url, cookies=jar, **kwargs)

    def _csrf(request: httpx.Request) -> None:
        if request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
            request.headers["X-CSRF-Token"] = jar["reflow_csrf"]

    client.event_hooks["request"].append(_csrf)

    orig_post = client.post

    def _post(url, **post_kwargs):
        rewritten = _rewrite_legacy_board_new(client, url, post_kwargs)
        data = rewritten.get("data")
        if isinstance(data, dict) and "part" in data and "value" not in data:
            data = dict(data)
            data["value"] = data.get("part") or ""
            data.setdefault("model", "")
            rewritten["data"] = data
        return orig_post(url, **rewritten)

    client.post = _post
    return client
