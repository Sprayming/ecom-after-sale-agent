import type { DemoUser, RuntimeRole } from "../types/api";

interface UserSwitcherProps {
  users: DemoUser[];
  selectedUserId: string;
  onSelectUser: (userId: string) => void;
  role: RuntimeRole;
  onRoleChange: (role: RuntimeRole) => void;
}

const ROLES: Array<{ key: RuntimeRole; label: string; hint: string }> = [
  { key: "buyer", label: "买家", hint: "仅业务库；只能运行时提问，进不了管理台" },
  { key: "support", label: "客服", hint: "可查 internal_playbook，负责处理买家工单" },
  { key: "operator", label: "运营", hint: "可查内部知识，负责退款审批" },
  { key: "supervisor", label: "主管", hint: "全部知识库 + 管理台全权限" },
  { key: "tester", label: "测试", hint: "全部知识库 + 管理台全权限" },
];

export function UserSwitcher({ users, selectedUserId, onSelectUser, role, onRoleChange }: UserSwitcherProps) {
  return (
    <div className="panel user-panel">
      <div className="panel-header">
        <span>调试用户与身份</span>
        <small>切换用户/角色会重置会话；runtime_role 只由这里注入，消息文本自称无效</small>
      </div>
      <div className="user-tabs">
        {users.map((user) => (
          <button
            key={user.profile.userId}
            type="button"
            className={user.profile.userId === selectedUserId ? "active" : ""}
            onClick={() => onSelectUser(user.profile.userId)}
          >
            <strong>{user.profile.nickname}</strong>
            <small>
              {user.profile.userId} · {user.profile.buyerLevel} · risk {user.profile.riskLevel}
            </small>
            {user.profile.userId === "buyer-gray-whitelist" && (
              <em className="gray-tag">灰度白名单</em>
            )}
          </button>
        ))}
      </div>
      <div className="role-tabs" role="radiogroup" aria-label="运行时角色">
        <span className="role-label">运行时角色（runtime_role）：</span>
        {ROLES.map((item) => (
          <button
            key={item.key}
            type="button"
            role="radio"
            aria-checked={role === item.key}
            className={role === item.key ? "active" : ""}
            title={item.hint}
            onClick={() => onRoleChange(item.key)}
          >
            {item.label}
          </button>
        ))}
        <small className="role-hint">{ROLES.find((r) => r.key === role)?.hint}</small>
      </div>
    </div>
  );
}
