import csv
import io

from app.bom import Part, format_part, natural_sort_key, part_of


def bom_to_csv(bom: dict[str, Part]) -> str:
    """把折叠后的 BOM 渲染为 CSV 文本。表头：位号,数值,型号。"""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["位号", "数值", "型号"])
    for ref in sorted(bom, key=natural_sort_key):
        raw = bom[ref]
        part = part_of(raw)
        writer.writerow([ref, part.value, part.model])
    return buf.getvalue()


def changes_to_csv(changes: list[dict]) -> str:
    """把一个节点的 changeset 渲染为 CSV。表头：位号,数值,型号,操作。"""
    op_label = {"add": "新增", "modify": "修改", "remove": "不贴"}
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["位号", "数值", "型号", "操作"])
    for c in sorted(changes, key=lambda c: natural_sort_key(c["reference"])):
        if c["op"] == "remove":
            writer.writerow([c["reference"], "", "", op_label["remove"]])
        else:
            if "value" in c or "model" in c:
                value, model = c.get("value") or "", c.get("model") or ""
            else:
                value, model = c.get("part") or "", ""
            writer.writerow([
                c["reference"], value, model,
                op_label.get(c["op"], c["op"]),
            ])
    return buf.getvalue()


def diff_to_csv(rows: list[dict], left_label: str, right_label: str) -> str:
    """把对比页的差异行渲染为 CSV。"""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["位号", left_label, right_label, "变更"])
    for r in sorted(rows, key=lambda r: natural_sort_key(r["reference"])):
        writer.writerow([
            r["reference"],
            r["left"] or "",
            r["right"] or "",
            r["kind"],
        ])
    return buf.getvalue()


# 兼容旧导入
__all__ = ["bom_to_csv", "changes_to_csv", "diff_to_csv", "natural_sort_key", "format_part"]
