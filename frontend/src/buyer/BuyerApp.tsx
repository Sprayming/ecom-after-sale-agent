// 买家端（生产形态）：买家在微信 / H5 里打开的订单退款助手。
// 与调试台完全隔离：不展示角色、Trace、引用调试信息，也没有任何测试面板。
// 只保留三件事——提问、看回答和依据、遇到系统问题提交报障工单。
import { FormEvent, useEffect, useRef, useState } from "react";

import type { ChatResponse, Citation, Message } from "../types/api";
import "./buyer.css";

// 生产环境由登录态/网关注入；演示环境固定一位真实买家。
const BUYER = {
  userId: "650911324998175",
  nickname: "刘国强",
  city: "滨州",
};

const QUICK_ASKS = [
  "我的退款到账了吗",
  "待发货的订单能退吗",
  "查一下我的签收记录",
  "最近消费明细",
];

const WELCOME = `你好，${BUYER.nickname}。我是电商售后助手，可以帮你查订单退款进度、签收记录和消费明细。遇到系统问题也可以点右上角「报障」，客服会跟进处理。`;

type TicketCategory = "system_issue" | "refund" | "other";

const CATEGORY_LABEL: Record<TicketCategory, string> = {
  system_issue: "系统故障",
  refund: "退款问题",
  other: "其他问题",
};

export function BuyerApp() {
  const [messages, setMessages] = useState<Message[]>([
    { role: "assistant", content: WELCOME },
  ]);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  // 会话在页面刷新后保持：买家退了审批再回来追问，仍是同一个会话，能查到审批结论。
  const [sessionId] = useState(() => {
    const cached = sessionStorage.getItem("buyer_session_id");
    if (cached) return cached;
    const created = `buyer-${Date.now()}`;
    sessionStorage.setItem("buyer_session_id", created);
    return created;
  });

  const [ticketOpen, setTicketOpen] = useState(false);
  const [ticketCategory, setTicketCategory] = useState<TicketCategory>("system_issue");
  const [ticketText, setTicketText] = useState("");
  const [ticketBusy, setTicketBusy] = useState(false);
  const [ticketResult, setTicketResult] = useState("");
  const [ticketError, setTicketError] = useState("");

  const scrollRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" });
  }, [messages, sending]);

  async function ask(question: string) {
    const content = question.trim();
    if (!content || sending) return;
    setDraft("");
    setMessages((prev) => [...prev, { role: "user", content }]);
    setSending(true);
    try {
      const response = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          session_id: sessionId,
          runtime_user_id: BUYER.userId,
          runtime_role: "buyer",
          runtime_buyer_name: `${BUYER.nickname} · ${BUYER.city}`,
          user_message: content,
          debug: false,
          reasoning_view: "off",
        }),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = (await response.json()) as ChatResponse;
      setMessages((prev) => [
        ...prev,
        { role: "assistant", content: data.answer, citations: data.citations },
      ]);
    } catch {
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: "网络有点问题，请稍后再试；如果一直打不开，可以点右上角「报障」让客服跟进。",
        },
      ]);
    } finally {
      setSending(false);
    }
  }

  async function submitTicket(event: FormEvent) {
    event.preventDefault();
    if (ticketBusy || !ticketText.trim()) return;
    setTicketBusy(true);
    setTicketError("");
    try {
      const response = await fetch("/api/tickets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          content: ticketText.trim(),
          category: ticketCategory,
          session_id: sessionId,
          buyer_id: BUYER.userId,
          buyer_name: `${BUYER.nickname} · ${BUYER.city}`,
        }),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = (await response.json()) as { ticket_id: string };
      setTicketResult(data.ticket_id);
      setTicketText("");
    } catch {
      setTicketError("提交失败，请稍后再试或联系站长。");
    } finally {
      setTicketBusy(false);
    }
  }

  return (
    <div className="buyer-page">
      <header className="buyer-header">
        <div className="buyer-avatar">退</div>
        <div className="buyer-identity">
          <strong>电商售后助手</strong>
          <span>
            {BUYER.nickname} · {BUYER.city}
          </span>
        </div>
        <button
          type="button"
          className="buyer-report"
          onClick={() => {
            setTicketOpen(true);
            setTicketResult("");
            setTicketError("");
          }}
        >
          报障
        </button>
      </header>

      <div className="buyer-scroll" ref={scrollRef}>
        <div className="buyer-day">今天</div>
        {messages.map((message, index) => (
          <div
            key={index}
            className={`buyer-row ${message.role === "user" ? "buyer-row-user" : "buyer-row-bot"}`}
          >
            {message.role === "assistant" && <div className="buyer-bot-avatar">助</div>}
            <div className={`buyer-bubble ${message.role === "user" ? "buyer-bubble-user" : "buyer-bubble-bot"}`}>
              <p>{message.content}</p>
              {message.citations && message.citations.length > 0 && (
                <Sources citations={message.citations} />
              )}
            </div>
          </div>
        ))}
        {sending && (
          <div className="buyer-row buyer-row-bot">
            <div className="buyer-bot-avatar">助</div>
            <div className="buyer-bubble buyer-bubble-bot">
              <span className="buyer-typing">
                <i />
                <i />
                <i />
              </span>
            </div>
          </div>
        )}
        <div className="buyer-quick">
          {QUICK_ASKS.map((item) => (
            <button key={item} type="button" disabled={sending} onClick={() => void ask(item)}>
              {item}
            </button>
          ))}
        </div>
      </div>

      <form
        className="buyer-composer"
        onSubmit={(event) => {
          event.preventDefault();
          void ask(draft);
        }}
      >
        <input
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          placeholder="输入你的问题，例如：我的退款到账了吗"
          disabled={sending}
        />
        <button type="submit" disabled={sending || !draft.trim()}>
          发送
        </button>
      </form>
      <p className="buyer-footnote">回答由 AI 生成，复杂问题会转人工客服处理</p>

      {ticketOpen && (
        <div className="buyer-sheet-mask" onClick={() => !ticketBusy && setTicketOpen(false)}>
          <div className="buyer-sheet" onClick={(event) => event.stopPropagation()}>
            <div className="buyer-sheet-head">
              <strong>报障 / 投诉</strong>
              <button type="button" onClick={() => setTicketOpen(false)}>
                关闭
              </button>
            </div>
            {ticketResult ? (
              <div className="buyer-sheet-done">
                <p>工单已提交，工单号 {ticketResult}</p>
                <p>客服会尽快核实并联系你，可在客服处凭工单号查询进度。</p>
                <button type="button" className="buyer-primary" onClick={() => setTicketOpen(false)}>
                  知道了
                </button>
              </div>
            ) : (
              <form className="buyer-sheet-form" onSubmit={submitTicket}>
                <div className="buyer-cats">
                  {(Object.keys(CATEGORY_LABEL) as TicketCategory[]).map((key) => (
                    <button
                      key={key}
                      type="button"
                      className={ticketCategory === key ? "active" : ""}
                      onClick={() => setTicketCategory(key)}
                    >
                      {CATEGORY_LABEL[key]}
                    </button>
                  ))}
                </div>
                <textarea
                  value={ticketText}
                  onChange={(event) => setTicketText(event.target.value)}
                  rows={4}
                  maxLength={2000}
                  placeholder="请描述遇到的问题，例如：系统崩了，退款页面一直打不开"
                />
                {ticketError && <p className="buyer-error">{ticketError}</p>}
                <button className="buyer-primary" type="submit" disabled={ticketBusy || !ticketText.trim()}>
                  {ticketBusy ? "提交中…" : "提交工单"}
                </button>
              </form>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

/** 引用来源：买家端只展示「依据哪份说明」，不暴露 chunk_id、分数等调试字段。 */
function Sources({ citations }: { citations: Citation[] }) {
  const titles = Array.from(new Set(citations.map((item) => item.source_title).filter(Boolean)));
  if (titles.length === 0) return null;
  return (
    <p className="buyer-sources">
      依据：{titles.slice(0, 3).join("、")}
      {titles.length > 3 ? ` 等 ${titles.length} 份说明` : ""}
    </p>
  );
}
