"""节点对比纯逻辑：BOM 差异、时间区间内硬更改（零 Web/DB 依赖）。"""

from datetime import datetime, timezone

from app.bom import Part, format_part, natural_sort_key, part_of


def _parse_ts(value: str) -> datetime:
    """解析时间。无时区的一律按 UTC，避免 naive/aware 混比抛 TypeError。"""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def diff_boms(left: dict[str, Part], right: dict[str, Part]) -> list[dict]:
    """对比两个折叠后的完整 BOM，返回按位号自然序排列的差异行。

    kind 判定：仅右有→add；两边都有且值不同→modify；都有且相同→same；仅左有→remove。
    """
    rows = []
    for ref in sorted(set(left) | set(right), key=natural_sort_key):
        lv = part_of(left.get(ref)) if ref in left else None
        rv = part_of(right.get(ref)) if ref in right else None
        if lv is None:
            kind = "add"
        elif rv is None:
            kind = "remove"
        elif lv == rv:
            kind = "same"
        else:
            kind = "modify"
        rows.append({
            "reference": ref,
            "left": None if lv is None else format_part(lv),
            "right": None if rv is None else format_part(rv),
            "kind": kind,
        })
    return rows


def hard_changes_between(hcs: list[dict], lo_ts: str, hi_ts: str) -> list[dict]:
    """取 occurred_at 落在 [lo, hi]（含两端）的硬更改，按时间升序。

    lo/hi 顺序无关（内部归一）；时间用 fromisoformat 解析比较，避免字符串格式脆弱。
    无时区的时间按 UTC 处理。
    """
    lo, hi = sorted([_parse_ts(lo_ts), _parse_ts(hi_ts)])
    picked = [h for h in hcs if lo <= _parse_ts(h["occurred_at"]) <= hi]
    return sorted(picked, key=lambda h: _parse_ts(h["occurred_at"]))
