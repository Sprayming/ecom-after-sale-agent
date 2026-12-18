interface SampleQuestionsProps {
  disabled: boolean;
  onSelect: (question: string) => void;
}

interface SampleRow {
  q: string;
  tag: string;      // 链路标签，如 "tool" / "hybrid" / "rag" / "edge"
  kind?: string;    // 命中的 BusinessFactNeed.kind（tool-calling 用）
}

// 扁平列表：编号 + 链路标签 + kind 徽章（方便在调试台一眼看出这条预期走哪条分支）。
// 所有带参数的问题对齐 buyer_service_mock（8082）内置的电商事实库，确保点了就能拿到 found=True。
// 默认买家（前端 selectedUserId=650911324998175，刘国强·滨州）真实订单号：ORD-1001 / ORD-1002
// 活动完成度、活动资格、售后单退款进度都由 8082 事实服务提供，可直接点开验证。
const SAMPLE_ROWS: SampleRow[] = [
  // ── ① tool-calling 纯实时业务 ──
  { q: "我今天下了多少单",                              tag: "tool",   kind: "buyer_order_stats" },
  { q: "我本月下了多少单，消费怎么样",                     tag: "tool",   kind: "buyer_order_stats" },
  { q: "本月我的消费里退款占了多少",                       tag: "tool",   kind: "buyer_payment" },
  { q: "我的账户里还有几笔待发货的订单",                    tag: "tool",   kind: "buyer_orders" },
  { q: "订单 ORD-1001 的签收记录",                       tag: "tool",   kind: "buyer_logistics" },
  { q: "查一下我这张 ORD-1002 订单的物流签收情况",          tag: "tool",   kind: "buyer_logistics" },
  { q: "我这月订单消费明细",                              tag: "tool",   kind: "buyer_payment" },
  { q: "我的退款到账了吗",                                tag: "tool",   kind: "buyer_refund" },
  { q: "活动 ACT-12345 我还差几单达标",                   tag: "tool",   kind: "buyer_promotion" },
  { q: "我能参加活动 ACT-12346 吗",                       tag: "tool",   kind: "buyer_qualification" },

  // ── ② 工具 + RAG 混合（事实 + 政策解释） ──
  { q: "我昨天买的套餐现在想退，还剩多少时间能退",           tag: "hybrid" },
  { q: "我有笔订单快超出售后窗口了，还能申请吗",              tag: "hybrid" },
  { q: "ORD-1003 这笔订单已经关闭了，还能退吗",             tag: "hybrid" },
  { q: "我这月下了好几单，售后政策能讲讲吗",                 tag: "hybrid" },

  // ── ③ 纯 RAG 对照组 ──
  { q: "订单买完还没发货，能退不",                         tag: "rag" },
  { q: "会员卡买了一个月没用，会过期吗",                     tag: "rag" },
  { q: "退款一般多长时间到账",                             tag: "rag" },
  { q: "订单能转让给其他买家吗",                            tag: "rag" },
  { q: "平台抽佣比例是多少",                               tag: "rag" },

  // ── ④ 边界 / 寒暄 / 低置信 ──
  { q: "你好",                                           tag: "edge" },
  { q: "谢谢",                                           tag: "edge" },
  { q: "你们平台创始人是谁",                               tag: "edge" },
  { q: "你能帮我写首诗吗",                                 tag: "edge" },
];

const TAG_LABEL: Record<string, string> = {
  tool:   "Tool",
  hybrid: "混合",
  rag:    "RAG",
  edge:   "边界",
};

export function SampleQuestions({ disabled, onSelect }: SampleQuestionsProps) {
  return (
    <div className="panel sample-panel">
      <div className="panel-header">
        <span>示例问题</span>
        <small>点击填入输入框（共 {SAMPLE_ROWS.length} 条）</small>
      </div>
      <ul className="sample-list">
        {SAMPLE_ROWS.map((row, i) => (
          <li key={`${row.tag}-${row.q}`} className="sample-row">
            <span className="sample-idx">{i + 1}.</span>
            <span className={`sample-tag sample-tag-${row.tag}`}>{TAG_LABEL[row.tag]}</span>
            <button
              type="button"
              className="sample-item"
              disabled={disabled}
              onClick={() => onSelect(row.q)}
            >
              {row.q}
            </button>
            {row.kind && <span className="sample-kind">{row.kind}</span>}
          </li>
        ))}
      </ul>
    </div>
  );
}
