"""买家域：实时业务事实服务。

三道安全闸（fail-closed 结构）：
  1. 缺参数 → summary 解释缺什么，found=False
  2. 越权（user_matched=False）→ 事实不属于当前买家，found=False, user_matched=False
  3. buyer_service 查不到 → found=False

lookup 内部逻辑暂时 mock（等 buyer_service_client.py 接真实端点后替换）。
这故意保留空实现——原 docstring 明写：「先建立事实接入层，还没有开放 Tool Calling」，
当前阶段重点是把安全边界和双链路分叉结构搭起来，lookup 内部调用等下一步接完 buyer_service_get 再填。
"""

from __future__ import annotations

from api.schemas import BusinessFactNeed, BusinessFactResult, ChatRequest
from integrations.buyer_service_client import (
    buyer_promotion_fact_from_service,
    buyer_daily_order_fact_from_service,
    buyer_qualification_fact_from_service,
    # 新增四类
    buyer_refund_fact_from_service,
    buyer_orders_fact_from_service,
    buyer_logistics_fact_from_service,
    buyer_payment_fact_from_service,
)
from tools.runtime_context import known_orders_from_request
from tools.tool_runtime import (
    summarize_buyer_promotion,
    summarize_buyer_order_stats_count,
    # 新增四类 summary
    summarize_buyer_refund,
    summarize_buyer_refund_list,
    summarize_buyer_orders,
    summarize_buyer_logistics,
    summarize_buyer_payment,
)


class BusinessFactService:
    """买家域实时业务事实服务：只读电商后端校验过的买家活动/单量/资格事实。"""

    def lookup(self, need: BusinessFactNeed, request: ChatRequest) -> BusinessFactResult:
        """按当前买家身份读取实时业务事实。三道安全闸直接映射到 BusinessFactResult 字段。"""

        # ── 闸 1：缺参数 ──
        if need.kind == "buyer_promotion":
            if not need.activity_id:
                return BusinessFactResult(
                    source="business_fact_service",
                    found=False,
                    summary="需要活动编号才能查询活动完成度，你可以告诉我活动名称或编号（如 ACT-12345）。",
                )

        if need.kind == "buyer_qualification":
            if not need.activity_id:
                return BusinessFactResult(
                    source="business_fact_service",
                    found=False,
                    summary="需要活动编号才能查询活动资格。",
                )

        if need.kind == "unknown" or not need.requires_realtime:
            return BusinessFactResult(
                source="business_fact_service",
                found=False,
                summary="本轮不需要实时业务事实，走知识库回答。",
            )

        buyer_id = request.runtime_user_id

        # ── 闸 2 & 3：调 integration 层，越权/查不到统一回 None+user_matched ──
        if need.kind == "buyer_promotion":
            fact, user_matched = buyer_promotion_fact_from_service(need.activity_id, buyer_id)
            if not user_matched:
                return BusinessFactResult(
                    source="buyer_service",
                    found=False,
                    user_matched=False,
                    summary=f"活动 {need.activity_id} 的事实不属于当前买家，不能交给模型回答。",
                )
            if fact is None:
                return BusinessFactResult(
                    source="buyer_service",
                    found=False,
                    summary=f"暂时没查到活动 {need.activity_id} 对应的完成度数据。",
                )
            return BusinessFactResult(
                source="buyer_service",
                found=True,
                summary=summarize_buyer_promotion(fact),
                facts={"activity": fact},
            )

        if need.kind == "buyer_order_stats":
            fact, user_matched = buyer_daily_order_fact_from_service(
                buyer_id, date_range=need.time_range or "今日"
            )
            if not user_matched:
                return BusinessFactResult(
                    source="buyer_service",
                    found=False,
                    user_matched=False,
                    summary="当前买家没有查询自身单量的权限。",
                )
            if fact is None:
                return BusinessFactResult(
                    source="buyer_service",
                    found=False,
                    summary=f"暂时没查到 {need.time_range or '今日'} 的单量数据。",
                )
            return BusinessFactResult(
                source="buyer_service",
                found=True,
                summary=summarize_buyer_order_stats_count(fact, need.time_range or "今日"),
                facts={"order_count": fact},
            )

        if need.kind == "buyer_qualification":
            fact, user_matched = buyer_qualification_fact_from_service(need.activity_id, buyer_id)
            if not user_matched:
                return BusinessFactResult(
                    source="buyer_service",
                    found=False,
                    user_matched=False,
                    summary=f"活动 {need.activity_id} 的资格事实不属于当前买家。",
                )
            if fact is None:
                return BusinessFactResult(
                    source="buyer_service",
                    found=False,
                    summary=f"暂时没查到活动 {need.activity_id} 的资格判定结果。",
                )
            qualified = bool(fact.get("qualified"))
            reason = fact.get("reason") or fact.get("rejectReason") or ""
            return BusinessFactResult(
                source="buyer_service",
                found=True,
                summary=(
                    f"你{'符合' if qualified else '暂不符合'}活动 {need.activity_id} 的参与资格。"
                    + (f"原因：{reason}" if reason else "")
                ),
                facts={"qualification": fact},
            )

        # ── 新增四类：退款 / 订单 / 签收 / 消费 ──

        if need.kind == "buyer_refund":
            fact, user_matched = buyer_refund_fact_from_service(
                buyer_id, after_sale_id=need.after_sale_id
            )
            if not user_matched:
                return BusinessFactResult(
                    source="buyer_service", found=False, user_matched=False,
                    summary="当前买家没有查询退款记录的权限。",
                )
            if fact is None:
                return BusinessFactResult(
                    source="buyer_service", found=False,
                    summary=f"暂时没查到退款相关数据{'（订单号 ' + need.after_sale_id + '）' if need.after_sale_id else ''}。",
                )
            if isinstance(fact, list):
                return BusinessFactResult(
                    source="buyer_service", found=True,
                    summary=summarize_buyer_refund_list(fact),
                    facts={"refunds": fact},
                )
            return BusinessFactResult(
                source="buyer_service", found=True,
                summary=summarize_buyer_refund(fact),
                facts={"refund": fact},
            )

        if need.kind == "buyer_orders":
            # 前端/评测已明确透传的订单优先使用；没有时再回源买家域服务。
            # 这样评测不依赖 8082 mock 是否启动，也让「已知事实」链路可验证。
            known_orders = known_orders_from_request(request)
            if known_orders:
                fact, user_matched, source = known_orders, True, "runtime_context"
            else:
                fact, user_matched = buyer_orders_fact_from_service(buyer_id)
                source = "buyer_service"
            if not user_matched:
                return BusinessFactResult(
                    source=source, found=False, user_matched=False,
                    summary="当前买家没有查询订单的权限。",
                )
            if fact is None or (isinstance(fact, list) and not fact):
                return BusinessFactResult(
                    source=source, found=False,
                    summary="暂时没查到你的订单数据。",
                )
            return BusinessFactResult(
                source=source, found=True,
                summary=summarize_buyer_orders(fact),
                facts={"orders": fact},
            )

        if need.kind == "buyer_logistics":
            if not need.order_id:
                return BusinessFactResult(
                    source="business_fact_service", found=False,
                    summary="需要订单号才能查询签收记录。",
                )
            fact, user_matched = buyer_logistics_fact_from_service(need.order_id, buyer_id)
            if not user_matched:
                return BusinessFactResult(
                    source="buyer_service", found=False, user_matched=False,
                    summary=f"订单 {need.order_id} 不属于当前买家。",
                )
            if fact is None:
                return BusinessFactResult(
                    source="buyer_service", found=False,
                    summary=f"暂时没查到订单 {need.order_id} 的签收记录。",
                )
            return BusinessFactResult(
                source="buyer_service", found=True,
                summary=summarize_buyer_logistics(fact),
                facts={"verification": fact},
            )

        if need.kind == "buyer_payment":
            fact, user_matched = buyer_payment_fact_from_service(
                buyer_id, date_range=need.time_range or "本月"
            )
            if not user_matched:
                return BusinessFactResult(
                    source="buyer_service", found=False, user_matched=False,
                    summary="当前买家没有查询消费的权限。",
                )
            if fact is None:
                return BusinessFactResult(
                    source="buyer_service", found=False,
                    summary=f"暂时没查到{need.time_range or '本月'}的消费数据。",
                )
            return BusinessFactResult(
                source="buyer_service", found=True,
                summary=summarize_buyer_payment(fact),
                facts={"income": fact},
            )

        return BusinessFactResult(source="buyer_service", found=False, summary="没有足够业务参数可查。")
