"""统一 RBAC 角色定义：买家 / 客服 / 运营 / 主管 / 测试。

设计口径（取代原来的 viewer/editor/reviewer/publisher 与 buyer/agent/admin 双轨）：
- 运行时知识可见性由角色推导：买家只看业务库，客服及以上可查 internal_playbook；
- 管理台权限按能力集合声明，服务端强制校验（前端隐藏标签只是体验优化）；
- 买家只能在运行时提问，不在管理台角色集合里，进不了后台。
"""

from __future__ import annotations

ROLES: tuple[str, ...] = ("buyer", "support", "operator", "supervisor", "tester")

ROLE_LABELS: dict[str, str] = {
    "buyer": "买家",
    "support": "客服",
    "operator": "运营",
    "supervisor": "主管",
    "tester": "测试",
}

# 能进入管理者后台的角色（买家被排除）。
ADMIN_CONSOLE_ROLES: tuple[str, ...] = ("support", "operator", "supervisor", "tester")

# 主管与测试：所有权限开放（角色管理、知识库上传/删减、审批、工单、发布回滚）。
FULL_ACCESS_ROLES: tuple[str, ...] = ("supervisor", "tester")

# 退款审批：运营、主管、测试。
REFUND_APPROVAL_ROLES: tuple[str, ...] = ("operator", "supervisor", "tester")

# 工单处理：客服接单，主管/测试兜底。
TICKET_ROLES: tuple[str, ...] = ("support", "supervisor", "tester")

# 知识库上传/删减与发布链路（草稿、同步、审核、发布、灰度、回滚）。
KNOWLEDGE_ROLES: tuple[str, ...] = FULL_ACCESS_ROLES

# 账号与角色管理。
USER_MANAGE_ROLES: tuple[str, ...] = FULL_ACCESS_ROLES

# 只读观察（审计、评测、版本列表）：运营及以上，客服只做工单。
READ_ROLES: tuple[str, ...] = ("operator", *FULL_ACCESS_ROLES)

# —— 迁移映射：老库升级到五角色时使用 ——
# 旧账号角色 → 新角色（publisher 权限最高，归到主管）。
LEGACY_USER_ROLE_MAP: dict[str, str] = {
    "publisher": "supervisor",
    "reviewer": "tester",
    "editor": "support",
    "viewer": "operator",
    # 换域前的老库用 driver 表示买家侧账号
    "driver": "buyer",
}
# 旧演示账号用户名 → 新演示账号用户名（目标名已被占用时保持原名）。
LEGACY_USERNAME_MAP: dict[str, str] = {
    "admin": "supervisor",
    "reviewer": "tester",
    "editor": "support",
    "viewer": "operator",
}
# 旧知识库 allowed_roles 里的角色名 → 新角色集合。
LEGACY_KB_ROLE_FANOUT: dict[str, tuple[str, ...]] = {
    "buyer": ("buyer",),
    "agent": ("support", "operator", "supervisor", "tester"),
    "admin": ("operator", "supervisor", "tester"),
}


def is_full_access(role: str) -> bool:
    return role in FULL_ACCESS_ROLES


def knowledge_audiences(role: str) -> set[str]:
    """角色可见的 audience 集合：买家只能看 buyer，其余可看 internal。"""

    return {"buyer"} if role == "buyer" else {"buyer", "internal"}


def normalize_kb_roles(roles: list[str]) -> list[str]:
    """把知识库里的旧角色名展开成新角色名，去重并保持稳定顺序。"""

    expanded: list[str] = []
    for role in roles:
        for item in LEGACY_KB_ROLE_FANOUT.get(role, (role,)):
            if item in ROLES and item not in expanded:
                expanded.append(item)
    return expanded
