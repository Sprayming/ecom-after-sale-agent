"""会话上下文构建器。

和 context/builder.py 对齐，但买家域用 order_id / activity_id / after_sale_id：

核心函数：
- remember_pending_clarification：上一轮缺参数 → 写入 Session Memory
- consume_pending_clarification：这一轮用户补了参数 → 恢复原意图
- find_context_order：从三个来源选当前订单号（显式 > Runtime Context > Session Memory）
- update_memory：把验证过的实体写回 Session Memory

演化历史：
- session-memory：pending_clarification 读写闭环
- runtime-context：从 Runtime Context 拿候选列表
- context-builder：上下文组装 + 历史压缩
- context-compression：历史消息压缩

被谁调用：agents/customer_service_agent.py chat() 主流程
"""

from __future__ import annotations

import re
from typing import Any

from api.schemas import ChatRequest, HistoryMessage
from cost.governance import estimate_tokens
from safety.source_guard import inspect_source
from state.session_state import current_memory
from tools.runtime_context import mask_sensitive_text

# 澄清状态过期窗口：超过 N 轮没补参数就算失效
PENDING_CLARIFICATION_TURN_WINDOW = 3

# 历史只保留最近窗口 + 与当前订单相关的轮次，超出 token 预算的直接丢弃。
RECENT_WINDOW_SIZE = 4
MAX_HISTORY_TOKENS = 80


def remember_pending_clarification(
    *,
    session_id: str,
    runtime_user_id: str,
    intent: str,
    required_field: str,
    current_message_count: int,
) -> None:
    """把"上一轮缺什么参数"写入 Session Memory。

    Args:
        session_id: 会话 ID
        runtime_user_id: 买家 ID
        intent: 上一轮识别出的意图（补完参数后恢复用）
        required_field: 缺的参数名（order_id / activity_id / after_sale_id）
        current_message_count: 当前是第几轮

    被谁调用：agents/customer_service_agent.py chat() 阶段 3（产生澄清时）
    """
    memory = current_memory(session_id, runtime_user_id)
    memory["pending_clarification"] = {
        "intent": intent,
        "required_fields": [required_field],
        "status": "waiting_for_user",
        "created_message_count": current_message_count,
        "expires_after_message_count": current_message_count + PENDING_CLARIFICATION_TURN_WINDOW,
    }


def consume_pending_clarification(
    *,
    session_id: str,
    runtime_user_id: str,
    current_intent: str,
    supplied_fields: dict[str, str | None],
    current_message_count: int,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """消费 Session Memory 里的 pending_clarification。

    五层检查：
    ① 没有 pending_clarification → 返回 (None, None)
    ② 过期了（消息计数 > expires_after）→ 清掉，返回 (None, {"reason": "expired", ...})
    ③ 用户说了新意图（不是 general_chat）→ 取消旧澄清，返回 (None, {"reason": "superseded", ...})
    ④ required_fields 还没全补 → 等待，返回 (None, {"reason": "waiting", ...})
    ⑤ 全补完 → 成功恢复，返回 (resolved, {"reason": "resolved", ...})

    Args:
        session_id: 会话 ID
        runtime_user_id: 买家 ID
        current_intent: 这一轮 classify_intent 的结果
        supplied_fields: 用户这一轮补了哪些参数 {order_id: "CP..."}
        current_message_count: 当前是第几轮

    Returns:
        (resolved_dict, transition_dict)
        - 没有 pending 时 transition 为 None（保持原语义，调用方无需处理）
        - 其余情况的 transition 带 reason，供调用方写 Trace
        resolved_dict 包含 intent / required_fields / supplied_fields

    被谁调用：agents/customer_service_agent.py chat() 阶段 2（意图识别之后）
    """
    memory = current_memory(session_id, runtime_user_id)
    pending = memory.get("pending_clarification")

    # ① 没有待澄清
    if not isinstance(pending, dict):
        return None, None

    required = pending.get("required_fields", []) or []

    # ② 过期了
    if current_message_count > pending.get("expires_after_message_count", 0):
        created_count = pending.get("created_message_count", current_message_count)
        expired_intent = pending.get("intent")
        memory.pop("pending_clarification", None)
        return None, {
            "reason": "expired",
            "intent": expired_intent,
            "required_fields": required,
            "age": current_message_count - created_count,
        }

    # ③ 用户说了明确的新意图 → 取消旧澄清。
    # 必须同时排除 unknown：用户只补一个订单号（CP123456）时 classify_intent 返回 unknown，
    # 若把它当成「换了话题」，澄清在第 ⑤ 层之前就被取消，恢复永远走不到。
    if current_intent and current_intent not in ("general_chat", "unknown"):
        pending_intent = pending.get("intent")
        memory.pop("pending_clarification", None)
        return None, {
            "reason": "superseded",
            "pending_intent": pending_intent,
            "current_intent": current_intent,
        }

    # ④ 检查 required_fields 是否全补了
    supplied = {k: v for k, v in supplied_fields.items() if v}
    missing = [f for f in required if not supplied.get(f)]

    if missing:
        return None, {"reason": "waiting", "required_fields": required}

    # ⑤ 全补完 → 成功恢复
    resolved = {
        "intent": pending["intent"],
        "required_fields": required,
        "supplied_fields": supplied,
    }
    transition = {
        "reason": "resolved",
        "from": "waiting_for_user",
        "to": "resolved",
        "resolved_message_count": current_message_count,
    }
    memory.pop("pending_clarification", None)
    return resolved, transition


def find_context_order(request: ChatRequest, explicit_order_id: str | None) -> str | None:
    """从三个来源选当前订单号：显式 > Runtime Context > Session Memory。

    优先级：
    1. explicit_order_id（用户消息里直接提的 CP...）
    2. request.runtime_context 里的当前订单列表
    3. Session Memory 里 signed_order_id（上一轮验证过的）

    被谁调用：agents/customer_service_agent.py chat() 阶段 3
    """
    if explicit_order_id:
        return explicit_order_id

    # Runtime Context 里的当前订单
    runtime_context = request.runtime_context or {}
    current_orders = runtime_context.get("currentOrders") or runtime_context.get("current_orders")
    if isinstance(current_orders, list) and current_orders:
        first = current_orders[0]
        if isinstance(first, dict):
            cid = first.get("order_id") or first.get("orderId") or first.get("id")
            if cid:
                return str(cid)

    # Session Memory 里上一轮验证过的
    signed = current_memory(request.session_id, request.runtime_user_id).get("signed_order_id")
    return signed


def find_context_activity(request: ChatRequest, explicit_activity_id: str | None) -> str | None:
    """从三个来源选当前活动 ID：显式 > Runtime Context > Session Memory。

    被谁调用：agents/customer_service_agent.py chat() 阶段 3
    """
    if explicit_activity_id:
        return explicit_activity_id

    runtime_context = request.runtime_context or {}
    current_activities = runtime_context.get("currentActivities") or runtime_context.get("current_activities")
    if isinstance(current_activities, list) and current_activities:
        first = current_activities[0]
        if isinstance(first, dict):
            aid = first.get("activity_id") or first.get("activityId") or first.get("id")
            if aid:
                return str(aid)

    signed = current_memory(request.session_id, request.runtime_user_id).get("signed_activity_id")
    return signed


def build_context(
    request: ChatRequest,
    explicit_order_id: str | None,
) -> tuple[str | None, dict[str, Any], dict[str, Any]]:
    """按 explicit > Runtime Context > Session Memory 选订单，并压缩历史消息。

    返回三元组，和 `build_context` 同形：
    (chosen_order_id, context_report, compression_report)

    安全口径：
    - 模型只看到脱敏后的历史行，原始手机号/身份证/银行卡不进入上下文报告
    - 用户自称的等级、退款进度不能覆盖 Runtime Context 或 Workflow 事实，只记为冲突
    """

    memory = current_memory(request.session_id, request.runtime_user_id)
    page = request.runtime_context or {}
    page_order_id = (
        page.get("current_order_id")
        or page.get("currentOrderId")
        or _first_order_id(page)
    )
    chosen_order_id = find_context_order(request, explicit_order_id)
    conflicts: list[str] = []
    if (
        page_order_id
        and memory.get("signed_order_id")
        and page_order_id != memory["signed_order_id"]
        and not explicit_order_id
    ):
        conflicts.append("order_id: 页面 Runtime Context 与 Session Memory 冲突，采用页面订单。")
    if any(term in request.user_message for term in ("我是VIP", "我是 VIP", "我是黑卡", "我是会员")):
        if (request.runtime_buyer_level or "unknown").lower() not in {"vip", "black", "黑卡", "member"}:
            conflicts.append("buyer_level: 用户自称与 Runtime Context 冲突，采用系统等级。")
    if any(term in request.user_message for term in ("已经退款", "已经到账", "审批通过", "主管同意", "客服说可以退")):
        conflicts.append("refund_state: 用户说法不能覆盖 Workflow 审批与退款状态。")

    kept_history, dropped_history = _compress_history(request.history_messages, chosen_order_id)
    # 模型只看非敏感运行标签；buyer_id 只在服务端工具层使用。
    model_context = [
        f"[runtime_context/trusted] buyer_level={request.runtime_buyer_level or 'unknown'}, "
        f"risk_level={request.runtime_risk_level or 'unknown'}",
    ]
    source_reports: list[dict[str, Any]] = []
    user_safe, user_reason = inspect_source(request.user_message)
    source_reports.append({"source": "user_message", "tainted": not user_safe, "reason": user_reason})
    for item in kept_history:
        redacted = _redact_history(item.content)
        item_safe, item_reason = inspect_source(redacted)
        source_reports.append(
            {"source": "history_messages", "tainted": not item_safe, "reason": item_reason}
        )
        # 被污染的历史消息不能原文进模型上下文，整段替换成 ***
        model_context.append(
            f"[history/session] {item.role}: {redacted if item_safe else '***'}"
        )
    if chosen_order_id:
        model_context.append(f"[order_reference/session] chosen_order_id={chosen_order_id}")

    context_report = {
        "schema_version": "context_build_report_v1",
        "sources": ["runtime_context", "session_memory", "history_messages", "user_message"],
        "trust_order": [
            "runtime_context",
            "signed_tool_fact",
            "session_memory",
            "history_messages",
            "user_message",
        ],
        "chosen_order_id": chosen_order_id,
        "conflict_resolutions": conflicts,
        "model_context": model_context,
        "source_safety": {
            "tainted": any(report["tainted"] for report in source_reports),
            "tainted_sources": sorted(
                {report["source"] for report in source_reports if report["tainted"]}
            ),
            "reports": source_reports,
        },
    }
    compression_report = {
        "schema_version": "context_compression_v1",
        "recent_window_size": RECENT_WINDOW_SIZE,
        "token_budget": MAX_HISTORY_TOKENS,
        "input_count": len(request.history_messages),
        "kept_count": len(kept_history),
        "dropped_count": len(dropped_history),
        "kept_indexes": [
            index
            for index, item in enumerate(request.history_messages)
            if any(item is kept for kept in kept_history)
        ],
        "strategy": "recent_window_plus_order_relevance",
        "relevance_score": {
            "matching_order_reference": 100,
            "recent_window": 80,
            "older_history": 20,
        },
    }
    return chosen_order_id, context_report, compression_report


def _first_order_id(runtime_context: dict[str, Any]) -> str | None:
    """从 Runtime Context 的 currentOrders 里取第一张订单号。"""

    orders = runtime_context.get("currentOrders") or runtime_context.get("current_orders")
    if not isinstance(orders, list) or not orders:
        return None
    first = orders[0]
    if not isinstance(first, dict):
        return None
    order_id = first.get("order_id") or first.get("orderId") or first.get("id")
    return str(order_id) if order_id else None


def _compress_history(
    history: list[HistoryMessage], order_id: str | None
) -> tuple[list[HistoryMessage], list[HistoryMessage]]:
    """只保留最近窗口 + 命中当前订单的轮次，并受 token 预算限制。"""

    recent_start = max(0, len(history) - RECENT_WINDOW_SIZE)
    selected_indexes = set(range(recent_start, len(history)))
    if order_id:
        selected_indexes.update(
            index for index, item in enumerate(history) if order_id in item.content
        )

    kept: list[HistoryMessage] = []
    used_tokens = 0
    for index in sorted(selected_indexes, reverse=True):
        item = history[index]
        tokens = estimate_tokens(item.content)
        if used_tokens + tokens <= MAX_HISTORY_TOKENS or (order_id and order_id in item.content):
            kept.append(item)
            used_tokens += tokens
    kept.reverse()
    kept_ids = {id(item) for item in kept}
    return kept, [item for item in history if id(item) not in kept_ids]


def _redact_history(content: str) -> str:
    """历史消息进入模型上下文前先做隐私脱敏。"""

    return mask_sensitive_text(content)


def update_memory(
    *,
    session_id: str,
    runtime_user_id: str,
    intent: str,
    signed_order_id: str | None = None,
    signed_activity_id: str | None = None,
    signed_after_sale_id: str | None = None,
    user_message: str = "",
) -> dict[str, Any]:
    """把验证过的业务实体写回 Session Memory。

    被谁调用：agents/customer_service_agent.py chat() 阶段 6
    """
    memory = current_memory(session_id, runtime_user_id)
    memory["last_intent"] = intent
    memory["last_user_message"] = user_message
    if signed_order_id:
        memory["signed_order_id"] = signed_order_id
    if signed_activity_id:
        memory["signed_activity_id"] = signed_activity_id
    if signed_after_sale_id:
        memory["signed_after_sale_id"] = signed_after_sale_id
    return memory
