# skcollect

[![tests](https://github.com/lijiachao339-design/sketchfab-collector/actions/workflows/tests.yml/badge.svg)](https://github.com/lijiachao339-design/sketchfab-collector/actions/workflows/tests.yml)
![python](https://img.shields.io/badge/python-3.10%20%7C%203.12-blue)
![license](https://img.shields.io/badge/license-MIT-green)

一个**可中断、可续跑、幂等、会自己停**的 3D 模型元数据采集器。数据源是 Sketchfab 的
公开搜索接口，采集目标是模型元数据（名称、面数、许可证、作者、发布时间、缩略图地址），
落库到 SQLite。

> **30 秒看它能干什么**（不需要网络、不需要 API key、不碰真实站点）：
>
> ```bash
> git clone https://github.com/lijiachao339-design/sketchfab-collector.git
> cd sketchfab-collector && python -m venv .venv
> .venv/Scripts/python -m pip install -r requirements.txt pytest   # macOS/Linux: .venv/bin/python
> .venv/Scripts/python tools/risk_demo.py --mode 403 --expect stop
> ```
>
> 输出会告诉你：对面返回 403 → 采集器**只发了 1 次请求就停**、写了两条告警、
> 摘要里 `stop_reason=risk_control:HTTP_403`、退出码 2。
> 换成 `--mode ok` 则是正常跑完、退出码 0。

写它是因为采集真正的难点不在"把请求发出去"，而在这五件事：

1. **结果不可信** —— 接口 2xx、body 为空，管道跑完显示"成功，0 条"。
2. **中断昂贵** —— 跑到第 400 页被 kill，重启又从第 1 页开始。
3. **重复写入** —— 同一个对象在不同查询、不同排序里拿到不同 URL，重复入库。
4. **该停不停** —— 对面已经 403 了，脚本还在换 UA 重试，把封禁做实。
5. **事后说不清** —— 一晚上跑了什么、为什么少了 300 条，没有任何记录可查。

<details>
<summary><b>English summary</b> (click)</summary>

A resumable, idempotent, **self-stopping** metadata collector for Sketchfab's public
3D-model API. One batch run: 480 calls, 11,119 new rows, 401 duplicates caught by
the upsert, 0 errors, p50 749 ms. Later runs brought the database to 17,267 unique models (10,069 authors).

The interesting parts are the failure modes, not the happy path:

- **2xx is not success.** AWS WAF answered `202` with an empty body;
  `raise_for_status()` was happy and the pipeline reported "0 rows, all good".
  Now a non-JSON 2xx or an empty result set is a failure, and "empty because the
  query matched nothing" is distinguished from "empty because the API lied".
- **A kill costs one page, not the run.** The cursor is written only after the
  page's rows are committed; `resume` continues from there. Verified by killing
  a real run at page 4 and resuming at page 5 with no re-fetch.
- **It stops when told to.** 403 stops immediately (one request, zero retries),
  429 honours `Retry-After` and only escalates if it persists, and a `200` whose
  body says "Access Denied" also stops. No captcha solving, no fingerprint
  spoofing — the run halts, writes an alert, records `stop_reason`, exits 2.
- **Auditable.** Per-request capture (status, TTFB, bytes, redirects — never
  headers, so cookies cannot leak), a per-run summary JSON that diffs cleanly,
  and a local alert file.

`python tools/risk_demo.py --mode 403 --expect stop` demonstrates the whole stop
path offline, against a local stub, in one command. 65 tests; CI runs them on
Ubuntu, macOS and Windows against Python 3.10 and 3.12.

</details>

每一条在这个项目里都有对应的机制、对应的测试，以及在真实运行里的验证。
**其中第 4 条是设计出来的立场，不是兜底逻辑**：识别到风控信号就停止并告警，
不破解验证码、不伪造指纹、不用账号池对抗。

---

## 数据与合规

- 只采 **公开** 的元数据接口，不涉及登录态数据、不下载模型文件（archives），只下载公开缩略图。
- 默认 **1 req/s**（`--rate` 可调），给对端留余量。
- **遇到风控信号（403 / 持续 429 / 封禁页文本）立即停止整个运行并告警**，
  不换 UA、不换指纹、不破解验证码。这是硬性策略，写在 `risk.py` 里并有测试钉住。
- 遇到 bot challenge（AWS WAF）的处理方式是**用真实浏览器正常打开站点一次**，
  而不是伪造指纹去对抗。

---

## 环境要求

| 项 | 要求 | 说明 |
| --- | --- | --- |
| Python | **3.10+** | 只在 3.12 / 3.14 上实测过；没有 3.11+ 才有的语法 |
| 依赖 | 只有 `httpx` | `playwright` 是**可选**的，只有 `bootstrap` 需要它（40MB+，不装也能跑完全部采集） |
| 浏览器 | Chrome / Edge，或 `playwright install chromium` | **只有** `bootstrap` 需要 |
| 系统 | Windows / macOS / Linux | 路径都由 `__file__` 推导，没有写死绝对路径 |
| 数据 | 不需要预置 | 首次运行自动建 `var/`（SQLite + 抓包 + 摘要 + 告警） |

## 快速开始

**只跑采集（不构建安装包，最省事）**：

```bash
git clone https://github.com/lijiachao339-design/sketchfab-collector.git
cd sketchfab-collector
python -m venv .venv

# Windows
.venv/Scripts/python -m pip install -r requirements.txt
# macOS / Linux
.venv/bin/python -m pip install -r requirements.txt

# 之后所有命令都从仓库根目录执行，包目录就在根下，不需要 `pip install -e`
.venv/Scripts/python -m skcollect --rate 2 collect --queries "chair,lamp,car" --max-pages 20
```
（macOS / Linux 把 `Scripts/python` 换成 `bin/python`。装了 [uv](https://docs.astral.sh/uv/) 的话：
`uv venv && uv pip install -r requirements.txt`，快很多。）

**希望有 `skcollect` 这个命令行**（需要一次构建）：

```bash
pip install -e ".[dev]"     # 需要可用的构建后端（setuptools），然后可以直接用 skcollect 命令
```

## 常用命令

```bash
# 1) 首次运行（可选，只有被 WAF 挑战时才需要）：
#    先装可选依赖 pip install playwright，再用真浏览器打开一次站点存 cookie 罐
python -m skcollect bootstrap

# 2) 采集（可随时 Ctrl+C，进度落在 var/collector.db）
python -m skcollect --rate 2 collect --queries "chair,lamp,car" --max-pages 20 --thumbs 200

# 3) 中断之后接着跑（不重采已完成的部分）
python -m skcollect resume

# 4) 对账报告（含最近一次运行的摘要）
python -m skcollect report

# 5) 导出成 CSV（Excel / pandas 直接打开，带 BOM 所以中文不乱码）
python -m skcollect export --out deliver/models.csv

# 6) 数据质检：字段覆盖率、许可证分布、面数分布、可疑空缺
python -m skcollect check --out deliver/check.md

# 7) 一条命令验证"该停会停"（本地桩，不碰真实站点）
python tools/risk_demo.py --mode 403

# 8) 测试
python -m pytest
```

**一次真实交付的样子**（498 条样本，`check` 的输出节选）：

```
- items: 498
- distinct authors: 469

| field           | present | missing | coverage |
| `license_label` | 235     | 263     | 47.2%    |
| `name`          | 498     | 0       | 100.0%   |

## Mesh size (face_count > 0)
- min 48 / avg 112277 / max 3872722

## Licences (top 5)
- <missing>: 263
- CC Attribution: 171
- Standard: 45
```

那个 `47.2%` 就是质检的价值：**近一半模型没有许可证信息**，这份数据能不能作为训练数据、
要不要在报告里标注，是采集之后必须回答的问题，而不是跑完就完事。

服务端无浏览器、或者某些站点被限制时，走本地代理：

```bash
python -m skcollect --proxy http://127.0.0.1:7897 collect --queries "chair" --max-pages 5
```

## 自动化验证（CI）

每次 push，GitHub Actions 都会在 **3 个系统 × 2 个 Python 版本**上跑同一套流程：

| 项 | 内容 |
| --- | --- |
| 矩阵 | `ubuntu-latest` / `macos-latest` / `windows-latest` × Python `3.10` / `3.12` |
| 安装 | 只装 `requirements.txt`，**不构建安装包**（模拟陌生人） |
| 单测 | 65 个用例 |
| 空库 | `python -m skcollect report` 必须不报错 |
| 风控 | `risk_demo.py --mode 403 --expect stop` 必须退出码 2 |
| 对照 | `risk_demo.py --mode ok --expect ok` 必须退出码 0 |
| 静态检查 | `ruff check` + `ruff format --check` |

顶部的绿色徽章就是这个结果。**它证明的是"别人 clone 下来能跑"，而不是"只在我机器上能跑"**——
这也是我把它放进 CI 的唯一理由。

## 别人拿到这个仓库后要注意什么

已经实测过：从一个空目录 `git clone` → 建新 venv → 装依赖 → 65 个测试全绿 →
真实采集 24 条 → 风控自证 `exit 2`。**不依赖我本机的任何东西。**
CI 还会在 Ubuntu / macOS / Windows 三个系统上各跑一遍（见上一节）。

拿到手时**不存在**的东西（都正确地在 `.gitignore` 里）：

| 不随仓库走 | 为什么 | 影响 |
| --- | --- | --- |
| `var/collector.db` | 是运行产物 | 从头采即可；不带着我的 17,267 条数据 |
| `var/thumbs/`、`var/net/`、`var/runs/` | 产物 | 同上，重新生成 |
| `var/storage_state.json` | 登录态 cookie，属于凭据 | 需要时跑一次 `bootstrap` 自己生成 |
| `.venv/` | 平台相关，Windows 的 venv 在 macOS 上不能用 | 各自建自己的 |

**环境差异会改变行为（但不是 bug）：**

- **出口 IP**：机房 / 代理出口更容易触发 AWS WAF 挑战。我的环境里遇到过 `202 + 空 body`，
  换到干净的家宽 IP 可能直接 200。遇到就 `bootstrap` 一次，这是设计好的路径。
- **代理**：默认 `trust_env=False`，**不继承**环境里的 `HTTP_PROXY`。
  要代理必须显式 `--proxy` 或 `SKCOLLECT_PROXY`。理由见 TROUBLESHOOTING #10。
- **数据目录位置**：默认在仓库内的 `var/`；想放别处就设 `SKCOLLECT_ROOT`，或直接改 `Settings`。
- **接口变化**：Sketchfab 公开 API 的响应字段若调整，`store.upsert_item()` 里取不到的字段
  会落 `NULL` 而不会报错；这是有意的（采不到的字段不该让整页失败）。

---

## 架构

```
                    ┌──────────────────────────────┐
  search?q=...  ──► │ ApiClient                    │
  cursor 分页       │  令牌桶 1 req/s              │
                    │  指数退避 + 抖动             │
                    │  2xx 也要验 body ◄──── 关键  │──► var/net/run-NNNN.jsonl
                    │  403/429/封禁页 = 停 ◄─ 关键 │    （抓包，脱敏，无 Cookie）
                    └──────────┬───────────────────┘
                               │ 202 / x-amzn-waf-action: challenge
                               ▼
                    ┌──────────────────────────────┐
                    │ waf.bootstrap()              │
                    │  真 Chrome 过挑战 → 存 cookie │
                    └──────────┬───────────────────┘
                               │
                    ┌──────────▼───────────────────┐
                    │ Pipeline                     │
                    │  每页成功即写 cursor          │
                    │  upsert by uid（幂等）        │
                    └──────────┬───────────────────┘
                               ▼
        SQLite: runs / targets / items / attachments / events
                               │
              ┌────────────────┼────────────────┐
              ▼                ▼                ▼
    report.py 对账      var/runs/NNNN.json   var/alerts.jsonl
    总数/新增/重复      （运行摘要）          （本地告警 + 可选 webhook）
```

## 六个设计要点

### 1. 2xx 不算成功，body 才算

`http.ApiClient.get_json()` 在解析前先判定三类"假成功"：

| 现象 | 判定 | 处理 |
| --- | --- | --- |
| `202` + `x-amzn-waf-action: challenge` | 挑战 | `ChallengeError` → 浏览器过挑战 → 重试 |
| `200` 但 body 不是 JSON | 静默失败 | `SilentFailure` → 计入错误，绝不当作"0 条" |
| `200` 但 `results == []` | 分情况 | 首页无匹配 = 合法空结果；翻页途中空页 = 接口撒谎，连续 3 次中止 |

第三条最容易写错：**"空"和"失败"是两件事**。混在一起的结果，要么把正常的零结果当事故，
要么把静默失败当正常——后者更贵，因为你第二天才会发现。

### 2. 该停就停：风控信号的三种入口

`risk.py` 只看三件事：状态码、封禁语义词、验证码容器。命中就抛 `RiskControlDetected`，
由 pipeline 终止**整个运行**（不是只跳过当前目标），写告警、记摘要、退出码 2。

| 信号 | 反应 | 为什么 |
| --- | --- | --- |
| 403 / 407 | 立刻停，不重试 | 已经明说不行了，重试只是加重 |
| 429 | 尊重 `Retry-After` 重试 | 这是礼貌的限流，不是封禁 |
| 429 连续 3 次 | 升级为风控，停机 | 一直在 429 = 对面不想让你继续 |
| 200 但页面写着 Access Denied / 人机验证 | 立刻停 | 状态码说"成功"，只有正文说"不行" |

**这一条是有测试钉住的**，`test_403_stops_immediately_without_retrying` 断言：
403 时 `len(client.stats) == 1`，且一次退避都不发生。

### 3. 断点续跑：cursor 写在哪一层

每页处理完、items 落库之后，才把 `next_cursor / pages_done / items_seen` 写回 `targets` 表。
顺序颠倒就会丢一页。`resume` 从 `targets.next_cursor` 接着拉，而不是从头再来。

### 4. 幂等：用业务 id，不用 URL

`items.uid` 是主键，`ON CONFLICT(uid) DO UPDATE`。`upsert_item()` 返回 `(uid, was_new)`，
让管道能区分"新增"和"又见到一次"，报告里两个数分开给。

实测中 `chair` 和 `lamp` 两个查询确实返回了同一个模型 —— 如果拿 URL 做主键，
这里就是一条永远查不出来的重复数据。

### 5. 可观测：抓包 + 摘要 + 告警，三件事分开存

- **抓包**（`var/net/run-NNNN.jsonl`）：每个请求的状态码、`bytes_in`、TTFB、总耗时、
  重定向次数、尝试序号。**不写请求头**，所以 Cookie / Authorization 从设计上就进不了日志；
  URL 里的 `token` / `sign` / `sessionid` 一类参数会被替换成 `***`。
- **摘要**（`var/runs/run-NNNN.json`）：这次跑了几个目标、其中几个是从断点续的、
  本 run 翻了几页、新增/重复各多少、风控与错误各多少次、`stop_reason`、退出码。全是数字和短字符串，
  可以直接 diff 两次运行。
- **告警**（`var/alerts.jsonl` + 可选 webhook）：先落本地文件，webhook 尽力而为且失败不影响主流程。

> 抓包里的 TTFB 单独记，是因为它和总耗时回答的不是同一个问题：TTFB 高说明在网络/对端排队，
> 总耗时高而 TTFB 低说明卡在下载。实测里见过 `ttfb=1738ms / total=1740ms`，
> 那就是纯等首字节。

### 6. 限速与退避

- 令牌桶：`rate` 请求/秒，`burst` 上限，可注入时钟以便测试断言等待序列。
- 退避：1→2→4→8s，封顶 30s，**全抖动**（`uniform(raw/2, raw)`），避免重试风暴同步化。
- **代理策略是显式的**：`trust_env=False`，不继承环境里的 `HTTP_PROXY`。
  这条是踩出来的——见 TROUBLESHOOTING #10。

## 实测结果

完整原始记录（报告、摘要 JSON、抓包节选、风控停机输出、测试输出）见
[docs/sample-run.md](docs/sample-run.md)，全部是从 `var/` 里直接取的文件内容。

一次真实运行（2026-12-08，单机，`--rate 2`，24 个查询词）：

| 指标 | 数值 |
| --- | --- |
| API 调用 | 24 查询 × 20 页 = **480 次** |
| 翻出的记录 | 11,520 条（24 条/页） |
| 去重后新入库 | **11,119 条**；幂等拦截 **401 条**重复 |
| 错误事件 | **0** |
| 单请求延迟 | p50 **749 ms** / p95 **1,329 ms** |
| 缩略图 | **150 张 / 31.6 MB**，失败 0 |
| 累计库内 | **17,267 条**唯一模型（10,069 位作者，2012–2026） |

中断验证（不是模拟，是真 kill）：

1. 跑到第 4 页时结束进程 → `runs` 表留下一条 `running`，`targets` 里
   `pages_done=4`、`next_cursor=...&cursor=96` 已经落库。
2. `python -m skcollect resume` → 从第 5 页继续，前 96 条一条没重抓。
3. 下一个 `resume` 会把孤儿 run 标成 `aborted`，报告里不会永远挂着一个幽灵。

风控停机验证（`python tools/risk_demo.py --mode 403`，本地桩，不碰真实站点）：

```
capture: 1 call(s), statuses=[403]          ← 只发了 1 次，没有重试
alert:   risk_control  ... evidence=HTTP_403: HTTP 403
alert:   run_stopped   ... evidence=risk_control:HTTP_403
summary: stop_reason=risk_control:HTTP_403, risk_events=1, targets_started=1, exit_code=2
exit code = 2
```

同一条命令的对照组 `--mode ok`：4 次调用全部 200，`stop_reason=null`，退出码 0。

空结果的处理也在真实数据里验证过：`q=qqqzzzxxyy` 这种确实没有匹配的词，
第一次请求就返回 `results: []` + `next: null`，判定为**合法的零结果**
（`done=1`，不报错）；而翻页途中出现的空页则判定为接口在撒谎，连续 3 次即中止。

## 目录

```
skcollect/
  config.py      环境变量与默认值（速率、超时、代理、API 根、数据根）
  store.py       SQLite 状态机 + 幂等 upsert
  ratelimit.py   令牌桶与退避（可注入时钟/随机源）
  risk.py        风控信号识别：停机而非对抗
  waf.py         挑战判定 + 浏览器 bootstrap
  capture.py     抓包记录 + 脱敏（不记请求头）
  alerts.py      本地告警 + 尽力而为的 webhook
  summary.py     单次运行的摘要（可 diff）
  http.py        ApiClient：三类假成功 + 风控入口
  pipeline.py    cursor 分页、进度落库、缩略图
  report.py      对账报告 + 最近一次运行摘要
  export.py      CSV/JSONL 导出 + 数据质检（覆盖率、许可证、面数）
  console.py     非 UTF-8 控制台保护（cp936 / cp1252 下不崩）
  cli.py         bootstrap / collect / resume / report / status / export / check
tests/           65 个用例：幂等、断点、退避、假成功、风控、脱敏、摘要、导出
tools/
  stub_server.py 本地桩（ok / 403 / 429 / 封禁页），离线演示用
  risk_demo.py   一条命令跑通"该停会停"，自带对照组
docs/sample-run.md 真实运行记录（报告、摘要、抓包节选）
TROUBLESHOOTING.md 11 个真实踩坑，按发生的顺序
```

## 已知限制

- **单写者**：SQLite 单连接，适合单进程。多进程要换 PostgreSQL + advisory lock。
- **每行一次 commit**：正确但慢，fsync 是瓶颈；改为每页一个事务是 TODO（TROUBLESHOOTING #8）。
- **只翻了搜索页**：详情接口（`/v3/models/{uid}`）有更完整的字段，未接入。
- **没有代理池**：`--proxy` 只支持单出口，轮换策略未实现。
- **挑战的根因未完全隔离**：cookie 还是 IP 放行，见 TROUBLESHOOTING #1。
- **`--api-base` 只影响首次请求**：已保存的 cursor 是绝对 URL，指向原接口。
  这是有意的（断点不该因为换配置而失效），但演示时要换新查询词。
- **CI 不覆盖 `bootstrap`**：那条路要真浏览器 + 真的 WAF 挑战，放进 CI 只会
  让徽章因为网络抖动变红，所以它只在我本机验证过。CI 覆盖的是**不需要浏览器**的
  全部逻辑（采集、断点、风控、脱敏、摘要、65 个单测）。
