// 对话调试台（测试独享）：切换演示买家与运行时角色，观察检索、引用、Trace 与成本信号。
// 角色切换只影响 /chat 的 runtime_role，用于验收 RBAC；后台权限仍由登录账号决定。
import { FormEvent, useState } from "react";

import { useAgentChat } from "../hooks/useAgentChat";
import { MessageList } from "./MessageList";
import { SampleQuestions } from "./SampleQuestions";
import { TracePanel } from "./TracePanel";
import { UserSwitcher } from "./UserSwitcher";

export function DebugConsole() {
  const {
    users,
    selectedUser,
    selectedUserId,
    role,
    messages,
    isLoading,
    activeResponse,
    selectUser,
    selectRole,
    sendMessage,
  } = useAgentChat();

  const [draft, setDraft] = useState("我的退款到账了吗");

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (isLoading || !draft.trim()) return;
    await sendMessage(draft.trim());
  }

  return (
    <>
      <UserSwitcher
        users={users}
        selectedUserId={selectedUserId}
        onSelectUser={selectUser}
        role={role}
        onRoleChange={selectRole}
      />

      <section className="top-grid" aria-label="对话与调试">
        <MessageList messages={messages} isLoading={isLoading} showDebug />
        <TracePanel response={activeResponse} />
      </section>

      <section className="bottom-grid" aria-label="输入与示例">
        <form className="panel composer-panel" onSubmit={handleSubmit}>
          <div className="panel-header">
            <span>输入用户问题</span>
            <small>当前用户: {selectedUser.profile.nickname}</small>
          </div>

          <textarea
            id="question"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            disabled={isLoading}
            rows={4}
            placeholder="例如：这卡买完还没使，能退不"
          />

          <div className="composer-actions">
            <button className="submit-button" disabled={isLoading} type="submit">
              {isLoading ? "处理中..." : "发送"}
            </button>
          </div>
        </form>

        <SampleQuestions disabled={isLoading} onSelect={setDraft} />
      </section>
    </>
  );
}
