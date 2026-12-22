"""位号编辑校验（纯逻辑，零 Web/DB 依赖）。"""

import json
from datetime import datetime, timedelta, timezone

from app.bom import MODE_VALUE, Part, part_from, part_of, validate_placed_part


def validate_changes_payload(changes: str) -> tuple[list[dict], str | None]:
    """校验前端提交的 changes JSON：语法、形状、字段类型、位号唯一性。

    返回 (payload, error)；error 非 None 时 payload 为空。空数组不算错误，
    「空修改」的文案各路由不同，由调用方判断。

    op / value / model 允许缺省或为 None——CSV 的操作列留空即表示交给 op 推断。
    """
    try:
        payload = json.loads(changes)
    except (ValueError, TypeError, RecursionError):
        return [], "数据格式不正确"
    if not isinstance(payload, list) or not all(isinstance(c, dict) for c in payload):
        return [], "数据格式不正确"
    for c in payload:
        if not isinstance(c.get("reference"), str):
            return [], "数据格式不正确"
        for field in ("value", "model", "part", "op"):
            if field in c and not (c.get(field) is None or isinstance(c.get(field), str)):
                return [], "数据格式不正确"
    refs = [c["reference"].strip() for c in payload]
    if len(set(refs)) != len(refs):
        return [], "位号重复"
    return payload, None


def validate_insert_time(prev_ts: str, next_ts: str, chosen_ts: str | None) -> str | None:
    """校验插入节点所选时间：须严格落在「上一节点之后、下一节点之前」（开区间）。

    三个参数均为 ISO 8601 时间字符串；按时刻比较，不做字符串字面量比较。
    无时区的时间一律按 UTC 处理（避免 aware/naive 混比抛 TypeError）。
    合法返回 None，否则返回中文错误消息。
    """
    if not (chosen_ts or "").strip():
        return "时间不能为空"

    def _parse(s):
        d = datetime.fromisoformat(s)
        return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d

    try:
        prev = _parse(prev_ts)
        nxt = _parse(next_ts)
        chosen = _parse(chosen_ts)
    except ValueError:
        return "时间格式无效"
    if chosen <= prev:
        return "时间必须晚于上一个节点"
    if chosen >= nxt:
        return "时间必须早于下一个节点"
    return None


def insert_time_bounds(prev_ts: str, next_ts: str) -> tuple[str | None, str | None]:
    """插入时间可选区间的**闭区间**端点，供日期控件的 min/max 用。

    存在的理由是消除一处规则双份：`validate_insert_time` 判的是严格开区间，
    而 HTML `datetime-local` 的 min/max 是闭区间、且只能产出整分钟值。直接把
    prev/next 塞进 min/max 会两头漏——控件放行 chosen == prev（等于上一节点，
    服务端拒绝），截断秒还会把 10:00:30 的下界写成 10:00（比上一节点还早）。
    于是边界一律由本函数算：**开区间内最早 / 最晚的那个整分钟**，控件放行的
    每个值都必然能通过 `validate_insert_time`（由测试对拍锁定）。

    两节点相隔不足一个整分钟时区间里没有可选值，返回 (None, None)——调用方据
    此提示「无法插入」，而不是摆一个必然被拒的默认值。
    """

    def _parse(s):
        d = datetime.fromisoformat(s)
        return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d

    def _floor_minute(d):
        return d.replace(second=0, microsecond=0)

    prev = _parse(prev_ts)
    nxt = _parse(next_ts)
    # 下界：严格晚于 prev 的第一个整分钟（prev 正好压在整分钟上也要进位一分钟）
    lo = _floor_minute(prev + timedelta(minutes=1))
    # 上界：严格早于 next 的最后一个整分钟（同理，退一秒再向下取整）
    hi = _floor_minute(nxt - timedelta(seconds=1))
    if lo > hi:
        return None, None
    return _canonical(lo), _canonical(hi)


def _canonical(d: datetime) -> str:
    """与 `models._now` 同款的 canonical UTC 字面量。"""
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def validate_edit(
    full_bom: dict[str, Part], reference: str, op: str,
    value: str | None = None, model: str | None = None,
    *, mode: str = MODE_VALUE, part: str | None = None,
) -> str | None:
    """校验对折叠后 BOM 的一次位号编辑。

    full_bom: 被编辑节点折叠后的完整 BOM（根节点即初始 BOM）。
    reference: 位号；允许未裁剪，函数内部会 strip。
    op: 'add' | 'modify' | 'remove'。
    value / model: 新的数值与型号；remove 时忽略。
    part: 兼容旧调用，当作数值。
    合法返回 None，否则返回中文错误消息。
    """
    reference = (reference or "").strip()
    if not reference:
        return "位号不能为空"
    if op == "add":
        if reference in full_bom:
            return f"位号 {reference} 已存在，请用「修改」"
        err = validate_placed_part(part_from(value if value is not None else part, model), mode)
        if err:
            return err
    elif op == "modify":
        if reference not in full_bom:
            return f"位号 {reference} 不存在，无法修改"
        err = validate_placed_part(part_from(value if value is not None else part, model), mode)
        if err:
            return err
    elif op == "remove":
        if reference not in full_bom:
            return f"位号 {reference} 不存在或已是不贴状态"
    else:
        return f"未知操作类型：{op}"
    return None


def validate_new_name(new: str | None) -> str | None:
    """重命名时的新名校验：trim 后非空。返回中文错误消息或 None。

    只判断非空，不裁剪（裁剪由调用方负责，与 validate_edit 的 part 契约一致）。
    """
    if not (new or "").strip():
        return "名称不能为空"
    return None


def missing_models(boms: list[dict[str, Part]]) -> list[str]:
    """型号模式切换前：收集所有节点上缺型号的已贴装位号。"""
    missing: set[str] = set()
    for bom in boms:
        for ref, part in bom.items():
            if not (part_of(part).model or "").strip():
                missing.add(ref)
    from app.bom import natural_sort_key
    return sorted(missing, key=natural_sort_key)
