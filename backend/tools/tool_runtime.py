"""买家域：工具执行层。

summary 函数做「字段取值 → 可读句子」的确定性转换（deterministic_answer）。
新增 validate_tool_action / execute_tool_action，把 LLM 产出的 ToolAction
     转成 BusinessFactNeed 交給 BusinessFactService.lookup 跑三道安全闸，
     再把 BusinessFactResult 转回 ToolObservation。安全闸一道没动。
"""

from __future__ import annotations

from typing import Any

from api.schemas import BusinessFactNeed, ChatRequest, ToolAction, ToolObservation
from tools.contracts import TOOL_SPECS


# 工具名 → BusinessFactNeed.kind 的映射（7 个工具对 7 种事实）
_TOOL_NAME_TO_KIND: dict[str, str] = {
    "get_promotion_progress": "buyer_promotion",
    "get_buyer_order_count": "buyer_order_stats",
    "get_promotion_qualification": "buyer_qualification",
    "get_refund_status": "buyer_refund",
    "get_order_status": "buyer_orders",
    "get_logistics_record": "buyer_logistics",
    "get_payment_summary": "buyer_payment",
}


def validate_tool_action(action: ToolAction) -> ToolObservation | None:
    """校验 LLM 给出的工具名和必填参数。返回 None 表示通过。"""
    spec = TOOL_SPECS.get(action.tool_name)
    if spec is None:
        return ToolObservation(
            tool_name=action.tool_name,
            status="error",
            summary=f"工具 {action.tool_name} 不存在。",
        )
    missing = [field for field in spec.required if not action.arguments.get(field)]
    if missing:
        return ToolObservation(
            tool_name=action.tool_name,
            status="error",
            summary=f"工具参数缺失：{', '.join(missing)}。",
            data={"missing": missing, "parameters_schema": spec.parameters_schema},
        )
    return None


def _tool_action_to_need(action: ToolAction) -> BusinessFactNeed:
    """把 LLM 的 ToolAction 转成 BusinessFactService 认识的 BusinessFactNeed。"""
    kind = _TOOL_NAME_TO_KIND.get(action.tool_name, "unknown")
    args = action.arguments
    return BusinessFactNeed(
        kind=kind,
        requires_realtime=True,
        activity_id=args.get("activity_id"),
        time_range=args.get("time_range"),
        after_sale_id=args.get("after_sale_id"),
        order_id=args.get("order_id"),
        reason=f"LangChain 选择工具 {action.tool_name}",
    )


def execute_tool_action(action: ToolAction, request: ChatRequest) -> ToolObservation:
    """执行后端受控的只读工具调用（三道安全闸在 BusinessFactService.lookup 内）。

    LLM 只能决定「调哪个工具、传什么参数」，权限/归属/查不到全由后端闸卡死。
    """
    validation_error = validate_tool_action(action)
    if validation_error:
        return validation_error

    if action.tool_name not in _TOOL_NAME_TO_KIND:
        return ToolObservation(
            tool_name=action.tool_name,
            status="error",
            summary=f"工具 {action.tool_name} 未注册到买家域执行层。",
        )

    need = _tool_action_to_need(action)
    # 复用 BusinessFactService：三道闸（缺参数/越权/查不到）原样保留。
    # 懒导入避免 services.business_facts ↔ tools.tool_runtime 循环导入。
    from services.business_facts import BusinessFactService
    fact_result = BusinessFactService().lookup(need, request)

    status = "success" if fact_result.found else "error"
    return ToolObservation(
        tool_name=action.tool_name,
        status=status,
        summary=fact_result.summary,
        data={
            "found": fact_result.found,
            "user_matched": fact_result.user_matched,
            "source": fact_result.source,
            **fact_result.facts,
        },
    )


def summarize_buyer_promotion(activity_fact: dict[str, Any]) -> str:
    """把买家活动完成度事实整理成可直接回答用户的摘要（三态）。

    期望字段（buyer_service_client 接真实接口后按后端实际字段调整）：
      - targetOrders: 目标单量
      - completedOrders: 已完成单量
      - activityName / activityId: 活动标识
      - deadline: 截止时间（可选）
    """
    target = activity_fact.get("targetOrders") or activity_fact.get("target") or 0
    completed = activity_fact.get("completedOrders") or activity_fact.get("completed") or 0
    name = str(activity_fact.get("activityName") or activity_fact.get("activityId") or "该活动")
    deadline = str(activity_fact.get("deadline") or activity_fact.get("endTime") or "").strip()

    # 三态判定（deterministic_answer：代码做决策，不交给 LLM）
    if not target:
        return f"{name} 暂时没查到目标单量数据，无法判断你是否达标。"

    suffix = f"（截止 {deadline}）" if deadline else ""
    if completed >= target:
        return f"{name}{suffix}：你已完成 {completed} 单，达标了！"
    remaining = target - completed
    return f"{name}{suffix}：目标 {target} 单，你已完成 {completed} 单，还差 {remaining} 单。"


def summarize_buyer_order_stats_count(order_fact: dict[str, Any], time_range: str) -> str:
    """把买家成交单量事实整理成可读摘要。

    期望字段：totalOrders（总单量），可扩展分时段（peakOrders / nightOrders 等）。
    """
    total = order_fact.get("totalOrders") or order_fact.get("orderCount") or 0
    if not total:
        return f"{time_range}暂时没查到你的成交单量数据。"
    extra_parts: list[str] = []
    for key, label in [("peakOrders", "大促单量"), ("nightOrders", "夜间单量")]:
        val = order_fact.get(key)
        if val:
            extra_parts.append(f"{label} {val} 单")
    extra = f"，其中 {'，'.join(extra_parts)}" if extra_parts else ""
    return f"{time_range}你共成交 {total} 单{extra}。"


# ── 新增四类 summary ──


def summarize_buyer_refund(refund: dict[str, Any]) -> str:
    """单条退款记录摘要。"""
    status_text = refund.get("statusText") or refund.get("status") or "未知"
    amount = refund.get("amount", 0)
    after_sale_id = refund.get("afterSaleId", "")
    applied = refund.get("appliedAt", "")
    completed = refund.get("completedAt") or "处理中"
    bank = refund.get("bankAccount", "")
    reason = refund.get("rejectReason") or ""

    if refund.get("status") == "refunded":
        return f"售后单 {after_sale_id} 的退款 {amount} 元已到账（{completed}，到账账户 {bank}）。"
    if refund.get("status") == "processing":
        return f"售后单 {after_sale_id} 的退款 {amount} 元正在处理中（申请于 {applied}，当前还未到账）。"
    if refund.get("status") == "rejected":
        return f"售后单 {after_sale_id} 的退款 {amount} 元已驳回{'（原因：' + reason + '）' if reason else ''}。"
    return f"售后单 {after_sale_id} 的退款状态：{status_text}，金额 {amount} 元。"


def summarize_buyer_refund_list(refunds: list[dict[str, Any]]) -> str:
    """多条退款记录摘要（最近三条）。"""
    if not refunds:
        return "最近没有退款记录。"
    lines = [summarize_buyer_refund(r) for r in refunds]
    return "你的最近三条退款：\n" + "\n".join(f"  - {line}" for line in lines)


def summarize_buyer_orders(orders: list[dict[str, Any]]) -> str:
    """买家订单列表摘要。"""
    unshipped = [c for c in orders if c.get("status") == "unshipped"]
    signed = [c for c in orders if c.get("status") == "signed"]
    closed = [c for c in orders if c.get("status") == "closed"]

    parts: list[str] = []
    if unshipped:
        parts.append(f"{len(unshipped)} 笔待发货：" + "、".join(
            f"{c.get('name', '订单')}（{c.get('validFrom')} ~ {c.get('validTo')}）"
            for c in unshipped
        ))
    if signed:
        parts.append(f"{len(signed)} 笔已签收")
    if closed:
        parts.append(f"{len(closed)} 笔已关闭")

    if not parts:
        return "你当前没有订单。"
    return f"你共有 {len(orders)} 笔订单：" + "；".join(parts) + "。"


def summarize_buyer_logistics(verification: dict[str, Any]) -> str:
    """订单签收记录摘要。"""
    order_id = verification.get("orderId", "")
    order_name = verification.get("orderName", order_id)
    signed = verification.get("signed", False)
    if not signed:
        return f"订单 {order_name}（{order_id}）还没有被签收过。"
    signed_at = verification.get("signedAt", "")
    after_sale_id = verification.get("afterSaleId", "")
    amount = verification.get("amount", 0)
    if after_sale_id:
        return f"订单 {order_name} 已于 {signed_at} 签收（售后单 {after_sale_id}，金额 {amount} 元）。"
    return f"订单 {order_name} 已于 {signed_at} 签收（金额 {amount} 元）。"


def summarize_buyer_payment(income: dict[str, Any]) -> str:
    """买家消费统计摘要。"""
    time_range = income.get("timeRange", "本月")
    total = income.get("totalIncome", 0)
    refund = income.get("refundAmount", 0)
    percent = income.get("refundAmountPercent", 0)
    orders = income.get("orders", 0)
    scope = income.get("ordersScope", "all")
    orders_text = ""
    if orders:
        orders_text = f"，其中已签收 {orders} 笔" if scope == "order" else f"，完成 {orders} 笔"
    return (
        f"{time_range}你总消费 {total} 元{orders_text}；"
        f"其中退款 {refund} 元，占 {percent}%。"
    )
