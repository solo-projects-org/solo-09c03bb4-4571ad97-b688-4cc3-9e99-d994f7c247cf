# 交付说明：行表原页改单 · 反例连锁更新与交错更正

本次在既有“道路验收入仓定键”应用上，补齐了任务要求的**行表单元格原地保存**闭环：
改一个桩号可以解开原两批冲突、又与第三批撞键；验收员不离开 `/station/<id>/rows` 页即可保存，
页面按**提交时的生效键**增量更新该行与相关缺值/撞键反例；他人收批、改别行、换键后本格仍可保存；
保存/刷新保留其他未提交输入；保存失败整体不生效、输入可重试。

---

## 1. 需求对照

| 任务要求 | 落地方式 | 实测 |
| --- | --- | --- |
| 在道路验收行表上改一个桩号，解开原两批冲突、又和第三批撞键 | 新增专用播种站“示例站·桩号改单连锁”：`LINK-A`(在库)/`LINK-B`(待核) 在首键下同为 `绕城高速\|K10+000\|2026-05-01`（原冲突）；`LINK-C`(在库) 占 `K12+000`（第三批）；把 `LINK-B` 起点桩号 `K10+000→K12+000` 即撤 A/B 冲突、列 B/C 新冲突 | 单测 + E2E 29 项 + jsdom 18 项均断言该连锁 |
| 验收员在原页保存单元格 | `/station/<id>/rows` 改为点击任意单元格就地编辑（输入框+保存/取消，Enter/Esc，键盘可达），`fetch` JSON 提交，不跳页；保留无 JS 传统表单降级 | jsdom 模拟点击/输入/保存全通过 |
| 页面与库里一致时，应用只读取改单行和核对受影响反例所需明细 | `save_row_cell` 快路径在一个 `BEGIN IMMEDIATE` 事务内：读改单行 1 次；改前/改后各按键元组用 SQL `json_each`+绑定参数只读对应键组的 id/批号/行号；非键列只算 1 次键组。响应回 `read_scope=narrow:...` 与 `read_stats` | E2E 输出 `group_queries: 2, group_rows: 4`；单测断言 `changed_row_reads==1` |
| 网页按提交后的生效键更新该行及相关缺值、撞键反例，撤下已解除冲突、列出新冲突 | 服务端以**保存申请到达时的当前 active keyset** 计算 `removed/added/patch`（稳定 `pid`）；JS 用 patch 精确替换该行进过的反例，重渲染面板、更新该行单元格、toast 汇总 | 测试断言 removed=A/B、added=B/C；jsdom 断言面板行数与文案 |
| 别人已收批、改了别行或换键，仍可保存本格 | 保存不做版本锁拒绝：只校验行/列归属，永远 last-write-wins；`base_version/base_key_id` 仅用于漂移检测。三类交错各有单测与剧本步骤 | 3 个 stale 单测 + 剧本第二幕全 PASS |
| 网页可补齐其间反例变化，或标明旧反例过时并允许刷新 | 漂移/换键时响应直接带**全量最新 problems**（`read_scope=full-recompute`），JS 整面板补齐并显示琥珀色漂移条（列出事件消息）+“刷新整表对齐”；工具栏“刷新反例与行表”走 `GET /rows/state` 全量对齐 | jsdom 验证刷新后 B/E 新撞键；漂移条与 toast 行为有测试/脚本覆盖 |
| 保存和刷新都保留其他未提交输入 | 所有 DOM 更新按 `td.editing` 跳过打开中的编辑器；刷新只更新非编辑格的展示；多个编辑器可同时开着 | jsdom：D 格草稿在“刷新”和“保存 A 格”后均原样保留；Esc 取消恢复已存值 |
| 保存失败时本次更正及反例变化都不生效，留着输入可重试 | 写库+事件+反例计算同事务，异常 `rollback`；非法列/跨站行返回 4xx JSON 且不写；前端 400/网络错误时编辑器不关闭、输入不清空、行内报错+错误 toast，可原地重试 | 单测断言失败后数据逐格不变；jsdom 注入强制 400 验证输入保留→恢复后重试成功；剧本第三幕 PASS |
| 用 Docker Compose 启动，在行表演示改单及交错更正 | `docker-compose.yml`/`Dockerfile` 保持可用（新增 `static/rows.js` 经既有 `COPY static` 入镜像；新增 `.dockerignore`）；`docker compose config` 用 Compose v2.32.4 校验 exit 0；提供 `scripts/demo_row_flow.py` 一键剧本（29 断言）与导览/文档步骤 | 本沙箱无 Docker 守护进程（见余项），改用同版本 Python/Flask 等价运行完成全部实测 |
| 交付前对照改动自测，写清功能、实测结果、余项 | 新增 `tests/test_row_cells.py` 14 项；全量 `pytest` 39 passed；脚本 29/29；jsdom 18/18；`node --check`、`py_compile`、`compose config` 均通过；本文件即报告 | 见第 4 节 |

---

## 2. 做成的功能与文件

### 后端（`roadkey/`）

- `roadkey/db.py`
  - 新增 `CellError`（带 HTTP 状态）、`current_version()`（站点事件 max id 作为单调同步版本）、`events_since()`（漂移事件）。
  - 新增反例稳定标识 `problem_pid()` 与 `public_problem()`。
  - 新增窄读键组查询 `_find_key_group_members()`：把键匹配下推到 SQLite `json_each`，列名/键值全部绑定参数；JSON1 缺失时自动回退 Python 过滤。
  - 新增 `_problems_touching_row()`：一行单元格改动只可能影响“该行缺值列表”和“它所属的一个撞键组（改前/改后）”，据此只取所需明细。
  - 新增 `save_row_cell(...)`：`BEGIN IMMEDIATE` 单事务完成校验→改前反例→更新→事件→改后反例→提交；返回 `version/key/row/edit/patch/removed/added/problems/drift/stale/key_changed/read_scope/read_stats`；任何失败回滚。
  - 新增 `rows_state(station_id)`：刷新用全量快照（版本+生效键+带 pid 反例+全部行）。
  - 新增连锁演示站播种 `seed_chain_station()`（按站名幂等，旧卷升级启动也会补播）与 `CHAIN_ROWS/CHAIN_BATCHES`；`init_db` 改为首播+幂等补链；`log()` 返回事件 id；SQLite 连接加 10s busy timeout。
  - 保留原 `edit_row()`（既有测试与无脚本路由继续使用），原入库/改键/复验/查询逻辑未改。
- `roadkey/app.py`
  - `GET /station/<id>/rows`：注入 `boot_state`（版本、当前键、带 pid 反例）供 JS 首启。
  - 新增 `GET /station/<id>/rows/state` 与 `POST /station/<id>/rows/cell`（同时接受 JSON 与表单；4xx JSON 错误）。
  - 原 `POST /station/<id>/row/<row_id>/edit` 保留为无 JS 降级，提示语更新。
  - `/guide` 增加连锁站对象，供导览页跳转。

### 前端

- `static/rows.js`（新增，原生 JS 无构建）：
  - 引导状态、HTML 转义、反例面板渲染；纯函数 `mergePatch()` 做 pid 级补丁合并（并挂 `window.RowCellPage` 供测试）。
  - 单元格点击/键盘进入编辑，保存中禁用，Enter 保存、Esc 取消；成功后外科式更新该格与同行其他格、补丁渲染面板、高亮行、toast 汇总“撤下…/新出现…”、状态行显示版本与窄读统计。
  - 漂移/换键用全量快照重绘并显示漂移条；刷新按钮拉 `rows/state` 并只更新非编辑中单元格；失败保留草稿与错误；多编辑器共存。
- `templates/rows.html`（重写）：同步工具条（生效键/版本/刷新）、漂移条、toast、带 id 的反例表与空态、带 `data-row-id/data-column/data-value` 的可编辑单元格、`#rows-boot` JSON、`rows.js`、`<noscript>` 传统表单、宽表横向滚动容器。
- `static/style.css`：新增同步条、漂移条、toast、内联编辑器、单元格铅笔/悬停、行高亮动画（含 `prefers-reduced-motion`）等样式。
- `templates/guide.html`：新增“6. 行表改单连锁与交错更正”剧本说明；`templates/index.html`：卡片加“行表改格”入口、追加 4 个连锁样例下载。

### 数据与脚本

- `samples/demo_连锁_甲批已入库.csv`、`demo_连锁_乙批撞甲.csv`、`demo_连锁_丙批第三批.csv`、`demo_连锁_丁批缺日期.csv`（与播种行逐格一致，有测试断言）。
- `scripts/demo_row_flow.py`（新增，标准库 HTTP，可执行）：对运行中的服务跑完整三幕剧本并自带 29 项断言；输出存档 `scripts/demo_run_transcript.txt`（最近一次最终代码实跑，29/29）。
- `tests/test_row_cells.py`（新增 14 个测试）；`.dockerignore`（新增，排除 `.git`、`tests`、`scripts`、缓存等）；`README.md` 增补功能、接口、剧本与测试说明。

---

## 3. 用 Docker Compose 启动与演示

```bash
# 在 /workspace（含 docker-compose.yml 的目录）
docker compose up --build
# 浏览器打开 http://localhost:5000/
#   1) 首页点“示例站·桩号改单连锁”的“行表改格”（或直接 /station/2/rows）
#   2) 点 LINK-B 行“起点桩号”单元格：K10+000 -> K12+000，保存
#      观察：A/B 旧跨批冲突撤下；LINK-B/LINK-C 新撞键出现；toast 汇总
#   3) 另开终端跑交错剧本：
python3 scripts/demo_row_flow.py http://localhost:5000
#      （容器内服务映射在宿主机 5000；脚本只用 Python 标准库）
```

想反复看初始连锁数据：`docker compose down -v && docker compose up --build`
（剧本会把连锁站推进到“终点桩号”键、产生 LINK-E 与若干更正，属一次性演练状态）。

手动交错演示（两个浏览器会话）：A 会话停在 `/station/2/rows` 并在 `LINK-D` 验收日期格敲入草稿不保存；
B 会话用脚本/界面改 `LINK-C` 起点桩号、上传 `demo_连锁_交错批`（剧本内置 LINK-E）或在定键工作台切到“终点桩号”；
回 A 会话点“刷新反例与行表”——反例补齐而 D 的草稿仍在；或直接保存 D 草稿，服务端返回漂移信息并按新键重算。

---

## 4. 实测结果（均在本沙箱真实执行）

环境：Linux 7.0，Python 3.11.2，Flask 3.1.3（与 `requirements.txt`/`python:3.11-slim` 同版本线），
pytest 9.2，Node v22.23.4，SQLite 3.40.1（JSON1 可用）；**沙箱内没有 docker/podman 二进制与守护进程 socket**。

1. **全量单元/接口测试**：`python3 -m pytest -q tests`
   - 结果：**`39 passed`**（原 25 个全部保持通过 + 新增 14 个）。
   - 新增覆盖：连锁初始反例与批次状态、样例 CSV 与播种一致、单格改桩连锁（撤旧撞+撞第三批）、
     非键列改动无反例补丁、补日期撤缺值、清空键格产生缺值、陈旧页面遇他人改行/收批/换键仍保存且返回正确快照、
     非法列/不存在行/跨站行 4xx 且原子不落库、页面引导与 JSON/表单契约、旧表单路由 302、`node --check`。
2. **端到端剧本**：用与 Docker CMD 相同的 `python -m flask --app wsgi:app run --host 0.0.0.0 --port 5000`
   （全新 SQLite、`SEED_DEMO=1`）启动当前最终代码，运行 `scripts/demo_row_flow.py`：
   - 结果：**共 29 项检查，0 项失败**；完整输出见 `scripts/demo_run_transcript.txt`。
   - 关键实测输出：
     - 第一幕：`撤下：[(['绕城高速','K10+000','2026-05-01'], ['LINK-A','LINK-B'])]`；
       `新增：[(['绕城高速','K12+000','2026-05-01'], ['LINK-B','LINK-C'])]`；`read_scope=narrow...`。
     - 第二幕：他人把 `LINK-C` 改到 `K14+000`、收 `LINK-E`（`K12+000`）后，刷新得到当前撞键组 `[('LINK-B','LINK-E')]`；
       过期页面保存 D 日期返回 `stale=true`、漂移含 LINK-C 编辑与 LINK-E 导入；
       换键“终点桩号”后 `key_changed=true`、新键下反例 0 条、旧页面保存 A 备注成功。
     - 第三幕：非法列 `400 ok:false`，合法重试 `200`，非法更正未落库、重试备注落库。
3. **真实前端交互**：在 `/tmp/rk-ui` 安装 jsdom 24，装载**真实的 `static/rows.js`** 与运行中的服务页面，
   模拟点击/输入/按钮/键盘/fetch（含注入一次强制 400）：**UI harness 18/18 通过**，
   覆盖编辑器预填、保存后单元格与面板补丁、toast、刷新保草稿、保存别格保其他草稿、Esc、
   失败留输入+错误提示+重试成功、Enter 保存。
4. **静态校验**：`node --check static/rows.js` 通过；`python3 -m py_compile roadkey/*.py wsgi.py scripts/demo_row_flow.py` 通过。
5. **Compose 校验**：下载 Compose v2.32.4 独立二进制执行
   `/tmp/rk-setup/docker-compose -f /workspace/docker-compose.yml config` → **exit 0**，
   解析出 build context `/workspace`、`5000:5000`、`roadkey-data:/data`、环境变量与 healthcheck，均符合预期；
   PyYAML 解析也通过。连锁中文样例经 `/samples/...` 下载 HTTP 200 且字节与源文件一致；
   `python3 wsgi.py`（PORT=5066，全新库）直启路径返回 200，`/station/1/rows`、`/guide`、`/` 均 200 且含新 UI 标记。
6. 测试后已停止全部临时验证服务器并清理 `__pycache__`；工作区保留全部源码、测试、脚本与本报告。

---

## 5. 余项与诚实说明

- **未在本沙箱实际执行 `docker compose up --build`**：环境无 Docker/容器引擎与 daemon socket（也无 root 装引擎）。
  已用真实 Compose 二进制做 `config` 校验，并用镜像内同款 Python 3.11 + 锁定的 Flask 3.1.3 以相同启动命令完成
  全部功能实测；Dockerfile/Compose 本身未改语义，新增前端文件走既有 `COPY static` 入镜像。
  在有 Docker 的交付环境按第 3 节启动即可；若构建/运行出现问题，最可能是环境网络拉镜像/PyPI 因素，与本次改动无关。
- 前端交互验证用的是 **jsdom（DOM 行为级）而非真实浏览器截图/点选**；逻辑与事件路径已覆盖，
  但未做跨浏览器视觉回归。CSS 仅做了常规布局与动效，建议在真实浏览器里过一眼宽表与 toast 位置。
- 沿用基线定位：单文件 SQLite、开发服务器启动命令、无登录鉴权；README 原有“置于受控网络/反代后”的边界不变。
  本次单元格保存同样没有鉴权/CSRF 令牌（与既有表单一致）。
- 单元格更正**只改数据与反例展示，不自动切换生效键、不自动放行批次**（与原 `edit_row`/复验哲学一致）；
  批次状态变化仍只发生在入库判定与“验数并切换”时。连锁剧本里的换键/放行是“他人交错操作”的演示，不是保存格的副作用。
- 同步版本用站点事件 id 实现：若某站历史上没有任何事件（极端空站）版本为 0，JS 仍正常工作；
  漂移判定以 `base_version` 与当前站点 max 事件 id 比较，跨站事件互不干扰。
- 极小概率的 SQLite 无 JSON1 构建会走 Python 回退路径（本环境与官方 slim 镜像均有 JSON1）；
  高并发写依赖 10s busy timeout 与 `BEGIN IMMEDIATE` 串行化，仍符合 README“单实例小规模”的定位。
- 工作区 git 索引在交付前就是“基线归档提交 + 工作树文件未跟踪/暂存删除”的特殊状态；
  本次未执行任何 git commit（按约定仅在明确要求时提交）。如需，我可以把改动整理成一个提交或 PR。
