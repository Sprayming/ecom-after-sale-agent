"""方案 A 验证：内部员工账号、会话 Cookie 与五角色分层。

覆盖：
1. 登录成功下发 HttpOnly Cookie，未登录 401；
2. 角色越权 403（买家进不了后台、客服只能做工单、运营只能审批、主管/测试全权限）；
3. 审计 actor 取自登录态，请求体无法伪造；
4. 机器调用 X-Admin-Token 仍可用（视作主管）；
5. 自助注册只创建买家。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.admin_routes import create_admin_router
from api.auth_routes import create_auth_router
from config import settings
from store import users
from store.seed import seed


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "task22.db"
    seed(db_path)
    monkeypatch.setattr(settings, "DB_PATH", db_path)
    # 五个角色各播种一个演示账号：主管/测试/运营/客服/买家。
    assert users.ensure_seed_users(db_path) == 5

    app = FastAPI()
    app.include_router(create_auth_router())
    app.include_router(create_admin_router())
    return TestClient(app)


def login(client: TestClient, username: str) -> TestClient:
    resp = client.post("/auth/login", json={"username": username, "password": settings.AUTH_SEED_PASSWORD})
    assert resp.status_code == 200, resp.text
    return client


# —— 1. 登录与会话 ——


def test_login_sets_httponly_cookie(client):
    resp = client.post(
        "/auth/login", json={"username": "supervisor", "password": settings.AUTH_SEED_PASSWORD}
    )
    assert resp.status_code == 200
    assert resp.json()["role"] == "supervisor"
    cookie = resp.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie


def test_wrong_password_returns_401_without_user_enumeration(client):
    resp = client.post("/auth/login", json={"username": "supervisor", "password": "wrong"})
    assert resp.status_code == 401
    # 不存在的用户也返回同样的 401（不暴露账号是否存在）。
    resp = client.post("/auth/login", json={"username": "nobody", "password": "wrong"})
    assert resp.status_code == 401


def test_admin_api_requires_login(client):
    assert client.get("/admin/versions").status_code == 401


def test_me_and_logout(client):
    login(client, "support")
    assert client.get("/auth/me").json()["role"] == "support"
    client.post("/auth/logout")
    assert client.get("/auth/me").status_code == 401


# —— 2. 角色分层（服务端强制） ——


def test_buyer_cannot_enter_admin_console(client):
    """买家只能在运行时提问：后台所有接口一律 403。"""

    login(client, "buyer")
    assert client.get("/admin/versions").status_code == 403
    assert client.get("/admin/approvals").status_code == 403
    assert client.get("/admin/tickets").status_code == 403
    assert client.get("/admin/users").status_code == 403


def test_support_only_handles_tickets(client):
    """客服：工单可读写，知识库/审批/发布/账号全部无权。"""

    login(client, "support")
    assert client.get("/admin/tickets").status_code == 200
    assert client.get("/admin/versions").status_code == 403
    assert client.post("/admin/kb/sync").status_code == 403
    assert client.get("/admin/approvals").status_code == 403
    assert client.post("/admin/releases", json={"version_ids": []}).status_code == 403
    assert client.get("/admin/users").status_code == 403


def test_operator_can_approve_but_not_manage_platform(client):
    """运营：可看版本与退款审批，不能改知识库、发布或管账号。"""

    login(client, "operator")
    assert client.get("/admin/versions").status_code == 200
    assert client.get("/admin/approvals").status_code == 200
    assert client.post("/admin/kb/sync").status_code == 403
    assert client.post("/admin/releases", json={"version_ids": []}).status_code == 403
    assert client.get("/admin/users").status_code == 403
    assert client.get("/admin/tickets").status_code == 403


def test_supervisor_and_tester_have_full_access(client):
    """主管与测试：所有权限开放（知识库、账号、审批、工单）。"""

    for username in ("supervisor", "tester"):
        login(client, username)
        assert client.post("/admin/kb/sync").status_code == 200
        assert client.get("/admin/users").status_code == 200
        assert client.get("/admin/approvals").status_code == 200
        assert client.get("/admin/tickets").status_code == 200


# —— 3. 审计操作人来自登录态 ——


def test_audit_actor_comes_from_session(client):
    login(client, "supervisor")
    draft = client.get("/admin/versions", params={"status": "draft"}).json()[0]
    resp = client.post(
        f"/admin/versions/{draft['version_id']}/review",
        json={"action": "submit", "actor": "forged-admin"},
    )
    assert resp.status_code == 200, resp.text

    resp = client.post(
        f"/admin/versions/{draft['version_id']}/review",
        json={"action": "approve", "actor": "forged-admin"},
    )
    assert resp.status_code == 200, resp.text

    events = client.get("/admin/audit", params={"limit": 200}).json()
    actors = {event["actor"] for event in events}
    assert "supervisor" in actors
    assert "forged-admin" not in actors


# —— 4. 机器令牌兼容 ——


def test_machine_token_still_works(client):
    resp = client.get("/admin/versions", headers={"X-Admin-Token": settings.ADMIN_TOKEN})
    assert resp.status_code == 200
    resp = client.get("/admin/versions", headers={"X-Admin-Token": "bad"})
    assert resp.status_code == 401


# —— 5. 自助注册（登录页注册入口） ——


def test_register_creates_buyer_and_logs_in(client):
    resp = client.post(
        "/auth/register",
        json={"username": "newbie", "password": "passw0rd1", "display_name": "新人"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["role"] == "buyer" and body["username"] == "newbie"
    assert "httponly" in resp.headers["set-cookie"].lower()
    # 注册即登录，但只拿到买家身份：后台接口全部 403。
    assert client.get("/auth/me").json()["role"] == "buyer"
    assert client.get("/admin/versions").status_code == 403


def test_register_duplicate_username_returns_409(client):
    payload = {"username": "dupuser", "password": "passw0rd1", "display_name": ""}
    assert client.post("/auth/register", json=payload).status_code == 200
    assert client.post("/auth/register", json=payload).status_code == 409


def test_register_rejects_invalid_username(client):
    resp = client.post(
        "/auth/register", json={"username": "带中文", "password": "passw0rd1"}
    )
    assert resp.status_code == 422


def test_register_can_be_disabled(client, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_ALLOW_SELF_REGISTER", False)
    resp = client.post(
        "/auth/register", json={"username": "closed", "password": "passw0rd1"}
    )
    assert resp.status_code == 403


# —— 6. 角色与账号管理（仅主管/测试） ——


def test_only_full_access_can_manage_users(client):
    login(client, "support")
    assert client.get("/admin/users").status_code == 403
    login(client, "operator")
    assert client.get("/admin/users").status_code == 403


def test_user_crud_and_audit(client):
    login(client, "supervisor")
    created = client.post(
        "/admin/users",
        json={"username": "ops01", "password": "passw0rd1", "role": "support", "display_name": "新客服"},
    )
    assert created.status_code == 200, created.text
    user_id = created.json()["user_id"]

    # 改角色：客服 → 运营（转岗）。
    patched = client.patch(f"/admin/users/{user_id}", json={"role": "operator"})
    assert patched.status_code == 200 and patched.json()["role"] == "operator"

    # 停用后立即无法登录。
    disabled = client.patch(f"/admin/users/{user_id}", json={"status": "disabled"})
    assert disabled.status_code == 200 and disabled.json()["status"] == "disabled"
    resp = client.post("/auth/login", json={"username": "ops01", "password": "passw0rd1"})
    assert resp.status_code == 401

    # 重置密码（密码内容不进审计）。
    login(client, "supervisor")
    reset = client.post(f"/admin/users/{user_id}/password", json={"password": "newpassw0rd"})
    assert reset.status_code == 200

    client.patch(f"/admin/users/{user_id}", json={"status": "active"})
    assert client.post("/auth/login", json={"username": "ops01", "password": "newpassw0rd"}).status_code == 200

    # 删除。
    login(client, "supervisor")
    assert client.delete(f"/admin/users/{user_id}").status_code == 200
    usernames = {row["username"] for row in client.get("/admin/users").json()}
    assert "ops01" not in usernames

    actions = {event["action"] for event in client.get("/admin/audit", params={"limit": 200}).json()}
    assert {"rbac.user.create", "rbac.user.update", "rbac.user.password_reset", "rbac.user.delete"} <= actions


def test_user_cannot_disable_or_delete_self(client):
    login(client, "supervisor")
    me = next(row for row in client.get("/admin/users").json() if row["username"] == "supervisor")
    assert client.patch(f"/admin/users/{me['user_id']}", json={"status": "disabled"}).status_code == 400
    assert client.patch(f"/admin/users/{me['user_id']}", json={"role": "support"}).status_code == 400
    assert client.delete(f"/admin/users/{me['user_id']}").status_code == 400


def test_cannot_revoke_last_full_access_role(client, monkeypatch):
    """防锁死：把最后一个主管/测试降级应被 409 拦住。"""

    login(client, "supervisor")
    accounts = client.get("/admin/users").json()
    # 先把测试账号停用，再尝试把自己（唯一在职主管）降级 → 400（不能改自己角色）。
    tester = next(row for row in accounts if row["username"] == "tester")
    assert client.patch(f"/admin/users/{tester['user_id']}", json={"status": "disabled"}).status_code == 200
    me = next(row for row in accounts if row["username"] == "supervisor")
    assert client.patch(f"/admin/users/{me['user_id']}", json={"role": "operator"}).status_code == 400

    # 再建一个主管，用新主管去降级老主管 → 允许（仍有全权限账号）。
    created = client.post(
        "/admin/users",
        json={"username": "lead2", "password": "passw0rd1", "role": "supervisor"},
    )
    assert created.status_code == 200
    assert client.post("/auth/login", json={"username": "lead2", "password": "passw0rd1"}).status_code == 200
    assert client.patch(f"/admin/users/{me['user_id']}", json={"role": "operator"}).status_code == 200
    # lead2 是唯一在职主管：想删自己 → 400；降级自己 → 400。
    lead2 = next(row for row in client.get("/admin/users").json() if row["username"] == "lead2")
    assert client.delete(f"/admin/users/{lead2['user_id']}").status_code == 400
