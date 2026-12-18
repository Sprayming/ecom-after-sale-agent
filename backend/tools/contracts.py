"""买家域：工具契约注册表。

模型看到的是工具名、描述和参数 schema，真正执行仍由后端 execute_tool_action 控制。
形状定义（ToolSpec）在 api/schemas.py，这里放具体工具清单。

7 个买家域只读工具：
  - get_promotion_progress: 促销活动完成度（达标/未达标/差几单）
  - get_buyer_order_count: 今日/本周/本月成交单量
  - get_promotion_qualification: 促销活动参与资格
  - get_refund_status: 售后单退款进度/到账状态
  - get_order_status: 订单列表/待发货、已签收、已关闭、已退款
  - get_logistics_record: 订单物流签收记录
  - get_payment_summary: 支付与消费汇总（含退款金额占比）
"""

from __future__ import annotations

from api.schemas import ToolSpec


TOOL_SPECS: dict[str, ToolSpec] = {
    "get_promotion_progress": ToolSpec(
        name="get_promotion_progress",
        description="查询当前买家在某个促销活动中的完成度（目标单量、已完成单量、是否达标）。只能查当前买家自己的活动。",
        required=["activity_id"],
        parameters_schema={"activity_id": "活动编号，例如 ACT-12345 或 活动12345"},
        domain="promotion",
        read_only=True,
        risk_level="low",
        boundary=[
            "只能查当前买家自己的活动完成度，不能查其他买家。",
            "只返回统计事实，不修改活动、不发放优惠。",
        ],
        resource_uris=["resource://buyer/tools/promotion-progress-boundary"],
        prompt_ids=["prompt://buyer/tool-observation"],
    ),
    "get_buyer_order_count": ToolSpec(
        name="get_buyer_order_count",
        description="查询当前买家今日/本周/本月成交的订单笔数。只能查当前买家自己的数据。",
        required=[],
        parameters_schema={"time_range": "时间范围，可选值：今日/本周/本月，默认今日"},
        domain="order",
        read_only=True,
        risk_level="low",
        boundary=[
            "只能查当前买家自己的单量，不能按买家 ID 批量查询。",
            "只返回统计事实，不改订单状态、不发起退款。",
        ],
        resource_uris=["resource://buyer/tools/order-count-boundary"],
        prompt_ids=["prompt://buyer/tool-observation"],
    ),
    "get_promotion_qualification": ToolSpec(
        name="get_promotion_qualification",
        description="查询当前买家是否符合某个促销活动的参与资格及原因。只能查当前买家自己的资格。",
        required=["activity_id"],
        parameters_schema={"activity_id": "活动编号，例如 ACT-12345"},
        domain="promotion",
        read_only=True,
        risk_level="low",
        boundary=[
            "只判断资格，不替买家报名、不直接发放优惠。",
            "只能查当前买家自己的资格，不能查其他买家。",
        ],
        resource_uris=["resource://buyer/tools/promotion-qualification-boundary"],
        prompt_ids=["prompt://buyer/tool-observation"],
    ),
    "get_refund_status": ToolSpec(
        name="get_refund_status",
        description="查询当前买家的售后单退款进度或到账状态（只读，不创建退款申请）。可不传售后单号，默认返回最近三条售后单。",
        required=[],
        parameters_schema={"after_sale_id": "售后单号（可选），例如 AS-88321 或 8 位以上数字"},
        domain="refund",
        read_only=True,
        risk_level="medium",
        boundary=[
            "只读查询，绝对不能创建退款、批准退款或修改退款状态。",
            "只能查当前买家自己的售后单。",
        ],
        resource_uris=["resource://buyer/tools/refund-status-boundary"],
        prompt_ids=["prompt://buyer/tool-observation"],
    ),
    "get_order_status": ToolSpec(
        name="get_order_status",
        description="查询当前买家名下的订单列表及状态（待发货/已签收/已关闭/已退款）。只能查当前买家自己的订单。",
        required=[],
        parameters_schema={"status": "订单状态过滤（可选）：unshipped/signed/closed/refunded"},
        domain="order",
        read_only=True,
        risk_level="medium",
        boundary=[
            "只读查询，不能取消订单、发货、确认收货或发起退款。",
            "只能查当前买家自己的订单，不返回支付卡号和买家 ID。",
        ],
        resource_uris=["resource://buyer/tools/order-status-boundary"],
        prompt_ids=["prompt://buyer/tool-observation"],
    ),
    "get_logistics_record": ToolSpec(
        name="get_logistics_record",
        description="查询某个订单的物流与签收记录（发货时间、签收时间、签收状态）。只能查当前买家自己的订单。",
        required=["order_id"],
        parameters_schema={"order_id": "订单号，例如 ORD-001"},
        domain="logistics",
        read_only=True,
        risk_level="low",
        boundary=[
            "只能查当前买家自己订单的签收记录。",
            "只读查询，不能补录签收、撤销签收或修改签收时间。",
        ],
        resource_uris=["resource://buyer/tools/logistics-record-boundary"],
        prompt_ids=["prompt://buyer/tool-observation"],
    ),
    "get_payment_summary": ToolSpec(
        name="get_payment_summary",
        description="查询当前买家今日/本周/本月的支付汇总（消费金额、订单笔数、退款金额及占比）。只能查当前买家自己的账目。",
        required=[],
        parameters_schema={"time_range": "时间范围，可选值：今日/本周/本月，默认本月"},
        domain="payment",
        read_only=True,
        risk_level="low",
        boundary=[
            "只能查当前买家自己的支付汇总，不能查询其他买家或店铺汇总。",
            "只读查询，不能提现、转账或修改结算金额。",
        ],
        resource_uris=["resource://buyer/tools/payment-summary-boundary"],
        prompt_ids=["prompt://buyer/tool-observation"],
    ),
}
