// 工单（客服/主管/测试）：买家在运行时提交报障/投诉，落到客服账号处理。
// 状态流转 open（待处理）→ processing（处理中）→ resolved（已解决）。
import { useCallback, useEffect, useState } from "react";
import { formatApiError, listTickets, updateTicket } from "../lib/adminClient";
import type { SupportTicketView } from "../types/api";

const STATUS_LABEL: Record<SupportTicketView["status"], string> = {
  open: "待处理",
  processing: "处理中",
  resolved: "已解决",
};

const CATEGORY_LABEL: Record<string, string> = {
  system_issue: "系统故障",
  refund: "退款问题",
  other: "其他",
};

export function TicketsTab() {
  const [rows, setRows] = useState<SupportTicketView[]>([]);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [busyId, setBusyId] = useState("");

  const refresh = useCallback(async () => {
    setRows(await listTickets(status || undefined));
  }, [status]);

  useEffect(() => {
    refresh().catch((err) => setError(formatApiError(err)));
  }, [refresh]);

  async function run(ticketId: string, action: () => Promise<unknown>) {
    setBusyId(ticketId);
    setError("");
    try {
      await action();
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
          买家反馈的报障与投诉都在这里，接单后处理人自动记成当前账号。
        </span>
        <select value={status} onChange={(event) => setStatus(event.target.value)}>
          <option value="">全部工单</option>
          <option value="open">待处理</option>
          <option value="processing">处理中</option>
          <option value="resolved">已解决</option>
        </select>
      </div>

      {error && <p className="admin-error">{error}</p>}

      <table className="users-table">
        <thead>
          <tr>
            <th>买家</th>
            <th>类型</th>
            <th>问题描述</th>
            <th>状态</th>
            <th>处理人 / 回复</th>
            <th>提交时间</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 && (
            <tr>
              <td colSpan={7}>暂无工单。</td>
            </tr>
          )}
          {rows.map((row) => (
            <tr key={row.ticket_id}>
              <td className="users-name">
                {row.buyer_name || row.buyer_id || "买家"}
                <br />
                <small>{row.ticket_id}</small>
              </td>
              <td>{CATEGORY_LABEL[row.category] || row.category}</td>
              <td>{row.content}</td>
              <td>
                <span className={`status-pill ${row.status === "resolved" ? "active" : "disabled"}`}>
                  {STATUS_LABEL[row.status] || row.status}
                </span>
              </td>
              <td>
                {row.assignee || "—"}
                {row.reply && (
                  <>
                    <br />
                    <small>{row.reply}</small>
                  </>
                )}
              </td>
              <td>{row.created_at}</td>
              <td className="users-actions">
                <button
                  type="button"
                  className="mini-button"
                  disabled={busyId === row.ticket_id || row.status !== "open"}
                  onClick={() => void run(row.ticket_id, () => updateTicket(row.ticket_id, { status: "processing" }))}
                >
                  接单
                </button>
                <button
                  type="button"
                  className="mini-button"
                  disabled={busyId === row.ticket_id || row.status === "resolved"}
                  onClick={() => {
                    const reply = window.prompt("回复买家（同时结单）");
                    if (reply === null) return;
                    if (!reply.trim()) {
                      setError("请填写回复内容");
                      return;
                    }
                    void run(row.ticket_id, () =>
                      updateTicket(row.ticket_id, { status: "resolved", reply: reply.trim() }),
                    );
                  }}
                >
                  回复并结单
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
