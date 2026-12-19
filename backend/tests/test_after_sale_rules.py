"""售后新规则（规则 A 实物运费 / 规则 B 权益卡核销不可退）验证。

覆盖四层：
1. 配置层：商品品类识别、运费区域与首重/续重计算；
2. 政策层：按品类分叉的退款资格判断（含退款金额拆分与运费是否可退）；
3. 事实层：buyer_facts 种子数据是否体现两条规则（包邮/偏远运费/已核销拒退）；
4. 图路径：LangGraph 资格节点把规则字段透传进政策层，结论与 chat 直调一致。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

import pytest

from config.after_sale_rules import (
    classify_product_category,
    compute_freight,
    resolve_freight_region,
)
from policies.refund_policy import assess_refund_boundary


def _hours_ago(hours: int) -> str:
    """与 refund_policy 同口径的本地时间字符串（不带时区）。"""

    return (datetime.now() - timedelta(hours=hours)).replace(microsecond=0).isoformat(sep=" ")


# ---------------------------------------------------------------------------
# 1. 配置层：品类识别与运费表
# ---------------------------------------------------------------------------


def test_classify_virtual_cards():
    """免佣/飞涨/周卡/月卡 → virtual（权益卡）。"""

    assert classify_product_category("免佣卡（7天）") == "virtual"
    assert classify_product_category("飞涨卡（30天）") == "virtual"
    assert classify_product_category("周卡（7天）") == "virtual"
    assert classify_product_category("月卡（30天）") == "virtual"


def test_classify_physical_goods():
    """玻璃水/毛巾/手机支架/机油 → physical（实物商品）。"""

    assert classify_product_category("玻璃水 2L 装") == "physical"
    assert classify_product_category("超细纤维毛巾三件套") == "physical"
    assert classify_product_category("车载手机支架") == "physical"
    assert classify_product_category("全合成机油 4L") == "physical"


def test_classify_unknown_without_keywords():
    """没有关键字（或没给商品名）→ unknown，交回通用规则。"""

    assert classify_product_category("生鲜套餐（7天装）") == "unknown"
    assert classify_product_category(None) == "unknown"


def test_freight_region_judgement():
    """上海/江苏/浙江（含江浙沪）包邮；指定偏远省份走偏远价；其余走标准价。"""

    assert resolve_freight_region("上海市") == "free"
    assert resolve_freight_region("江苏") == "free"
    assert resolve_freight_region("浙江省") == "free"
    assert resolve_freight_region("江浙沪") == "free"
    assert resolve_freight_region("新疆维吾尔自治区") == "remote"
    assert resolve_freight_region("西藏") == "remote"
    assert resolve_freight_region("海南") == "remote"
    assert resolve_freight_region("山东") == "standard"
    assert resolve_freight_region("") == "unknown"


def test_freight_amount_by_region_and_weight():
    """江浙沪恒为 0；偏远首重 18 + 续重 8/kg；其余首重 6 + 续重 2/kg。"""

    # 江浙沪包邮：无论多重都是 0。
    assert compute_freight("上海", 5.0) == 0.0
    # 偏远地区：1kg=18；4kg=18+8*3=42；3.2kg 向上取整 4kg 同样 42。
    assert compute_freight("新疆", 1.0) == 18.0
    assert compute_freight("新疆", 4.0) == 42.0
    assert compute_freight("西藏", 3.2) == 42.0
    # 标准地区：1kg=6；2.5kg 向上取整 3kg = 6+2*2=10。
    assert compute_freight("山东", 1.0) == 6.0
    assert compute_freight("山东", 2.5) == 10.0


# ---------------------------------------------------------------------------
# 2. 政策层：规则 B（权益卡核销）
# ---------------------------------------------------------------------------


def test_redeemed_virtual_card_is_not_refundable():
    """已核销权益卡：一律不可退，理由必须说明「核销代表权益已使用」。"""

    result = assess_refund_boundary(
        order_status="signed",
        signed_at=_hours_ago(2),
        order_id="ORD-5001",
        product_name="免佣卡（7天）",
        province="上海",
        order_amount=29.9,
        redeem_status="redeemed",
    )

    assert result.eligibility_status == "not_eligible"
    assert result.category == "virtual"
    assert result.redeem_status == "redeemed"
    assert result.reason_code == "VIRTUAL_REDEEMED"
    assert any("核销代表权益已使用" in reason for reason in result.reasons)
    # 不可退场景不承诺金额。
    assert result.refund_amount == 0.0
    # 虚拟商品无运费。
    assert result.freight_amount == 0.0
    assert result.freight_refundable is False


def test_unredeemed_virtual_card_is_refundable_within_window():
    """未核销权益卡：7 天内可退，退款金额只含商品金额。"""

    result = assess_refund_boundary(
        order_status="signed",
        signed_at=_hours_ago(24),
        order_id="ORD-5009",
        product_name="月卡（30天）",
        province="上海",
        order_amount=39.0,
        redeem_status="unredeemed",
    )

    assert result.eligibility_status == "eligible_for_application"
    assert result.reason_code == "OK_VIRTUAL_UNREDEEMED"
    assert result.product_amount == 39.0
    assert result.freight_amount == 0.0
    assert result.refund_amount == 39.0


def test_unredeemed_virtual_card_beyond_window_needs_manual():
    """未核销但超过 7 天全额退款窗口 → 不可直接退，转人工按现有政策。"""

    result = assess_refund_boundary(
        order_status="signed",
        signed_at=_hours_ago(240),
        order_id="ORD-5010",
        product_name="飞涨卡（30天）",
        province="北京",
        order_amount=49.0,
        redeem_status="unredeemed",
    )

    assert result.eligibility_status == "not_eligible"
    assert result.reason_code == "VIRTUAL_WINDOW_EXPIRED"


# ---------------------------------------------------------------------------
# 3. 政策层：规则 A（实物七天无理由 + 运费）
# ---------------------------------------------------------------------------


def test_physical_seven_day_with_free_shipping():
    """江浙沪实物：签收 7 天内可退，运费 0，只退商品金额。"""

    result = assess_refund_boundary(
        order_status="signed",
        signed_at=_hours_ago(24),
        order_id="ORD-5003",
        product_name="玻璃水 2L 装",
        province="上海",
        order_amount=25.9,
        freight_amount=0.0,
        weight_kg=2.0,
    )

    assert result.eligibility_status == "eligible_for_application"
    assert result.category == "physical"
    assert result.reason_code == "OK_PHYSICAL_SEVEN_DAY"
    assert result.freight_region == "free"
    assert result.freight_amount == 0.0
    assert result.freight_refundable is False
    assert result.product_amount == 25.9
    assert result.refund_amount == 25.9


def test_physical_freight_not_refunded():
    """偏远地区实物：运费 42 元不退还，退款金额只等于商品金额。"""

    result = assess_refund_boundary(
        order_status="signed",
        signed_at=_hours_ago(24),
        order_id="ORD-5004",
        product_name="全合成机油 4L",
        province="新疆",
        order_amount=199.0,
        freight_amount=42.0,
        weight_kg=4.0,
    )

    assert result.eligibility_status == "eligible_for_application"
    assert result.freight_region == "remote"
    assert result.freight_amount == 42.0
    assert result.freight_refundable is False
    assert result.refund_amount == 199.0
    assert any("运费不退还" in reason for reason in result.reasons)


def test_physical_freight_refunded_when_merchant_fault():
    """商家责任（质量问题）场景：运费由商家承担，可随商品金额一并退还。"""

    result = assess_refund_boundary(
        order_status="signed",
        signed_at=_hours_ago(24),
        order_id="ORD-5004",
        product_name="全合成机油 4L",
        province="新疆",
        order_amount=199.0,
        freight_amount=42.0,
        weight_kg=4.0,
        merchant_fault=True,
    )

    assert result.eligibility_status == "eligible_for_application"
    assert result.freight_refundable is True
    assert result.refund_amount == 241.0


def test_physical_beyond_seven_days_is_not_refundable():
    """实物签收超过 7 天：不可退（七天无理由窗口结束）。"""

    result = assess_refund_boundary(
        order_status="signed",
        signed_at=_hours_ago(200),
        order_id="ORD-5006",
        product_name="超细纤维毛巾三件套",
        province="江苏",
        order_amount=29.9,
        weight_kg=1.0,
    )

    assert result.eligibility_status == "not_eligible"
    assert result.reason_code == "PHYSICAL_WINDOW_EXPIRED"


def test_physical_shipped_not_signed_can_intercept():
    """实物已发货未签收：可申请拦截退款。"""

    result = assess_refund_boundary(
        order_status="shipped",
        signed_at=None,
        order_id="ORD-5005",
        product_name="车载手机支架",
        province="甘肃",
        order_amount=39.0,
        weight_kg=1.0,
        logistics_status="shipped",
    )

    assert result.eligibility_status == "eligible_for_application"
    assert result.reason_code == "OK_PHYSICAL_INTERCEPT"
    assert result.freight_amount == 18.0


def test_physical_unshipped_only_refunds_product_amount():
    """实物未发货：仅退款，运费不计入退款金额。"""

    result = assess_refund_boundary(
        order_status="unshipped",
        signed_at=None,
        order_id="ORD-5008",
        product_name="玻璃水 4L 装",
        province="西藏",
        order_amount=35.9,
        weight_kg=4.0,
    )

    assert result.eligibility_status == "eligible_for_application"
    assert result.reason_code == "OK_UNSHIPPED_REFUND"
    assert result.freight_amount == 42.0
    assert result.refund_amount == 35.9


def test_unknown_category_keeps_legacy_behaviour():
    """拿不到商品名/品类：退回通用规则，行为与改造前一致。"""

    result = assess_refund_boundary(
        order_status="signed",
        signed_at=_hours_ago(24),
        order_id="ORD-1002",
    )

    assert result.eligibility_status == "eligible_for_application"
    assert result.category == "unknown"
    assert result.reason_code == "OK_SIGNED_WITHIN_WINDOW"
    # 没有商品金额时不虚构金额。
    assert result.refund_amount == 0.0


# ---------------------------------------------------------------------------
# 4. 事实层：buyer_facts 种子数据体现两条规则
# ---------------------------------------------------------------------------


@pytest.fixture()
def facts_db(tmp_path):
    """在临时目录重建事实库，不碰运行时的 backend/data/buyer_facts.db。"""

    from buyer_service_mock import ensure_facts_db

    return ensure_facts_db(tmp_path / "buyer_facts.db")


def _query(path, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    conn = sqlite3.connect(path)
    try:
        conn.row_factory = sqlite3.Row
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def test_seed_free_shipping_orders(facts_db):
    """江浙沪订单运费为 0，偏远订单运费大于 0。"""

    free_orders = _query(
        facts_db,
        "SELECT order_id, freight_amount, receiver_province FROM orders"
        " WHERE receiver_province IN ('上海', '江苏', '浙江') AND product_name LIKE '%玻璃水%'",
    )
    assert [row["order_id"] for row in free_orders] == ["ORD-5003"]
    assert all(row["freight_amount"] == 0 for row in free_orders)

    remote = _query(
        facts_db,
        "SELECT order_id, freight_amount, receiver_province FROM orders"
        " WHERE receiver_province IN ('新疆', '西藏') ORDER BY order_id",
    )
    assert [row["order_id"] for row in remote] == ["ORD-5004", "ORD-5008"]
    assert all(row["freight_amount"] > 0 for row in remote)


def test_seed_freight_matches_rule_formula(facts_db):
    """种子运费必须与 compute_freight 口径完全一致（避免手工写死漂移）。"""

    rows = _query(
        facts_db,
        "SELECT order_id, product_name, receiver_province, weight_kg, freight_amount FROM orders",
    )
    assert rows
    for row in rows:
        if classify_product_category(row["product_name"]) != "physical":
            continue
        expected = compute_freight(row["receiver_province"], row["weight_kg"])
        assert row["freight_amount"] == expected, row["order_id"]


def test_seed_redeemed_card_refund_rejected(facts_db):
    """已核销卡的退款申请在售后单里被驳回，理由与新规则一致。"""

    rows = _query(
        facts_db,
        "SELECT o.order_id, o.product_name, o.redeem_status, a.status, a.reject_reason"
        " FROM orders o JOIN after_sales a ON a.order_id = o.order_id"
        " WHERE o.order_id = 'ORD-5001'",
    )
    assert len(rows) == 1
    row = rows[0]
    assert classify_product_category(row["product_name"]) == "virtual"
    assert row["redeem_status"] == "redeemed"
    assert row["status"] == "rejected"
    assert "核销代表权益已使用" in row["reject_reason"]


def test_seed_unredeemed_card_has_pending_refund(facts_db):
    """未核销权益卡在种子里有一笔处理中的退款申请（可退的对照样本）。"""

    rows = _query(
        facts_db,
        "SELECT o.redeem_status, a.status FROM orders o"
        " JOIN after_sales a ON a.order_id = o.order_id"
        " WHERE o.order_id = 'ORD-5002'",
    )
    assert rows and rows[0]["redeem_status"] == "unredeemed"
    assert rows[0]["status"] == "processing"


# ---------------------------------------------------------------------------
# 5. 图路径：资格节点透传规则字段
# ---------------------------------------------------------------------------


def test_graph_node_passes_rule_fields_to_policy():
    """LangGraph 资格节点必须把品类/核销状态透传进政策层，否则图与直调结论会分叉。"""

    from workflows.after_sale_graph import _assess_refund_eligibility

    state = {
        "order_id": "ORD-5001",
        "order_status": "signed",
        "signed_at": _hours_ago(2),
        "product_name": "免佣卡（7天）",
        "province": "上海",
        "order_amount": 29.9,
        "redeem_status": "redeemed",
        "runtime_user_id": "buyer-1",
        "thread_id": "sess-rule",
    }
    result = _assess_refund_eligibility(state)
    assessment = result["eligibility"]

    assert assessment is not None
    assert assessment.category == "virtual"
    assert assessment.reason_code == "VIRTUAL_REDEEMED"
    # 已核销不可退：不进入审批挂起。
    assert result["approval_pending"] is False
