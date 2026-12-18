"""订单退款审批 LangGraph Workflow。

买家域是订单退款：

退款 Workflow 有两种：
1. REFUND_APPROVAL_GRAPH：未使用订单退款 → 2 节点（资格判断 → pause_for_human_approval）
2. (暂不实现) RETURN_GRAPH：订单退货（买家域一般不退实物，预留扩展）

业务规则（通用版，可在 refund_policy.py 调整）：
- 未使用 + 未签收 → eligible=True → 转人工审批
- 已使用 → eligible=False → 阻断
- 已签收 → eligible=False → 阻断
- 过期 → eligible=False → 阻断

checkpoint 设计：
- 图编译时挂 SqliteSaver，interrupt 会把「挂在哪、state 是什么」持久化；
- 进程重启后仍能按同一 thread_id 恢复，而不是只在内存里假装暂停；
- checkpoint 与业务表共用同一个 SQLite 文件，部署只需要挂一个卷。

被谁调用：agents/customer_service_agent.py chat() 高风险退款分支
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, TypedDict

from config import settings
from policies.refund_policy import assess_refund_boundary, HighRiskAssessment

try:
    # LangGraph 是可选依赖：没装也不阻断主流程（降级为纯资格判断）
    from langgraph.graph import StateGraph, END
    from langgraph.types import interrupt

    _LANGGRAPH_AVAILABLE = True
except Exception:
    _LANGGRAPH_AVAILABLE = False

    # 没装 langgraph 时提供占位类型，避免模块 import 失败
    class StateGraph:
        def __init__(self, *a, **k):
            pass

        def add_node(self, *a, **k):
            return self

        def add_edge(self, *a, **k):
            return self

        def add_conditional_edges(self, *a, **k):
            return self

        def set_entry_point(self, *a, **k):
            return self

        def compile(self, *a, **k):
            return None

    END = "__end__"

    def interrupt(_value):
        return None


class RefundApprovalState(TypedDict, total=False):
    """退款审批图的状态契约。

    - order_id / order_status：退款对象与当前状态
    - signed_at：签收时间（已签收订单算 7 天售后窗口用，必须随状态一起进图）
    - after_sale_id：售后单号，已有售后单时随状态一起进图
    - product_name / category：商品名与已识别品类（规则 A/B 分叉的依据）
    - province / freight_amount / weight_kg：收货省份、运费、重量（规则 A 算运费）
    - redeem_status：权益卡核销状态（规则 B 判已核销不可退）
    - logistics_status：物流状态（已发货未签收可拦截退款）
    - order_amount：订单商品金额（拆分商品金额与运费）
    - merchant_fault：是否商家责任（质量问题等，运费由商家承担）
    - runtime_user_id：发起审批的买家，恢复前复核订单归属与状态用
    - eligibility：退款资格判断结果
    - approval_pending：是否等待人工审批
    - thread_id：会话 ID（checkpoint 的 thread 键）
    - approval_decision：人工审批回传的决定（resume 时写入）
    """
    order_id: str
    order_status: str | None
    signed_at: str | None
    after_sale_id: str | None
    product_name: str | None
    category: str | None
    province: str | None
    freight_amount: float | None
    weight_kg: float | None
    redeem_status: str | None
    logistics_status: str | None
    order_amount: float | None
    merchant_fault: bool
    runtime_user_id: str
    eligibility: HighRiskAssessment | None
    approval_pending: bool
    thread_id: str
    approval_decision: dict[str, Any] | None
    # 节点级 trace 回写到哪个会话；为空时只跑图、不记 trace。
    trace_session_id: str | None


def _record_node_span(state: RefundApprovalState, node: str, status: str, **extra: Any) -> None:
    """把图节点执行结果写成节点级 Trace（评测中台按节点展示）。

    观测层失败不能影响退款主流程，因此这里全部吞异常。
    """

    session_id = state.get("trace_session_id")
    if not session_id:
        return
    try:
        from observability.trace import get_trace_store

        get_trace_store().add(
            session_id,
            "workflow_node_finished",
            {
                "session_id": session_id,
                "node": node,
                "status": status,
                "thread_id": state.get("thread_id", ""),
                **extra,
            },
        )
    except Exception:  # noqa: BLE001
        pass


def _assess_refund_eligibility(state: RefundApprovalState) -> RefundApprovalState:
    """节点 1：根据订单状态判断退款资格。

    直接复用 policies/refund_policy.py 的 assess_refund_boundary，
    保证 LangGraph 图内的判断逻辑和 chat() 里的判断逻辑完全一致。
    """

    order_id = state.get("order_id", "")
    order_status = state.get("order_status")
    signed_at = state.get("signed_at")
    after_sale_id = state.get("after_sale_id")

    eligibility = assess_refund_boundary(
        order_status=order_status,
        signed_at=signed_at,
        order_id=order_id,
        after_sale_id=after_sale_id,
        # 规则 A/B 的判定依据随状态透传：品类、核销状态、收货省份、运费、物流状态。
        product_name=state.get("product_name"),
        category=state.get("category"),
        province=state.get("province"),
        order_amount=state.get("order_amount"),
        freight_amount=state.get("freight_amount"),
        weight_kg=state.get("weight_kg"),
        redeem_status=state.get("redeem_status"),
        logistics_status=state.get("logistics_status"),
        merchant_fault=bool(state.get("merchant_fault")),
    )

    # 只有「可申请退款」才进人工审批。
    # 已签收/已使用（not_eligible）、证据不足（blocked）、缺参数（needs_clarification）
    # 都应该直接回复，挂起等审批没有意义，还会占住 checkpoint。
    approval_pending = eligibility.eligibility_status == "eligible_for_application"

    _record_node_span(
        state,
        "assess_eligibility",
        "completed",
        eligibility_status=eligibility.eligibility_status,
        needs_human_approval=eligibility.needs_human_approval,
    )

    return {
        "order_id": order_id,
        "order_status": order_status,
        "signed_at": signed_at,
        "after_sale_id": after_sale_id,
        "product_name": state.get("product_name"),
        "category": state.get("category"),
        "province": state.get("province"),
        "freight_amount": state.get("freight_amount"),
        "weight_kg": state.get("weight_kg"),
        "redeem_status": state.get("redeem_status"),
        "logistics_status": state.get("logistics_status"),
        "order_amount": state.get("order_amount"),
        "merchant_fault": bool(state.get("merchant_fault")),
        "runtime_user_id": state.get("runtime_user_id", ""),
        "eligibility": eligibility,
        "approval_pending": approval_pending,
        "thread_id": state.get("thread_id", ""),
        "trace_session_id": state.get("trace_session_id"),
    }


def _pause_for_human_approval(state: RefundApprovalState) -> RefundApprovalState:
    """节点 2：暂停等待人工审批（LangGraph interrupt）。

    只有 approval_pending=True 时才会走到这个节点。
    interrupt() 抛出 GraphInterrupt，Pregel 把当前状态写入 checkpointer 后挂起；
    人工审批回调通过 Command(resume=...) 把决定送回，作为这里的返回值。
    """

    eligibility = state.get("eligibility")
    if state.get("approval_pending") and eligibility is not None:
        _record_node_span(state, "pause_for_human_approval", "waiting")
        decision = interrupt({
            "type": "human_approval_required",
            "order_id": state.get("order_id"),
            "thread_id": state.get("thread_id"),
            "eligibility_status": eligibility.eligibility_status,
            "reasons": eligibility.reasons,
        })
        _record_node_span(state, "pause_for_human_approval", "resumed")
        return {
            "approval_decision": decision if isinstance(decision, dict) else {"raw": decision},
            "trace_session_id": state.get("trace_session_id"),
        }
    return {"trace_session_id": state.get("trace_session_id")}


def _build_refund_graph(checkpointer: Any = None):
    """构建退款审批 LangGraph 图。

    条件边决定两种走向：需要人工审批 → pause 节点；否则 → END。
    checkpointer 传入 SqliteSaver 后，interrupt 才有可恢复的现场。
    """

    graph = StateGraph(RefundApprovalState)
    graph.add_node("assess_eligibility", _assess_refund_eligibility)
    graph.add_node("pause_for_human_approval", _pause_for_human_approval)
    graph.set_entry_point("assess_eligibility")

    def _route_after_assess(state: RefundApprovalState) -> str:
        if state.get("approval_pending"):
            return "pause_for_human_approval"
        return END

    # 第三个参数是路径映射：路由函数的返回值 → 实际节点名。
    graph.add_conditional_edges("assess_eligibility", _route_after_assess, {
        "pause_for_human_approval": "pause_for_human_approval",
        END: END,
    })
    graph.add_edge("pause_for_human_approval", END)

    if not _LANGGRAPH_AVAILABLE:
        return None
    return graph.compile(checkpointer=checkpointer)


# 按 DB 路径缓存编译结果：测试切库后能拿到新的 saver，不会复用旧连接。
_GRAPH_CACHE: dict[str, Any] = {}
# 显式持有连接，避免 SqliteSaver 内部连接被回收。
_CHECKPOINTER_CONNECTIONS: dict[str, sqlite3.Connection] = {}


def _build_checkpointer(db_path: str) -> Any:
    """建 SQLite checkpointer；包没装就退回无持久化（条件边仍然工作）。"""

    try:
        from langgraph.checkpoint.sqlite import SqliteSaver
    except Exception:
        return None
    try:
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(db_path, check_same_thread=False)
        saver = SqliteSaver(connection)
        saver.setup()
    except Exception:
        return None
    _CHECKPOINTER_CONNECTIONS[db_path] = connection
    return saver


def get_refund_graph():
    """按当前 DB 路径懒加载退款审批图（带 checkpoint）。"""

    if not _LANGGRAPH_AVAILABLE:
        return None
    db_path = str(settings.DB_PATH)
    cached = _GRAPH_CACHE.get(db_path)
    if cached is not None:
        return cached
    graph = _build_refund_graph(_build_checkpointer(db_path))
    if graph is not None:
        _GRAPH_CACHE[db_path] = graph
    return graph


def reset_graph_cache() -> None:
    """测试用：切库后清掉编译缓存与连接。"""

    for connection in _CHECKPOINTER_CONNECTIONS.values():
        try:
            connection.close()
        except Exception:
            pass
    _CHECKPOINTER_CONNECTIONS.clear()
    _GRAPH_CACHE.clear()


def build_thread_id(session_id: str, order_id: str | None) -> str:
    """审批线程键：会话 + 订单。

    同一会话里不同订单必须各自独立挂起，否则第二单会复用第一单的资格结论
    （checkpoint 按 thread_id 存，一个会话只有一个槽）。
    没有订单号时退回会话级（高风险分支也可能只带订单号）。

    发起（chat）与恢复（/chat/resume）必须用同一个公式，否则找不到存档。
    """

    order_id = (order_id or "").strip()
    return f"{session_id}:{order_id}" if order_id else session_id


def has_pending_approval(thread_id: str) -> bool:
    """该线程是否真的有挂起的审批（interrupt 已把状态写进 checkpoint）。

    回答文案依赖这个判断：LangGraph 不可用或 checkpointer 没建成时，图不会留下
    挂起状态，这时不能对用户说“已进入审批流程”——否则 /chat/resume 永远查不到单子。
    """

    graph = get_refund_graph()
    if graph is None:
        return False
    try:
        snapshot = graph.get_state({"configurable": {"thread_id": thread_id}})
    except Exception:  # noqa: BLE001 - 查询失败按「没有挂起」处理，不能让回答 500
        return False
    return bool(snapshot is not None and snapshot.next)


def _record_pending_request(
    *,
    thread_id: str,
    session_id: str,
    order_id: str | None,
    order_status: str | None,
    runtime_user_id: str,
    buyer_name: str,
    eligibility: HighRiskAssessment,
) -> None:
    """把挂起的审批登记进待办表，供运营/主管/测试在后台「退款审批」页处理。

    待办表是后台列表的唯一数据源（checkpoint 只能按 thread 单查，无法全量列）。
    登记失败不影响退款主流程，因此整体吞异常。
    """

    try:
        from store import refund_requests

        refund_requests.record_pending(
            thread_id=thread_id,
            session_id=session_id or thread_id,
            order_id=order_id or "",
            after_sale_id=eligibility.after_sale_id or "",
            order_status=order_status or "",
            buyer_id=runtime_user_id,
            buyer_name=buyer_name,
            eligibility_status=eligibility.eligibility_status,
            reasons=list(eligibility.reasons),
        )
    except Exception:  # noqa: BLE001 - 后台列表缺一条也不能让买家侧报错
        pass


def run_refund_approval(
    *,
    order_id: str,
    order_status: str | None,
    thread_id: str,
    signed_at: str | None = None,
    after_sale_id: str | None = None,
    runtime_user_id: str = "",
    buyer_name: str = "",
    trace_session_id: str | None = None,
    product_name: str | None = None,
    category: str | None = None,
    province: str | None = None,
    freight_amount: float | None = None,
    weight_kg: float | None = None,
    redeem_status: str | None = None,
    logistics_status: str | None = None,
    order_amount: float | None = None,
    merchant_fault: bool = False,
) -> HighRiskAssessment:
    """执行退款审批图。

    LangGraph 可用 → 跑图（需要审批会在 pause 节点中断并写入 checkpoint）
    LangGraph 不可用 → 降级为直接调 _assess_refund_eligibility

    signed_at：已签收订单的签收时间，必须透传进图——否则 7 天售后窗口
    在图路径上永远算不出来，会被误判成 not_eligible。
    after_sale_id：用户只给订单号时也要透传，否则策略层会误判成「缺编号」而反复追问。
    runtime_user_id：冻结进 state，恢复前用它复核订单归属和状态是否漂移。
    product_name / category / province / freight_amount / weight_kg / redeem_status /
    logistics_status / order_amount / merchant_fault：规则 A/B 的判定依据，
    同样必须透传进图，否则图里的资格判断和 chat() 直调结果会不一致。

    同一会话已有待审批的图时不重复发起，直接复用上次的资格结论（避免一单多审批）。
    """

    initial_state: RefundApprovalState = {
        "order_id": order_id,
        "order_status": order_status,
        "signed_at": signed_at,
        "after_sale_id": after_sale_id,
        "product_name": product_name,
        "category": category,
        "province": province,
        "freight_amount": freight_amount,
        "weight_kg": weight_kg,
        "redeem_status": redeem_status,
        "logistics_status": logistics_status,
        "order_amount": order_amount,
        "merchant_fault": merchant_fault,
        "runtime_user_id": runtime_user_id,
        "eligibility": None,
        "approval_pending": False,
        "thread_id": thread_id,
        "trace_session_id": trace_session_id,
    }

    graph = get_refund_graph()
    if graph is None:
        result_state = _assess_refund_eligibility(initial_state)
        return result_state["eligibility"]

    config = {"configurable": {"thread_id": thread_id}}

    # 已有挂起的审批：直接复用，不覆盖 checkpoint。
    snapshot = graph.get_state(config)
    if snapshot is not None and snapshot.next:
        pending = (snapshot.values or {}).get("eligibility")
        if pending is not None:
            _record_pending_request(
                thread_id=thread_id,
                session_id=trace_session_id or "",
                order_id=order_id,
                order_status=order_status,
                runtime_user_id=runtime_user_id,
                buyer_name=buyer_name,
                eligibility=pending,
            )
            return pending

    result_state = graph.invoke(initial_state, config=config)
    eligibility = result_state.get("eligibility")
    if eligibility is None:
        # interrupt 时返回的可能是挂起快照，兜底从 checkpoint 再取一次。
        snapshot = graph.get_state(config)
        eligibility = (snapshot.values or {}).get("eligibility") if snapshot else None
    if eligibility is None:
        return HighRiskAssessment(
            eligibility_status="needs_clarification",
            reasons=["退款资格判断异常，请联系客服。"],
            suggested_action="ask_clarification",
            risk_level="medium",
        )
    # 图真的停在 pause 节点：登记待办，后台按角色就能看到这一单。
    if has_pending_approval(thread_id):
        _record_pending_request(
            thread_id=thread_id,
            session_id=trace_session_id or "",
            order_id=order_id,
            order_status=order_status,
            runtime_user_id=runtime_user_id,
            buyer_name=buyer_name,
            eligibility=eligibility,
        )
    return eligibility
