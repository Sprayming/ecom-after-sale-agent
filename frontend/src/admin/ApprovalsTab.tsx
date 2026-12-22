// 退款审批待办（运营/主管/测试）：买家发起的高风险退款单在这里人工把关。
// 通过/驳回都会恢复挂起的 LangGraph 图；驳回必须写理由（后端 422 兜底）。
import { useCallback, useEffect, useState } from "react";
import { decideApproval, formatApiError, listApprovals } from "../lib/adminClient";
import type { RefundApprovalView } from "../types/api";

const STATUS_LABEL: Record<RefundApprovalView["status"], string> = {
  pending: "待审批",
  approved: "已通过",
  rejected: "已驳回",
  cancelled: "已作废",
};

export function ApprovalsTab() {
  const [rows, setRows] = useState<RefundApprovalView[]>([]);
  const [status, setStatus] = useState("pending");
  const [error, setError] = useState("");
  const [busyId, setBusyId] = useState("");

  const refresh = useCallback(async () => {
    setRows(await listApprovals(status));
  }, [status]);

  useEffect(() => {
    refresh().catch((err) => setError(formatApiError(err)));
  }, [refresh]);

  async function decide(row: RefundApprovalView, approved: boolean) {
    let comment = "";
    if (!approved) {
      const input = window.prompt(`驳回 ${row.order_id || row.thread_id} 的退款申请，请填写理由`);
      if (input === null) return;
      if (!input.trim()) {
        setError("驳回必须填写理由");
        return;
      }
      comment = input.trim();
    }
    setBusyId(row.approval_id);
    setError("");
    try {
      await decideApproval(row.approval_id, approved, comment);
      await refresh();
    } catch (err) {
      setError(formatApiError(err));
    } finally {
      setBusyId("");
    }
  }

  return (
    <div className="users-tab">
      <div className="users-toolbar">
        <span className="users-hint">
          买家发起的高风险退款会挂在这里；通过/驳回会恢复暂停的审批流程。
        </span>
        <select value={status} onChange={(event) => setStatus(event.target.value)}>
          <option value="pending">只看待审批</option>
          <option value="approved">已通过</option>
          <option value="rejected">已驳回</option>
          <option value="cancelled">已作废</option>
          <option value="">全部</option>
        </select>
      </div>

      {error && <p className="admin-error">{error}</p>}

      <table className="users-table">
        <thead>
          <tr>
            <th>买家</th>
            <th>订单</th>
            <th>资格判断</th>
            <th>理由</th>
            <th>发起时间</th>
            <th>状态</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 && (
            <tr>
              <td colSpan={7}>当前没有符合条件的审批单。</td>
            </tr>
          )}
          {rows.map((row) => (
            <tr key={row.approval_id}>
              <td className="users-name">
                {row.buyer_name || row.buyer_id || "未知买家"}
                <br />
                <small>{row.buyer_id}</small>
              </td>
              <td>
                {row.order_id || "—"}
                <br />
                <small>
                  订单状态：{row.order_status || "未知"}
                  {row.after_sale_id ? ` · 售后单 ${row.after_sale_id}` : ""}
                </small>
              </td>
              <td>{row.eligibility_status || "—"}</td>
              <td>{(row.reasons || []).join("；") || "—"}</td>
              <td>{row.created_at}</td>
              <td>
                <span className={`status-pill ${row.status === "pending" ? "active" : "disabled"}`}>
                  {STATUS_LABEL[row.status] || row.status}
                </span>
                {row.approver && (
                  <>
                    <br />
                    <small>
                      {row.approver}：{row.comment || "—"}
                    </small>
                  </>
                )}
              </td>
              <td className="users-actions">
                <button
                  type="button"
                  className="mini-button"
                  disabled={busyId === row.approval_id || row.status !== "pending"}
                  onClick={() => void decide(row, true)}
                >
                  通过
                </button>
                <button
                  type="button"
                  className="mini-button danger"
                  disabled={busyId === row.approval_id || row.status !== "pending"}
                  onClick={() => void decide(row, false)}
                >
                  驳回
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
