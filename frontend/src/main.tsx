import React from "react";
import ReactDOM from "react-dom/client";

import App from "./App";
import { BuyerApp } from "./buyer/BuyerApp";
import "./styles.css";

// 两个独立入口共用一个构建：
// - /buyer（或旧的 ?mode=buyer）→ 生产形态的买家端；
// - 其余路径 → 内部调试台（含管理者后台）。
const params = new URLSearchParams(window.location.search);
const isBuyerEntry =
  window.location.pathname.startsWith("/buyer") || params.get("mode") === "buyer";

// 两个入口的浏览器标签标题也不同，买家端不该出现「调试后台」字样。
document.title = isBuyerEntry ? "电商售后助手" : "电商售后 Agent 调试后台";

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>{isBuyerEntry ? <BuyerApp /> : <App />}</React.StrictMode>,
);
