import json
import os
from urllib.parse import quote

from fastapi import APIRouter, Request, Form, UploadFile, File, HTTPException
from fastapi.responses import PlainTextResponse, RedirectResponse, Response

from app.main import templates, get_conn
from app import dsn, models, schematic, storage
from app.bom import MODE_LABELS, natural_sort_key
from app.csv_import import lint_entries, parse_bom_csv, validate_initial_entries
from app.validation import validate_new_name

router = APIRouter()


def _board_card(conn, row) -> dict:
    ws = models.workspace_node(conn, row["id"])
    return {
        "id": row["id"], "board_uid": row["board_uid"], "name": row["name"],
        "role": row["role"], "mode": row["mode"],
        "node_count": len(models.list_nodes(conn, row["id"])),
        "pending": len(models.get_changeset(conn, ws["id"])) if ws else 0,
    }


@router.get("/")
def home(request: Request):
    conn = get_conn()
    user_id = request.state.user["id"]
    groups: dict[str, dict] = {}
    for row in models.list_visible_boards(conn, user_id):
        group = groups.setdefault(row["board_type_name"], {"versions": {}})
        versions = group["versions"]
        key = row["version_name"]
        if key not in versions:
            versions[key] = {
                "version_name": row["version_name"],
                "pcb_label": row["pcb_label"],
                "boards": [],
            }
        versions[key]["boards"].append(_board_card(conn, row))
    return templates.TemplateResponse(request, "home.html", {
        "groups": groups,
        "is_admin": bool(request.state.user["is_admin"]),
    })


def _strip(*vals: str) -> list[str]:
    return [v.strip() for v in vals]


async def _read_csv(file: UploadFile, mode: str):
    try:
        text = (await file.read()).decode("utf-8")
        entries, problems = parse_bom_csv(text)
        entries, lint_notes = lint_entries(entries)
        problems = list(problems) + validate_initial_entries(entries, mode)
        return entries, problems, lint_notes, None
    except UnicodeDecodeError:
        return [], [], [], "文件不是 UTF-8 编码"
    except ValueError as e:
        return [], [], [], str(e)


def _require_admin(request: Request):
    if not request.state.user["is_admin"]:
        raise HTTPException(status_code=403, detail="只有系统管理员能新建单板")


@router.get("/board/new")
def board_new(request: Request):
    _require_admin(request)
    conn = get_conn()
    types = models.list_board_types(conn)
    versions = models.list_versions(conn)
    users = [u for u in models.list_users(conn) if not u["disabled_at"]]
    return templates.TemplateResponse(request, "board_new.html", {
        "types": types, "versions": versions, "users": users,
        "current_user_id": request.state.user["id"],
        "mode_labels": MODE_LABELS,
    })


@router.post("/board/new/preview")
async def board_new_preview(
    request: Request,
    version_id: str = Form(""), mode: str = Form("value"),
    file: UploadFile | None = File(None),
    source: str = Form("csv"),
):
    _require_admin(request)
    conn = get_conn()
    ctx: dict = {"ready": False, "status": "fill", "problems": [], "lint_notes": [],
                 "ref_count": 0, "message": ""}
    if not version_id:
        return templates.TemplateResponse(request, "_new_preview.html", ctx)
    version = models.get_version(conn, int(version_id))
    if version is None:
        ctx.update(status="bad_csv", message="版本不存在")
        return templates.TemplateResponse(request, "_new_preview.html", ctx)
    if not version["dsn_path"]:
        ctx.update(status="bad_csv", message="该版本还没有原理图")
        return templates.TemplateResponse(request, "_new_preview.html", ctx)
    if file is None or not file.filename:
        ctx["status"] = "need_csv"
        return templates.TemplateResponse(request, "_new_preview.html", ctx)
    try:
        schematic_parts = dsn.read_schematic(schematic.version_dsn_abspath(version))
    except dsn.DsnError as exc:
        ctx.update(status="bad_csv", message=str(exc))
        return templates.TemplateResponse(request, "_new_preview.html", ctx)
    non_physical = schematic.non_physical_set(version)
    if source == "dsn" or (file.filename or "").lower().endswith(".dsn"):
        data = await file.read()
        tmp = os.path.join(storage.upload_dir(), "tmp-import.dsn")
        with open(tmp, "wb") as fh:
            fh.write(data)
        try:
            imported = dsn.read_schematic(tmp)
        except dsn.DsnError as exc:
            ctx.update(status="bad_csv", message=str(exc))
            return templates.TemplateResponse(request, "_new_preview.html", ctx)
        bom = dsn.initial_bom_from_schematic(imported, non_physical)
        problems = []
        from app.csv_import import CsvEntry, CsvProblem
        entries = [CsvEntry(ref, part.value, part.model) for ref, part in bom.items()]
        problems.extend(validate_initial_entries(entries, mode))
        missing = [ref for ref in bom if ref not in schematic_parts]
        blocked = [ref for ref in bom if ref in non_physical]
        for ref in missing:
            problems.append(CsvProblem("invalid", ref, "位号不在该版本原理图中"))
        for ref in blocked:
            problems.append(CsvProblem("invalid", ref, "非实物位号不能进入 BOM"))
        ctx.update(status="csv", problems=problems, lint_notes=[],
                   ref_count=len(entries), ready=not problems)
        return templates.TemplateResponse(request, "_new_preview.html", ctx)

    entries, problems, lint_notes, err = await _read_csv(file, mode)
    if err:
        ctx.update(status="bad_csv", message=err)
    else:
        from app.csv_import import CsvProblem
        extra = []
        for e in entries:
            if e.reference in non_physical:
                extra.append(CsvProblem("invalid", e.reference, "非实物位号不能进入 BOM"))
            elif e.reference not in schematic_parts:
                extra.append(CsvProblem("invalid", e.reference, "位号不在该版本原理图中"))
        problems = list(problems) + extra
        ctx.update(status="csv", problems=problems, lint_notes=lint_notes,
                   ref_count=len(entries), ready=not problems)
    return templates.TemplateResponse(request, "_new_preview.html", ctx)


@router.post("/board/new")
async def board_create(
    request: Request,
    version_id: int = Form(...),
    board_name: str = Form(...),
    owner_user_id: int = Form(...),
    mode: str = Form("value"),
    source: str = Form("csv"),
    file: UploadFile | None = File(None),
):
    _require_admin(request)
    conn = get_conn()
    board_name = board_name.strip()
    if not board_name:
        raise HTTPException(status_code=400, detail="单板名称不能为空")
    if models.board_name_taken(conn, board_name):
        raise HTTPException(status_code=400, detail=f"单板名称 “{board_name}” 已存在")
    version = models.get_version(conn, version_id)
    if version is None:
        raise HTTPException(status_code=400, detail="版本不存在")
    if not version["dsn_path"]:
        raise HTTPException(status_code=400, detail="该版本还没有原理图")
    owner = conn.execute(
        "SELECT id, disabled_at FROM users WHERE id=?", (owner_user_id,)
    ).fetchone()
    if owner is None or owner["disabled_at"]:
        raise HTTPException(status_code=400, detail="负责人账号不可用")
    if mode not in ("value", "model"):
        raise HTTPException(status_code=400, detail="模式只能是数值模式或型号模式")
    if file is None or not file.filename:
        raise HTTPException(status_code=400, detail="必须上传初始 BOM（CSV 或 DSN）")

    non_physical = schematic.non_physical_set(version)
    schematic_parts = dsn.read_schematic(schematic.version_dsn_abspath(version))
    filename = (file.filename or "").lower()
    if source == "dsn" or filename.endswith(".dsn"):
        data = await file.read()
        tmp = os.path.join(storage.upload_dir(), "tmp-import.dsn")
        with open(tmp, "wb") as fh:
            fh.write(data)
        imported = dsn.read_schematic(tmp)
        bom = dsn.initial_bom_from_schematic(imported, non_physical)
        from app.csv_import import CsvEntry
        entries = [CsvEntry(ref, part.value, part.model) for ref, part in bom.items()]
        entries, _notes = lint_entries(entries)
        problems = validate_initial_entries(entries, mode)
    else:
        entries, problems, _lint, err = await _read_csv(file, mode)
        if err:
            raise HTTPException(status_code=400, detail=err)
    if problems:
        raise HTTPException(status_code=400, detail="初始 BOM 存在校验问题，无法创建")
    for e in entries:
        if e.reference in non_physical:
            raise HTTPException(status_code=400, detail=f"非实物位号 {e.reference} 不能进入 BOM")
        if e.reference not in schematic_parts:
            raise HTTPException(status_code=400, detail=f"位号 {e.reference} 不在该版本原理图中")

    try:
        board_id = models.create_board(
            conn, board_name, version_id, mode, owner_user_id=owner_user_id)
        models.write_initial_bom(conn, board_id, entries)
        root = models.list_nodes(conn, board_id)[0]
        schematic.generate_node(conn, root["id"])
    except dsn.DsnError as exc:
        if "board_id" in locals():
            models.delete_board(conn, board_id)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(f"/board/{board_id}?flash=✓ 已创建 {board_name}",
                            status_code=303)


def _hx_redirect(url: str) -> Response:
    resp = Response(status_code=200)
    resp.headers["HX-Redirect"] = url
    return resp


@router.delete("/board/{board_id}")
def board_delete(request: Request, board_id: int):
    if not request.state.user["is_admin"]:
        raise HTTPException(status_code=403, detail="只有系统管理员能删除单板")
    conn = get_conn()
    if not models.get_board(conn, board_id):
        raise HTTPException(status_code=404, detail="单板不存在")
    att_paths = models.board_attachment_paths(conn, board_id)
    storage.delete_images(models.delete_board(conn, board_id))
    storage.delete_files(att_paths)
    return _hx_redirect("/")


@router.post("/board/{board_id}/rename")
def board_uid_rename(request: Request, board_id: int, new_name: str = Form(...)):
    if not request.state.user["is_admin"]:
        return Response(status_code=200,
                        headers={"HX-Trigger": json.dumps({"showToast": "只有系统管理员能改单板名称"})})
    conn = get_conn()
    new_name = new_name.strip()
    err = validate_new_name(new_name)
    if err:
        return Response(status_code=200,
                        headers={"HX-Trigger": json.dumps({"showToast": err})})
    try:
        models.rename_board_uid(conn, board_id, new_name)
    except ValueError as e:
        return Response(status_code=200,
                        headers={"HX-Trigger": json.dumps({"showToast": str(e)})})
    return _hx_redirect("/")


@router.post("/board/{board_id}/notes")
def board_notes(request: Request, board_id: int, notes: str = Form("")):
    role = models.load_membership(conn := get_conn(), request.state.user["id"], board_id)
    if role != "owner" and not request.state.user["is_admin"]:
        raise HTTPException(status_code=403, detail="只有单板负责人能改备注")
    models.set_board_notes(conn, board_id, notes)
    return RedirectResponse(f"/board/{board_id}?flash=✓ 已保存备注", status_code=303)


@router.post("/board/{board_id}/mode")
def board_mode(request: Request, board_id: int, mode: str = Form(...)):
    conn = get_conn()
    role = models.load_membership(conn, request.state.user["id"], board_id)
    if role != "owner" and not request.state.user["is_admin"]:
        raise HTTPException(status_code=403, detail="只有管理员或单板负责人能切换模式")
    board = models.get_board(conn, board_id)
    if board is None:
        raise HTTPException(status_code=404, detail="单板不存在")
    if mode not in ("value", "model"):
        raise HTTPException(status_code=400, detail="模式只能是数值模式或型号模式")
    if mode == board["mode"]:
        return RedirectResponse(f"/board/{board_id}", status_code=303)
    if board["mode"] == "value" and mode == "model":
        from app.bom_engine import fold_bom
        from app.validation import missing_models
        boms = []
        for node in models.list_nodes(conn, board_id):
            initial, chain = models.get_chain(conn, node["id"])
            boms.append(fold_bom(initial, chain))
        missing = missing_models(boms)
        if missing:
            raise HTTPException(
                status_code=400,
                detail="以下位号缺少型号，不能切换到型号模式：" + "、".join(missing),
            )
    try:
        models.set_board_mode(conn, board_id, mode, commit=False)
        schematic.generate_committed_nodes(conn, board_id, commit=False)
        conn.commit()
    except dsn.DsnError as exc:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(
        f"/board/{board_id}?flash=✓ 已切换为{MODE_LABELS[mode]}", status_code=303)
