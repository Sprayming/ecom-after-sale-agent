// 内部后台入口：除买家外，所有角色统一先登录，登录后进入各自工作台。
// - 测试：对话调试台（含角色切换/Trace）+ 管理者后台；
// - 主管：管理者后台全部权限；
// - 运营：退款审批 + 审计/评测；
// - 客服：工单；
// - 买家：不登录后台，提示去买家端（/buyer）。
// 前端隐藏只是体验优化，真正的权限由后端按会话角色强制校验。
import { useEffect, useState } from "react";
import {
  type AdminUser,
  fetchCurrentUser,
  formatApiError,
  login,
  logout,
} from "../lib/adminClient";
import { DebugConsole } from "../components/DebugConsole";
import { AdminConsole } from "./AdminConsole";

type PortalView = "admin" | "debug";

const ROLE_LABEL: Record<AdminUser["role"], string> = {
  buyer: "买家",
  support: "客服",
  operator: "运营",
  supervisor: "主管",
  tester: "测试",
};

// 演示账号：与 course.env 的 AGENT_AUTH_SEED_PASSWORD 保持一致（默认 demo123456）。
// 生产改了密码后，要么同步这里，要么整块删掉，避免把真实口令暴露在登录页。
const DEMO_PASSWORD = "demo123456";

const DEMO_ACCOUNTS: {
  username: string;
  password: string;
  label: string;
  role: string;
  note: string;
}[] = [
  { username: "supervisor", password: DEMO_PASSWORD, label: "主管", role: "主管", note: "全权限，含角色与知识库管理" },
  { username: "tester", password: DEMO_PASSWORD, label: "测试", role: "测试", note: "全权限 + 调试台" },
  { username: "operator", password: DEMO_PASSWORD, label: "运营", role: "运营", note: "退款审批、审计与评测" },
  { username: "support", password: DEMO_PASSWORD, label: "客服", role: "客服", note: "处理买家工单" },
  { username: "buyer", password: DEMO_PASSWORD, label: "买家", role: "买家", note: "进不了后台，请用买家端 /buyer" },
];

export function AdminPortal() {
  const [user, setUser] = useState<AdminUser | null>(null);
  const [loading, setLoading] = useState(true);
  const [view, setView] = useState<PortalView>("admin");
  const [draft, setDraft] = useState({ username: "", password: "" });
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    let alive = true;
    fetchCurrentUser()
      .then((current) => {
        if (!alive) return;
        setUser(current);
        // 测试登录后默认进调试台，其余角色只进工作台。
        if (current?.role === "tester") setView("debug");
      })
      .catch(() => undefined)
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, []);

  async function handleLogin(event: React.FormEvent) {
    event.preventDefault();
    setSubmitting(true);
    setError("");
    try {
      const current = await login(draft.username.trim(), draft.password);
      setUser(current);
      setView(current.role === "tester" ? "debug" : "admin");
      setDraft((prev) => ({ ...prev, password: "" }));
    } catch (err) {
      setError(formatApiError(err));
    } finally {
      setSubmitting(false);
    }
  }

  async function handleLogout() {
    await logout().catch(() => undefined);
    setUser(null);
    setView("admin");
  }

  if (loading) {
    return <p className="admin-hint">正在校验登录状态…</p>;
  }

  if (!user) {
    return (
      <div className="admin-auth-wrap">
        <form className="admin-login" onSubmit={handleLogin}>
          <h2>电商订单AI审批中台</h2>
          <p>内部员工登录 · 客服、运营、主管、测试统一从这里登录；买家请使用买家端（/buyer）。</p>
          <div className="demo-chips" role="group" aria-label="演示账号一键填充">
            {DEMO_ACCOUNTS.map((item) => (
              <button
                key={item.username}
                type="button"
                className="demo-chip"
                title={`${item.username} / ${item.password}`}
                onClick={() => {
                  setDraft({ username: item.username, password: item.password });
                  setError("");
                }}
              >
                {item.label}
              </button>
            ))}
          </div>
          <label>
            用户名
            <input
              value={draft.username}
              onChange={(event) => setDraft((prev) => ({ ...prev, username: event.target.value }))}
              autoComplete="username"
              placeholder="例如 supervisor / operator / support / tester"
              required
            />
          </label>
          <label>
            密码
            <input
              type="password"
              value={draft.password}
              onChange={(event) => setDraft((prev) => ({ ...prev, password: event.target.value }))}
              autoComplete="current-password"
              required
            />
          </label>
          {error && <p className="admin-error">{error}</p>}
          <button className="submit-button" type="submit" disabled={submitting}>
            {submitting ? "登录中..." : "登录"}
          </button>
          <div className="demo-box">
            <b>演示账号（启动即预置，密码均为 demo123456）：</b>
            {DEMO_ACCOUNTS.map((item) => (
              <span key={item.username}>
                {item.username} — {item.role}
                {item.note ? `，${item.note}` : ""}
              </span>
            ))}
          </div>
        </form>
      </div>
    );
  }

  // 买家账号不开放后台，直接引导到买家端。
  if (user.role === "buyer") {
    return (
      <div className="admin-auth-wrap">
        <div className="admin-login">
          <h2>买家账号不进后台</h2>
          <p>买家只能在买家端提问和报障，请打开买家端页面继续使用。</p>
          <a className="submit-button" href="/buyer" style={{ display: "block", textAlign: "center" }}>
            打开买家端
          </a>
          <button type="button" className="link-button admin-auth-switch" onClick={handleLogout}>
            退出登录
          </button>
        </div>
      </div>
    );
  }

  const isTester = user.role === "tester";

  return (
    <main className="app-shell">
      <header className="app-header">
        <div>
          <p className="eyebrow">Buyer Order Refund Agent</p>
          <h1>{view === "debug" ? "订单退款 Agent 调试台" : "订单退款 Agent 管理者后台"}</h1>
        </div>
        <p>
          {view === "debug"
            ? "观察向量检索、Citations 引用和成本信号如何支撑 Agent 回答。"
            : "按角色开放知识库、退款审批、工单与账号管理。"}
        </p>
        <nav className="view-switch" aria-label="视图切换">
          {isTester && (
            <>
              <button
                type="button"
                className={view === "debug" ? "active" : ""}
                onClick={() => setView("debug")}
              >
                对话调试
              </button>
              <button
                type="button"
                className={view === "admin" ? "active" : ""}
                onClick={() => setView("admin")}
              >
                管理者后台
              </button>
            </>
          )}
        </nav>
        <div className="account-box">
          <span>
            {user.display_name}（{ROLE_LABEL[user.role]}）
          </span>
          <button type="button" className="mini-button" onClick={handleLogout}>
            退出
          </button>
        </div>
      </header>

      {view === "debug" && isTester ? <DebugConsole /> : <AdminConsole user={user} />}
    </main>
  );
}
