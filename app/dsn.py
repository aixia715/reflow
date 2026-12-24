"""DSN 读取 / 叠加适配层。

测试与 CI 默认走假后端：文件以 `REFLOW-FAKE-DSN` 开头，内容是 JSON。
部署时设置 `REFLOW_DSN_BACKEND=cli`（或把 `capture-dsn` 放进 PATH），
由本模块调用 capture-dsn-cli 的 `bom-read` / `bom-set`。

capture-dsn-cli 目前能读写 Value / Model，但不能改画布上的显示开关和颜色。
假后端会把显示与颜色一并记下，便于测试核对叠加计划；真机路径先保证属性
写入正确，显示计划仍按同一套规则计算。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from typing import NamedTuple

from app.bom import MODE_MODEL, MODE_VALUE, Part, part_from

FAKE_MAGIC = b"REFLOW-FAKE-DSN\n"
# OrCAD Capture 调色板里的蓝色，黑底和白底都还能看清。
MODEL_COLOR = "blue"
CLI_TIMEOUT = 180


class SchematicPart(NamedTuple):
    refdes: str
    value: str
    model: str
    value_visible: bool = True
    model_visible: bool = True
    model_color: str = ""


class DsnError(Exception):
    """DSN 读取或写入失败。消息可直接给用户。"""


def backend_name() -> str:
    forced = (os.environ.get("REFLOW_DSN_BACKEND") or "").strip().lower()
    if forced in {"fake", "cli"}:
        return forced
    if shutil.which(os.environ.get("REFLOW_CAPTURE_DSN", "capture-dsn")):
        return "cli"
    return "fake"


def is_fake_dsn(data: bytes) -> bool:
    return data.startswith(FAKE_MAGIC)


def write_fake_dsn(parts: list[SchematicPart] | dict[str, dict]) -> bytes:
    """生成一份假 DSN 字节，供测试和板型库预览使用。"""
    payload = {"parts": {}}
    if isinstance(parts, dict):
        items = parts.items()
        for ref, info in items:
            if isinstance(info, SchematicPart):
                payload["parts"][ref] = {
                    "value": info.value,
                    "model": info.model,
                    "value_visible": info.value_visible,
                    "model_visible": info.model_visible,
                    "model_color": info.model_color,
                }
            else:
                payload["parts"][ref] = {
                    "value": info.get("value", ""),
                    "model": info.get("model", ""),
                    "value_visible": info.get("value_visible", True),
                    "model_visible": info.get("model_visible", True),
                    "model_color": info.get("model_color", ""),
                }
    else:
        for part in parts:
            payload["parts"][part.refdes] = {
                "value": part.value,
                "model": part.model,
                "value_visible": part.value_visible,
                "model_visible": part.model_visible,
                "model_color": part.model_color,
            }
    return FAKE_MAGIC + json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


def _read_fake(data: bytes) -> dict[str, SchematicPart]:
    try:
        payload = json.loads(data[len(FAKE_MAGIC):].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DsnError("假 DSN 内容无法解析") from exc
    parts = {}
    for ref, info in (payload.get("parts") or {}).items():
        parts[ref] = SchematicPart(
            refdes=ref,
            value=info.get("value") or "",
            model=info.get("model") or "",
            value_visible=bool(info.get("value_visible", True)),
            model_visible=bool(info.get("model_visible", True)),
            model_color=info.get("model_color") or "",
        )
    return parts


def _cli_bin() -> str:
    return os.environ.get("REFLOW_CAPTURE_DSN", "capture-dsn")


def _run_cli(args: list[str]) -> dict:
    cmd = [_cli_bin(), *args, "--json"]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=CLI_TIMEOUT, check=False,
        )
    except FileNotFoundError as exc:
        raise DsnError("找不到 capture-dsn，无法读写真实原理图") from exc
    except subprocess.TimeoutExpired as exc:
        raise DsnError("capture-dsn 超时") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip() or f"退出码 {proc.returncode}"
        raise DsnError(f"capture-dsn 失败：{detail}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise DsnError("capture-dsn 没有返回 JSON") from exc


def read_schematic(path: str) -> dict[str, SchematicPart]:
    """读取原理图上全部位号的 Value / Model。"""
    with open(path, "rb") as fh:
        data = fh.read()
    if is_fake_dsn(data) or backend_name() == "fake":
        if not is_fake_dsn(data):
            raise DsnError("当前是假 DSN 后端，但文件不是测试用原理图")
        return _read_fake(data)
    result = _run_cli(["bom-read", "--dsn", os.path.abspath(path), "--property", "Model"])
    parts = {}
    for row in result.get("components") or []:
        ref = row.get("refdes") or ""
        if not ref:
            continue
        props = row.get("properties") or {}
        model_info = props.get("Model") or {}
        model = model_info.get("value") if model_info.get("present") else ""
        value = row.get("value") if row.get("present") else ""
        parts[ref] = SchematicPart(ref, value or "", model or "")
    return parts


def _strip_star(text: str) -> str:
    text = text or ""
    return text[:-1] if text.endswith("*") else text


def _with_star(text: str) -> str:
    text = text or ""
    return text if text.endswith("*") else text + "*"


def display_plan(part: Part | None, mode: str) -> tuple[bool, bool]:
    """返回 (显示 Value, 显示 Model)。part 为 None 表示不贴，仍按模式决定看哪一列。"""
    if mode == MODE_MODEL:
        return False, True
    # 数值模式：有数值就显示 Value，否则显示 Model
    if part is not None and (part.value or "").strip():
        return True, False
    if part is None:
        return True, False
    return False, True


def overlay_plan(
    schematic: dict[str, SchematicPart],
    bom: dict[str, Part],
    *,
    mode: str,
    non_physical: set[str],
) -> list[dict]:
    """根据状态 BOM 算出要写回原理图的变更。缺位号或碰到非实物位号则抛错。"""
    missing = sorted(ref for ref in bom if ref not in schematic)
    if missing:
        raise DsnError("BOM 位号不在原理图中：" + "、".join(missing))
    blocked = sorted(ref for ref in bom if ref in non_physical)
    if blocked:
        raise DsnError("BOM 含有非实物位号：" + "、".join(blocked))

    changes = []
    for ref, symbol in schematic.items():
        if ref in non_physical:
            continue
        placed = bom.get(ref)
        show_value, show_model = display_plan(placed, mode)
        if placed is None:
            # 不贴：保留符号，给当前显示列末尾加 *
            value = symbol.value
            model = symbol.model
            if show_value:
                value = _with_star(_strip_star(value) or "")
            else:
                model = _with_star(_strip_star(model) or "")
        else:
            value = placed.value or ""
            model = placed.model or ""
        changes.append({
            "refdes": ref,
            "value": value,
            "model": model,
            "value_visible": show_value,
            "model_visible": show_model,
            "model_color": MODEL_COLOR,
        })
    return changes


def _remove_best_effort(path: str | None) -> None:
    if not path:
        return
    try:
        os.remove(path)
    except OSError:
        pass


def _unique_sibling(dest_path: str, suffix: str) -> str:
    """在目标文件同目录生成尚不存在的临时路径。

    capture-dsn 的 --output 拒绝覆盖已有文件；sidecar 与 Reflow 只共享 /data，
    临时文件必须落在目标目录，不能用系统 /tmp。
    """
    directory = os.path.dirname(os.path.abspath(dest_path)) or "."
    os.makedirs(directory, exist_ok=True)
    name = os.path.basename(dest_path)
    for _ in range(100):
        candidate = os.path.join(directory, f".{name}.{os.urandom(8).hex()}{suffix}")
        if not os.path.exists(candidate):
            return candidate
    raise DsnError("无法分配临时文件")


def apply_overlay(source_path: str, dest_path: str, changes: list[dict]) -> None:
    """把叠加计划写到 dest_path。失败抛 DsnError，不留下半截目标文件。"""
    with open(source_path, "rb") as fh:
        data = fh.read()
    if is_fake_dsn(data) or backend_name() == "fake":
        if not is_fake_dsn(data):
            raise DsnError("当前是假 DSN 后端，但文件不是测试用原理图")
        parts = _read_fake(data)
        for change in changes:
            ref = change["refdes"]
            if ref not in parts:
                raise DsnError(f"原理图中没有位号 {ref}")
            parts[ref] = SchematicPart(
                refdes=ref,
                value=change.get("value") or "",
                model=change.get("model") or "",
                value_visible=bool(change.get("value_visible", True)),
                model_visible=bool(change.get("model_visible", True)),
                model_color=change.get("model_color") or MODEL_COLOR,
            )
        blob = write_fake_dsn(parts)
        tmp = dest_path + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(blob)
        os.replace(tmp, dest_path)
        return

    payload = {"changes": []}
    for change in changes:
        item = {
            "refdes": change["refdes"],
            "value": change.get("value") or "",
            "properties": {"Model": change.get("model") or ""},
        }
        payload["changes"].append(item)
    dest_abs = os.path.abspath(dest_path)
    changes_path = _unique_sibling(dest_abs, ".changes.json")
    tmp_out = _unique_sibling(dest_abs, ".tmp.dsn")
    try:
        with open(changes_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        _run_cli([
            "bom-set",
            "--dsn", os.path.abspath(source_path),
            "--changes", changes_path,
            "--output", tmp_out,
        ])
        os.replace(tmp_out, dest_abs)
    finally:
        _remove_best_effort(changes_path)
        _remove_best_effort(tmp_out)


def generate_schematic(
    source_path: str, dest_path: str, bom: dict[str, Part], *,
    mode: str, non_physical: set[str],
) -> None:
    schematic = read_schematic(source_path)
    changes = overlay_plan(schematic, bom, mode=mode, non_physical=non_physical)
    apply_overlay(source_path, dest_path, changes)


def initial_bom_from_schematic(
    schematic: dict[str, SchematicPart], non_physical: set[str],
) -> dict[str, Part]:
    """从原理图抽出初始 BOM：忽略非实物；Value 以 * 结尾的视为不贴。"""
    bom = {}
    for ref, symbol in schematic.items():
        if ref in non_physical:
            continue
        if (symbol.value or "").rstrip().endswith("*"):
            continue
        bom[ref] = part_from(symbol.value, symbol.model)
    return bom


def preselect_non_physical(
    schematic: dict[str, SchematicPart], prefixes: list[str],
) -> set[str]:
    """前缀命中（前缀表默认为空）或 Value 与 Model 都空，则预选为非实物。"""
    chosen = set()
    cleaned = [p.strip() for p in prefixes if p and p.strip()]
    for ref, symbol in schematic.items():
        if any(ref.startswith(prefix) for prefix in cleaned):
            chosen.add(ref)
            continue
        if not (symbol.value or "").strip() and not (symbol.model or "").strip():
            chosen.add(ref)
    return chosen
