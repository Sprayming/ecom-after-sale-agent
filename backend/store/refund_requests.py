"""退款审批待办：给运营 / 主管 / 测试提供「待审批列表」与决策结果。

为什么单独一张表：
- LangGraph 的 checkpoint 只回答「某个 thread 有没有挂起」，没有「全量待审批」查询；
- 后台审批页需要按角色列出所有待办（谁、哪笔订单、什么理由），必须落业务表；
- 表里存的是审批单状态（pending/approved/rejected/cancelled），
  approval_results 仍然负责请求级幂等，两者职责不重叠。

写入时机：workflows/after_sale_graph.run_refund_approval 在 interrupt 挂起后调用
record_pending；决策时由 workflows/resume 回写 mark_decided。
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from config import settings
from store.db import transaction, utc_now_iso

PENDING = "pending"
APPROVED = "approved"
REJECTED = "rejected"
CANCELLED = "cancelled"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS refund_approval_requests (
    approval_id        TEXT PRIMARY KEY,
    thread_id          TEXT NOT NULL,
    session_id         TEXT NOT NULL DEFAULT '',
    order_id           TEXT NOT NULL DEFAULT '',
    after_sale_id      TEXT NOT NULL DEFAULT '',
    order_status       TEXT NOT NULL DEFAULT '',
    buyer_id           TEXT NOT NULL DEFAULT '',
    buyer_name         TEXT NOT NULL DEFAULT '',
    eligibility_status TEXT NOT NULL DEFAULT '',
    reasons            TEXT NOT NULL DEFAULT '[]',
    status             TEXT NOT NULL DEFAULT 'pending',
    approver           TEXT NOT NULL DEFAULT '',
    comment            TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL,
    decided_at         TEXT
);
CREATE INDEX IF NOT EXISTS idx_refund_approval_status ON refund_approval_requests(status, created_at);
"""

_ENSURED: set[str] = set()


def _path(db_path: Path | str | None) -> Path | str:
    """默认跟 settings.DB_PATH 走（与 store/approvals 口径一致），测试切库才生效。"""

    return db_path if db_path is not None else settings.DB_PATH


def ensure_schema(db_path: Path | str | None = None) -> None:
    """幂等建表：独立建一次，测试用临时库也能直接用。"""

    path = _path(db_path)
    with transaction(path) as connection:
        connection.executescript(_SCHEMA_SQL)
    _ENSURED.add(str(path))


def _row_to_dict(row) -> dict:
    data = dict(row)
    try:
        data["reasons"] = json.loads(data.get("reasons") or "[]")
    except json.JSONDecodeError:
        data["reasons"] = []
    return data


def record_pending(
    *,
    thread_id: str,
    session_id: str = "",
    order_id: str = "",
    after_sale_id: str = "",
    order_status: str = "",
    buyer_id: str = "",
    buyer_name: str = "",
    eligibility_status: str = "",
    reasons: list[str] | None = None,
    db_path: Path | str | None = None,
) -> dict:
    """登记一条待审批单；同一 thread 已有 pending 时直接复用，避免一单多审批。"""

    db_path = _path(db_path)
    if str(db_path) not in _ENSURED:
        ensure_schema(db_path)

    with transaction(db_path) as connection:
        existing = connection.execute(
            "SELECT * FROM refund_approval_requests WHERE thread_id = ? AND status = ?"
            " ORDER BY created_at DESC LIMIT 1",
            (thread_id, PENDING),
        ).fetchone()
        if existing is not None:
            return _row_to_dict(existing)

        approval_id = f"APV-{uuid.uuid4().hex[:10]}"
        connection.execute(
            """
            INSERT INTO refund_approval_requests
                (approval_id, thread_id, session_id, order_id, after_sale_id, order_status,
                 buyer_id, buyer_name, eligibility_status, reasons, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                approval_id,
                thread_id,
                session_id,
                order_id,
                after_sale_id,
                order_status,
                buyer_id,
                buyer_name,
                eligibility_status,
                json.dumps(reasons or [], ensure_ascii=False),
                PENDING,
                utc_now_iso(),
            ),
        )
        row = connection.execute(
            "SELECT * FROM refund_approval_requests WHERE approval_id = ?", (approval_id,)
        ).fetchone()
    return _row_to_dict(row)


def list_requests(
    status: str | None = PENDING,
    *,
    limit: int = 100,
    db_path: Path | str | None = None,
) -> list[dict]:
    """按状态列出审批单（默认只看待审批，新到旧）。"""

    db_path = _path(db_path)
    if str(db_path) not in _ENSURED:
        ensure_schema(db_path)

    with transaction(db_path) as connection:
        if status:
            rows = connection.execute(
                "SELECT * FROM refund_approval_requests WHERE status = ?"
                " ORDER BY created_at DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM refund_approval_requests ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [_row_to_dict(row) for row in rows]


def get(approval_id: str, db_path: Path | str | None = None) -> dict | None:
    db_path = _path(db_path)
    if str(db_path) not in _ENSURED:
        ensure_schema(db_path)

    with transaction(db_path) as connection:
        row = connection.execute(
            "SELECT * FROM refund_approval_requests WHERE approval_id = ?", (approval_id,)
        ).fetchone()
    return _row_to_dict(row) if row else None


def latest_decided_for_session(
    session_id: str, db_path: Path | str | None = None
) -> dict | None:
    """取该会话最近一条已裁决的审批单，供买家追问进度时回答真实审批结论。

    真实中台没有退款流水（Mock 明确返回 not available），平台自己的审批结果
    不能因此丢失，所以按会话从本地审批表补一条事实。
    """

    if not session_id:
        return None
    db_path = _path(db_path)
    if str(db_path) not in _ENSURED:
        ensure_schema(db_path)

    with transaction(db_path) as connection:
        row = connection.execute(
            """
            SELECT * FROM refund_approval_requests
            WHERE session_id = ? AND status IN (?, ?, ?)
            ORDER BY created_at DESC LIMIT 1
            """,
            (session_id, APPROVED, REJECTED, CANCELLED),
        ).fetchone()
    return _row_to_dict(row) if row else None


def mark_decided(
    thread_id: str,
    approval_id: str,
    *,
    status: str,
    approver: str = "",
    comment: str = "",
    db_path: Path | str | None = None,
) -> None:
    """回写审批结论；找不到待办行时静默跳过（兼容直接调 /chat/resume 的调用方）。"""

    db_path = _path(db_path)
    if str(db_path) not in _ENSURED:
        ensure_schema(db_path)

    with transaction(db_path) as connection:
        connection.execute(
            """
            UPDATE refund_approval_requests
               SET status = ?, approver = ?, comment = ?, decided_at = ?
             WHERE approval_id = ? AND thread_id = ?
            """,
            (status, approver, comment, utc_now_iso(), approval_id, thread_id),
        )
