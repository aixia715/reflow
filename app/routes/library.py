"""管理员板型库：板型、版本、原理图/PCB、非实物位号表。"""

from __future__ import annotations

import json
import os
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response

from app import dsn, models, schematic, storage
from app.main import get_conn, templates

router = APIRouter()


def _prefixes(conn) -> list[str]:
    return models.non_physical_prefixes(conn)


@router.get("/admin/library")
def library_page(request: Request):
    conn = get_conn()
    types = []
    for board_type in models.list_board_types(conn):
        versions = []
        for version in models.list_versions(conn, board_type["id"]):
            versions.append({
                "row": version,
                "non_physical": json.loads(version["non_physical_json"] or "[]"),
            })
        types.append({"row": board_type, "versions": versions,
                      "board_count": models.type_board_count(conn, board_type["id"])})
    return templates.TemplateResponse(request, "library.html", {
        "types": types,
        "prefixes": ",".join(_prefixes(conn)),
    })


@router.post("/admin/library/types")
def create_type(request: Request, name: str = Form(...)):
    conn = get_conn()
    try:
        models.create_board_type(conn, name)
    except ValueError as exc:
        return RedirectResponse(
            f"/admin/library?flash={quote(str(exc), safe='')}", status_code=303)
    return RedirectResponse("/admin/library?flash=✓ 已创建板型", status_code=303)


@router.post("/admin/library/types/{type_id}/delete")
def delete_type(type_id: int):
    conn = get_conn()
    try:
        models.delete_board_type(conn, type_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse("/admin/library?flash=✓ 已删除板型", status_code=303)


@router.post("/admin/library/types/{type_id}/versions")
async def create_version(
    request: Request, type_id: int,
    version_name: str = Form(...), pcb_label: str = Form(""),
    dsn_file: UploadFile | None = File(None),
    brd_file: UploadFile | None = File(None),
):
    conn = get_conn()
    try:
        version_id = models.create_version(conn, type_id, version_name, pcb_label)
    except ValueError as exc:
        return RedirectResponse(
            f"/admin/library?flash={quote(str(exc), safe='')}", status_code=303)
    if dsn_file is None or not dsn_file.filename:
        return RedirectResponse(
            f"/admin/library/versions/{version_id}/dsn?flash={quote('请上传原理图', safe='')}",
            status_code=303)
    data = await dsn_file.read()
    rel = f"library/{type_id}/{version_id}/source.dsn"
    storage.save_attachment(rel, data)
    brd_rel = None
    if brd_file is not None and brd_file.filename:
        brd_rel = f"library/{type_id}/{version_id}/source.brd"
        storage.save_attachment(brd_rel, await brd_file.read())
    models.update_version_files(conn, version_id, dsn_path=rel, brd_path=brd_rel)
    return RedirectResponse(f"/admin/library/versions/{version_id}/dsn", status_code=303)


@router.post("/admin/library/versions/{version_id}/delete")
def delete_version(version_id: int):
    conn = get_conn()
    try:
        models.delete_version(conn, version_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse("/admin/library?flash=✓ 已删除版本", status_code=303)


@router.post("/admin/library/prefixes")
def save_prefixes(prefixes: str = Form("")):
    conn = get_conn()
    items = [p.strip() for p in prefixes.replace("，", ",").split(",") if p.strip()]
    models.set_setting(conn, "non_physical_prefixes", json.dumps(items, ensure_ascii=False))
    return RedirectResponse("/admin/library?flash=✓ 已保存非实物前缀", status_code=303)


def _preview_context(conn, version, pasted: str = ""):
    source = schematic.version_dsn_abspath(version)
    parts = dsn.read_schematic(source)
    selected = dsn.preselect_non_physical(parts, _prefixes(conn))
    stored = set(json.loads(version["non_physical_json"] or "[]"))
    if stored:
        selected = stored
    pasted_refs = {tok.strip() for tok in pasted.replace("，", ",").replace("\n", ",").split(",") if tok.strip()}
    selected |= {ref for ref in pasted_refs if ref in parts}
    rows = []
    from app.bom import natural_sort_key
    for ref in sorted(parts, key=natural_sort_key):
        symbol = parts[ref]
        rows.append({
            "refdes": ref, "value": symbol.value, "model": symbol.model,
            "checked": ref in selected,
        })
    boards = models.boards_for_version(conn, version["id"])
    node_count = 0
    for board in boards:
        node_count += sum(1 for n in models.list_nodes(conn, board["id"]) if n["is_committed"])
    return {
        "version": version, "rows": rows, "pasted": pasted,
        "board_count": len(boards), "node_count": node_count,
    }


@router.get("/admin/library/versions/{version_id}/dsn")
def dsn_preview(request: Request, version_id: int, pasted: str = ""):
    conn = get_conn()
    version = models.get_version(conn, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="版本不存在")
    if not version["dsn_path"]:
        raise HTTPException(status_code=400, detail="该版本还没有原理图")
    try:
        ctx = _preview_context(conn, version, pasted)
    except dsn.DsnError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return templates.TemplateResponse(request, "library_dsn.html", ctx)


@router.post("/admin/library/versions/{version_id}/dsn")
async def dsn_confirm(
    request: Request, version_id: int,
    non_physical: list[str] = Form(default=[]),
    pasted: str = Form(""),
    dsn_file: UploadFile | None = File(None),
    confirm: str = Form(""),
):
    conn = get_conn()
    version = models.get_version(conn, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="版本不存在")
    replacing = dsn_file is not None and bool(dsn_file.filename)
    staged_path = None
    if replacing:
        data = await dsn_file.read()
        staged_path = os.path.join(
            storage.upload_dir(), f"library/{version['board_type_id']}/{version_id}/staged.dsn")
        os.makedirs(os.path.dirname(staged_path), exist_ok=True)
        with open(staged_path, "wb") as fh:
            fh.write(data)
        # 预览新文件
        version = dict(version)
        version["dsn_path"] = f"library/{version['board_type_id']}/{version_id}/staged.dsn"
        try:
            ctx = _preview_context(conn, version, pasted)
        except dsn.DsnError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        ctx["replacing"] = True
        return templates.TemplateResponse(request, "library_dsn.html", ctx)

    chosen = [ref.strip() for ref in non_physical if ref.strip()]
    if pasted:
        chosen.extend(
            tok.strip() for tok in pasted.replace("，", ",").replace("\n", ",").split(",")
            if tok.strip()
        )
    chosen = sorted(set(chosen))
    source_rel = version["dsn_path"]
    staged_rel = f"library/{version['board_type_id']}/{version_id}/staged.dsn"
    staged_abs = os.path.join(storage.upload_dir(), staged_rel)
    if os.path.exists(staged_abs):
        source_rel = staged_rel
    source_abs = os.path.join(storage.upload_dir(), source_rel)

    # 原子替换：先在内存/临时文件里验证并重生成，全部成功才落库
    boards = models.boards_for_version(conn, version_id)
    generated: list[tuple[int, int, str]] = []
    try:
        parts = dsn.read_schematic(source_abs)
        unknown = [ref for ref in chosen if ref not in parts]
        if unknown:
            raise dsn.DsnError("非实物位号不在原理图中：" + "、".join(unknown))
        non_physical_set = set(chosen)
        for board in boards:
            for node in models.list_nodes(conn, board["id"]):
                if not node["is_committed"]:
                    continue
                bom = schematic.folded_bom(conn, node["id"])
                dest_rel = schematic.node_dsn_relpath(board["id"], node["id"]) + ".new"
                dest = os.path.join(storage.upload_dir(), dest_rel)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                dsn.generate_schematic(
                    source_abs, dest, bom, mode=board["mode"],
                    non_physical=non_physical_set,
                )
                generated.append((board["id"], node["id"], dest_rel))
    except dsn.DsnError as exc:
        for _b, _n, rel in generated:
            try:
                os.remove(os.path.join(storage.upload_dir(), rel))
            except OSError:
                pass
        if os.path.exists(staged_abs):
            try:
                os.remove(staged_abs)
            except OSError:
                pass
        return templates.TemplateResponse(
            request, "library_dsn.html",
            {**_preview_context(conn, models.get_version(conn, version_id), pasted),
             "error": str(exc)},
            status_code=400,
        )

    final_rel = f"library/{version['board_type_id']}/{version_id}/source.dsn"
    final_abs = os.path.join(storage.upload_dir(), final_rel)
    os.makedirs(os.path.dirname(final_abs), exist_ok=True)
    with open(source_abs, "rb") as fh:
        storage.save_attachment(final_rel, fh.read())
    for board_id, node_id, rel in generated:
        new_abs = os.path.join(storage.upload_dir(), rel)
        dest_rel = schematic.node_dsn_relpath(board_id, node_id)
        dest_abs = os.path.join(storage.upload_dir(), dest_rel)
        os.replace(new_abs, dest_abs)
        models.set_node_schematic(conn, node_id, dest_rel, commit=False)
    models.update_version_files(
        conn, version_id, dsn_path=final_rel, non_physical=chosen, commit=False)
    conn.commit()
    if os.path.exists(staged_abs) and staged_abs != final_abs:
        try:
            os.remove(staged_abs)
        except OSError:
            pass
    return RedirectResponse("/admin/library?flash=✓ 已保存原理图与非实物位号表", status_code=303)


@router.post("/admin/library/versions/{version_id}/brd")
async def upload_brd(version_id: int, brd_file: UploadFile = File(...),
                     pcb_label: str = Form("")):
    conn = get_conn()
    version = models.get_version(conn, version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="版本不存在")
    rel = f"library/{version['board_type_id']}/{version_id}/source.brd"
    storage.save_attachment(rel, await brd_file.read())
    models.update_version_files(
        conn, version_id, brd_path=rel,
        pcb_label=pcb_label if pcb_label.strip() else None,
    )
    return RedirectResponse("/admin/library?flash=✓ 已保存 PCB 文件", status_code=303)


@router.get("/admin/library/versions/{version_id}/dsn-file")
def download_source_dsn(version_id: int):
    conn = get_conn()
    version = models.get_version(conn, version_id)
    if version is None or not version["dsn_path"]:
        raise HTTPException(status_code=404, detail="原理图不存在")
    path = os.path.join(storage.upload_dir(), version["dsn_path"])
    return Response(
        content=open(path, "rb").read(),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{version["board_type_name"]}_{version["version_name"]}.dsn"'},
    )
