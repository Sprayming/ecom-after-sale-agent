"""买家报障 / 投诉工单：买家在运行时提交，落到客服账号处理。

设计口径：
- 买家没有管理台，提工单是唯一的「升级」通道；
- 工单不绑定登录态（买家端不走后台登录），只带会话、买家 ID 与内容；
- 客服在管理台「工单」页接单（open → processing → resolved），主管/测试也能处理。
"""

from __future__ import annotations

import uuid
from pathlib import Path

from config import settings
from store.db import transaction, utc_now_iso

OPEN = "open"
PROCESSING = "processing"
RESOLVED = "resolved"
STATUSES: tuple[str, ...] = (OPEN, PROCESSING, RESOLVED)

# 工单分类：系统故障（买家反馈「系统崩了」）/ 退款问题 / 其他。
CATEGORIES: tuple[str, ...] = ("system_issue", "refund", "other")

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS support_tickets (
    ticket_id   TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL DEFAULT '',
    buyer_id   TEXT NOT NULL DEFAULT '',
    buyer_name TEXT NOT NULL DEFAULT '',
    category    TEXT NOT NULL DEFAULT 'system_issue',
    content     TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'open',
    assignee    TEXT NOT NULL DEFAULT '',
    reply       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_support_tickets_status ON support_tickets(status, created_at);
"""

_ENSURED: set[str] = set()


def _path(db_path: Path | str | None) -> Path | str:
    """默认跟 settings.DB_PATH 走（与 store/approvals 口径一致），测试切库才生效。"""

    return db_path if db_path is not None else settings.DB_PATH


def ensure_schema(db_path: Path | str | None = None) -> None:
    path = _path(db_path)
    with transaction(path) as connection:
        connection.executescript(_SCHEMA_SQL)
    _ENSURED.add(str(path))


def create(
    *,
    content: str,
    category: str = "system_issue",
    session_id: str = "",
    buyer_id: str = "",
    buyer_name: str = "",
    db_path: Path | str | None = None,
) -> dict:
    """新建工单：状态 open，等待客服接单。"""

    if category not in CATEGORIES:
        category = "other"
    db_path = _path(db_path)
    if str(db_path) not in _ENSURED:
        ensure_schema(db_path)

    ticket_id = f"TK-{uuid.uuid4().hex[:10]}"
    now = utc_now_iso()
    with transaction(db_path) as connection:
        connection.execute(
            """
            INSERT INTO support_tickets
                (ticket_id, session_id, buyer_id, buyer_name, category, content,
                 status, assignee, reply, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, '', '', ?, ?)
            """,
            (ticket_id, session_id, buyer_id, buyer_name, category, content, OPEN, now, now),
        )
        row = connection.execute(
            "SELECT * FROM support_tickets WHERE ticket_id = ?", (ticket_id,)
        ).fetchone()
    return dict(row)


def list_tickets(
    status: str | None = None,
    *,
    limit: int = 100,
    db_path: Path | str | None = None,
) -> list[dict]:
    db_path = _path(db_path)
    if str(db_path) not in _ENSURED:
        ensure_schema(db_path)

    with transaction(db_path) as connection:
        if status:
            rows = connection.execute(
                "SELECT * FROM support_tickets WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM support_tickets ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
    return [dict(row) for row in rows]


def get(ticket_id: str, db_path: Path | str | None = None) -> dict | None:
    db_path = _path(db_path)
    if str(db_path) not in _ENSURED:
        ensure_schema(db_path)

    with transaction(db_path) as connection:
        row = connection.execute(
            "SELECT * FROM support_tickets WHERE ticket_id = ?", (ticket_id,)
        ).fetchone()
    return dict(row) if row else None


def find_open_by_session(session_id: str, db_path: Path | str | None = None) -> dict | None:
    """同一会话已有未结工单就复用，避免买家连续追问刷出一串重复工单。"""

    if not session_id:
        return None
    db_path = _path(db_path)
    if str(db_path) not in _ENSURED:
        ensure_schema(db_path)

    with transaction(db_path) as connection:
        row = connection.execute(
            """
            SELECT * FROM support_tickets
            WHERE session_id = ? AND status != ?
            ORDER BY created_at DESC LIMIT 1
            """,
            (session_id, RESOLVED),
        ).fetchone()
    return dict(row) if row else None


def update(
    ticket_id: str,
    *,
    status: str | None = None,
    reply: str | None = None,
    assignee: str | None = None,
    db_path: Path | str | None = None,
) -> dict | None:
    """更新工单状态/回复/处理人；非法状态抛 ValueError（路由层转 422）。"""

    if status is not None and status not in STATUSES:
        raise ValueError(f"unknown ticket status: {status}")
    db_path = _path(db_path)
    if str(db_path) not in _ENSURED:
        ensure_schema(db_path)

    fields: list[str] = []
    values: list[str] = []
    if status is not None:
        fields.append("status = ?")
        values.append(status)
    if reply is not None:
        fields.append("reply = ?")
        values.append(reply)
    if assignee is not None:
        fields.append("assignee = ?")
        values.append(assignee)

    with transaction(db_path) as connection:
        if fields:
            fields.append("updated_at = ?")
            values.append(utc_now_iso())
            connection.execute(
                f"UPDATE support_tickets SET {', '.join(fields)} WHERE ticket_id = ?",
                (*values, ticket_id),
            )
        row = connection.execute(
            "SELECT * FROM support_tickets WHERE ticket_id = ?", (ticket_id,)
        ).fetchone()
    return dict(row) if row else None
