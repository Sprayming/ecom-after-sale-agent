// 评测（只读）：展示最新一次意图识别对照结果，不在后台触发跑分。
import { useEffect, useState } from "react";
import { ConfigProvider, Table, Tag } from "antd";
import zhCN from "antd/locale/zh_CN";
import type { ColumnsType } from "antd/es/table";
import {
  type IntentEvalFailure,
  type IntentEvalReport,
  formatApiError,
  getIntentEvalReport,
} from "../lib/adminClient";
import { EvalChart } from "../components/EvalChart";
import { ErrorBanner } from "./ui";

const PROVIDER_LABELS: Record<string, string> = {
  rules: "规则",
  hybrid: "规则 + 语义兜底",
  llm: "全量 LLM",
  jev: "Jev",
};

function percent(value: number): string {
  return `${(value * 100).toFixed(2)}%`;
}

function latency(value: number): string {
  return value > 0 ? `${Math.round(value)} ms` : "—";
}

// 失败样本可能上百条，表格交给 antd 托管分页与横向滚动，省掉手写分页状态。
const FAILURE_COLUMNS: ColumnsType<IntentEvalFailure> = [
  {
    title: "方案",
    dataIndex: "provider",
    width: 150,
    render: (value: string) => <Tag color="blue">{PROVIDER_LABELS[value] ?? value}</Tag>,
  },
  { title: "样本", dataIndex: "case_id", width: 120, className: "cell-sub" },
  { title: "买家原话", dataIndex: "message" },
  { title: "期望意图", dataIndex: "expected", width: 140 },
  { title: "实际判定", dataIndex: "actual", width: 140 },
  {
    title: "标签",
    dataIndex: "tags",
    width: 180,
    render: (value: string) => (value ? <Tag>{value}</Tag> : "—"),
  },
];

export function EvalTab() {
  const [report, setReport] = useState<IntentEvalReport | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getIntentEvalReport()
      .then(setReport)
      .catch((e) => setError(formatApiError(e)));
  }, []);

  if (error) {
    return (
      <div className="admin-tab">
        <ErrorBanner message={error} onClose={() => setError(null)} />
      </div>
    );
  }

  if (!report) {
    return <p className="admin-hint">正在读取评测报告…</p>;
  }

  if (!report.available) {
    return (
      <div className="admin-tab">
        <h3 className="admin-section-title">意图识别对照评测</h3>
        <p className="admin-hint">
          暂无评测报告。在 backend 目录运行
          <code> python -m evals.intent_bakeoff --providers rules,hybrid,llm </code>
          生成后，这里会自动展示最新一次结果。
        </p>
      </div>
    );
  }

  return (
    <div className="admin-tab">
      <h3 className="admin-section-title">意图识别对照评测（最新一次）</h3>
      <p className="admin-hint">
        数据集 {report.dataset_version || "版本未记录（旧报告）"}
        {report.dataset_sha256 ? `（${report.dataset_sha256}）` : ""} · 样本{" "}
        {report.cases_count} 条 · 生成于 {report.generated_at} · 分类模型{" "}
        {report.llm_model} · 报告 {report.report_file}
      </p>

      <table className="admin-table">
        <thead>
          <tr>
            <th>方案</th>
            <th>准确率</th>
            <th>macro-F1</th>
            <th>平均延迟</th>
            <th>P95 延迟</th>
            <th>失败样本</th>
          </tr>
        </thead>
        <tbody>
          {report.providers.map((provider) => (
            <tr key={provider.key}>
              <td>
                <strong>{PROVIDER_LABELS[provider.key] ?? provider.key}</strong>
              </td>
              <td>{provider.status === "ok" ? percent(provider.accuracy) : "未执行"}</td>
              <td>{provider.status === "ok" ? provider.macro_f1.toFixed(4) : "—"}</td>
              <td>{latency(provider.avg_ms)}</td>
              <td>{latency(provider.p95_ms)}</td>
              <td>{provider.failure_count}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <h3 className="admin-section-title">方案对照图</h3>
      <EvalChart providers={report.providers} />

      <h3 className="admin-section-title">失败样本（{report.failures.length}）</h3>
      {report.failures.length === 0 ? (
        <p className="admin-hint">本次对照没有失败样本。</p>
      ) : (
        <ConfigProvider locale={zhCN}>
          <Table<IntentEvalFailure>
            rowKey={(row) => `${row.provider}-${row.case_id}`}
            size="small"
            columns={FAILURE_COLUMNS}
            dataSource={report.failures}
            pagination={{
              pageSize: 10,
              hideOnSinglePage: true,
              showTotal: (total) => `共 ${total} 条失败样本`,
            }}
          />
        </ConfigProvider>
      )}

      <p className="admin-hint">
        数据集为自建中文口语样本（含否定、同义改写、关键词冲突与业务外边界），非盲测；
        指标用于版本间横向对比，不代表线上真实分布。报告只读，跑分请在 backend 执行命令行。
      </p>
    </div>
  );
}
