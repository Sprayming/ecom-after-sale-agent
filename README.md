# 电商售后 Agent（买家域 · buyer-order-refund-agent）

面向电商买家订单签收 / 退款 / 签收记录 / 消费查询等高频审批场景的 AI 审批助手。**个人独立项目**：以真实业务痛点为原型，通过 Mock 买家域微服务复刻场景做技术验证。

## 界面预览

**对话调试台**：买家用自然语言提审批诉求，Agent 按 6 层决策链逐层校验后给出结论，并回显工具调用与耗时。

![对话调试台](docs/images/02-chat-console.jpg)

**决策轨迹**：每轮对话的意图、业务事实、校验结果与草案全部落成可追溯的轨迹。

![决策轨迹](docs/images/03-chat-dialog.jpg)

**管理后台**：退款审批、工单、知识库上传、审核流、发布与回滚、灰度、角色与账号、审计日志、评测共 9 个模块，按 RBAC 角色分发可见性。

![管理后台](docs/images/01-admin-workbench.jpg)

## 核心设计

- **业务契约驱动**：将"这笔订单能不能退款"抽象为 `BusinessFactNeed` 契约（7 类事实查询：活动完成度 / 成交单量 / 活动资格 / 售后单退款 / 订单状态 / 物流签收 / 支付消费），LLM 仅负责生成草案，后端硬校验锁定审批口径
- **6 层决策链**：意图识别 → 业务事实契约 → 证据校验 → 风险与权限门禁 → 草案生成 → 终审校验，每层输入输出结构化，单层异常不拖垮全链路
- **双轨 RAG**：稳定知识（退款规则 / 话术）走向量检索，实时业务事实走 Tool-Calling 查询 Mock 微服务，杜绝模型编造
- **全链路 Trace 调试台**：记录每轮对话的决策轨迹与工具调用，线上问题可逐层定位
- **知识生命周期**：草稿 → 审核 → 发布 → 灰度 → 回滚，配套 RBAC 角色可见性与管理后台

## 技术栈

- 后端：Python / FastAPI / SQLite（知识发布与审计）/ ChromaDB（向量检索）/ BM25 + RRF 融合
- 前端：React 19 / TypeScript / Vite（审批对话台 + 管理后台 + Trace 面板，浏览器标题「电商售后 Agent 调试后台」，买家端为「电商售后助手」）
- 质量：pytest 98 项自动化测试 / 22 条评估样本（复杂查询 / 投诉 / 边界案例）

## 快速开始

```bash
# 后端
cd backend
pip install -r requirements.txt
cp ../course.env.example ../course.env  # 填入你的 OpenAI 兼容接口 Key
uvicorn main:app --reload --port 8000

# Mock 买家域微服务(另开终端,端口 8082)
cd backend
uvicorn buyer_service_mock:app --port 8082

# 前端
cd frontend
npm install
npm run dev

# 测试
cd backend && pytest
```

> 配置说明：模型走 OpenAI 兼容接口（硅基流动 / DeepSeek 等均可），将 `course.env.example` 复制为 `course.env` 并填入自己的 Key。

### 数据源模式

买家域事实服务自带电商售后事实库（SQLite：`backend/data/buyer_facts.db`，首次启动自动建表播种），不再返回手写 Mock：

- 订单列表 → 待发货 / 已签收 / 已关闭 / 已退款四态订单
- 物流签收 → 按订单号回查发货、签收时间与关联售后单
- 售后单退款 → 处理中 / 已到账 / 已驳回三种状态（不传售后单号返回最近三条）
- 活动完成度 / 活动资格 → 促销活动目标单量与参与资格（含不通过原因）
- 支付消费 → 区间消费金额、订单笔数与退款金额占比
- 前端买家下拉框为演示库内买家 ID（刘国强 / 韦志宁 / 顾宗峰），评测用 `eval-buyer`
- 事实库路径可用 `BUYER_FACT_DB` 覆盖；接真实电商后端时只改 `BUYER_SERVICE_BASE_URL`，Agent 协议不动

### 上游数据中台与库名

- 上游数据中台 MySQL 库已统一改名为 `ecom_platform`，本地只读快照为 `ecom-data-platform/data/ecom_platform.db`；评测中心的数据质量明细直接读这份快照，不要再指向旧库名
- 评测中心内部常量（`eval_center/collectors.py` 的 `RIDE_PY` / `RIDE_JAVA`）沿用旧命名，只是跨项目别名，实际指向 `ecom-nl2sql-python` / `ecom-nl2sql-java` 两个 ecom 项目；数据库一律读 `ecom_platform`

### 管理后台登录（内部员工）

RBAC 五个角色，服务端强制校验（前端隐藏入口只是体验优化）：

| 角色 | 能做什么 |
|---|---|
| 买家 `buyer` | 只能在运行时提问（查退款/签收/消费、提交报障工单），进不了管理者后台 |
| 客服 `support` | 运行时知识库问答（可见 internal_playbook）+ 处理买家报障/投诉工单 |
| 运营 `operator` | 运行时问答 + 退款审批（通过/驳回），可看审计与评测 |
| 主管 `supervisor` | 全部权限：角色与账号管理、知识库上传/删减/审核/发布/灰度/回滚、退款审批、工单 |
| 测试 `tester` | 与主管相同（全部权限开放） |

首次启动会自动播种五个演示账号（密码为 `AGENT_AUTH_SEED_PASSWORD`，默认 `demo123456`）：`supervisor` / `tester` / `operator` / `support` / `buyer`。老库（四角色 viewer/editor/reviewer/publisher）启动时自动迁移角色名，无需重建数据库。

会话使用 HttpOnly Cookie（8 小时），前端不接触任何令牌；机器调用仍可用 `X-Admin-Token`（视作主管）。

登录页支持自助注册：注册账号固定为 `buyer`（仅运行时提问），注册后自动登录；需要其他角色由主管/测试在「角色与账号」里分配。角色与账号管理（增删账号、改角色、重置密码、停用）仅主管/测试可见，所有变更写入审计。生产环境可设 `AGENT_ALLOW_SELF_REGISTER=false` 关闭注册入口。


## Docker 一键部署

```bash
cp course.env.example course.env   # 先填入自己的 Key(只读挂载进容器,不打包进镜像)
docker compose up -d --build
```

- 前端对话台：http://localhost （默认 80 端口，`FRONTEND_PORT=8080 docker compose up -d` 可改）
- 后端 API + Trace 调试台：http://localhost:8000
- 三个容器：`frontend`（nginx 托管 React 产物，`/api` 反代后端）→ `backend`（FastAPI，首启自动播种 SQLite 平台库）→ `buyer-mock`（Mock 买家域微服务，仅容器内网可见）
- 接真实买家域后端时，只需把 `docker-compose.yml` 里 `BUYER_SERVICE_BASE_URL` 改为真实地址

## 目录结构

```
backend/
  agents/        # Agent 编排
  api/           # FastAPI 路由（含管理端）
  planner/       # 意图识别与任务规划
  rag/           # 双轨检索（向量 + BM25 + RRF 融合 + Rerank）
  tools/         # Tool-Calling 契约与运行时
  store/         # 知识生命周期（发布/灰度/回滚/审计）
  policies/      # 审批策略硬校验
  evals/         # 评估样本与回归
  tests/         # 98 项自动化测试
frontend/
  src/           # 对话台 / 管理后台 / Trace 调试台
```

## 开发流程

改动一律走「分支 + Pull Request」，不直接推 `main`：

```bash
git checkout -b feat/xxx        # 或 docs/xxx、fix/xxx、refactor/xxx
# ... 修改 ...
cd backend && pytest            # 涉及代码时，合并前必须本地全绿
git push -u origin feat/xxx
gh pr create --fill
```

- **分支命名**：`feat/` 新功能、`fix/` 修复、`docs/` 文档、`refactor/` 重构
- **提交信息**：`type(scope): 摘要`，与仓库现有提交保持一致
- **PR 正文**必须写清两件事：改了什么、怎么验证（测试命令与关键输出，或界面截图）
- **合并方式**：squash merge，保持 `main` 历史线性；合并后删除远端与本地分支
- **审批与回滚**：涉及退款资格、运费承担等策略改动时，PR 里需附上对应测试用例；上线后异常按 `store/` 的发布记录回滚
