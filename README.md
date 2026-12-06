# 土壤污染详查数据系统

环境工程师、采样员和数据分析师共同管理农用地和建设用地土壤污染详查，记录样品检测结果和风险分级，核验修复效果后按地块编制污染管控方案。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 地块登记 | `plot_register` | 地块档案 | 地块编号、地块位置、地块类型 |
| 采样布点 | `sample_point` | 采样点位 | 关联地块、点位编号、经纬度 |
| 样品流转 | `sample_dispatch` | 流转档案 | 采样点位、样品编号、样品类型 |
| 检测结果 | `detect_result` | 检测报告 | 样品编号、检测项目、分析方法 |
| 风险分级 | `risk_grade` | 分级结果 | 关联地块、污染物种类、污染程度 |
| 修复方案 | `remedy_plan` | 方案文档 | 关联地块、修复目标、修复技术 |
| 修复进展 | `remedy_progress` | 实施记录 | 关联方案、施工阶段、完成进度 |
| 效果评估 | `effect_assess` | 评估报告 | 关联方案、评估指标、修复前值 |
| 管控措施 | `control_measure` | 管控档案 | 关联地块、管控类型、管控范围 |
| 监测井管理 | `monitor_well` | 监测井档案 | 井位编号、关联地块、井深 |
| 地下水检测 | `groundwater_test` | 地下水数据 | 关联监测井、检测项目、检出值 |
| 农用地安全 | `agriculture_safe` | 安全利用 | 关联地块、农作物、超标元素 |
| 技术评审 | `tech_review` | 评审档案 | 评审项目、评审专家、评审意见 |
| 企业监管 | `enterprise_super` | 监管档案 | 企业名称、所属行业、监管地块 |
| 信息公开 | `public_disclose` | 公开档案 | 公开事项、公开内容、公开渠道 |
| 数据汇总 | `data_summary` | 汇总报表 | 汇总范围、时间周期、详查地块 |
| 质量控制 | `quality_control` | 质控记录 | 质控项目、质控措施、平行样 |
| 技术培训 | `training_record` | 培训记录 | 培训主题、培训对象、培训讲师 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 地块登记 / 风险分级：JSON 整段存量 → 逐行新版本结构

旧版把每个模块的整段记录数组以一个 JSON 字符串存进 SQLite 的 `modules(name, records)`，
一次动作要整体覆写整段。本次迁移把**地块登记**与**风险分级**两个模块迁到同一库内的
逐行新表，其它 16 个模块仍走旧 JSON 结构，业务服务通过 `app/migration/runtime.py`
按入口版本自动选择后端，领域代码不感知存储代际。

### 同一安装、两个入口、一个库

- 数据库路径仍由 `WORKBENCH_DB` 指定（默认 `backend/runtime/workbench.sqlite3`），
  新旧入口进程共用同一个 SQLite 文件（WAL + busy_timeout，支持双进程并发）。
- 入口由 `WORKBENCH_ENTRY` 选择：
  - `old`：旧版本入口，地块/评级读写 `modules` 整段 JSON（过去口径完全保留）；
  - `new`：新版本入口，地块/评级读写 `plot_register_v2` / `risk_grade_v2` 逐行表；
  - `auto`（默认）：跟随 `migration_state.active_entry`，提交切换后走新表，
    中止/回滚后回到旧 JSON。
- 状态机：`legacy → staging（快照已读旧模块、新表与回执已写、切换未提交）→ new（提交追平并接管）`；
  任意时刻可 `abort/rollback → rolled_back`，旧入口恢复办理，**新表与全部回执不删除**。

### 保留的标识与口径

- 存量 `id`、中文键字段、`status`/风险状态、`关联地块` 全部原样保留；新表以原 `id` 为主键
  （`MIG-PLOT-<id>` / `MIG-RISK-<id>` 为确定性迁移回执号）。
- 每行同时保存完整 `payload`（原始中文字段 JSON）与分列索引；缺失的 `备注说明` 键与空串
  `""` 都按旧访问口径 `row.get("备注说明", "")` 读成空，不补造键、不丢空值。
- 每条存量地块一张**地块迁移回执**、每条存量评级一张**评级迁移回执**（含批次、源校验和、
  目标表/ID、备注键存在标记、状态与时间），另有批次回执与切换事件回执。

### 跨版本动作回执与 exactly-once 重投

- 业务动作 `POST /api/{module}/{id}/actions` 支持 `receipt_id`（或 `idempotency_key`、
  `Idempotency-Key` 头）。旧风险页送交的复核结果携带旧回执号，第一次受理即在
  `action_receipts` 落台账（唯一键），业务效果与回执在同一流程内闭环。
- 同一回执号重投到**旧入口或新入口**都直接回查首次结果（响应 `replayed: true`），
  `apply_count` 恒为 1：不会生成第二条评级/复核，不会重复改状态。
- 同一回执号被换用到不同记录 id 或动作时返回 `409 Conflict`，杜绝串单覆盖另一个地块。
- 评级复核另写 `risk_reviews`（按原风险记录 id 递增 `seq`，`receipt_id` 唯一），
  故事里搬迁窗口提交的第三条复核即 `seq=3`。
- 切换提交时按原 id 重新读取旧 JSON 并逐条 UPSERT 追平窗口内写入（只复制状态、
  不重放动作），并把动作回执的 `forwarded_to` 指向 `risk_grade_v2#<id>`。

### 接口一览（固定路径，先于 `/api/{module}` 通配路由注册）

| 方法与路径 | 作用 |
| --- | --- |
| `GET /api/health` | 额外返回 `entry`、`phase`、`generations` |
| `GET /api/migration/status` | 阶段、权威入口、批次/令牌、新旧行数与回执计数 |
| `POST /api/migration/snapshot` | 读取旧 JSON → 逐行新表 + 迁移回执，进入 staging |
| `POST /api/migration/commit` | 最终追平窗口写入、转发回执、翻转到 new |
| `POST /api/migration/abort` | `{mode:"abort"\|"rollback", reason, switch_token?}` 中止/回旧版 |
| `POST /api/migration/switch` | 统一切换入口（`mode`: snapshot/commit/abort/rollback） |
| `GET /api/migration/trace?plot=PLOT-001&risk_id=2&receipt_id=...` | 地块→评级→迁移回执→复核回执真实去向与核对结论 |
| `GET /api/migration/receipts?kind=migration\|action` | 两类回执清单 |
| `GET /api/receipts/{receipt_id}` | 旧入口回执在新入口回查（含该风险的复核事件） |
| `POST /api/receipts/{receipt_id}/redeliver` | 用同一旧回执重投原操作，验证幂等 |

命令行等价操作：`WORKBENCH_DB=<库> backend/.venv/bin/python -m app.migration.cli status|snapshot|commit|abort|trace|receipts`。

### 前端

- 新增侧边栏「**迁移切换台**」（路由 `/migration`，`frontend/src/views/MigrationConsole.vue`）：
  阶段/入口/计数卡片、快照/提交/中止/回滚按钮、按地块编号或风险原 ID 或回执号追溯、
  回执回查与同回执重投、迁移/动作回执清单与六项核对结论。
- 风险分级页（`WorkbenchView.vue`）新增：当前存储代际徽标（旧 JSON / 新逐行 + 阶段）、
  「按原编号查询」（数字走原记录 id，`PLOT-*` 走关联地块过滤）、每个动作生成回执号、
  成功/重投反馈条与「用同一回执重投」按钮；列表只来自当前权威后端，按原 id 唯一，
  不会同时出现新旧两条有效评级。

### 验收演练与测试

- 端到端故事脚本（真实启动旧 8011 / 新 8012 两个 uvicorn 进程共用一个库，
  含主线 A 与提交前中止时序 B，共 52 项断言）：

  ```bash
  make scenario            # 等价于 backend/.venv/bin/python /workspace/scripts/run_migration_scenario.py
  ```

  脚本严格复现：老库 `PLOT-001` 与风险记录 2 为存量 → 快照后搬迁窗口内在旧页提交
  第三条复核（`OLD-REVIEW-003`，seq=3）→ 新入口按原编号查到含复核的评级与回执 →
  中止/回滚切换 → 同一旧回执在旧入口、新入口、redeliver 三处重投，`apply_count=1`、
  投递计数=4、复核事件仅 1 条；并校验缺/空备注口径、关联不串地块、回滚后写入不丢、
  再切换可追平。产物与服务日志在 `/tmp/soil-migration-scenario/`。
- 核心不变量单元测试（8 个用例，秒级）：`make test-migration`。
- 前端类型检查与构建：`cd frontend && npm run build`（已通过）。

