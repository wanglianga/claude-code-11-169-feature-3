# 网店售后退换货演练平台（React + TypeScript + FastAPI + SQLite）

一个可一键启动的网店售后（退货退款 / 同款同价换货）全流程演练应用，完整落实题目要求的
**库存承诺时点协议**、角色分工、逐件验收、差异复核、按合格件原实付退款、替换真实补发、
支付回执丢失查询、获准调整与逐项对账。承运、库存、款项全部为**本地演练端**，不接真实商店、快递或银行。

- 前端：React 18 + TypeScript + Vite + React Router（中文界面，角色化工作台）
- 后端：FastAPI + Pydantic + 原生 sqlite3（WAL，`BEGIN IMMEDIATE` 写事务保证竞争安全）
- 数据库：SQLite（文件 `data/aftersales.db`，首次启动自动建表并播种）
- 部署：根目录多阶段 `Dockerfile` + `docker-compose.yml`，单容器同时提供 API 与前端构建产物

> 本项目是**全栈应用**（含供用户完成业务操作的前端页面）；FastAPI 仍自带 OpenAPI/Swagger：
> 启动后访问 <http://localhost:8000/docs>。

> **2026-12-08 新增「退货争议与材料保全」子系统**（题目 169-feature-3）：以虚构收纳盒与明示商家约定
> `BOX_DISPUTE_AGREEMENT_V1` 落地「具体件 × 具体差异主张 → 四分类证据（拍录者/时间/件号/可见面/未知部分/哈希）
> → 质疑 → 补核 → 独立裁定 → 顾客答复 → 独立调整单退款」全链路；选定**原物封签留存 SEAL_RETAIN_V1**
> 保全组织（10 件第0日收到、第5日裁定 = 真实核算 **50 件日**，两岗合计 **50 分钟**工时），
> 并以对照剧本真实演算证据包协议（**10 件日 + 50 分钟**）下第3日底面缺证、商家按约承担 79 元的风险。
> 页面入口：顶部导航「**退货争议**」（`/disputes`），五个交付页签：双方争点 / 仓检逐项回应 / 实际材料保全 /
> 补核与独立裁定 / 钱款调整。两个新剧本：`box-dispute-seal`（31 项断言）、`box-package-missing`（9 项断言）。

---

## 1. 核心决策：换货替换件何时形成库存承诺？

题目给出两种商家都认可的承诺时点，并要求「落实一套库存协议，不要求两个库存引擎」。
本平台**选定并实现协议一：`APPROVE_RESERVE_V1` —— 客服批准换货申请的同一数据库事务内，
把同款同规格替换件从可售库存原子转为「预留」**。承诺说明页（`/commitment`）同时用纯计算轨迹
对照协议二（验收入仓后才预留）在题目五日样例下的不同结果，但不实现第二套库存引擎。

精确规则（后端 `backend/app/domain.py`）：

1. 库存按 **SKU（商品型号 + 规格的精确键）** 分三个桶记账：
   `stock_on_hand`（可售在库，含已预留）、`stock_reserved`（换货预留）、`stock_quarantine`（退回合格件隔离保管）；
   `available = on_hand - reserved`。所有变动追加 `stock_ledger`（append-only）。
2. 客服「批准换货」与预留处于**同一事务**：`available ≥ 1` 时生成 `ACTIVE` 预留、`reserved + 1`，
   **库存承诺此刻形成**；`available = 0` 时生成 `WAITING` 预留并进入 FIFO 等待队列，
   页面明确提示「承诺尚未形成」，顾客必须**明确选择继续等补货或改退款**，不假称批准保证现货。
3. **预留 ≠ 出库**。顾客撤销只释放本申请、本具体件名下未消耗的预留（`ACTIVE→RELEASED`）并解锁具体件，
   释放/补货触发等待队列 FIFO 分配（销售等待→出库交付；换货等待→激活预留）。
4. 补发岗真实发货时才同时 `on_hand -1, reserved -1`（`EXCHANGE_OUT`），预留转 `CONSUMED`；
   **已发出的预留不可能再释放回可售**。
5. 同型号不同规格是不同 SKU，库存与预留绝不按型号名混用；一张申请只能含同一精确规格的具体件。
6. **同一具体件任一时刻只能占用一张未结束售后申请**（申请即置 `IN_RMA + current_rma_id`，
   并有跨单重复校验）；并发争用由 SQLite 写锁 + 读-改-写守卫保证「两人争最后件只许一人取得有效占用」。

题目五日样例在本协议下的真实演算结果（剧本 `canonical-five-days`，13 项断言全过）：

| 时间 | 动作 | 本协议演算结果 |
| --- | --- | --- |
| 第0日 | A/B 获准换货 | 各预留 1 件，`reserved=2, available=0`，承诺形成 |
| 第1日 | C/D 依序各买1件 | 无现货，进入销售等待队列 |
| 第2日 | B 未寄并撤销 | 仅释放 B 自己的预留 → FIFO 分给 C，C 当日交付 |
| 第3日 | A 退物验收合格 | A 的预留早已有效 → 当日真实补发并妥投；A 原物入隔离桶 |
| 第5日 | 补货 2 件到仓 | D 按队列取得 1 件；最终 `on_hand=1, reserved=0, quarantine=1` |

协议二的对照（C/D 第1日买走两件、A 第3日无替换件只能等第5日或明确改退款）由
`GET /api/drill/whatif/protocol-b` 纯函数生成、在承诺说明页与演练中心展示，**不写库**。

---

## 2. 页面与交付物地图

| 题目要求的页面 | 路由 | 说明 |
| --- | --- | --- |
| 顾客申请与承诺说明 | `/apply`、`/commitment` | 选订单→勾选具体件→退货退款/同款换货；未知交付日期强制补证；两种承诺时点对照 |
| 客服处理 | `/cs` | 资格/30日期限/规格/补证核验，批准（同事务预留）/驳回/要求补证 |
| 仓检差异 | `/warehouse` | 包裹到场登记、逐件验收（合格/错物/少件/损坏）、差异由**非原经办**复核 |
| **退货争议与材料保全** | `/disputes`、`/disputes/:batchId` | **本题新增**：批次列表 + 五页签工作台（双方争点/仓检回应/材料保全/补核与独立裁定/钱款调整）；SVG 带件标记资料与封签、哈希、占用核算、复核、裁定版本、调整单 |
| 替换库存与真实补发 | `/dispatch` | 三桶库存、台账、等待队列、补货分配、补发发货、承运妥投、末件竞争、对账 |
| 退款及未完事项 | `/finance`、`/pending` | 退款发起/回执丢失按号查询/幂等；资金调整审批付款；九类待办聚合 |
| 我的售后与详情 | `/my-rmas`、`/rma/:id` | 时间线、预留状态、运单、退款、按角色开放的全部操作 |
| 演练中心 | `/drill` | 12 个可重复运行的剧本（含 2 个争议剧本），含轨迹与逐项断言 |
| 登录 | `/login` | 12 个测试账号一键填充登录（含裁定员/拍录岗/核验岗） |

每个售后单详情页（`/rma/:id`，组件 `src/components/RmaPanel.tsx`）按登录角色内联开放
补证、批准、交寄、到场、验收、复核、撤销、等待/改退款选择、退款发起与查询、调整申请、
补发与妥投等全部操作，并展示 append-only 事件时间线。

### 演练剧本（`backend/app/scenarios.py`，均调用与 HTTP 相同的领域服务）

| 剧本 key | 对应题目演示点 | 断言 |
| --- | --- | --- |
| `canonical-five-days` | 五日样例（批准即预留协议完整演算） | 13 |
| `short-pack` | **拆包少件**：两件各实付50、合格退1件只退50；原经办不能自审 | 6 |
| `wrong-extra` | **错物/多塞一件独立核查**，不按整单退款、不混规格库存 | 4 |
| `duplicate-unit` | **跨申请重复退同一具体件**被 `UNIT_OCCUPIED` 拦截，撤销后恢复 | 5 |
| `cancel-race` | **撤销与收货同刻**：8 轮真实线程竞争，唯一生效且账目一致 | 9 |
| `last-unit-race` | **旧库存页抢末件**：并发购买仅一人出库，另一人排队 | 4 |
| `payment-lost` | **支付回执丢失**：UNKNOWN→按原退款号查询→幂等唯一钱账 | 6 |
| `miscount-stock` | **换货后原物被误计销售库存**：错误更正 422 拦截，RESHELF 获批后才转可售 | 6 |
| `post-exchange-adjust` | **换货已发后又请求退钱**：直接退款被拒，走获准调整单独付款、不双履约 | 6 |
| `stockout-choice` | 无库存时顾客**明确选择继续等补货 / 改退款**两条路径 | 7 |
| `box-dispute-seal` | **收纳盒争议·封签留存五日完整推演（本题主剧本，31 断言）**：10 件 50 件日+50 分钟；只交有利角度、模糊图不定胜诉、同图跨件哈希告警、原经办冒充裁定员 403、第3日底面授权补核、第4日擅拆封签→复核、第5日裁定前新凭证、回避改派、V1/V2 裁定版本不删观点、顾客答复、7900 分独立调整付款、PII 403/脱敏、对账 | 31 |
| `box-package-missing` | **证据包协议对照（9 断言）**：两岗 50 分钟、未核完第10件整批释放被拦、第1日转出占 10 件日；第3日底面缺证且实物不可追回、别件图顶替被 `CROSS_UNIT_HASH` 拒绝、列缺证按约商家承担 7900 并经调整单付款 | 9 |

---

## 3. 技术栈与目录

```
/workspace/169-feature-3
├── Dockerfile                 # 多阶段：node 构建前端 → python:3.12-slim 运行
├── docker-compose.yml         # 一键启动，SQLite 数据卷持久化
├── .dockerignore
├── README.md
├── data/                      # 运行时 SQLite（首次启动自动生成，已 gitignore）
├── backend/
│   ├── requirements.txt
│   ├── pytest.ini
│   ├── scripts/verify_e2e.py  # 对运行中服务的 51 项 HTTP 端到端验证
│   ├── scripts/verify_disputes.py  # 争议与材料保全专项 25 项 HTTP 验证
│   ├── tests/                 # 20 个 pytest（剧本断言 + 领域不变量 + HTTP 流程 + 争议专项）
│   └── app/
│       ├── main.py            # FastAPI、CORS、SPA 托管与深链接回退
│       ├── db.py              # SQLite schema（含 dispute_* / box_* 十张表）、事务、种子数据、密码哈希
│       ├── auth.py            # HMAC 令牌与角色依赖（含 adjudicator/capture/verifier）
│       ├── domain.py         # 全部售后领域服务/状态机/库存台账/退款/调整/对账（含 DISPUTE_MONEY_ADJUST 执行分支）
│       ├── disputes.py       # 【新】退货争议与材料保全：证据/SVG 产物/封签/占用核算/补核/裁定版本/复核/PII
│       ├── scenarios.py       # 12 个演练剧本（含 box-dispute-seal / box-package-missing）与协议二纯算对照
│       └── routers/
│           ├── api.py         # 全部原有 /api 路由
│           └── disputes.py    # 【新】/api/disputes 全部路由与 SVG 文件鉴权
└── frontend/
    ├── package.json / vite.config.ts / tsconfig.json
    └── src/
        ├── api.ts             # 类型化 API 客户端、金额/状态字典
        ├── auth.tsx           # 登录态 Context
        ├── App.tsx            # 路由与角色化导航
        ├── styles.css
        ├── components/        # ui.tsx、RmaPanel.tsx、ScenarioView.tsx
        └── pages/             # Login/Shop/Apply/Commitment/MyRmas/RmaDetail
                               # CsWorkspace/Warehouse/Finance/Dispatch/Drill/Pending
                               # Disputes.tsx（【新】争议列表 + 五页签工作台）
```

金额一律以**整数分**存储与计算（前端显示元）；订单行快照保存商品规格、整数分实付单价、
已交付量与原付款人；售后退款始终回到订单 `payer_user_id`。

---

## 4. 本地启动

> 容器内已预装运行时：Python 3.12.10（`/opt/python-3.12/bin/python3`）、Node 22.14 / npm 10.9
> （`/opt/node-22/bin/node`、`/opt/node-22/bin/npm`）。下列命令在本工作区已实际执行通过。

### 方式 A：Docker Compose 一键启动（推荐交付方式）

```bash
cd /workspace/169-feature-3
docker compose up --build
# 打开 http://localhost:8000 （前端与 API 同源；Swagger 在 /docs）
# 数据持久化在命名卷 aftersales-data（容器内 /app/data/aftersales.db）
docker compose logs -f
docker compose down          # 停止；加 -v 同时删除数据卷
```

Dockerfile 内 pip 使用清华镜像、npm 使用 npmmirror（均带官方源回退）。
当前验证容器内无 Docker 守护进程，故镜像构建未在本环境执行；应用本身已用下述本机方式完整验证。

### 方式 B：本机单进程（后端托管已构建的前端）

```bash
# 1) 后端依赖（工作区已创建 backend/.venv 并安装好依赖）
cd /workspace/169-feature-3/backend
/opt/python-3.12/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements.txt \
  -i https://pypi.tuna.tsinghua.edu.cn/simple

# 2) 前端构建（依赖已安装在 frontend/node_modules）
cd /workspace/169-feature-3/frontend
/opt/node-22/bin/npm install --registry=https://registry.npmmirror.com
./node_modules/.bin/npm run build        # 产物 frontend/dist

# 3) 启动后端（会自动托管 frontend/dist，并把 /cs 等深链接回退到 index.html）
cd /workspace/169-feature-3/backend
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

打开 <http://localhost:8000>。删除 `data/aftersales.db*` 后重启即恢复初始种子。

### 方式 C：前后端开发模式（热更新）

```bash
# 终端 1：后端
cd /workspace/169-feature-3/backend && .venv/bin/uvicorn app.main:app --reload --port 8000

# 终端 2：前端（Vite 5173，/api 代理到 127.0.0.1:8000）
cd /workspace/169-feature-3/frontend && /opt/node-22/bin/npm run dev
# 打开 http://localhost:5173
```

### 重置演示数据

- 界面：用 `admin` 登录 → 调用 `POST /api/admin/reset`（管理员工具，或在演练页重新运行剧本，剧本按 tag 自清重跑）。
- 命令行：`rm -f /workspace/169-feature-3/data/aftersales.db*` 后重启后端。

---

## 5. 测试账号（密码均为 `demo123`）

登录页提供一键填充按钮；也可直接在登录表单输入。

| 账号 | 姓名 | 角色 | 用途 |
| --- | --- | --- | --- |
| `lin` | 林晓 | 顾客 | 主顾客：订单含 14/25 天内交付、45 天超 30 日期限、**交付日期未知需补证**等样例；原付款人 |
| `he` | 何雨 | 顾客 | 第二位顾客 |
| `cs01` | 陈静 | 客服 | 核资格、批准换货（形成预留）、要求补证、调整审批 |
| `wh01` | 王仓 | 仓管 | 到场登记、逐件验收（差异原经办） |
| `wh02` | 李复核 | 仓管 | **仓检争议非原经办复核**（wh01 不能自审，后端 403）；也可办结材料归错件复核 |
| `jd01` | 周正 | 独立裁定员 | 退货争议裁定员（剧本中因与原仓检同班组被顾客申请回避，未出裁定即改派） |
| `jd02` | 吴衡 | 独立裁定员 | 回避后改派的独立裁定员，作出 `DRUL-SEAL-V1/V2` 与包协议缺证裁定 |
| `cap01` | 赵拍 | 拍录岗 | 按获批拍录项目逐面拍录带件标记 SVG（拍录岗，3 分钟/件） |
| `ver01` | 孙验 | 核验岗 | 件号/哈希/可见面独立核验、两岗第 2 岗（2 分钟/件）、授权补核与重新封签 |
| `fin01` | 钱进 | 财务 | 退款发起 / 按原退款号查询 / 调整付款（含争议独立调整单执行） |
| `dp01` | 赵发 | 补发岗 | 替换件真实出库发货、模拟妥投 |
| `admin` | 管理员 | admin | 全部权限（仍受职责分离业务校验约束）、补货、重置、运行演练 |

建议体验路径：`admin` 登录 → 演练中心「一键运行全部剧本」查看 12 个剧本轨迹与断言；
或用 `lin` 登录 → 商城/订单对 `O-SEED-001`（两件耳机）发起申请，再依次切换
`cs01 → wh01/wh02 → dp01 → fin01` 完成协作闭环。

**本题争议子系统推荐路径**：`admin` 登录 → 顶部导航「退货争议」→ 点「▶ 运行封签五日完整演示」
（自动运行 `box-dispute-seal` 并打开 `DBX-SEAL-10` 工作台），依次查看五个页签；
再用 `jd02` 登录可看到裁定工作台（也可在「补核与独立裁定」对已结案件签发新版本）、
用 `wh01` 登录在「仓检逐项回应」页尝试替代回应会被 403、用 `he` 登录直接访问
`/disputes/DBX-SEAL-10` 会收到 403（PII 隔离）；「运行证据包缺底对照」可看
`DBX-PKG-10` 的缺证与商家承担路径。所有页面操作与剧本共用同一组领域服务。

---

## 6. 验证方式与已实际执行的结果

以下验证均在本工作区真实执行，结论只记录实际输出。**2026-12-08（争议子系统交付后）完整复跑结果**：

1. **后端单元/集成测试**：`cd backend && .venv/bin/python -m pytest tests/ -q`
   → **20 passed**（原 13 个 + 新增 `tests/test_disputes.py` 7 个）。新增覆盖：两个争议剧本关键数字
   （50/10 件日、50 分钟、7900 分锁定、V1/V2 版本链、缺证商家承担、顶替/放行守卫触发）、
   新角色登录、`/api/disputes/meta` 与协议对照、SVG 产物令牌访问、无关顾客 403 `DISPUTE_FORBIDDEN`、
   财务标签脱敏、裁定端点角色分离、顾客批次隔离；原有 13 测试（10 剧本断言、唯一占用、部分退款、
   非原经办复核 403、回执幂等、并发竞争、`reconcile()` 全平衡、TestClient 三条 HTTP 流程）全部保持通过。
2. **剧本演算**：HTTP `POST /api/drill/run-all` → **12/12 剧本 `ok=True`，断言合计 106/106 通过**
   （原十剧本 13+6+4+5+9+4+6+6+6+7=66；`box-dispute-seal` **31/31**；`box-package-missing` **9/9**）；
   含 8 轮撤销/收货真实线程竞争与末件双线程竞争。
3. **真实 HTTP 端到端（全新数据库冷启动 uvicorn）**：
   - `.venv/bin/python scripts/verify_e2e.py` → **`VERIFY_OK`，51 项检查全部 PASS、0 FAIL**：
     健康检查、`/` 与 `/drill`、`/cs`、`/disputes` 深链接 SPA 回退、构建 JS 资源、**12 个账号登录角色**
     （含 jd01/jd02/cap01/ver01）、错误密码/无令牌 401、run-all 十二剧本、两个争议剧本最终状态
     （50 件日/50 分钟/7900/双版本；10 件日/缺底面/顶替与放行守卫）、lin 未知交付订单完整角色协作、全局对账。
   - `.venv/bin/python scripts/verify_disputes.py`（新增，25 项）→ **`DISPUTE_VERIFY_OK`，25 PASS / 0 FAIL**：
     元信息与协议对照、两剧本经 HTTP 重跑、顾客批次隔离、占用汇总、PII 完整/脱敏/403、
     案件 2 争点/2 裁定/3 复核/SETTLED、V2 锁定与获准/排除证据、调整单 7900 SUCCESS、
     包协议缺证裁定、SVG 文件无令牌 401/无关顾客 403/query token 200 且含件号与模糊标记、
     同图跨件哈希一致双标记、wh01 裁定 403、顾客拍录 403、三个履职岗位可见、全局对账。
4. **前端类型与构建**：`cd frontend && ./node_modules/.bin/tsc --noEmit` → 退出码 0；
   `./node_modules/.bin/vite build` → 成功（**52 模块**；`dist/index.html` + CSS 19.43KB + JS 306.29KB）。
5. **前端路由初始渲染冒烟**：用 `react-dom/server` 对 `/disputes` 列表与 `/disputes/:batchId`
   做 `renderToString`（临时脚本，已删除）→ 列表/批次页均正常渲染加载态、`App` 路由树含「退货争议」导航，无组件级异常；
   数据态由上述 HTTP 验证覆盖（SSR 不执行 effect）。
6. **手工/页面验证建议**：启动后按第 5 节争议路径点击；演练中心每个剧本可展开完整轨迹与逐项断言；
   `/disputes` 工作台五个页签可按角色操作（拍录/核验/封签/补核/裁定/复核/答复/调整单），
   所有违规演示动作（冒充裁定、同图跨件、擅拆封签、未批准补核、超范围裁定）均有后端守卫与留痕。

> 2026-12-07 首次交付时的基线结果（13 pytest、10 剧本 66 断言、verify_e2e 43 项、前端 51 模块）
> 已被本次 2026-12-08 复跑完整覆盖并扩展，结论以上述最新实际输出为准。

> 说明：本容器内没有 Docker 守护进程/`docker` CLI，因此未实际执行 `docker compose build`；
> Dockerfile/compose 按标准多阶段与 Compose 规范编写，应用已用等价的本机运行时（同一 Python/Node 版本体系）
> 完成上述全部验证。

---

## 7. 关键业务与合规规则（与题目逐条对应）

- **订单快照**：商品规格、整数分实付单价、已交付量、原付款人；无优惠券、无运费争议。
- **30 日售后期限**为虚构商家规则，按服务端/剧本时间与订单 `delivered_at` 计算；
  **交付日期未知时必须补证**（`proof_text`），申请与客服批准两处强制，绝不改用下单日。
- **交寄、包裹到场、逐件验收合格/不符分别记录**（`shipments` + `rma_events` + `rma_items`）；
  客服动作不产生实收效果。
- **退款**：仅对 `refund_eligible=1` 的合格件按 `unit_price_fen` 汇总，退到 `order.payer_user_id`；
  两件各 50 元、退 1 件合格只退 50 元；少件/错物/多塞件独立核查，不按整单退款、不给额外物退款。
- **支付未知**：退款置 `UNKNOWN`，禁止再次发起（`PAY_UNKNOWN_QUERY`），只能按原退款号查询
  本地网关交易；查询成功幂等补记唯一钱账（`money_ledger.idempotency_key` 唯一）。
- **仓检争议**：`review_cases` 记录原经办，复核人等于原经办时后端 403 `REVIEWER_CONFLICT`。
- **真实钱物只能经获准调整**：`adjustments` 有 PROPOSED→APPROVED→EXECUTED 流程；
  库存更正不得把隔离桶退件直接转入可售（执行层 422），再上架必须走 `RESHELF`；
  换货已发后的退款走 `MONEY_ADJUST` 独立退款单（`idempotency_key=ADJUST:{id}`），不双履约；
  所有历史通过事件/台账追加，不覆写。
- **对账** `GET /api/ops/reconcile`：库存桶与台账重算一致、ACTIVE 预留合计=reserved、
  具体件无跨单重复占用、退款金额=合格件原实付、成功退款钱账唯一、换货出库=CONSUMED 预留、
  等待队列与预留/订单状态一致等。
- 全部操作有角色令牌鉴权（`Authorization: Bearer <token>`），前端按角色显示操作，后端强制角色与职责规则。

## 8. API 速览（完整文档见 `/docs`）

- 认证：`POST /api/auth/login`、`GET /api/auth/me`、`GET /api/meta/demo-accounts`、`GET /api/meta/protocol`
- 商城/订单：`GET /api/catalog/skus`、`POST /api/shop/orders`、`GET /api/orders`
- 售后：`POST /api/rmas`、`GET /api/rmas`、`GET /api/rmas/{id}`、`POST /api/rmas/{id}/proof|cancel|decision|request-refund|return-handover|cs-decision|cs-proof-request|inspect|ship-replacement|money-adjustment`
- 复核/承运：`POST /api/reviews/{caseId}/decide`、`POST /api/sim/return-shipments/{id}/arrive`、`POST /api/sim/shipments/{id}/deliver`
- 财务/调整：`GET /api/finance/refunds`、`POST /api/finance/refunds/{id}/submit|query`、`GET/POST /api/adjustments`、`POST /api/adjustments/{id}/review|execute`
- 运营：`GET /api/ops/inventory|ledger|waitlist|reconcile`、`POST /api/ops/restock|inventory-adjustments`、`GET /api/workbench`、`POST /api/admin/reset`
- 演练：`GET /api/drill/scenarios|runs|whatif/protocol-b`、`POST /api/drill/run/{key}|run-all`
- **退货争议与材料保全（`/api/disputes`，完整 OpenAPI 见 `/docs`）**：
  `GET /meta|protocol-compare|batches`、`POST /batches`、`GET /batches/{id}`、
  `POST /batches/{id}/clock|release|seal-check|cases`、`GET/POST /cases/{id}`（`/issues|recusal|assign-adjudicator|reply|adjudicate|adjustment|missing-faces`）、
  `POST /issues/{id}/respond|challenge`、`POST /evidence/{id}/challenge`、
  `POST /units/{id}/capture|verify|confirm-package|seal|supplement-approve|supplement-execute|tamper|cross-unit-attempt`、
  `POST /reviews/{id}/resolve`、`GET /artifacts/{evidenceId}/file`（支持 `?token=` 供 `<img>` 鉴权）；
  专项 HTTP 验证脚本：`backend/scripts/verify_disputes.py`（25 项）。

---

## 9. 退货争议与材料保全实现要点（169-feature-3 题目逐条对应）

> 范围声明：本子系统只使用**虚构「叠盒乐」收纳盒**与平台**明示商家约定 `BOX_DISPUTE_AGREEMENT_V1`**，
> 所有角色、拍录、核验、裁定、支付均为本地演练，**不判断真实法律责任**，不接真实快递/支付/身份。

### 9.1 角色与职责分离

| 角色 | 账号 | 在争议链路中的职责 | 硬守卫 |
| --- | --- | --- | --- |
| 顾客 | `lin`（林晓，封签批次）/ `he`（何雨，包对照批次） | 就具体件+具体差异提出主张、提交交寄前资料、质疑、第3日追加底面争点、答复裁定 | 只能操作本人批次/案件；无关顾客访问批次或材料 → 403 `DISPUTE_FORBIDDEN` |
| 原仓检人 | `wh01`（王仓，`u_wang`） | 第0日逐件仓检观察、对每个争点**逐项回应** | 回应端点校验 `actor.id == case.original_inspector_id`，他人替代 → 403 `INSPECTOR_MISMATCH`；以原经办身份调裁定 → 403 `ADJUDICATOR_CONFLICT`（剧本中被真实拦截并留痕） |
| 拍录岗 | `cap01`（赵拍，`u_cap`） | 按获批拍录项目逐面生成带件标记资料（3 分钟/件） | 仅 `capture/warehouse/admin` 可拍录 |
| 核验岗 | `ver01`（孙验，`u_ver`） | 件号/哈希/可见面/完整性独立核验（2 分钟/件）、同图跨件扫描、授权补核拍录与重新封签 | 仅 `verifier/warehouse/admin` 可核验/补核执行 |
| 独立裁定员 | `jd01`（周正，`u_jd1`）、`jd02`（吴衡，`u_jd2`） | 逐争点事实认定、有理由裁定 | 裁定员不得等于原仓检人；`jd01` 在主剧本中因回避复核未出裁定，改派 `jd02` |
| 客服 | `cs01`（陈静） | 批准追加补核项目、审批争议独立调整单 | 补核批准/调整审批角色门 |
| 财务 | `fin01`（钱进） | 执行已批准调整单真实出款 | 调整执行角色门；标签 PII 对财务脱敏 |
| 管理员 | `admin` | 回避复核裁决、重置、运行剧本 | 仍受业务身份规则约束 |

### 9.2 证据四分类与「哈希语义」

`dispute_evidence.evidence_class` 固定四类，每份材料必带：`capturer_id/capturer_name`（拍录者）、
`captured_at`（形成时间，图面展示）与 `created_at`（入册/到达时间，用于「裁定时新凭证」）、
`unit_no`（件号，**绘制在 SVG 醒目标记牌与水印中**）、`face` + `visible_faces`（可见面）、
`unknown_parts`（未知/未覆盖部分）、`quality`（CLEAR/BLURRY/PARTIAL）、`content_hash`（对实际写入的
SVG 字节取 sha256）。资料由 `app/disputes.py::render_material_svg` **真实生成磁盘 SVG**
（`data/dispute_artifacts/<evidenceId>.svg`，经 `/api/disputes/artifacts/{id}/file?token=` 鉴权读取，
`<img>` 可直接用 query token）。

- **哈希相同只证明内容相同，不能证明拍的是该物**：`_flag_cross_unit` 按 `content_hash` 分组，
  同一哈希出现在 ≥2 个件号即把双方材料置 `cross_unit_duplicate=1`，核验自动开 `MATERIAL_MISASSIGN` 复核；
  主剧本中 `EV-SEAL-WH-CROSS` 复制 `EV-SEAL-03-LID_EDGE`（BX-2026-0003）字节挂到 BX-2026-0007，
  断言两哈希相等且双标记；显式「拿别件图补本件底面」的 HTTP/领域动作被 `CROSS_UNIT_HASH` 409 拒绝。
- **模糊图不能定商家胜诉**：`EV-SEAL-WH-BLUR` 为高斯模糊 SVG（quality=BLURRY，图面自带警示），
  裁定 V1 明确其不能证明裂纹新旧/外力掰裂；仓检「顾客掰坏」仅为自述推断，须与客观材料印证。
- **只交有利角度**：`EV-SEAL-WH-TOP` 只拍完好盒盖顶面、`unknown_parts` 自认裂纹所在盖沿未入镜，
  裁定认定其不能覆盖争议部位。

### 9.3 保全组织选择与真实占用计算

开发者按题目授权**选定并落实 `SEAL_RETAIN_V1`（原物封签留存）**为页面与主剧本的保全组织：

- 10 件第 0 日（锚点 `2026-12-01`）同批收到；每件生成 6 个获批面（`STANDARD_PLAN`：
  盖顶/盖沿/正面/背面/左面/右面，**不含底面**）共 60 份 SVG；拍录岗每件 3 分钟、核验岗每件 2 分钟，
  两岗依次操作 → 常规工时 **50 分钟**（`dispute_custody_events.work_minutes` 汇总，断言 == 50）。
- 每件加贴唯一封签（`dispute_seals.seal_no` UNIQUE + 封签 SVG + seal_hash），状态
  INTACT→（第3日授权开签）OPEN_AUTHORIZED→RESEALED；第4日 `tamper_open` 如实记录擅拆并置 BROKEN、
  自动开 `SEAL_DAMAGE` 复核；第5日裁定与复核全部结束后 `release_batch` 才放行。
- **件日由流转事件重算**（`occupancy_conn`）：`Σ(RELEASE_TRANSFER 日 − RECEIVE 日)` = 10×(5−0) = **50 件日**；
  主剧本最终断言 `total_item_days == 50`。
- **未核完一件不能把整批先放走**：包协议 `release_batch` 要求每件 `package_ready=1`，
  主对照剧本先只确认 1–9 件即整批释放 → 409 `BATCH_NOT_FULLY_CHECKED`（pending=PKG-BX-0010）；
  封签协议则要求每件 `check_complete=1`、案件均有裁定、无 OPEN 复核。
- 商家认可的第二种办法 `EVIDENCE_PACKAGE_V1` 由 `box-package-missing` 用**同一套领域服务**真实演算
  （非纯文案）：第1日齐全后转出 → 10×(1−0) = **10 件日** + 50 分钟；`/api/disputes/protocol-compare`
  与 `/disputes` 列表页卡片给出两种协议的数字对照与取舍。

### 9.4 第3日底面裂纹的两条分叉与缺证风险承担

- **封签留存（选定路径）**：顾客第3日 `add_issue(BOTTOM)` 追加争点（仍属同一件、同一锁定金额）；
  客服 `approve_supplement` 批准后核验岗 `execute_supplement` 凭授权事件开签、生成
  `EV-...-SUP-BOTTOM`（清晰、新哈希、独立核验类）与盖沿重拍 `EV-...-SUP-LID`（归错件复核要求），
  再重新封签；未批准部位（如 INTERIOR）执行补核 → 409 `SUPPLEMENT_NOT_AUTHORIZED`。
- **证据包（对照路径）**：第0日获批项目本就无底面，实物第1日已释放给获准处理方、不可追回；
  `list_missing_faces` 列出 BOTTOM 缺证；跨件顶替被拒；裁定 `MISSING_EVIDENCE_MERCHANT_BEAR`，
  缺证清单带 `bearer=MERCHANT` 与约定依据——商家因自行释放实物/未覆盖项目而无法举证，
  **按本题约定承担该锁定件争议款 7900 分，不强迫顾客证明不可能的证据，也不拿别件底图补上**。

### 9.5 裁定范围锁定、复核不删观点、钱款走独立调整单

- 案件 `locked_amount_fen` = 该件原实付（7900 分）；`adjudicate_case` 校验
  `0 ≤ award_fen ≤ locked_amount_fen`，越界 → 400 `SCOPE_AMOUNT_LOCKED`（剧本用 7901 尝试被拒）；
  顾客第3日追加一项差异**不扩大到整单 79000 分**，主剧本断言裁定/调整均为 7900。
- 裁定为 append-only 版本链 `dispute_rulings`（V1=`DRUL-SEAL-V1`、V2=`DRUL-SEAL-V2`，
  `supersedes_id` 指向前版）；三类复核（`ADJUDICATOR_RECUSAL`/`SEAL_DAMAGE`/`MATERIAL_MISASSIGN`）
  办结时必须写 `impact`（对结论/可复核范围的影响）并可关联 `original_ruling_id/new_ruling_id`，
  **复核与新版本不删除原观点**（断言两版本都在、V1 内容可查）。
- 双方各见获准证据：裁定 `evidence_scope_ids` 内材料置 `APPROVED/approved=1`，排除项置 `EXCLUDED`
  （跨件图）；裁定理由逐争点给出 `SUPPORTED/REFUTED/UNPROVEN/MISSING` 认定与证据依据；
  裁定时到达的新凭证 `EV-SEAL-LATE-VIDEO`（形成于第−1日、入册于第5日 09:25）在 `late_handling`
  中显式处理：登记、列入获准范围、向原仓检开放、与交寄前照片印证后采信。
- 钱款**不改原支付成功记录**：订单 `O-BOX-SEAL-10` 的 PURCHASE 钱账始终只有一笔 IN 79000；
  9 件无争议盒经既有 RMA 退款 71100（`MONEY:REFUND:{rf}` 唯一）；争议件经
  `create_case_adjustment` → 既有 `adjustments`（新 kind `DISPUTE_MONEY_ADJUST`，
  PROPOSED→APPROVED→EXECUTED）→ `domain.execute_adjustment` 生成立独立退款
  （`idempotency_key=ADJUST:{adj}`、钱账 `MONEY:ADJUST:{adj}` 唯一、kind `DISPUTE_ADJUST_REFUND`），
  付款成功同事务回调 `mark_case_adjustment_paid_conn` 置案件 SETTLED。
  钱账闭环：71100 + 7900 = 79000 = 原实付。追偿场景同样复用该独立调整单通道。

### 9.6 页面交付物与演示点对照

| 题目要求的交付页 | 前端位置 | 真实数据来源 |
| --- | --- | --- |
| 双方争点 | `/disputes/:id` →「双方争点」页签 | `dispute_cases/issues` + 顾客主张/仓检回应/质疑/认定 |
| 仓检回应 | 「仓检逐项回应」页签 | `dispute_issues.response_*`，原经办身份门 + 材料质疑表 |
| 实际材料保全 | 「实际材料保全」页签 | 件表/封签状态/占用件日工时表、60+ 份 SVG 画廊（分类/件号筛选、大图元数据）、对抗动作按钮 |
| 补核与独立裁定 | 「补核与独立裁定」页签 | 复核单（三类）、裁定版本卡（认定/理由/获准证据/缺证/新凭证处理）、裁定/复核表单 |
| 钱款调整页 | 「钱款调整」页签 | 订单钱账、普通退款、争议调整单审批/执行、退款与幂等键 |

五个必演演示点在 `box-dispute-seal` 剧本中均有**真实动作 + 断言**，并在页面提供可交互复现按钮：
①只交有利角度（`EV-SEAL-WH-TOP`）；②原经办冒充独立员（`u_wang` 调裁定被 403）；
③同图跨件（哈希相等双标记 + 复核 + 顶替 409）；④封存中擅自拆物（`tamper_open` + BROKEN + 复核）；
⑤裁定时又收到新凭证（`EV-SEAL-LATE-VIDEO` 到达时点与 `late_handling`）。
`box-package-missing` 额外给出商家缺证承担的真实钱账依据。

### 9.7 一键启动与验证

- Docker：根目录 `docker compose up --build`（Dockerfile 多阶段构建前端 + Python 运行时，
  `COPY backend/app ./app` 自动包含 `disputes.py` 与 `routers/disputes.py`；无新增第三方依赖，
  仅用标准库 + 既有 FastAPI/Pydantic）。本容器无 Docker 守护进程，镜像未在本环境构建；
  应用已用等价本机运行时完成下列全部验证。
- 本机：见第 4 节方式 B/C；启动后访问 <http://localhost:8000/disputes>，
  或先在「演练中心」运行 `box-dispute-seal` / `box-package-missing`（也可在争议页一键运行）。
- 验证命令：`cd backend && .venv/bin/python -m pytest tests/ -q`（20 passed）；
  启动服务后 `.venv/bin/python scripts/verify_e2e.py`（51 PASS）与
  `.venv/bin/python scripts/verify_disputes.py`（25 PASS）。
