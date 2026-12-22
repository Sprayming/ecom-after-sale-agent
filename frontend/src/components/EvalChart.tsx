// 意图识别方案对照图：左轴准确率，右轴平均 / P95 延迟，横向对比规则、混合、全量 LLM 三套方案。
// 用按需引入（echarts/core）控制包体积，只注册柱图、折线图与必要组件。
import { useEffect, useRef } from "react";
import * as echarts from "echarts/core";
import { BarChart, LineChart } from "echarts/charts";
import {
  GridComponent,
  LegendComponent,
  TooltipComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import type { IntentEvalProvider } from "../lib/adminClient";

echarts.use([
  BarChart,
  LineChart,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  CanvasRenderer,
]);

const PROVIDER_LABELS: Record<string, string> = {
  rules: "规则",
  hybrid: "规则 + 语义兜底",
  llm: "全量 LLM",
  jev: "Jev",
};

export function EvalChart({ providers }: { providers: IntentEvalProvider[] }) {
  const hostRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) {
      return;
    }
    const executed = providers.filter((provider) => provider.status === "ok");
    const chart = echarts.init(host);
    chart.setOption({
      tooltip: { trigger: "axis" },
      legend: {
        top: 0,
        data: ["准确率", "平均延迟", "P95 延迟"],
      },
      grid: { left: 56, right: 64, top: 48, bottom: 32 },
      xAxis: {
        type: "category",
        data: executed.map((provider) => PROVIDER_LABELS[provider.key] ?? provider.key),
      },
      yAxis: [
        {
          type: "value",
          name: "准确率",
          min: 0,
          max: 100,
          axisLabel: { formatter: "{value}%" },
        },
        {
          type: "value",
          name: "延迟 ms",
        },
      ],
      series: [
        {
          name: "准确率",
          type: "bar",
          barWidth: 36,
          itemStyle: { color: "#2f6feb" },
          data: executed.map((provider) => Number((provider.accuracy * 100).toFixed(2))),
        },
        {
          name: "平均延迟",
          type: "line",
          yAxisIndex: 1,
          smooth: true,
          itemStyle: { color: "#f5a524" },
          data: executed.map((provider) => Math.round(provider.avg_ms)),
        },
        {
          name: "P95 延迟",
          type: "line",
          yAxisIndex: 1,
          smooth: true,
          itemStyle: { color: "#e5484d" },
          data: executed.map((provider) => Math.round(provider.p95_ms)),
        },
      ],
    });

    // 侧边栏折叠、窗口缩放时容器宽度会变，交给 ResizeObserver 兜住，避免图表被拉伸变形。
    const observer = new ResizeObserver(() => chart.resize());
    observer.observe(host);
    return () => {
      observer.disconnect();
      chart.dispose();
    };
  }, [providers]);

  return (
    <div
      ref={hostRef}
      style={{ width: "100%", height: 320 }}
      role="img"
      aria-label="意图识别方案准确率与延迟对照图"
    />
  );
}
