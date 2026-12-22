import csv
import io
from typing import NamedTuple

from app.bom import Part, column_swap_warning, part_from, part_of, validate_placed_part
from app.component_lint import lint_part
from app.validation import validate_edit


class CsvEntry(NamedTuple):
    reference: str
    value: str
    model: str = ""

    @property
    def part(self) -> str:
        """兼容旧测试与 lint：单列 Part 视为数值。"""
        return self.value

    def as_part(self) -> Part:
        return part_from(self.value, self.model)


class CsvProblem(NamedTuple):
    kind: str        # "duplicate" | "empty_part" | "empty_reference" | "bad_op" | "invalid"
    reference: str
    detail: str


class LintNote(NamedTuple):
    level: str  # "fix" | "warning"
    reference: str
    detail: str


def lint_entries(entries: list):
    """对一批已解析的 CSV 条目逐条跑元器件值 lint（只处理数值列）。

    返回 (修正后的条目, 提示列表)：fix 级直接改写数值，warning 级只作为提示。
    """
    linted = []
    notes: list[LintNote] = []
    for entry in entries:
        value = getattr(entry, "value", None)
        if value is None:
            value = getattr(entry, "part", "") or ""
        if not value:
            linted.append(entry)
            continue
        fixed, issues = lint_part(entry.reference, value)
        if hasattr(entry, "value"):
            linted.append(entry._replace(value=fixed))
        else:
            linted.append(entry._replace(part=fixed))
        notes.extend(LintNote(issue.level, entry.reference, issue.message) for issue in issues)
    return linted, notes


def _is_cell_blank(v: str | list | tuple | None) -> bool:
    if isinstance(v, (list, tuple)):
        return all(_is_cell_blank(x) for x in v)
    return not (v or "").strip()


def _is_blank_row(row: dict) -> bool:
    return all(_is_cell_blank(v) for v in row.values())


def _fieldmap(fieldnames) -> dict[str, str]:
    return {(name or "").strip(): name for name in (fieldnames or [])}


def _col(fieldmap: dict[str, str], *names: str) -> str | None:
    lower = {k.lower(): v for k, v in fieldmap.items()}
    for name in names:
        if name in fieldmap:
            return fieldmap[name]
        if name.lower() in lower:
            return lower[name.lower()]
    return None


def _is_dnp_value(value: str) -> bool:
    return (value or "").rstrip().endswith("*")


def parse_bom_csv(text: str, forbid_op: bool = False) -> tuple[list[CsvEntry], list[CsvProblem]]:
    """解析初始 BOM CSV。表头：位号,数值,型号。数值以 * 结尾的行视为不贴，不导入。"""
    if text.startswith("\ufeff"):
        text = text[1:]

    reader = csv.DictReader(io.StringIO(text))
    fieldmap = _fieldmap(reader.fieldnames)
    if forbid_op and _col(fieldmap, "操作", "OP", "op"):
        raise ValueError("全量模式的 CSV 不应包含 OP 列，请删除后重试")
    ref_col = _col(fieldmap, "位号", "Reference")
    value_col = _col(fieldmap, "数值", "Value")
    model_col = _col(fieldmap, "型号", "Model")
    part_col = _col(fieldmap, "Part")
    if ref_col is None or (value_col is None and part_col is None):
        raise ValueError("CSV 必须包含 位号、数值、型号 列")

    entries: list[CsvEntry] = []
    problems: list[CsvProblem] = []
    seen: dict[str, str] = {}

    for row in reader:
        if _is_blank_row(row):
            continue
        raw_refs = (row.get(ref_col) or "")
        if value_col:
            value = (row.get(value_col) or "").strip()
        else:
            value = (row.get(part_col) or "").strip()
        model = (row.get(model_col) or "").strip() if model_col else ""
        for ref in raw_refs.split(","):
            ref = ref.strip()
            if ref == "":
                if raw_refs.strip() != "":
                    continue
                problems.append(CsvProblem("empty_reference", "", "位号为空"))
                continue
            if ref in seen:
                problems.append(
                    CsvProblem("duplicate", ref, f"位号重复（已有 数值={seen[ref]}）")
                )
                continue
            if _is_dnp_value(value):
                seen[ref] = value
                continue
            if value == "" and model == "":
                problems.append(CsvProblem("empty_part", ref, "数值和型号都为空"))
            seen[ref] = value
            entries.append(CsvEntry(ref, value, model))

    return entries, problems


class ChangeEntry(NamedTuple):
    """CSV 里的一行修改。op 为 None 表示待按折叠 BOM 推断。"""
    reference: str
    op: str | None
    value: str
    model: str = ""

    @property
    def part(self) -> str:
        return self.value


_VALID_OPS = ("add", "modify", "remove")
_OP_ALIASES = {
    "add": "add", "新增": "add",
    "modify": "modify", "修改": "modify",
    "remove": "remove", "不贴": "remove",
}


def change_csv_template() -> str:
    return "位号,数值,型号,操作\n"


def full_bom_csv_template() -> str:
    return "位号,数值,型号\n"


def parse_change_csv(text: str) -> tuple[list[ChangeEntry], list[CsvProblem]]:
    """解析修改清单 CSV：位号 / 数值 / 型号，操作列可选。"""
    if text.startswith("\ufeff"):
        text = text[1:]

    reader = csv.DictReader(io.StringIO(text))
    fieldmap = _fieldmap(reader.fieldnames)
    ref_col = _col(fieldmap, "位号", "Reference")
    value_col = _col(fieldmap, "数值", "Value")
    model_col = _col(fieldmap, "型号", "Model")
    part_col = _col(fieldmap, "Part")
    op_col = _col(fieldmap, "操作", "OP")
    if ref_col is None or (value_col is None and part_col is None):
        raise ValueError("CSV 必须包含 位号、数值、型号 列")

    entries: list[ChangeEntry] = []
    problems: list[CsvProblem] = []
    seen: set[str] = set()

    for row in reader:
        if _is_blank_row(row):
            continue
        raw_refs = row.get(ref_col) or ""
        if value_col:
            value = (row.get(value_col) or "").strip()
        else:
            value = (row.get(part_col) or "").strip()
        model = (row.get(model_col) or "").strip() if model_col else ""
        raw_op = (row.get(op_col) or "").strip() if op_col else ""
        op = _OP_ALIASES.get(raw_op.lower(), _OP_ALIASES.get(raw_op, raw_op.lower() if raw_op else ""))
        for ref in raw_refs.split(","):
            ref = ref.strip()
            if ref == "":
                if raw_refs.strip() != "":
                    continue
                problems.append(CsvProblem("empty_reference", "", "位号为空"))
                continue
            if ref in seen:
                problems.append(CsvProblem("duplicate", ref, "位号在 CSV 中重复"))
                continue
            seen.add(ref)
            if raw_op and op not in _VALID_OPS:
                problems.append(
                    CsvProblem("bad_op", ref,
                               f"操作值无效：{raw_op}（只能是 新增 / 修改 / 不贴）"))
                continue
            entries.append(ChangeEntry(ref, op or None, value, model))

    return entries, problems


class PlannedChange(NamedTuple):
    """一条已确定 op 且通过校验的修改。remove 时 value/model 为 None。"""
    reference: str
    op: str
    value: str | None = None
    model: str | None = None
    warning: str = ""

    @property
    def part(self) -> str | None:
        if self.op == "remove":
            return None
        return Part(self.value or "", self.model or "").label()

    def as_part(self) -> Part | None:
        if self.op == "remove":
            return None
        return part_from(self.value, self.model)


def plan_changes(
    full_bom: dict[str, Part], entries: list[ChangeEntry], *, mode: str = "value",
) -> tuple[list[PlannedChange], list[CsvProblem]]:
    """把 CSV 条目落到某节点折叠后的 BOM 上：推断 op、逐条校验。"""
    changes: list[PlannedChange] = []
    problems: list[CsvProblem] = []
    for e in entries:
        op = e.op or ("modify" if e.reference in full_bom else "add")
        if op == "remove":
            value = model = None
        else:
            value, model = e.value, e.model
        err = validate_edit(full_bom, e.reference, op, value, model, mode=mode)
        if err:
            problems.append(CsvProblem("invalid", e.reference, err))
            continue
        warning = ""
        if op != "remove":
            warning = column_swap_warning(full_bom.get(e.reference), part_from(value, model))
        changes.append(PlannedChange(e.reference, op, value, model, warning))
    return changes, problems


def plan_full_changes(
    current_bom: dict[str, Part], target_bom: dict[str, Part], *, mode: str = "value",
) -> tuple[list[PlannedChange], list[CsvProblem]]:
    """把「完整目标 BOM」求差为修改清单（全量导入模式）。"""
    changes: list[PlannedChange] = []
    problems: list[CsvProblem] = []
    from app.bom import natural_sort_key
    for ref in sorted(set(current_bom) | set(target_bom), key=natural_sort_key):
        in_cur, in_tgt = ref in current_bom, ref in target_bom
        if in_tgt and not in_cur:
            op = "add"
            parsed = part_of(target_bom[ref])
            value, model = parsed.value, parsed.model
        elif in_tgt and in_cur:
            if part_of(current_bom[ref]) == part_of(target_bom[ref]):
                continue
            op = "modify"
            parsed = part_of(target_bom[ref])
            value, model = parsed.value, parsed.model
        else:
            op, value, model = "remove", None, None
        err = validate_edit(current_bom, ref, op, value, model, mode=mode)
        if err:
            problems.append(CsvProblem("invalid", ref, err))
            continue
        warning = ""
        if op != "remove":
            warning = column_swap_warning(current_bom.get(ref), part_from(value, model))
        changes.append(PlannedChange(ref, op, value, model, warning))
    return changes, problems


class PreviewRow(NamedTuple):
    """导入预览里的一行。op 为 None 且 error 非空即「问题行」，不可导入。"""
    reference: str
    op: str | None
    part: str | None
    fix: str
    warning: str
    error: str
    value: str | None = None
    model: str | None = None


def build_preview_rows(
    changes: list[PlannedChange], problems: list[CsvProblem],
    lint_notes: list[LintNote],
) -> list[PreviewRow]:
    """把「变更 / 问题 / lint 提示」合成一张统一的预览行表（纯逻辑）。"""
    first: dict[tuple[str, str], str] = {}
    for note in lint_notes:
        first.setdefault((note.level, note.reference), note.detail)

    def _notes(reference: str) -> tuple[str, str]:
        return first.get(("fix", reference), ""), first.get(("warning", reference), "")

    rows = [PreviewRow(p.reference, None, None, *_notes(p.reference), p.detail)
            for p in problems]
    for c in changes:
        fix, warning = _notes(c.reference)
        if c.warning:
            warning = (warning + "；" if warning else "") + c.warning
        label = None if c.op == "remove" else Part(c.value or "", c.model or "").label()
        rows.append(PreviewRow(
            c.reference, c.op, label, fix, warning, "", c.value, c.model,
        ))
    return rows


def validate_initial_entries(entries: list[CsvEntry], mode: str) -> list[CsvProblem]:
    problems = []
    for e in entries:
        err = validate_placed_part(e.as_part(), mode)
        if err:
            problems.append(CsvProblem("invalid", e.reference, err))
    return problems
