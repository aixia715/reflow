"""BOM 双列值：数值 / 型号。纯逻辑，零 Web/DB 依赖。"""

from __future__ import annotations

import re
from typing import NamedTuple


class Part(NamedTuple):
    """一个已贴装位号的两列值。空串表示该列未填。"""

    value: str = ""
    model: str = ""

    def label(self) -> str:
        """审计日志和冲突弹窗用的单行展示。"""
        value = (self.value or "").strip()
        model = (self.model or "").strip()
        if value and model:
            return f"{value} / {model}"
        return value or model or ""

    def as_dict(self) -> dict[str, str]:
        return {"value": self.value or "", "model": self.model or ""}

    def __eq__(self, other):
        if isinstance(other, str):
            return self.label() == other or (self.value == other and not self.model)
        return tuple.__eq__(self, other)

    def __hash__(self):
        return tuple.__hash__(self)


def part_from(value: str | None = None, model: str | None = None) -> Part:
    return Part((value or "").strip(), (model or "").strip())


def part_of(raw) -> Part | None:
    """把折叠结果、changeset 行或 None 收成 Part。不贴返回 None。"""
    if raw is None:
        return None
    if isinstance(raw, Part):
        return raw
    if isinstance(raw, dict):
        if raw.get("value") is None and raw.get("model") is None and raw.get("part"):
            return part_from(raw.get("part"), "")
        return part_from(raw.get("value"), raw.get("model"))
    if isinstance(raw, str):
        return part_from(raw, "")
    raise TypeError(f"无法把 {type(raw)!r} 收成 Part")


def parts_equal(left, right) -> bool:
    return part_of(left) == part_of(right)


def format_part(raw) -> str:
    part = part_of(raw)
    return "" if part is None else part.label()


_VERSION_RE = re.compile(r"^V([1-9][0-9]*)$")


def validate_version_name(name: str) -> str | None:
    """版本名必须是 V 加正整数。合法返回 None。"""
    if not _VERSION_RE.match((name or "").strip()):
        return "版本名必须是 V 加正整数，例如 V1、V2"
    return None


def natural_sort_key(reference: str) -> list:
    """位号自然排序键：C1 < C2 < C10。"""
    return [
        int(tok) if tok.isdigit() else tok.lower()
        for tok in re.split(r"(\d+)", reference)
    ]


MODE_VALUE = "value"
MODE_MODEL = "model"
MODE_LABELS = {MODE_VALUE: "数值模式", MODE_MODEL: "型号模式"}


def validate_placed_part(part: Part, mode: str) -> str | None:
    """按单板模式校验一个已贴装位号。合法返回 None。"""
    value = (part.value or "").strip()
    model = (part.model or "").strip()
    if mode == MODE_MODEL:
        if not model:
            return "型号模式要求每个已贴装位号都填写型号"
        return None
    if mode == MODE_VALUE:
        if not value and not model:
            return "数值模式要求每个已贴装位号至少填写数值或型号之一"
        return None
    return f"未知模式：{mode}"


def column_swap_warning(old: Part | None, new: Part) -> str:
    """原先只有一列、这次把另一列填上时，提醒可能把两列填反了。不阻断。"""
    if old is None:
        return ""
    old = part_of(old)
    old_value = bool((old.value or "").strip())
    old_model = bool((old.model or "").strip())
    new_value = bool((new.value or "").strip())
    new_model = bool((new.model or "").strip())
    if old_value and not old_model and new_model:
        return "该位号原先只有数值，这次填写了型号，请确认没有把两列填反"
    if old_model and not old_value and new_value:
        return "该位号原先只有型号，这次填写了数值，请确认没有把两列填反"
    return ""
