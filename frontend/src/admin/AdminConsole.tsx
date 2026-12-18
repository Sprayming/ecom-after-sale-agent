// 管理者后台（登录后由 AdminPortal 渲染）：标签页按登录账号角色收敛。
// 客服：工单；运营：退款审批 + 审计/评测；主管/测试：全部（角色与账号、知识库上传/删减、发布回滚）。
// 注意：前端隐藏标签只是体验优化，权限由后端按会话角色强制校验。
import { useState } from "react";
import type { AdminUser } from "../lib/adminClient";
import { ApprovalsTab } from "./ApprovalsTab";
import { AuditTab } from "./AuditTab";
import { DraftsTab } from "./DraftsTab";
import { EvalTab } from "./EvalTab";
import { GrayTab } from "./GrayTab";
import { PublishTab } from "./PublishTab";
import { ReviewTab } from "./ReviewTab";
import { TicketsTab } from "./TicketsTab";
import { UsersTab } from "./UsersTab";

const FULL = ["supervisor", "tester"] as const;

const TABS = [
  { key: "approvals", label: "退款审批", roles: ["operator", ...FULL] },
  { key: "tickets", label: "工单", roles: ["support", ...FULL] },
  { key: "drafts", label: "知识库上传", roles: [...FULL] },
  { key: "review", label: "审核流", roles: [...FULL] },
  { key: "publish", label: "发布与回滚", roles: [...FULL] },
  { key: "gray", label: "灰度", roles: [...FULL] },
  { key: "users", label: "角色与账号", roles: [...FULL] },
  { key: "audit", label: "审计日志", roles: ["operator", ...FULL] },
  { key: "eval", label: "评测", roles: ["operator", ...FULL] },
] as const;

export type TabKey = (typeof TABS)[number]["key"];

function visibleTabs(role: AdminUser["role"]) {
  return TABS.filter((tab) => (tab.roles as readonly string[]).includes(role));
}

export function AdminConsole({ user }: { user: AdminUser }) {
  const tabs = visibleTabs(user.role);
  const [activeTab, setActiveTab] = useState<TabKey>(tabs[0]?.key ?? "tickets");

  return (
    <div className="admin-console">
      <div className="admin-topbar">
        <div className="admin-tabs" role="tablist">
          {tabs.map((tab) => (
            <button
              key={tab.key}
              type="button"
              role="tab"
              aria-selected={activeTab === tab.key}
              className={activeTab === tab.key ? "active" : ""}
              onClick={() => setActiveTab(tab.key)}
            >
              {tab.label}
            </button>
          ))}
        </div>
      </div>

      <div className="admin-tab-body" key={activeTab}>
        {activeTab === "approvals" && <ApprovalsTab />}
        {activeTab === "tickets" && <TicketsTab />}
        {activeTab === "drafts" && <DraftsTab />}
        {activeTab === "review" && <ReviewTab />}
        {activeTab === "publish" && <PublishTab />}
        {activeTab === "gray" && <GrayTab />}
        {activeTab === "users" && <UsersTab />}
        {activeTab === "audit" && <AuditTab />}
        {activeTab === "eval" && <EvalTab />}
      </div>
    </div>
  );
}
