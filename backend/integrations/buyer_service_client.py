"""买家域：电商交易后端只读客户端。

身份委托结构：
  - Agent 服务方头：X-Agent-Service-Token（让业务后端知道请求来自可信 Agent）
  - 身份头：X-Agent-Buyer-Id（"以该买家身份"调 API，越权由业务后端 403/404 拒掉）

buyer_service_get 的 `(data, user_matched)` 二元组：
  - data=None, user_matched=False  → 越权或资源归属不匹配（后端 403/404）
  - data=None, user_matched=True   → 后端不可用 / 没配地址 / 非 success（fail-closed，没越权迹象）
  - data={...}, user_matched=True  → 正常，data 里带 buyerId 字段已被二次校验
"""

from __future__ import annotations

import os
from typing import Any

import httpx


def buyer_service_base_url() -> str:
    """解析买家电商交易后端地址。默认 localhost:8082（mock 服务端口）。"""
    return os.getenv(
        "BUYER_SERVICE_BASE_URL",
        os.getenv("AGENT_BUYER_SERVICE_BASE_URL", "http://localhost:8082"),
    ).rstrip("/")


def delegated_service_headers(current_buyer_id: str | None) -> dict[str, str]:
    """服务身份头 + 当前买家 ID 头（fail-closed 身份委托结构）。"""
    buyer_id = str(current_buyer_id or "").strip()
    token = os.getenv(
        "AGENT_BUYER_SERVICE_TOKEN",
        os.getenv("AGENT_SERVICE_AUTH_TOKEN", "buyer-order-debug-agent"),
    ).strip()
    if not buyer_id or not token:
        return {}  # 任何一环缺失 → 下游判空后走 fail-closed
    return {"X-Agent-Service-Token": token, "X-Agent-Buyer-Id": buyer_id}


def buyer_service_get(
    path: str,
    *,
    delegated_buyer_id: str | None = None,
) -> tuple[dict[str, Any] | list[Any] | None, bool]:
    """买家电商后端只读 GET。双重越权校验（同款设计）：

    1. HTTP 状态码级：403/404 → 保守算越权
    2. data 级：成功后比对 data.buyerId 归属（后端若有漏洞，Agent 这层兜住）
    """
    base = buyer_service_base_url()
    headers = delegated_service_headers(delegated_buyer_id)
    if not base or not headers:
        return None, True  # 没配地址或头拼不全 → fail-closed，但没越权迹象
    try:
        response = httpx.get(
            f"{base}{path}",
            headers=headers,
            timeout=5,
        )
        if response.status_code == 403:
            return None, False  # Service Token 没通过 → 越权
        if response.status_code == 404:
            return None, False  # 身份委托下查不到（归属不匹配也会返回 404）→ 保守算越权
        response.raise_for_status()  # 5xx 等其他异常抛出来
        payload = response.json()
    except httpx.HTTPStatusError as e:
        if e.response.status_code in (403, 404):
            return None, False
        return None, True  # 5xx → 后端挂了
    except Exception:
        return None, True  # 连接超时 / DNS 失败 → 后端不可用

    if not isinstance(payload, dict) or payload.get("success") is not True:
        return None, True  # success=False → 后端业务拒单，不是越权

    data = payload.get("data")
    # 二次校验：data 是 dict 且带 buyerId 时，比对归属
    if isinstance(data, dict):
        data_buyer_id = str(data.get("buyerId") or data.get("buyer_id") or "")
        if data_buyer_id and delegated_buyer_id and data_buyer_id != delegated_buyer_id:
            return None, False  # 后端返回的 data 归属不是当前买家 → 越权
    return data, True


# ──────────────────────────────────────────────────────────────
# 七个买家域端点：真实路径对齐 mock 服务（buyer_service_mock.py）
# ──────────────────────────────────────────────────────────────


def buyer_promotion_fact_from_service(
    activity_id: str,
    current_buyer_id: str,
) -> tuple[dict[str, Any] | None, bool]:
    """GET /api/activities/{id}/buyer/{buyerId} → 活动完成度事实。"""
    return buyer_service_get(
        f"/api/activities/{activity_id}/buyer/{current_buyer_id}",
        delegated_buyer_id=current_buyer_id,
    )


def buyer_daily_order_fact_from_service(
    current_buyer_id: str,
    *,
    date_range: str = "今日",
) -> tuple[dict[str, Any] | None, bool]:
    """GET /api/buyers/{buyerId}/order-count?range=xxx → 买家成交单量事实。"""
    return buyer_service_get(
        f"/api/buyers/{current_buyer_id}/order-count?range={date_range}",
        delegated_buyer_id=current_buyer_id,
    )


def buyer_qualification_fact_from_service(
    activity_id: str,
    current_buyer_id: str,
) -> tuple[dict[str, Any] | None, bool]:
    """GET /api/activities/{id}/qualification/{buyerId} → 活动资格判定。"""
    return buyer_service_get(
        f"/api/activities/{activity_id}/qualification/{current_buyer_id}",
        delegated_buyer_id=current_buyer_id,
    )


# ── 新增四类：退款 / 订单 / 签收 / 消费 ──


def buyer_refund_fact_from_service(
    current_buyer_id: str,
    *,
    after_sale_id: str | None = None,
) -> tuple[dict[str, Any] | list[Any] | None, bool]:
    """GET /api/buyers/{buyerId}/after-sales?afterSaleId=xxx → 售后单退款进度/状态。

    after_sale_id=None 时返回该买家最近三条售后单（list）。
    after_sale_id 有值时返回单条 dict。
    """
    path = f"/api/buyers/{current_buyer_id}/after-sales"
    if after_sale_id:
        path += f"?afterSaleId={after_sale_id}"
    return buyer_service_get(path, delegated_buyer_id=current_buyer_id)


def buyer_orders_fact_from_service(
    current_buyer_id: str,
    *,
    status: str | None = None,
) -> tuple[dict[str, Any] | list[Any] | None, bool]:
    """GET /api/buyers/{buyerId}/orders?status=unshipped → 买家订单列表。"""
    path = f"/api/buyers/{current_buyer_id}/orders"
    if status:
        path += f"?status={status}"
    return buyer_service_get(path, delegated_buyer_id=current_buyer_id)


def buyer_logistics_fact_from_service(
    order_id: str,
    current_buyer_id: str,
) -> tuple[dict[str, Any] | None, bool]:
    """GET /api/orders/{orderId}/logistics → 订单物流签收记录。"""
    return buyer_service_get(
        f"/api/orders/{order_id}/logistics",
        delegated_buyer_id=current_buyer_id,
    )


def buyer_payment_fact_from_service(
    current_buyer_id: str,
    *,
    date_range: str = "本月",
) -> tuple[dict[str, Any] | None, bool]:
    """GET /api/buyers/{buyerId}/payment-summary?range=本月 → 买家支付消费汇总。"""
    return buyer_service_get(
        f"/api/buyers/{current_buyer_id}/payment-summary?range={date_range}",
        delegated_buyer_id=current_buyer_id,
    )
