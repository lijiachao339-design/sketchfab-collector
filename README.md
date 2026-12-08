# skcollect

一个**可中断、可续跑、幂等**的 3D 模型元数据采集器。数据源是 Sketchfab 的公开搜索接口，
采集目标是模型元数据（名称、面数、许可证、作者、发布时间、缩略图地址），落库到 SQLite。

写它是因为采集真正的难点不在"把请求发出去"，而在这三件事：

1. **结果不可信** —— 接口 2xx、body 为空，管道跑完显示"成功，0 条"。
2. **中断昂贵** —— 跑到第 400 页被 kill，重启又从第 1 页开始。
3. **重复写入** —— 同一个对象在不同查询、不同排序里拿到不同 URL，重复入库。

这个项目对每一条都有对应的机制和对应的测试，而不是靠"跑的时候小心点"。

---

## 数据与合规

- 只采 **公开** 的元数据接口，不涉及登录态数据、不下载模型文件（archives），只下载公开缩略图。
- 默认 **1 req/s**（`--rate` 可调），并发度上限 1，这是主动给对端留余量。
- 不绕过验证码、不做账号池。遇到 bot challenge 的处理方式是**用真实浏览器正常打开站点一次**，
  而不是伪造指纹去对抗。

---

## 快速开始

```bash
# Windows: 依赖装在本仓 .venv 里
uv venv .venv && uv pip install --python .venv/Scripts/python.exe -e ".[dev]"
# 或
python -m venv .venv && .venv/Scripts/python -m pip install -e ".[dev]"

# 1) 首次运行：用真实浏览器打开一次站点，保存 cookie 罐
python -m skcollect bootstrap

# 2) 采集（可随时 Ctrl+C）
python -m skcollect --rate 2 collect --queries "chair,lamp,car" --max-pages 20 --thumbs 200

# 3) 中断之后接着跑（不重采已完成的部分）
python -m skcollect resume

# 4) 对账报告
python -m skcollect report

# 5) 测试
python -m pytest
```

服务端无浏览器时（CI / 容器）：

```bash
python -m skcollect --proxy http://127.0.0.1:7897 collect --queries "chair" --max-pages 5
```

---

## 架构

```
                    ┌──────────────────────────────┐
  search?q=...  ──► │ ApiClient                    │
  cursor 分页       │  令牌桶 1 req/s              │
                    │  指数退避 + 抖动             │
                    │  2xx 也要验 body ◄──── 关键  │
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
                               ▼
                    report.py  ←─ 对账：总数/新增/重复/失败原因/p50,p95
```

## 四个设计要点

### 1. 2xx 不算成功，body 才算

`http.ApiClient.get_json()` 在解析前先判定三种"假成功"：

| 现象 | 判定 | 处理 |
| --- | --- | --- |
| `202` + `x-amzn-waf-action: challenge` | 挑战 | `ChallengeError` → 浏览器过挑战 → 重试 |
| `200` 但 body 不是 JSON | 静默失败 | `SilentFailure` → 计入错误，绝不当作"0 条" |
| `200` 但 `results == []` | 静默失败 | `SilentFailure`，连续 3 次 → 整个 run 标 `alarm` |

第三条最重要：**空结果和失败必须区分开**。连续空页意味着接口在撒谎，此时继续跑只会
把"0 条"写进报告，让人第二天以为一切正常。

### 2. 断点续跑：cursor 写在哪一层

每页处理完、items 落库之后，才把 `next_cursor / pages_done / items_seen` 写回 `targets` 表。
顺序颠倒就会丢一页。`resume` 从 `targets.next_cursor` 接着拉，而不是从头再来。

单测 `test_kill_then_resume_has_no_gap_and_no_duplicates` 就是这条的规格说明：
第 1 页后停 → 再跑 → 只拉第 2、3 页，总数 6 条，不重不漏。

### 3. 幂等：用业务 id，不用 URL

`items.uid` 是主键，`ON CONFLICT(uid) DO UPDATE`。`upsert_item()` 返回
`(uid, was_new)`，让管道能区分"新增"和"又见到一次"，报告里两个数分开给。

实测中 `chair` 和 `lamp` 两个查询确实返回了同一个模型 —— 如果是 URL 做主键，
这里就是一条重复数据，永远查不出来。

### 4. 限速与退避

- 令牌桶：`rate` 请求/秒，`burst` 上限，可注入时钟以便测试断言等待序列。
- 退避：1→2→4→8s，封顶 30s，**全抖动**（`uniform(raw/2, raw)`），避免重试风暴同步化。
- 429 与 5xx 同样走退避；挑战**不走**退避（重试没有意义，只会加重负担）。

## 实测结果

一次真实运行（2026-12-08，单机，`--rate 2`，24 个查询词）：

| 指标 | 数值 |
| --- | --- |
| API 调用 | 24 查询 × 20 页 = **480 次** |
| 翻出的记录 | 11,520 条（24 条/页） |
| 去重后新入库 | **11,119 条**；幂等拦截 **401 条**重复 |
| 错误事件 | **0** |
| 单请求延迟 | p50 **749 ms** / p95 **1,329 ms** |
| 缩略图 | **150 张 / 31.6 MB**，失败 0 |
| 累计库内 | **13,176 条**唯一模型 |

中断验证（不是模拟，是真 kill）：

1. 跑到第 4 页时结束进程 → `runs` 表留下一条 `running`，`targets` 里
   `pages_done=4`、`next_cursor=...&cursor=96` 已经落库。
2. `python -m skcollect resume` → 从第 5 页继续，日志显示
   `pages=23 new=68`，前 96 条一条没重抓。
3. 下一个 `resume` 会把这条孤儿 run 标成 `aborted`，报告的"未完成 run"一节
   因此不会永远挂着一个幽灵。

空结果的处理也在真实数据里验证过：`q=qqqzzzxxyy` 这种确实没有匹配的词，
第一次请求就返回 `results: []` + `next: null`，判定为**合法的零结果**
（`done=1`，不报错）；而翻页途中出现的空页则判定为接口在撒谎，连续 3 次即中止。

## 目录

```
skcollect/
  config.py      环境变量与默认值（速率、超时、代理、页大小）
  store.py       SQLite 状态机 + 幂等 upsert
  ratelimit.py   令牌桶与退避（可注入时钟/随机源）
  waf.py         挑战判定 + 浏览器 bootstrap
  http.py        ApiClient：3 种假成功的识别与处理
  pipeline.py    cursor 分页、进度落库、缩略图
  report.py      对账报告
  cli.py         bootstrap / collect / resume / report / status
tests/           23 个用例：幂等、断点、退避序列、假成功
TROUBLESHOOTING.md  8 个真实踩坑，按发生的顺序
```

## 已知限制

- **单写者**：SQLite 单连接，适合单进程。多进程要换 PostgreSQL + advisory lock。
- **每行一次 commit**：正确但慢，fsync 是瓶颈；改为每页一个事务是 TODO（见 TROUBLESHOOTING #8）。
- **只翻了搜索页**：详情接口（`/v3/models/{uid}`）有更完整的字段，未接入。
- **没有代理池**：`--proxy` 只支持单出口，轮换策略未实现。
- **挑战的根因未完全隔离**：cookie 还是 IP 放行，见 TROUBLESHOOTING #1 的说明。
