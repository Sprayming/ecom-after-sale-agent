r"""买家域：实时业务事实识别。

和 rag/planning.py（检索前计划）是不同职责：
- rag.planning → 产出 RetrievalPlan，决定 RAG 链走哪些主题
- tools.planning → 产出 BusinessFactNeed，决定要不要分叉到实时链

买家域关键词映射 + 参数抽取：
  - 活动完成度类 → kind=buyer_promotion
  - 今日/本周单量类 → kind=buyer_order_stats
  - 活动资格类 → kind=buyer_qualification
  - 退款进度/状态 → kind=buyer_refund
  - 订单状态 → kind=buyer_orders
  - 签收记录 → kind=buyer_logistics
  - 消费统计 → kind=buyer_payment
  - 抽 activity_id（ACT-\d+ 或 "活动\d+"），time_range（今日/本周/本月）
  - 抽 after_sale_id（订单\d+ / 8位以上数字），order_id（订单号）
"""

from __future__ import annotations

import re

from api.schemas import BusinessFactNeed, ChatRequest


# ── 关键词表：按业务场景分组，命中即走实时链 ──
_ACTIVITY_COMPLETION_TERMS = [
    "活动", "达标", "单量", "还差", "差多少", "目标", "进度", "完成度",
    "跑了多少", "跑到多少", "做了多少", "完成多少",
]
_ORDER_COUNT_TERMS = [
    "今日", "今天", "本周", "本月", "跑了多少单", "今天几单",
    "今天做了多少", "这个月跑了", "这周几单",
]
_QUALIFICATION_TERMS = [
    "资格", "能参加", "能不能进", "报名条件", "报名门槛",
    "能不能报", "能报名", "能报", "符合条件", "我符合",
]

# 纯时间单量查询词（不含"活动"的单量问法，优先级高于活动完成度）
_TIME_ORDER_TERMS = [
    "今日", "今天", "本周", "本月", "下了多少单", "今天几单",
    "今天买了多少", "这个月下了", "这周几单",
]

# 强实时完成度信号。只有"活动"两个字命中时可能是规则问题（如"活动规则是什么"），
# 交给 RAG；命中这些词说明买家在问自己的进度，缺 activity_id 也该进实时链做澄清。
_STRONG_COMPLETION_TERMS = [
    "达标", "还差", "差多少", "进度", "完成度", "目标",
]

# ── 新四类：退款/订单/签收/消费 ──
_REFUND_TERMS = [
    "退款", "退款到账", "到账了吗", "退款进度", "订单退款", "退款状态",
    "退款申请", "退款处理", "审核到哪", "处理进度", "到账没", "退款了吗",
]
_ORDER_TERMS = [
    "订单", "我的订单", "待发货", "已签收订单", "还剩几笔", "还有几笔",
    "订单状态", "订单记录",
]
_VERIFICATION_TERMS = [
    "签收", "签收记录", "签收了吗", "被签收", "签收没",
]
_INCOME_TERMS = [
    "消费", "订单消费", "本月消费", "我的消费", "消费明细",
]


def extract_activity_id(user_message: str) -> str | None:
    """从用户消息抽活动 ID。支持 ACT-12345 或 "活动12345" 两种格式。"""
    match = re.search(r"(?:ACT[_\-]?\d{3,}|活动\d{3,})", user_message, re.IGNORECASE)
    return match.group(0) if match else None


def extract_time_range(user_message: str) -> str | None:
    """从用户消息抽时间范围（今日/本周/本月）。"""
    for label in ["本月", "这周", "本周", "今日", "今天", "昨天", "最近"]:
        if label in user_message:
            return label
    return None


def extract_after_sale_id(user_message: str) -> str | None:
    """从用户消息抽订单号。支持 "订单88321" 或 8 位以上纯数字。"""
    m = re.search(r"订单\s*(\d{5,})", user_message)
    if m:
        return m.group(1)
    m = re.search(r"\b(\d{8,})\b", user_message)
    return m.group(1) if m else None


def extract_order_id(user_message: str) -> str | None:
    """从用户消息抽订单号。支持 "订单号"/"订单" 后面跟的编号（允许含连字符）。"""
    # 先试 "订单号 ORD-xxx" / "订单: ORD-xxx"
    m = re.search(r"(?:订单号|订单)\s*[:：]?\s*([A-Za-z0-9][A-Za-z0-9\-]{3,})", user_message)
    if m:
        return m.group(1)
    # 再试纯编号模式 ORD-xxx（独立出现）
    m = re.search(r"\b([A-Z]{2,}-\d{4,})\b", user_message)
    return m.group(1) if m else None


def detect_business_fact_need(request: ChatRequest) -> BusinessFactNeed:
    """判断本轮是否需要实时业务事实（买家域）。

    规则优先级（从高到低）：
    1. 资格类（带/不带 activity_id） → buyer_qualification
    2. 活动完成度（且有 activity_id） → buyer_promotion
    3. 签收记录 → buyer_logistics（先于订单，更精确）
    4. 退款类 → buyer_refund（planning.py 新增，覆盖之前 realtime_gap 的退款问题）
    5. 消费统计 → buyer_payment
    6. 订单状态 → buyer_orders
    7. 纯时间单量查询（有时间词）→ buyer_order_stats
    8. 活动完成度关键词命中但没 activity_id → 降级 buyer_order_stats 或 unknown
    9. 其他 → unknown，走 RAG 链
    """
    message = request.user_message

    activity_id = extract_activity_id(message)
    time_range = extract_time_range(message)
    after_sale_id = extract_after_sale_id(message)
    order_id = extract_order_id(message)

    # ── 最高优先：资格类（带或不带 activity_id 都可判定） ──
    if any(term in message for term in _QUALIFICATION_TERMS):
        return BusinessFactNeed(
            kind="buyer_qualification",
            requires_realtime=True,
            activity_id=activity_id,
            reason="活动资格判定依赖买家最近单量/违规记录等实时业务数据。",
        )

    # ── 活动完成度（必须有 activity_id 才走这个分支） ──
    if any(term in message for term in _ACTIVITY_COMPLETION_TERMS):
        if activity_id:
            return BusinessFactNeed(
                kind="buyer_promotion",
                requires_realtime=True,
                activity_id=activity_id,
                time_range=time_range,
                reason="活动完成度/单量进度是实时业务事实，不能从订单知识库推断。",
            )
        # 没 activity_id → 降级：如果有时间词，当纯单量查询处理
        if time_range or any(term in message for term in _TIME_ORDER_TERMS):
            return BusinessFactNeed(
                kind="buyer_order_stats",
                requires_realtime=True,
                time_range=time_range or "今日",
                reason="纯单量查询，无活动编号，按时间维度查电商系统。",
            )
        # ：买家在问自己的达标/进度但没给活动编号 → 仍然进实时链，

        # 由澄清规划器追问 activity_id，而不是悄悄降级成 RAG 规则回答。
        if any(term in message for term in _STRONG_COMPLETION_TERMS):
            return BusinessFactNeed(
                kind="buyer_promotion",
                requires_realtime=True,
                activity_id=None,
                time_range=time_range,
                reason="买家在问自己的活动进度，但没给活动编号，需要先澄清 activity_id。",
            )

    # ── 签收记录（先于退款/订单，更精确的意图） ──
    if any(term in message for term in _VERIFICATION_TERMS):
        return BusinessFactNeed(
            kind="buyer_logistics",
            requires_realtime=True,
            order_id=order_id,
            reason="签收记录是实时业务事实，必须查订单系统。",
        )

    # ── 退款类（覆盖原 realtime_gap 的退款/到账问题） ──
    if any(term in message for term in _REFUND_TERMS):
        return BusinessFactNeed(
            kind="buyer_refund",
            requires_realtime=True,
            after_sale_id=after_sale_id,
            time_range=time_range,
            reason="退款进度/到账状态是个人当前状态，知识库答不了，必须查订单系统。",
        )

    # ── 消费统计 ──
    if any(term in message for term in _INCOME_TERMS):
        return BusinessFactNeed(
            kind="buyer_payment",
            requires_realtime=True,
            time_range=time_range or "本月",
            reason="买家消费统计是实时业务事实，必须查财务系统。",
        )

    # ── 订单状态 ──
    if any(term in message for term in _ORDER_TERMS):
        return BusinessFactNeed(
            kind="buyer_orders",
            requires_realtime=True,
            order_id=order_id,
            reason="订单余额/状态是实时业务事实，必须查订单系统。",
        )

    # ── 纯时间单量查询 ──
    if any(term in message for term in _TIME_ORDER_TERMS):
        return BusinessFactNeed(
            kind="buyer_order_stats",
            requires_realtime=True,
            time_range=time_range or "今日",
            reason="买家今日/本周/本月单量属于实时业务事实，必须查电商系统。",
        )

    return BusinessFactNeed(
        kind="unknown",
        requires_realtime=False,
        reason="本轮没有识别到需要实时业务事实的买家域问题。",
    )
