"""五角色 RBAC 回归：退款审批待办（运营/主管/测试）与买家工单（客服）。

覆盖用户口径：
- 买家只能在运行时提问，工单是唯一的升级通道，落到客服账号；
- 客服只处理工单，看不到审批与知识库；
- 运营能审批退款，但改不了角色与知识库；
- 主管/测试全权限。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.admin_routes import create_admin_router
from api.auth_routes import create_auth_router
from api.routes import create_router
from config import settings
from store import refund_requests, users
from store.seed import seed


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "task23.db"
    seed(db_path)
    monkeypatch.setattr(settings, "DB_PATH", db_path)
    users.ensure_seed_users(db_path)

    app = FastAPI()
    app.include_router(create_router(lambda: None))
    app.include_router(create_auth_router())
    app.include_router(create_admin_router())
    return TestClient(app)


def login(client: TestClient, username: str) -> TestClient:
    resp = client.post(
        "/auth/login", json={"username": username, "password": settings.AUTH_SEED_PASSWORD}
    )
    assert resp.status_code == 200, resp.text
    return client


def _submit_ticket(client: TestClient) -> dict:
    resp = client.post(
        "/tickets",
        json={
            "content": "系统崩了，退款页面一直转圈打不开",
            "category": "system_issue",
            "session_id": "sess-buyer-1",
            "buyer_id": "650911324998175",
            "buyer_name": "刘国强",
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


# —— 工单：买家提交 → 客服处理 ——


def test_buyer_ticket_is_handled_by_support(client):
    created = _submit_ticket(client)
    assert created["status"] == "open"

    login(client, "support")
    tickets = client.get("/admin/tickets").json()
    assert [row["ticket_id"] for row in tickets] == [created["ticket_id"]]
    assert tickets[0]["content"].startswith("系统崩了")

    # 接单 → 结单，处理人自动记成客服账号。
    processing = client.patch(
        f"/admin/tickets/{created['ticket_id']}", json={"status": "processing"}
    )
    assert processing.status_code == 200, processing.text
    assert processing.json()["assignee"] == "support"

    resolved = client.patch(
        f"/admin/tickets/{created['ticket_id']}",
        json={"status": "resolved", "reply": "已重启服务，请刷新重试"},
    )
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "resolved"
    assert resolved.json()["reply"].startswith("已重启服务")
    assert client.get("/admin/tickets", params={"status": "resolved"}).json()[0]["ticket_id"] == created["ticket_id"]


def test_operator_and_buyer_cannot_handle_tickets(client):
    created = _submit_ticket(client)

    login(client, "operator")
    assert client.get("/admin/tickets").status_code == 403
    assert client.patch(f"/admin/tickets/{created['ticket_id']}", json={"status": "resolved"}).status_code == 403

    login(client, "buyer")
    assert client.patch(f"/admin/tickets/{created['ticket_id']}", json={"status": "resolved"}).status_code == 403


def test_ticket_content_is_validated(client):
    resp = client.post("/tickets", json={"content": "a"})
    assert resp.status_code == 422


def test_update_unknown_ticket_returns_404(client):
    login(client, "support")
    assert client.patch("/admin/tickets/TK-not-exist", json={"status": "resolved"}).status_code == 404


# —— 退款审批：运营/主管/测试可见，客服与买家不可见 ——


def _seed_pending_approval() -> str:
    row = refund_requests.record_pending(
        thread_id="sess-approval:ORDER-1",
        session_id="sess-approval",
        order_id="ORDER-1",
        order_status="unshipped",
        buyer_id="650911324998175",
        buyer_name="刘国强",
        eligibility_status="eligible_for_application",
        reasons=["订单未使用且未签收，可申请退款"],
        db_path=settings.DB_PATH,
    )
    return row["approval_id"]


def test_operator_sees_pending_approvals(client):
    approval_id = _seed_pending_approval()

    login(client, "operator")
    rows = client.get("/admin/approvals").json()
    assert [row["approval_id"] for row in rows] == [approval_id]
    assert rows[0]["order_id"] == "ORDER-1"
    assert rows[0]["reasons"]

    # 全权限角色也能看。
    login(client, "tester")
    assert client.get("/admin/approvals").json()[0]["approval_id"] == approval_id


def test_support_and_buyer_cannot_see_approvals(client):
    _seed_pending_approval()
    login(client, "support")
    assert client.get("/admin/approvals").status_code == 403
    login(client, "buyer")
    assert client.get("/admin/approvals").status_code == 403


def test_reject_requires_comment(client):
    approval_id = _seed_pending_approval()
    login(client, "operator")
    resp = client.post(
        f"/admin/approvals/{approval_id}/decision",
        json={"approved": False, "comment": "  "},
    )
    assert resp.status_code == 422


def test_decision_without_pending_graph_keeps_ticket_pending(client):
    """没有挂起的 checkpoint（进程重启/已被处理）时返回 409，单子留在待办里。"""

    approval_id = _seed_pending_approval()
    login(client, "operator")
    resp = client.post(
        f"/admin/approvals/{approval_id}/decision",
        json={"approved": True, "comment": "同意退款"},
    )
    assert resp.status_code == 409, resp.text
    assert client.get("/admin/approvals").json()[0]["status"] == "pending"


def test_decision_requires_approval_permission(client):
    approval_id = _seed_pending_approval()
    login(client, "support")
    assert (
        client.post(
            f"/admin/approvals/{approval_id}/decision",
            json={"approved": True, "comment": "越权尝试"},
        ).status_code
        == 403
    )


def test_approve_pending_graph_marks_request_approved(tmp_path, monkeypatch):
    """真实挂起 → 运营审批通过 → 待办消失、审批结论落库。"""

    pytest.importorskip("langgraph")

    db_path = tmp_path / "task23_approve.db"
    seed(db_path)
    monkeypatch.setattr(settings, "DB_PATH", db_path)
    users.ensure_seed_users(db_path)

    # 恢复前的订单状态复核会调 Mock 买家服务：这里直接返回「归属正确 + 待发货」。
    monkeypatch.setattr(
        "workflows.resume.buyer_orders_fact_from_service",
        lambda buyer_id: ([{"order_id": "ORDER-9", "status": "unshipped"}], True),
    )

    from workflows import after_sale_graph

    after_sale_graph.reset_graph_cache()
    assessment = after_sale_graph.run_refund_approval(
        order_id="ORDER-9",
        order_status="unshipped",
        thread_id="sess-approve:ORDER-9",
        runtime_user_id="buyer-1",
        buyer_name="刘国强",
        trace_session_id="sess-approve",
    )
    assert assessment.eligibility_status == "eligible_for_application"

    pending = refund_requests.list_requests(db_path=db_path)
    assert len(pending) == 1
    assert pending[0]["order_id"] == "ORDER-9"

    app = FastAPI()
    app.include_router(create_auth_router())
    app.include_router(create_admin_router())
    client = TestClient(app)
    login(client, "operator")

    resp = client.post(
        f"/admin/approvals/{pending[0]['approval_id']}/decision",
        json={"approved": True, "comment": "同意退款"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "approved"
    assert body["approver"] == "operator"
    # 待办列表清空，审批结论留在库里。
    assert client.get("/admin/approvals").json() == []
    decided = client.get("/admin/approvals", params={"status": "approved"}).json()
    assert [row["approval_id"] for row in decided] == [pending[0]["approval_id"]]

    after_sale_graph.reset_graph_cache()
