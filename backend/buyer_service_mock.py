"""买家域：电商交易后端事实服务（FastAPI，端口 8082）。

自包含只读事实库（SQLite：backend/data/buyer_facts.db），首次启动自动建表播种：
  - 订单（待发货 / 已签收 / 已关闭 / 已退款），带品类与售后判定所需字段：
    收货省份、运费、重量、权益卡核销状态、物流状态
  - 售后单（退款中 / 已到账 / 已驳回）
  - 物流签收记录
  - 促销活动完成度与参与资格
  - 支付与消费汇总

运费口径统一从 config/after_sale_rules.py 读取（与退款政策层同一份配置）：
  - 江浙沪（上海/江苏/浙江）包邮，运费恒为 0；
  - 偏远地区（新疆/西藏/青海/内蒙古/宁夏/甘肃/海南）首重 18 元、续重 8 元/kg；
  - 其余地区首重 6 元、续重 2 元/kg。

换真实电商后端时只需改 BUYER_SERVICE_BASE_URL，Agent 侧协议不用动。

安全边界保持不变：
  - Dependency 验 X-Agent-Service-Token，缺失/错配 → 403
  - 每个端点从 Header 读 X-Agent-Buyer-Id（身份委托），必须和 URL 里的 buyer_id 匹配
  - 身份委托下查不到 → 404（和越权统一口径，Agent 侧保守判 user_matched=False）

配置：
  BUYER_FACT_DB  事实库路径，默认 backend/data/buyer_facts.db

启动：  uvicorn buyer_service_mock:app --host 0.0.0.0 --port 8082
"""

from __future__ import annotations

import os
import sqlite3
from datetime import date, timedelta
from pathlib import Path as FilePath
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request
from pydantic import BaseModel

from config.after_sale_rules import classify_product_category, compute_freight


# ── 配置 ──
EXPECTED_SERVICE_TOKEN = os.getenv(
    "AGENT_BUYER_SERVICE_TOKEN",
    os.getenv("AGENT_SERVICE_AUTH_TOKEN", "buyer-order-debug-agent"),
)

BACKEND_DIR = FilePath(__file__).resolve().parent
FACT_DB = FilePath(os.getenv("BUYER_FACT_DB", str(BACKEND_DIR / "data" / "buyer_facts.db")))

# 演示买家：前端买家端固定使用这一位；评测用 eval-buyer。
DEMO_BUYER_ID = os.getenv("BUYER_DEMO_ID", "650911324998175")
EVAL_BUYER_ID = "eval-buyer"

ORDER_STATUS_TEXT = {
    "unshipped": "待发货",
    "signed": "已签收",
    "closed": "已关闭",
    "refunded": "已退款",
}
AFTER_SALE_STATUS_TEXT = {
    "processing": "退款处理中",
    "refunded": "已到账",
    "rejected": "已驳回",
}


# ── 建表与播种 ──
FACT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS buyers (
    buyer_id   TEXT PRIMARY KEY,
    buyer_name TEXT NOT NULL,
    buyer_city TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS promotions (
    activity_id   TEXT PRIMARY KEY,
    activity_name TEXT NOT NULL,
    target_orders INTEGER NOT NULL,
    start_at      TEXT NOT NULL,
    end_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS promotion_progress (
    activity_id      TEXT NOT NULL REFERENCES promotions(activity_id),
    buyer_id         TEXT NOT NULL REFERENCES buyers(buyer_id),
    completed_orders INTEGER NOT NULL DEFAULT 0,
    qualified        INTEGER NOT NULL DEFAULT 1,
    reason           TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (activity_id, buyer_id)
);

CREATE TABLE IF NOT EXISTS orders (
    order_id     TEXT PRIMARY KEY,
    buyer_id     TEXT NOT NULL REFERENCES buyers(buyer_id),
    product_name TEXT NOT NULL,
    status       TEXT NOT NULL,
    amount       REAL NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    signed_at    TEXT,
    closed_at    TEXT,
    -- 售后判定扩展字段（规则 A / 规则 B）
    receiver_province TEXT NOT NULL DEFAULT '',
    freight_amount    REAL NOT NULL DEFAULT 0,
    weight_kg         REAL NOT NULL DEFAULT 1.0,
    redeem_status     TEXT NOT NULL DEFAULT 'not_applicable',
    logistics_status  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS after_sales (
    after_sale_id TEXT PRIMARY KEY,
    order_id      TEXT NOT NULL REFERENCES orders(order_id),
    buyer_id      TEXT NOT NULL REFERENCES buyers(buyer_id),
    amount        REAL NOT NULL DEFAULT 0,
    status        TEXT NOT NULL,
    applied_at    TEXT NOT NULL,
    completed_at  TEXT,
    reject_reason TEXT NOT NULL DEFAULT '',
    bank_account  TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_orders_buyer ON orders(buyer_id, status);
CREATE INDEX IF NOT EXISTS idx_after_sales_buyer ON after_sales(buyer_id, status);
"""

# 旧库补列：CREATE TABLE IF NOT EXISTS 不会给已存在的表加列，这里做确定性迁移。
# 列名与 DDL 都是本文件常量，不存在外部输入拼接。
_ORDER_COLUMN_MIGRATIONS: dict[str, str] = {
    "receiver_province": "TEXT NOT NULL DEFAULT ''",
    "freight_amount": "REAL NOT NULL DEFAULT 0",
    "weight_kg": "REAL NOT NULL DEFAULT 1.0",
    "redeem_status": "TEXT NOT NULL DEFAULT 'not_applicable'",
    "logistics_status": "TEXT NOT NULL DEFAULT ''",
}


def _migrate_order_columns(connection: sqlite3.Connection) -> None:
    """给已存在的 orders 表补齐售后判定扩展字段（幂等）。"""

    existing = {row[1] for row in connection.execute("PRAGMA table_info(orders)")}
    for column, ddl in _ORDER_COLUMN_MIGRATIONS.items():
        if column not in existing:
            connection.execute(f"ALTER TABLE orders ADD COLUMN {column} {ddl}")


def _iso(offset_days: int) -> str:
    return (date.today() + timedelta(days=offset_days)).isoformat()


def _seed_rows() -> dict[str, list[tuple]]:
    """种子数据日期按「今天」相对生成，保证售后窗口与时间范围筛选永远有真实数据。"""

    buyers = [
        (DEMO_BUYER_ID, "刘国强", "滨州"),
        ("650910974085609", "韦志宁", "柳州"),
        ("650911430130553", "顾宗峰", "临沂"),
        (EVAL_BUYER_ID, "评测买家", "杭州"),
    ]
    promotions = [
        ("ACT-12345", "冬季生鲜满 5 单返 50 元", 5, _iso(-20), _iso(10)),
        ("ACT-12346", "周末次日达套餐拼团", 3, _iso(-10), _iso(20)),
    ]
    progress = [
        ("ACT-12345", DEMO_BUYER_ID, 4, 1, ""),
        ("ACT-12346", DEMO_BUYER_ID, 1, 0, "近 30 天有 1 笔退款，暂不满足活动门槛"),
        ("ACT-12345", EVAL_BUYER_ID, 2, 1, ""),
        ("ACT-12345", "650910974085609", 5, 1, ""),
        ("ACT-12346", "650910974085609", 3, 1, ""),
        ("ACT-12345", "650911430130553", 1, 0, "账号注册未满 30 天，暂不满足活动门槛"),
    ]
    # 订单字段顺序：单号、买家、商品名、状态、金额、下单、签收、关闭、
    # 收货省份、运费、重量(kg)、权益卡核销状态、物流状态。
    # 运费一律用 compute_freight(省份, 重量) 生成，保证事实库与政策层口径一致。
    orders = [
        # —— 原有通用订单（品类无法识别，保留给订单/退款进度的历史演示）——
        ("ORD-1001", DEMO_BUYER_ID, "生鲜套餐（周卡）", "unshipped", 129.00, _iso(-1), None, None,
         "山东", 0.0, 1.0, "not_applicable", "not_shipped"),
        ("ORD-1002", DEMO_BUYER_ID, "次日达套餐", "signed", 89.00, _iso(-12), _iso(-6) + "T10:20:00", None,
         "山东", 0.0, 1.0, "not_applicable", "signed"),
        ("ORD-1003", DEMO_BUYER_ID, "周末生鲜套餐", "closed", 199.00, _iso(-40), None, _iso(-25),
         "山东", 0.0, 1.0, "not_applicable", "not_shipped"),
        ("ORD-1004", DEMO_BUYER_ID, "生鲜套餐（月卡）", "refunded", 329.00, _iso(-20), _iso(-18) + "T09:05:00", None,
         "山东", 0.0, 1.0, "not_applicable", "signed"),
        ("ORD-2001", EVAL_BUYER_ID, "次日达套餐", "signed", 89.00, _iso(-10), _iso(-3) + "T18:40:00", None,
         "浙江", 0.0, 1.0, "not_applicable", "signed"),
        ("ORD-2002", EVAL_BUYER_ID, "周末生鲜套餐", "unshipped", 199.00, _iso(-2), None, None,
         "浙江", 0.0, 1.0, "not_applicable", "not_shipped"),
        ("ORD-3001", "650910974085609", "生鲜套餐（周卡）", "signed", 129.00, _iso(-8), _iso(-4) + "T12:15:00", None,
         "广西", 0.0, 1.0, "not_applicable", "signed"),
        ("ORD-3002", "650910974085609", "定时达套餐", "unshipped", 79.00, _iso(-1), None, None,
         "广西", 0.0, 1.0, "not_applicable", "not_shipped"),
        ("ORD-4001", "650911430130553", "周末生鲜套餐", "signed", 199.00, _iso(-15), _iso(-9) + "T20:05:00", None,
         "山东", 0.0, 1.0, "not_applicable", "signed"),

        # —— 规则 A/B 演示订单：司机商城虚拟权益卡 + 汽车周边实物 ——
        # 已核销免佣卡：规则 B 命中，退款申请已在售后单里被驳回。
        ("ORD-5001", DEMO_BUYER_ID, "免佣卡（7天）", "signed", 29.90, _iso(-5), _iso(-5) + "T09:30:00", None,
         "上海", 0.0, 0.0, "redeemed", "signed"),
        # 未核销权益次卡：规则 B 未核销分支，有效期内可退。
        ("ORD-5002", DEMO_BUYER_ID, "权益次卡（10次）", "unshipped", 59.00, _iso(-2), None, None,
         "浙江", 0.0, 0.0, "unredeemed", "not_shipped"),
        # 江浙沪包邮实物：运费恒为 0。
        ("ORD-5003", DEMO_BUYER_ID, "玻璃水 2L 装", "signed", 25.90, _iso(-4), _iso(-2) + "T15:10:00", None,
         "上海", compute_freight("上海", 2.0), 2.0, "not_applicable", "signed"),
        # 偏远地区实物：新疆 4kg → 首重 18 + 续重 8×3 = 42 元。
        ("ORD-5004", DEMO_BUYER_ID, "全合成机油 4L", "signed", 199.00, _iso(-10), _iso(-6) + "T11:20:00", None,
         "新疆", compute_freight("新疆", 4.0), 4.0, "not_applicable", "signed"),
        # 偏远地区待发货实物：甘肃 1kg → 首重 18 元。
        ("ORD-5005", DEMO_BUYER_ID, "车载手机支架", "unshipped", 39.00, _iso(-1), None, None,
         "甘肃", compute_freight("甘肃", 1.0), 1.0, "not_applicable", "not_shipped"),
        # 包邮但已签收超 7 天：规则 A 的「超期不可退」案例。
        ("ORD-5006", DEMO_BUYER_ID, "超细纤维毛巾三件套", "signed", 29.90, _iso(-30), _iso(-20) + "T10:00:00", None,
         "江苏", compute_freight("江苏", 1.0), 1.0, "not_applicable", "signed"),
        # 评测买家：已核销飞涨卡，售后申请被驳回。
        ("ORD-5007", EVAL_BUYER_ID, "飞涨卡（30天）", "signed", 49.00, _iso(-3), _iso(-3) + "T08:40:00", None,
         "北京", 0.0, 0.0, "redeemed", "signed"),
        # 评测买家：西藏偏远地区待发货实物，4kg → 42 元运费。
        ("ORD-5008", EVAL_BUYER_ID, "玻璃水 4L 装", "unshipped", 35.90, _iso(-1), None, None,
         "西藏", compute_freight("西藏", 4.0), 4.0, "not_applicable", "not_shipped"),
        # 评测买家：未核销权益次卡，已签收但在 7 天窗口内 → 可退。
        ("ORD-5009", EVAL_BUYER_ID, "权益次卡（5次）", "signed", 39.00, _iso(-1), _iso(-1) + "T09:10:00", None,
         "上海", 0.0, 0.0, "unredeemed", "signed"),
    ]
    after_sales = [
        (
            "AS-88321", "ORD-1004", DEMO_BUYER_ID, 329.00, "refunded",
            _iso(-18), _iso(-16), "", "招商银行****8821",
        ),
        (
            "AS-88345", "ORD-1002", DEMO_BUYER_ID, 89.00, "processing",
            _iso(-1), None, "", "招商银行****8821",
        ),
        (
            "AS-88350", "ORD-1003", DEMO_BUYER_ID, 199.00, "rejected",
            _iso(-24), _iso(-23), "订单已关闭超过 7 天，不在售后受理范围", "",
        ),
        (
            "AS-88401", "ORD-2001", EVAL_BUYER_ID, 89.00, "refunded",
            _iso(-2), _iso(-1), "", "工商银行****3102",
        ),
        # 规则 B 案例：已核销免佣卡申请退款被驳回（只退商品金额，虚拟商品无运费）。
        (
            "AS-90001", "ORD-5001", DEMO_BUYER_ID, 29.90, "rejected",
            _iso(-4), _iso(-4), "权益卡购买后即生效，核销代表权益已使用", "",
        ),
        # 规则 B 案例：未核销权益次卡申请退款处理中（可退）。
        (
            "AS-90002", "ORD-5002", DEMO_BUYER_ID, 59.00, "processing",
            _iso(-1), None, "", "招商银行****8821",
        ),
        # 规则 B 案例（评测买家）：已核销飞涨卡的退款申请被驳回。
        (
            "AS-90003", "ORD-5007", EVAL_BUYER_ID, 49.00, "rejected",
            _iso(-2), _iso(-2), "权益卡购买后即生效，核销代表权益已使用", "",
        ),
    ]
    return {
        "buyers": buyers,
        "promotions": promotions,
        "promotion_progress": progress,
        "orders": orders,
        "after_sales": after_sales,
    }


def ensure_facts_db(path: FilePath | None = None) -> FilePath:
    """幂等建表 + 播种：可被启动钩子和测试直接调用。"""

    target = path or FACT_DB
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target)
    try:
        conn.executescript(FACT_SCHEMA_SQL)
        # 旧库补列：先迁移再播种，已有订单也能拿到扩展字段。
        _migrate_order_columns(conn)
        seed = _seed_rows()
        conn.executemany(
            "INSERT OR IGNORE INTO buyers (buyer_id, buyer_name, buyer_city) VALUES (?, ?, ?)",
            seed["buyers"],
        )
        conn.executemany(
            "INSERT OR IGNORE INTO promotions (activity_id, activity_name, target_orders, start_at, end_at)"
            " VALUES (?, ?, ?, ?, ?)",
            seed["promotions"],
        )
        conn.executemany(
            "INSERT OR IGNORE INTO promotion_progress"
            " (activity_id, buyer_id, completed_orders, qualified, reason) VALUES (?, ?, ?, ?, ?)",
            seed["promotion_progress"],
        )
        # 扩展字段用 ON CONFLICT 回填：老库里的同名订单也能补齐省份/运费/核销/物流状态，
        # 其余业务字段（状态、金额）保持原样，不做覆盖。
        conn.executemany(
            "INSERT INTO orders"
            " (order_id, buyer_id, product_name, status, amount, created_at, signed_at, closed_at,"
            "  receiver_province, freight_amount, weight_kg, redeem_status, logistics_status)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(order_id) DO UPDATE SET"
            "  receiver_province=excluded.receiver_province,"
            "  freight_amount=excluded.freight_amount,"
            "  weight_kg=excluded.weight_kg,"
            "  redeem_status=excluded.redeem_status,"
            "  logistics_status=excluded.logistics_status",
            seed["orders"],
        )
        conn.executemany(
            "INSERT OR IGNORE INTO after_sales"
            " (after_sale_id, order_id, buyer_id, amount, status, applied_at, completed_at,"
            " reject_reason, bank_account) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            seed["after_sales"],
        )
        conn.commit()
    finally:
        conn.close()
    return target


# ── 只读查询 ──
def _fetch(sql: str, params: tuple = ()) -> list[dict[str, Any]] | None:
    """只读查询；库不可用返回 None（上层统一转 503）。"""

    if not FACT_DB.is_file():
        return None
    try:
        conn = sqlite3.connect(f"file:{FACT_DB}?mode=ro", uri=True, timeout=3)
        try:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _require_db(rows: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if rows is None:
        raise HTTPException(status_code=503, detail="UNAVAILABLE: fact database not found")
    return rows


def _buyer_exists(buyer_id: str) -> bool | None:
    rows = _fetch("SELECT 1 AS ok FROM buyers WHERE buyer_id = ? LIMIT 1", (buyer_id,))
    if rows is None:
        return None
    return bool(rows)


def _range_bounds(time_range: str) -> tuple[str, str]:
    """今日 / 本周 / 本月 → [start, end] 日期闭区间。"""

    end = date.today()
    if "今日" in time_range:
        start = end
    elif "本周" in time_range:
        start = end - timedelta(days=6)
    else:
        start = end.replace(day=1)
    return start.isoformat(), end.isoformat()


def _order_row_to_fact(row: dict[str, Any]) -> dict[str, Any]:
    """订单行 → Agent 侧订单事实（字段名与 tools/tool_runtime 对齐）。"""

    status = row["status"]
    fact: dict[str, Any] = {
        "buyerId": row["buyer_id"],
        "orderId": row["order_id"],
        "name": row["product_name"],
        "status": status,
        "statusText": ORDER_STATUS_TEXT.get(status, status),
        "amount": row["amount"],
        # Agent 侧把 validFrom/validTo 当「下单时间 ~ 状态时间」展示
        "validFrom": row["created_at"],
        "validTo": row["signed_at"] or row["closed_at"] or "",
        # 售后判定扩展字段：品类、收货省份、运费、重量、核销状态、物流状态。
        "category": classify_product_category(row["product_name"]),
        "receiverProvince": row["receiver_province"],
        "freight": row["freight_amount"],
        "weightKg": row["weight_kg"],
        "redeemStatus": row["redeem_status"],
        "logisticsStatus": row["logistics_status"],
    }
    if status == "signed" and row["signed_at"]:
        fact["signedAt"] = row["signed_at"]
    return fact


def _after_sale_row_to_fact(row: dict[str, Any]) -> dict[str, Any]:
    status = row["status"]
    return {
        "buyerId": row["buyer_id"],
        "afterSaleId": row["after_sale_id"],
        "orderId": row["order_id"],
        "amount": row["amount"],
        "status": status,
        "statusText": AFTER_SALE_STATUS_TEXT.get(status, status),
        "appliedAt": row["applied_at"],
        "completedAt": row["completed_at"] or "",
        "rejectReason": row["reject_reason"],
        # 到账账户只在真实后端按需返回，这里留着让 Agent 侧脱敏链路可验证
        "bankAccount": row["bank_account"],
    }


# ── 统一响应 ──
class ApiResponse(BaseModel):
    success: bool
    data: Any | None = None
    error: str | None = None


# ── 安全依赖 ──
def verify_service_token(
    x_agent_service_token: str | None = Header(default=None, alias="X-Agent-Service-Token"),
) -> None:
    """全局验 Agent 服务身份头。缺失或错配 → 403。"""

    if not x_agent_service_token or x_agent_service_token.strip() != EXPECTED_SERVICE_TOKEN:
        raise HTTPException(status_code=403, detail="FORBIDDEN: invalid or missing X-Agent-Service-Token")


def resolve_delegated_buyer(
    request: Request,
    header_buyer_id: str | None = Header(default=None, alias="X-Agent-Buyer-Id"),
) -> str:
    """身份委托校验：Header 里的 buyer_id 必须和 URL 里的 buyer_id 一致（如果 URL 里有的话）。"""

    if not header_buyer_id:
        raise HTTPException(status_code=404, detail="NOT_FOUND: missing X-Agent-Buyer-Id")
    url_buyer_id = request.path_params.get("buyer_id")
    if url_buyer_id and header_buyer_id.strip() != url_buyer_id:
        raise HTTPException(status_code=404, detail="NOT_FOUND: buyer not found or not delegated")
    return header_buyer_id.strip()


# ── App ──
app = FastAPI(title="Buyer Order Service Facts", version="0.3")


@app.on_event("startup")
def _startup() -> None:
    """首次启动自建事实库，避免演示前还要手动跑播种脚本。"""

    try:
        ensure_facts_db()
    except OSError:
        # 只读文件系统（如容器挂载只读）时不阻断启动，接口层统一返回 503
        pass


@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "service": "buyer-order-service-facts",
        "fact_db": str(FACT_DB),
        "db_enabled": FACT_DB.is_file(),
    }


# 1. 活动完成度
@app.get(
    "/api/activities/{activity_id}/buyer/{buyer_id}",
    dependencies=[Depends(verify_service_token)],
    response_model=ApiResponse,
)
def get_promotion_progress(
    activity_id: str = Path(...),
    buyer_id: str = Path(...),
    delegated: str = Depends(resolve_delegated_buyer),
) -> ApiResponse:
    rows = _require_db(
        _fetch(
            """
            SELECT p.activity_id, p.activity_name, p.target_orders, p.end_at,
                   pp.completed_orders
            FROM promotions p
            JOIN promotion_progress pp ON pp.activity_id = p.activity_id
            WHERE p.activity_id = ? AND pp.buyer_id = ?
            """,
            (activity_id.upper(), delegated),
        )
    )
    if not rows:
        raise HTTPException(
            status_code=404,
            detail=f"NOT_FOUND: activity {activity_id} not found for delegated buyer",
        )
    row = rows[0]
    return ApiResponse(success=True, data={
        "buyerId": delegated,
        "activityId": row["activity_id"],
        "activityName": row["activity_name"],
        "targetOrders": int(row["target_orders"]),
        "completedOrders": int(row["completed_orders"]),
        "deadline": row["end_at"],
        "reached": int(row["completed_orders"]) >= int(row["target_orders"]),
    })


# 2. 成交单量
@app.get(
    "/api/buyers/{buyer_id}/order-count",
    dependencies=[Depends(verify_service_token)],
    response_model=ApiResponse,
)
def get_buyer_order_count(
    buyer_id: str = Path(...),
    range: str = Query(default="今日", description="今日 / 本周 / 本月"),
    delegated: str = Depends(resolve_delegated_buyer),
) -> ApiResponse:
    exists = _buyer_exists(delegated)
    if exists is None:
        raise HTTPException(status_code=503, detail="UNAVAILABLE: fact database not found")
    if not exists:
        raise HTTPException(status_code=404, detail=f"Buyer {delegated} not found")

    start, end = _range_bounds(range)
    rows = _require_db(
        _fetch(
            """
            SELECT COUNT(*) AS total_orders
            FROM orders
            WHERE buyer_id = ? AND date(created_at) BETWEEN ? AND ? AND status != 'closed'
            """,
            (delegated, start, end),
        )
    )
    return ApiResponse(success=True, data={
        "buyerId": delegated,
        "timeRange": range,
        "totalOrders": int(rows[0]["total_orders"] or 0),
    })


# 3. 活动资格
@app.get(
    "/api/activities/{activity_id}/qualification/{buyer_id}",
    dependencies=[Depends(verify_service_token)],
    response_model=ApiResponse,
)
def get_promotion_qualification(
    activity_id: str = Path(...),
    buyer_id: str = Path(...),
    delegated: str = Depends(resolve_delegated_buyer),
) -> ApiResponse:
    rows = _require_db(
        _fetch(
            """
            SELECT p.activity_id, p.activity_name, pp.qualified, pp.reason
            FROM promotions p
            JOIN promotion_progress pp ON pp.activity_id = p.activity_id
            WHERE p.activity_id = ? AND pp.buyer_id = ?
            """,
            (activity_id.upper(), delegated),
        )
    )
    if not rows:
        raise HTTPException(
            status_code=404,
            detail=f"NOT_FOUND: activity {activity_id} not found for delegated buyer",
        )
    row = rows[0]
    return ApiResponse(success=True, data={
        "buyerId": delegated,
        "activityId": row["activity_id"],
        "activityName": row["activity_name"],
        "qualified": bool(row["qualified"]),
        "reason": row["reason"],
    })


# 4. 售后单退款进度（不传售后单号返回最近三条）
@app.get(
    "/api/buyers/{buyer_id}/after-sales",
    dependencies=[Depends(verify_service_token)],
    response_model=ApiResponse,
)
def get_buyer_after_sales(
    buyer_id: str = Path(...),
    afterSaleId: str | None = Query(default=None, description="指定售后单号时返回单条"),
    delegated: str = Depends(resolve_delegated_buyer),
) -> ApiResponse:
    exists = _buyer_exists(delegated)
    if exists is None:
        raise HTTPException(status_code=503, detail="UNAVAILABLE: fact database not found")
    if not exists:
        raise HTTPException(status_code=404, detail=f"Buyer {delegated} not found")

    if afterSaleId:
        rows = _require_db(
            _fetch(
                "SELECT * FROM after_sales WHERE buyer_id = ? AND after_sale_id = ?",
                (delegated, afterSaleId.strip().upper()),
            )
        )
        if not rows:
            # 归属不匹配与不存在统一 404，避免被用来探测别人的售后单
            raise HTTPException(status_code=404, detail="NOT_FOUND: after-sale not found")
        return ApiResponse(success=True, data=_after_sale_row_to_fact(rows[0]))

    rows = _require_db(
        _fetch(
            "SELECT * FROM after_sales WHERE buyer_id = ? ORDER BY applied_at DESC LIMIT 3",
            (delegated,),
        )
    )
    return ApiResponse(success=True, data=[_after_sale_row_to_fact(r) for r in rows])


# 5. 订单列表
@app.get(
    "/api/buyers/{buyer_id}/orders",
    dependencies=[Depends(verify_service_token)],
    response_model=ApiResponse,
)
def get_buyer_orders(
    buyer_id: str = Path(...),
    status: str | None = Query(default=None, description="unshipped / signed / closed / refunded"),
    delegated: str = Depends(resolve_delegated_buyer),
) -> ApiResponse:
    exists = _buyer_exists(delegated)
    if exists is None:
        raise HTTPException(status_code=503, detail="UNAVAILABLE: fact database not found")
    if not exists:
        raise HTTPException(status_code=404, detail=f"Buyer {delegated} not found")

    sql = "SELECT * FROM orders WHERE buyer_id = ?"
    params: list[Any] = [delegated]
    if status:
        sql += " AND status = ?"
        params.append(status.strip().lower())
    sql += " ORDER BY created_at DESC LIMIT 10"
    rows = _require_db(_fetch(sql, tuple(params)))
    return ApiResponse(success=True, data=[_order_row_to_fact(r) for r in rows])


# 6. 物流签收记录
@app.get(
    "/api/orders/{order_id}/logistics",
    dependencies=[Depends(verify_service_token)],
    response_model=ApiResponse,
)
def get_order_logistics(
    order_id: str = Path(...),
    delegated: str = Depends(resolve_delegated_buyer),
) -> ApiResponse:
    rows = _require_db(
        _fetch(
            "SELECT * FROM orders WHERE order_id = ? AND buyer_id = ?",
            (order_id.strip().upper(), delegated),
        )
    )
    if not rows:
        raise HTTPException(status_code=404, detail="NOT_FOUND: order not found")
    row = rows[0]
    signed = row["status"] == "signed" and bool(row["signed_at"])

    fact: dict[str, Any] = {
        "buyerId": delegated,
        "orderId": row["order_id"],
        "orderName": row["product_name"],
        "signed": signed,
        # 售后判定扩展字段与订单列表保持同一口径。
        "category": classify_product_category(row["product_name"]),
        "receiverProvince": row["receiver_province"],
        "freight": row["freight_amount"],
        "weightKg": row["weight_kg"],
        "redeemStatus": row["redeem_status"],
        "logisticsStatus": row["logistics_status"],
    }
    if signed:
        sale_rows = _fetch(
            "SELECT after_sale_id FROM after_sales WHERE order_id = ? ORDER BY applied_at DESC LIMIT 1",
            (row["order_id"],),
        )
        fact["signedAt"] = row["signed_at"]
        fact["amount"] = row["amount"]
        fact["afterSaleId"] = sale_rows[0]["after_sale_id"] if sale_rows else ""
    return ApiResponse(success=True, data=fact)


# 7. 支付与消费汇总
@app.get(
    "/api/buyers/{buyer_id}/payment-summary",
    dependencies=[Depends(verify_service_token)],
    response_model=ApiResponse,
)
def get_buyer_payment_summary(
    buyer_id: str = Path(...),
    range: str = Query(default="本月", description="今日 / 本周 / 本月"),
    delegated: str = Depends(resolve_delegated_buyer),
) -> ApiResponse:
    exists = _buyer_exists(delegated)
    if exists is None:
        raise HTTPException(status_code=503, detail="UNAVAILABLE: fact database not found")
    if not exists:
        raise HTTPException(status_code=404, detail=f"Buyer {delegated} not found")

    start, end = _range_bounds(range)
    paid = _require_db(
        _fetch(
            """
            SELECT COALESCE(ROUND(SUM(amount), 2), 0) AS total_amount,
                   COUNT(*)                          AS orders
            FROM orders
            WHERE buyer_id = ? AND date(created_at) BETWEEN ? AND ? AND status != 'closed'
            """,
            (delegated, start, end),
        )
    )
    refunded = _require_db(
        _fetch(
            """
            SELECT COALESCE(ROUND(SUM(amount), 2), 0) AS refund_amount
            FROM after_sales
            WHERE buyer_id = ? AND status = 'refunded' AND date(applied_at) BETWEEN ? AND ?
            """,
            (delegated, start, end),
        )
    )
    total = paid[0]["total_amount"] or 0
    refund = refunded[0]["refund_amount"] or 0
    return ApiResponse(success=True, data={
        "buyerId": delegated,
        "timeRange": range,
        "totalIncome": total,
        "refundAmount": refund,
        "refundAmountPercent": round(refund * 100.0 / total, 1) if total else 0,
        "orders": int(paid[0]["orders"] or 0),
        "ordersScope": "order",
    })
