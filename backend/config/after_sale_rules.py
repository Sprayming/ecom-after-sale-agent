"""买家域售后规则配置：商品品类识别 + 实物运费计算。

本模块是规则 A（实物运费）与规则 B（权益卡核销后不可退款）的唯一配置来源，
供三处复用，避免同一个口径散落在多个文件里：

1. ``policies/refund_policy.py``：退款资格判断时识别品类、算运费、算可退金额；
2. ``buyer_service_mock.py``：事实库播种时按同一套运费规则生成订单运费；
3. 测试：直接对照这里的常量与函数断言。

本模块只放纯配置与纯函数，不读环境变量、不连数据库、不引入项目其他层。
"""

from __future__ import annotations

import math
from typing import Literal

# 商品品类：virtual=虚拟权益（权益卡），physical=实物商品，unknown=无法识别（走旧的通用规则）。
ProductCategory = Literal["virtual", "physical", "unknown"]
# 运费区域：free=江浙沪包邮，remote=偏远地区，standard=其余地区，virtual=虚拟商品（无运费），unknown=没拿到收货省份。
FreightRegion = Literal["free", "remote", "standard", "virtual", "unknown"]

# ──────────────────────────────────────────────────────────────
# 规则 A-1：商品品类识别（商品名关键字映射）
# 判定顺序：先匹配实物关键字，再匹配虚拟关键字；都不命中 → unknown。
# 关键字全部小写比较，兼容商品名里的大小写与空格差异。
# ──────────────────────────────────────────────────────────────
PRODUCT_CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "physical": ("玻璃水", "毛巾", "手机支架", "支架", "机油", "实物", "周边"),
    "virtual": ("免佣", "飞涨", "次卡", "权益卡", "免佣卡", "飞涨卡", "权益次卡", "虚拟"),
}

# 品类别名：外部事实库里可能直接给 "virtual"、"虚拟商品"、"权益卡" 这类取值。
PRODUCT_CATEGORY_ALIASES: dict[str, tuple[str, ...]] = {
    "virtual": ("virtual", "virtual_goods", "虚拟", "虚拟商品", "权益卡", "虚拟权益"),
    "physical": ("physical", "physical_goods", "实物", "实物商品", "实体商品"),
    "unknown": ("", "unknown", "none", "null"),
}

# 运费区域别名：江浙沪（上海/江苏/浙江）包邮。
FREIGHT_FREE_REGION_ALIASES: tuple[str, ...] = ("江浙沪", "包邮区", "free")
FREIGHT_FREE_PROVINCES: tuple[str, ...] = ("上海", "江苏", "浙江")
# 偏远地区：首重 18 元、续重 8 元/kg。
FREIGHT_REMOTE_PROVINCES: tuple[str, ...] = (
    "新疆",
    "西藏",
    "青海",
    "内蒙古",
    "宁夏",
    "甘肃",
    "海南",
)

# 规则 A-2：运费价格表（单位：元）。
FREIGHT_REMOTE_FIRST_WEIGHT_FEE = 18.0
FREIGHT_REMOTE_CONTINUED_WEIGHT_FEE = 8.0
FREIGHT_STANDARD_FIRST_WEIGHT_FEE = 6.0
FREIGHT_STANDARD_CONTINUED_WEIGHT_FEE = 2.0
# 首重按 1kg 计；没给重量时按首重算，不做猜测性加价。
FREIGHT_FIRST_WEIGHT_KG = 1.0

# 省级行政区后缀：归一化时剥掉，保证「上海市」「浙江省」「新疆维吾尔自治区」都能命中。
_PROVINCE_SUFFIXES: tuple[str, ...] = (
    "维吾尔自治区",
    "壮族自治区",
    "回族自治区",
    "特别行政区",
    "自治区",
    "省",
    "市",
)

# 权益卡核销状态取值归一化：不同后端可能给英文或中文。
REDEEM_STATUS_REDEEMED_ALIASES: tuple[str, ...] = ("redeemed", "used", "已核销", "已使用", "核销")
REDEEM_STATUS_UNREDEEMED_ALIASES: tuple[str, ...] = ("unredeemed", "unused", "未核销", "未使用", "unactivated")

# 规则 B：虚拟权益卡未核销时的全额退款窗口（7 个自然日）。
VIRTUAL_FULL_REFUND_WINDOW_HOURS = 168
# 规则 A：实物商品七天无理由窗口（签收后 7 个自然日）。
PHYSICAL_REFUND_WINDOW_HOURS = 168

# 退款原因码（可解释字段，调试台/审计/测试直接断言，不依赖中文文案）。
REASON_CODE_TEXT: dict[str, str] = {
    "MISSING_ORDER_ID": "缺少订单号或售后单号",
    "ORDER_STATUS_UNKNOWN": "没有拿到可信的订单状态",
    "ORDER_CLOSED": "订单已关闭",
    "ORDER_REFUNDED": "订单已退款，不能重复申请",
    "ORDER_STATUS_UNSUPPORTED": "订单状态不支持退款",
    "SIGNED_AT_MISSING": "已签收但缺少签收时间",
    "SIGNED_AT_UNPARSABLE": "签收时间无法解析",
    "OK_UNSHIPPED_REFUND": "未发货可申请仅退款",
    "OK_SIGNED_WITHIN_WINDOW": "已签收且在 7 天售后窗口内",
    "OK_PHYSICAL_SEVEN_DAY": "实物商品七天无理由可退",
    "OK_PHYSICAL_INTERCEPT": "实物商品已发货未签收，可申请拦截退款",
    "OK_VIRTUAL_UNREDEEMED": "权益卡未核销，有效期内可退",
    "VIRTUAL_REDEEMED": "权益卡已核销，不可退款",
    "VIRTUAL_WINDOW_EXPIRED": "权益卡未核销但已超过 7 天全额退款窗口",
    "PHYSICAL_WINDOW_EXPIRED": "实物商品已超过签收后 7 天",
}


def _normalize_text(value: str) -> str:
    """商品名/省份统一去空白、转小写，保证关键字匹配稳定。"""

    return "".join(str(value or "").split()).lower()


def normalize_province(province: str | None) -> str:
    """省级行政区归一化：去空白、剥掉「省/市/自治区」等后缀。

    ``上海市`` → ``上海``；``新疆维吾尔自治区`` → ``新疆``；``江浙沪`` 原样保留。
    """

    text = "".join(str(province or "").split())
    for suffix in _PROVINCE_SUFFIXES:
        if text.endswith(suffix) and len(text) > len(suffix):
            text = text[: -len(suffix)]
            break
    return text


def normalize_category(category: str | None) -> ProductCategory | None:
    """把外部传入的品类取值归一化成 virtual/physical/unknown；空值返回 None（交给商品名识别）。"""

    raw = _normalize_text(category or "")
    if not raw:
        return None
    for name, aliases in PRODUCT_CATEGORY_ALIASES.items():
        if raw in aliases:
            return name  # type: ignore[return-value]
    return "unknown"


def classify_product_category(product_name: str | None) -> ProductCategory:
    """按商品名关键字识别品类：命中实物词 → physical；命中虚拟词 → virtual；都不中 → unknown。"""

    text = _normalize_text(product_name or "")
    if not text:
        return "unknown"
    for keyword in PRODUCT_CATEGORY_KEYWORDS["physical"]:
        if keyword.lower() in text:
            return "physical"
    for keyword in PRODUCT_CATEGORY_KEYWORDS["virtual"]:
        if keyword.lower() in text:
            return "virtual"
    return "unknown"


def resolve_freight_region(province: str | None) -> FreightRegion:
    """按收货省份判定运费区域。

    - 上海/江苏/浙江（含「江浙沪」）→ free（包邮，运费恒为 0）；
    - 新疆/西藏/青海/内蒙古/宁夏/甘肃/海南 → remote；
    - 其它能识别的省份 → standard；
    - 没拿到省份 → unknown（不猜运费，由后续人工核实）。
    """

    raw = _normalize_text(province or "")
    if not raw:
        return "unknown"
    if raw in (alias.lower() for alias in FREIGHT_FREE_REGION_ALIASES):
        return "free"
    normalized = normalize_province(province)
    if not normalized:
        return "unknown"
    if normalized in FREIGHT_FREE_PROVINCES:
        return "free"
    if normalized in FREIGHT_REMOTE_PROVINCES:
        return "remote"
    return "standard"


def compute_freight(province: str | None, weight_kg: float | None = None) -> float:
    """按省份与重量计算运费（首重 + 续重）。

    江浙沪包邮区恒为 0；偏远地区首重 18 元、续重 8 元/kg；
    其余地区首重 6 元、续重 2 元/kg。没拿到省份时返回 0，由调用方标记「待核实」。
    重量不足首重按首重算，超过首重按整公斤向上取整计续重。
    """

    region = resolve_freight_region(province)
    if region in ("free", "virtual", "unknown"):
        return 0.0

    try:
        weight = float(weight_kg) if weight_kg is not None else FREIGHT_FIRST_WEIGHT_KG
    except (TypeError, ValueError):
        weight = FREIGHT_FIRST_WEIGHT_KG
    weight = max(weight, FREIGHT_FIRST_WEIGHT_KG)

    extra_kg = max(0, math.ceil(weight) - int(FREIGHT_FIRST_WEIGHT_KG))
    if region == "remote":
        return round(
            FREIGHT_REMOTE_FIRST_WEIGHT_FEE + FREIGHT_REMOTE_CONTINUED_WEIGHT_FEE * extra_kg, 2
        )
    return round(
        FREIGHT_STANDARD_FIRST_WEIGHT_FEE + FREIGHT_STANDARD_CONTINUED_WEIGHT_FEE * extra_kg, 2
    )


def resolve_freight_amount(
    province: str | None,
    freight_amount: float | None = None,
    weight_kg: float | None = None,
) -> tuple[FreightRegion, float]:
    """确定运费金额：事实库已给运费时以事实为准，否则按省份+重量现算。

    返回 ``(运费区域, 运费金额)``。事实库给的运费为 0 且省份属于包邮区时同样返回 free。
    """

    region = resolve_freight_region(province)
    if freight_amount is not None:
        try:
            amount = round(max(float(freight_amount), 0.0), 2)
        except (TypeError, ValueError):
            amount = compute_freight(province, weight_kg)
        if region == "free":
            return "free", 0.0
        return region, amount
    return region, compute_freight(province, weight_kg)


def normalize_redeem_status(redeem_status: str | None) -> Literal["redeemed", "unredeemed", "unknown"]:
    """核销状态归一化：已核销 / 未核销 / 未知（未知按未核销处理，但文案里注明需核实）。"""

    raw = _normalize_text(redeem_status or "")
    if not raw:
        return "unknown"
    if raw in (alias.lower() for alias in REDEEM_STATUS_REDEEMED_ALIASES):
        return "redeemed"
    if raw in (alias.lower() for alias in REDEEM_STATUS_UNREDEEMED_ALIASES):
        return "unredeemed"
    return "unknown"
