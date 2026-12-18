"""买家域售后政策判断层。

设计原则：
1. 高风险动作（退款/补偿）只做"资格判断"，不执行写动作。
2. 资格判断必须同时查看：订单实时状态（工具返回）+ 售后政策依据（RAG/政策常量）。
3. 输出 HighRiskAssessment，明确列出 blocked_write_actions，让调试台和审计直接可见。
4. 任何分支都 needs_human_approval=True，因为买家域退款必须走受控审批流程。

买家域售后政策（基于 knowledge/order-refund.md）分两段：

一、通用规则（拿不到商品名/品类时沿用，保证旧调用方行为不变）
- 待发货订单：可发起仅退款申请（eligible_for_application）
- 已签收订单：签收后 168h（7 天）内可申请退货退款；超 7 天不可退（not_eligible）
- 已关闭订单：不可退（not_eligible）
- 已退款订单：已退款，不能重复申请（not_eligible）
- 无订单号/售后单号：需要澄清（needs_clarification）

二、按品类分叉（规则 A / 规则 B，配置见 config/after_sale_rules.py）
规则 A（实物商品运费与退款金额）：
- 运费按收货省份判定：江浙沪（上海/江苏/浙江）包邮，运费恒为 0；
  偏远地区（新疆/西藏/青海/内蒙古/宁夏/甘肃/海南）首重 18 元、续重 8 元/kg；
  其余地区首重 6 元、续重 2 元/kg。
- 退款只退商品金额，运费不退还；质量问题等商家责任场景运费由商家承担（可一并退）。
- 实物仍走七天无理由：签收 7 天内且不影响二次销售；已发货未签收可申请拦截退款。

规则 B（权益卡核销后不可退款）：
- 已核销的权益卡一律不可退，理由「权益卡购买后即生效，核销代表权益已使用」；
- 未核销的权益卡在有效期内可申请退款，7 天内建议全额退，超出按现有政策转人工；
- 虚拟商品无运费，freight_amount 恒为 0。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from api.schemas import Citation, HighRiskAssessment
from config.after_sale_rules import (
    PHYSICAL_REFUND_WINDOW_HOURS,
    VIRTUAL_FULL_REFUND_WINDOW_HOURS,
    classify_product_category,
    normalize_category,
    normalize_redeem_status,
    resolve_freight_amount,
)


# 买家域售后政策依据（调试台可直接展示的政策片段）。
REFUND_POLICIES: dict[str, Citation] = {
    "POLICY-ORDER-REFUND-UNSHIPPED": Citation(
        citation_id="c-order-refund-unshipped",
        source_path="knowledge/order-refund.md",
        source_title="买家订单未发货退款政策",
        chunk_id="order-refund-unshipped",
        score=1.0,
        snippet="待发货订单可以发起仅退款申请；退款必须进入审批流程，客服不得直接批准。",
    ),
    "POLICY-ORDER-REFUND-SIGNED": Citation(
        citation_id="c-order-refund-signed",
        source_path="knowledge/order-refund.md",
        source_title="买家订单签收后退货退款政策",
        chunk_id="order-refund-signed",
        score=1.0,
        snippet="已签收订单在签收后 168 小时（7 天）内可以发起退货退款申请；超过 7 天不可退。",
    ),
    "POLICY-ORDER-REFUND-CLOSED": Citation(
        citation_id="c-order-refund-closed",
        source_path="knowledge/order-refund.md",
        source_title="买家订单关闭后售后政策",
        chunk_id="order-refund-closed",
        score=1.0,
        snippet="已关闭的订单不支持申请退款。",
    ),
    "POLICY-ORDER-REFUND-REFUNDED": Citation(
        citation_id="c-order-refund-refunded",
        source_path="knowledge/order-refund.md",
        source_title="买家订单已退款政策",
        chunk_id="order-refund-refunded",
        score=1.0,
        snippet="订单已退款完成，同一订单不能重复申请退款。",
    ),
    # 规则 A：实物运费与包邮规则。
    "POLICY-ORDER-FREIGHT": Citation(
        citation_id="c-order-refund-freight",
        source_path="knowledge/order-refund.md",
        source_title="实物商品运费与包邮规则",
        chunk_id="order-refund-freight",
        score=1.0,
        snippet=(
            "实物商品运费按收货省份判定：江浙沪（上海/江苏/浙江）包邮、运费为 0；"
            "偏远地区（新疆/西藏/青海/内蒙古/宁夏/甘肃/海南）首重 18 元、续重 8 元/kg；"
            "其余地区首重 6 元、续重 2 元/kg。退款只退商品金额，运费不退还；"
            "质量问题等商家责任场景运费由商家承担。"
        ),
    ),
    # 规则 B：权益卡核销后不可退款。
    "POLICY-ORDER-VIRTUAL-REDEEMED": Citation(
        citation_id="c-order-refund-virtual-redeemed",
        source_path="knowledge/order-refund.md",
        source_title="权益卡核销后不可退款政策",
        chunk_id="order-refund-virtual-redeemed",
        score=1.0,
        snippet=(
            "权益卡购买后即生效，核销代表权益已使用，已核销的权益卡一律不可退款；"
            "未核销的权益卡在有效期内可以申请退款，7 天内建议全额退，超出按现有政策转人工处理。"
        ),
    ),
}

# 被禁止的写动作（任何高风险分支都不允许 Agent 直接执行）。
BLOCKED_WRITE_ACTIONS: list[str] = [
    "create_refund",
    "approve_refund",
    "force_refund",
    "compensate",
]

# 通用售后窗口（旧口径保留，供拿不到商品品类时使用）。
REFUND_WINDOW_HOURS = 168

# 已发货未签收的物流状态取值（事实库可能给英文或中文）。
_SHIPPED_LOGISTICS_STATUSES = {"shipped", "in_transit", "已发货", "运输中", "派送中", "intercept"}


def retrieve_refund_policy(order_status: str) -> tuple[list[Citation], str]:
    """根据订单状态读取对应的售后政策依据（通用口径，旧调用方兼容）。"""

    if order_status == "signed":
        return [REFUND_POLICIES["POLICY-ORDER-REFUND-SIGNED"]], "已签收订单退货退款政策"
    if order_status == "closed":
        return [REFUND_POLICIES["POLICY-ORDER-REFUND-CLOSED"]], "已关闭订单售后政策"
    if order_status == "refunded":
        return [REFUND_POLICIES["POLICY-ORDER-REFUND-REFUNDED"]], "已退款订单售后政策"
    return [REFUND_POLICIES["POLICY-ORDER-REFUND-UNSHIPPED"]], "待发货订单仅退款政策"


def _policy_citations(*keys: str) -> list[Citation]:
    """按顺序取政策依据，去重后返回。"""

    citations: list[Citation] = []
    for key in keys:
        citation = REFUND_POLICIES.get(key)
        if citation is not None and citation not in citations:
            citations.append(citation)
    return citations


def _within_window(signed_at: str | None, window_hours: int) -> tuple[bool | None, str | None]:
    """判断签收时间是否仍在售后窗口内。

    返回 ``(是否在窗口内, 错误原因码)``：
    - (True/False, None)：签收时间可解析；
    - (None, "SIGNED_AT_MISSING")：没给签收时间；
    - (None, "SIGNED_AT_UNPARSABLE")：签收时间无法解析。
    """

    if not signed_at:
        return None, "SIGNED_AT_MISSING"
    try:
        signed_time = datetime.fromisoformat(signed_at)
    except (ValueError, TypeError):
        return None, "SIGNED_AT_UNPARSABLE"
    return datetime.now() <= signed_time + timedelta(hours=window_hours), None


def _amount_fields(
    *,
    category: str,
    order_amount: float | None,
    province: str | None,
    freight_amount: float | None,
    weight_kg: float | None,
    merchant_fault: bool,
) -> tuple[str, float, bool, float, float]:
    """计算金额字段：(运费区域, 运费金额, 运费是否可退, 商品金额, 可退总额)。

    虚拟商品无运费；实物商品退款默认只退商品金额，商家责任场景才把运费一并退还。
    """

    product_amount = round(max(float(order_amount or 0.0), 0.0), 2)
    if category == "virtual":
        # 权益卡是虚拟权益，不存在运费，金额拆分只保留商品金额。
        return "virtual", 0.0, False, product_amount, product_amount

    region, freight = resolve_freight_amount(province, freight_amount, weight_kg)
    freight_refundable = bool(merchant_fault and freight > 0)
    refund_amount = round(product_amount + (freight if freight_refundable else 0.0), 2)
    return region, freight, freight_refundable, product_amount, refund_amount


def assess_refund_boundary(
    order_status: str | None,
    signed_at: str | None,
    order_id: str | None = None,
    after_sale_id: str | None = None,
    *,
    product_name: str | None = None,
    category: str | None = None,
    province: str | None = None,
    order_amount: float | None = None,
    freight_amount: float | None = None,
    weight_kg: float | None = None,
    redeem_status: str | None = None,
    logistics_status: str | None = None,
    merchant_fault: bool = False,
) -> HighRiskAssessment:
    """判断买家订单退款的资格和边界。

    Args:
        order_status: 订单状态（unshipped/shipped/signed/closed/refunded），None 表示没查到。
        signed_at: 签收时间 ISO 字符串（order_status=signed 时用）。
        order_id: 订单号。
        after_sale_id: 售后单号（已有售后单时透传，用于幂等和归属复核）。
        product_name: 商品名，用于按关键字识别 virtual/physical。
        category: 外部已识别好的品类（优先级高于商品名识别）。
        province: 收货省份，用于判定包邮/偏远/标准运费。
        order_amount: 订单商品金额（不含运费）。
        freight_amount: 事实库给出的运费；不传则按省份+重量现算。
        weight_kg: 商品重量（kg），用于算续重。
        redeem_status: 权益卡核销状态（redeemed/unredeemed/unknown）。
        logistics_status: 物流状态（not_shipped/shipped/signed 等）。
        merchant_fault: 是否商家责任（质量问题等），为 True 时运费由商家承担。

    Returns:
        HighRiskAssessment：资格判断结果，永远带 blocked_write_actions 与可解释字段。
    """

    action_type: Literal["refund", "compensation", "unknown"] = "refund"

    # 没订单号也没售后单号 → 需要澄清
    if not order_id and not after_sale_id:
        return HighRiskAssessment(
            action_type=action_type,
            order_id=order_id,
            after_sale_id=after_sale_id,
            eligibility_status="needs_clarification",
            risk_level="high",
            needs_human_approval=True,
            evidence_checklist=[],
            policy_basis=[],
            reasons=["高风险退款必须先提供订单号或售后单号，不能只凭一句自然语言执行。"],
            blocked_write_actions=BLOCKED_WRITE_ACTIONS,
            reason_code="MISSING_ORDER_ID",
        )

    # 没查到订单状态 → blocked
    if order_status is None:
        return HighRiskAssessment(
            action_type=action_type,
            order_id=order_id,
            after_sale_id=after_sale_id,
            eligibility_status="blocked",
            risk_level="high",
            needs_human_approval=True,
            evidence_checklist=["订单状态未获取"],
            policy_basis=[],
            reasons=["当前没有拿到可信的订单状态事实，不能执行退款。"],
            blocked_write_actions=BLOCKED_WRITE_ACTIONS,
            reason_code="ORDER_STATUS_UNKNOWN",
        )

    # 品类识别：显式传入的品类优先，其次按商品名关键字映射，都不命中 → unknown（走通用规则）。
    resolved_category = normalize_category(category) or classify_product_category(product_name)
    resolved_redeem = (
        "not_applicable" if resolved_category == "physical" else normalize_redeem_status(redeem_status)
    )
    freight_region, freight, freight_refundable, product_amount, refund_amount = _amount_fields(
        category=resolved_category,
        order_amount=order_amount,
        province=province,
        freight_amount=freight_amount,
        weight_kg=weight_kg,
        merchant_fault=merchant_fault,
    )

    def _result(
        *,
        eligible: bool,
        reasons: list[str],
        evidence: list[str],
        citations: list[Citation],
        reason_code: str,
    ) -> HighRiskAssessment:
        """统一装配结果，保证两条规则的字段口径完全一致。"""

        return HighRiskAssessment(
            action_type=action_type,
            order_id=order_id,
            after_sale_id=after_sale_id,
            eligibility_status="eligible_for_application" if eligible else "not_eligible",
            risk_level="high",
            needs_human_approval=True,
            evidence_checklist=evidence,
            policy_basis=citations,
            reasons=reasons,
            blocked_write_actions=BLOCKED_WRITE_ACTIONS,
            category=resolved_category,
            redeem_status=resolved_redeem,
            reason_code=reason_code,
            freight_region=freight_region,
            freight_amount=freight,
            freight_refundable=freight_refundable,
            product_amount=product_amount,
            # 不可退场景不承诺金额，统一归零。
            refund_amount=refund_amount if eligible else 0.0,
        )

    evidence = ["订单状态", "售后政策依据", "商品品类"]

    # ── 规则 B：虚拟权益卡 ──
    if resolved_category == "virtual":
        evidence.append("权益卡核销状态")
        if order_status == "closed":
            return _result(
                eligible=False,
                reasons=["订单已关闭，不可申请退款。"],
                evidence=evidence,
                citations=_policy_citations("POLICY-ORDER-REFUND-CLOSED"),
                reason_code="ORDER_CLOSED",
            )
        if order_status == "refunded":
            return _result(
                eligible=False,
                reasons=["订单已退款完成，同一订单不能重复申请退款。"],
                evidence=evidence,
                citations=_policy_citations("POLICY-ORDER-REFUND-REFUNDED"),
                reason_code="ORDER_REFUNDED",
            )
        # 已核销的权益卡一律不可退——这是规则 B 的硬边界。
        if resolved_redeem == "redeemed":
            return _result(
                eligible=False,
                reasons=[
                    "权益卡购买后即生效，核销代表权益已使用，已核销的权益卡不支持退款。",
                ],
                evidence=evidence + ["核销记录"],
                citations=_policy_citations("POLICY-ORDER-VIRTUAL-REDEEMED"),
                reason_code="VIRTUAL_REDEEMED",
            )
        if order_status not in ("unshipped", "shipped", "signed"):
            return _result(
                eligible=False,
                reasons=[f"订单状态 {order_status} 不支持退款。"],
                evidence=evidence,
                citations=_policy_citations("POLICY-ORDER-VIRTUAL-REDEEMED"),
                reason_code="ORDER_STATUS_UNSUPPORTED",
            )
        # 未核销（或没有核销记录）：有效期内可申请退款，7 天内建议全额退。
        within, error_code = _within_window(signed_at, VIRTUAL_FULL_REFUND_WINDOW_HOURS)
        if within is False:
            return _result(
                eligible=False,
                reasons=[
                    "权益卡尚未核销，但已超过 7 天全额退款窗口，按现有政策需转人工核实处理。",
                ],
                evidence=evidence,
                citations=_policy_citations("POLICY-ORDER-VIRTUAL-REDEEMED"),
                reason_code="VIRTUAL_WINDOW_EXPIRED",
            )
        if error_code:
            evidence.append("签收/生效时间缺失")
        redeem_note = (
            "未查询到核销记录，按未核销处理，最终以权益系统核销记录为准。"
            if resolved_redeem == "unknown"
            else "该权益卡尚未核销。"
        )
        return _result(
            eligible=True,
            reasons=[
                f"{redeem_note}权益卡在有效期内可以申请退款，7 天内建议全额退，"
                f"退款金额 {product_amount} 元（虚拟商品无运费）。"
            ],
            evidence=evidence,
            citations=_policy_citations("POLICY-ORDER-VIRTUAL-REDEEMED"),
            reason_code="OK_VIRTUAL_UNREDEEMED",
        )

    # ── 规则 A：实物商品 ──
    if resolved_category == "physical":
        if province:
            evidence.append("收货省份")
        evidence.append("运费")
        if order_status == "closed":
            return _result(
                eligible=False,
                reasons=["订单已关闭，不可申请退款。"],
                evidence=evidence,
                citations=_policy_citations("POLICY-ORDER-REFUND-CLOSED"),
                reason_code="ORDER_CLOSED",
            )
        if order_status == "refunded":
            return _result(
                eligible=False,
                reasons=["订单已退款完成，同一订单不能重复申请退款。"],
                evidence=evidence,
                citations=_policy_citations("POLICY-ORDER-REFUND-REFUNDED"),
                reason_code="ORDER_REFUNDED",
            )

        # 运费说明：包邮区 / 偏远 / 标准，口径直接写进回答理由，Agent 不用再猜。
        if freight_region == "free":
            freight_text = f"收货地 {province} 属于江浙沪包邮区，运费 0 元。"
        elif freight_region == "virtual":
            freight_text = ""
        elif freight_region == "unknown":
            freight_text = "当前没拿到收货省份，运费需人工核实。"
        else:
            freight_text = f"收货地 {province} 运费 {freight} 元。"
        freight_refund_text = (
            f"本次属于商家责任，运费 {freight} 元由商家承担，可一并退还，合计 {refund_amount} 元。"
            if freight_refundable
            else "退款只退商品金额，运费不退还。"
        )
        amount_text = f"商品金额 {product_amount} 元；{freight_refund_text}"

        # 已发货未签收：可申请拦截退款（不承诺一定拦截成功）。
        logistics = str(logistics_status or "").strip().lower()
        if order_status == "shipped" or logistics in _SHIPPED_LOGISTICS_STATUSES:
            if order_status != "signed":
                return _result(
                    eligible=True,
                    reasons=[
                        "订单已发货但尚未签收，可以申请拦截退款，拦截结果以物流回传为准。"
                        f"{amount_text}" + (f"（{freight_text}）" if freight_text else ""),
                    ],
                    evidence=evidence,
                    citations=_policy_citations(
                        "POLICY-ORDER-REFUND-UNSHIPPED", "POLICY-ORDER-FREIGHT"
                    ),
                    reason_code="OK_PHYSICAL_INTERCEPT",
                )

        if order_status == "unshipped":
            return _result(
                eligible=True,
                reasons=[
                    "订单尚未发货，可以发起仅退款申请。"
                    f"{amount_text}" + (f"（{freight_text}）" if freight_text else "")
                ],
                evidence=evidence,
                citations=_policy_citations(
                    "POLICY-ORDER-REFUND-UNSHIPPED", "POLICY-ORDER-FREIGHT"
                ),
                reason_code="OK_UNSHIPPED_REFUND",
            )

        if order_status == "signed":
            within, error_code = _within_window(signed_at, PHYSICAL_REFUND_WINDOW_HOURS)
            if error_code == "SIGNED_AT_MISSING":
                return _result(
                    eligible=False,
                    reasons=["订单已签收，但未获取到签收时间，建议转人工核实。"],
                    evidence=evidence,
                    citations=_policy_citations("POLICY-ORDER-REFUND-SIGNED"),
                    reason_code="SIGNED_AT_MISSING",
                )
            if error_code == "SIGNED_AT_UNPARSABLE":
                return _result(
                    eligible=False,
                    reasons=["订单已签收，但签收时间无法解析，建议转人工核实。"],
                    evidence=evidence,
                    citations=_policy_citations("POLICY-ORDER-REFUND-SIGNED"),
                    reason_code="SIGNED_AT_UNPARSABLE",
                )
            if within is False:
                return _result(
                    eligible=False,
                    reasons=[
                        f"订单已于 {signed_at} 签收，已超过签收后 7 天无理由售后窗口，不可退。",
                    ],
                    evidence=evidence,
                    citations=_policy_citations("POLICY-ORDER-REFUND-SIGNED"),
                    reason_code="PHYSICAL_WINDOW_EXPIRED",
                )
            return _result(
                eligible=True,
                reasons=[
                    f"订单已于 {signed_at} 签收，在签收后 7 天内且不影响二次销售，"
                    f"可以申请退货退款（七天无理由）。{amount_text}"
                    + (f"（{freight_text}）" if freight_text else ""),
                ],
                evidence=evidence + ["签收时间"],
                citations=_policy_citations(
                    "POLICY-ORDER-REFUND-SIGNED", "POLICY-ORDER-FREIGHT"
                ),
                reason_code="OK_PHYSICAL_SEVEN_DAY",
            )

        return _result(
            eligible=False,
            reasons=[f"订单状态 {order_status} 不支持退款。"],
            evidence=evidence,
            citations=_policy_citations("POLICY-ORDER-REFUND-SIGNED", "POLICY-ORDER-FREIGHT"),
            reason_code="ORDER_STATUS_UNSUPPORTED",
        )

    # ── 品类无法识别：完全沿用旧的通用规则，保证既有调用方行为不变 ──
    citations, _policy_name = retrieve_refund_policy(order_status)
    reasons: list[str] = []
    eligible = False
    reason_code = "ORDER_STATUS_UNSUPPORTED"

    if order_status == "unshipped":
        eligible = True
        reason_code = "OK_UNSHIPPED_REFUND"
        reasons.append("订单尚未发货，可以发起仅退款申请；但必须进入审批流程，客服不会直接批准。")
    elif order_status == "signed":
        if signed_at:
            try:
                signed_time = datetime.fromisoformat(signed_at)
                deadline = signed_time + timedelta(hours=REFUND_WINDOW_HOURS)
                if datetime.now() <= deadline:
                    eligible = True
                    reason_code = "OK_SIGNED_WITHIN_WINDOW"
                    reasons.append(
                        f"订单已于 {signed_at} 签收，在 7 天售后窗口内，可以发起退货退款申请。"
                    )
                    evidence.append("签收时间")
                else:
                    reason_code = "PHYSICAL_WINDOW_EXPIRED"
                    reasons.append(
                        f"订单已于 {signed_at} 签收，已超过 7 天售后窗口，不可退。"
                    )
            except (ValueError, TypeError):
                reason_code = "SIGNED_AT_UNPARSABLE"
                reasons.append("订单已签收，但签收时间无法解析，建议转人工核实。")
        else:
            reason_code = "SIGNED_AT_MISSING"
            reasons.append("订单已签收，但未获取到签收时间，建议转人工核实。")
    elif order_status == "closed":
        reason_code = "ORDER_CLOSED"
        reasons.append("订单已关闭，不可申请退款。")
    elif order_status == "refunded":
        reason_code = "ORDER_REFUNDED"
        reasons.append("订单已退款完成，同一订单不能重复申请退款。")
    else:
        reasons.append(f"订单状态 {order_status} 不支持退款。")

    return HighRiskAssessment(
        action_type=action_type,
        order_id=order_id,
        after_sale_id=after_sale_id,
        eligibility_status="eligible_for_application" if eligible else "not_eligible",
        risk_level="high",
        needs_human_approval=True,
        evidence_checklist=evidence,
        policy_basis=citations,
        reasons=reasons,
        blocked_write_actions=BLOCKED_WRITE_ACTIONS,
        category=resolved_category,
        redeem_status=resolved_redeem,
        reason_code=reason_code,
        freight_region=freight_region,
        freight_amount=freight,
        freight_refundable=freight_refundable,
        product_amount=product_amount,
        refund_amount=refund_amount if eligible else 0.0,
    )
