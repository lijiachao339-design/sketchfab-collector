# 真实运行记录（2026-12-08）

下面全部是从本机 `var/` 目录里直接取出来的原始文件内容，不是手写的示例。
删掉了几行重复的缩略图请求，其余原样。

---

## 1. 一次批量采集（24 个查询词 × 20 页）

```
[search:chair]    pages=25(+20) items=600(+480) new=469 dup=11 errors=0 done=False resumed=True
[search:table]    pages=20(+20) items=480(+480) new=424 dup=56 errors=0 done=False resumed=True
[search:lamp]     pages=25(+20) items=600(+480) new=471 dup=9  errors=0 done=False resumed=True
...
[thumbs] ok=150 failed=0
```

`python -m skcollect report`：

```
# Collection report

- runs: 4  (first 2026-12-08T02:55:53+00:00 -> last 2026-12-08T02:57:03+00:00)
- items in DB: 11357 (new in last run: 11119)
- targets: done 0 / pending 24
- thumbnails: ok 150 / pending 11206 / failed 0
- error events: 0
- latency: p50 749 ms, p95 1329 ms (480 calls)
```

为什么 `targets: done 0`：`--max-pages 20` 是每轮上限，翻到页数上限就停，
target 保持 `pending`（cursor 已落库），下次 `resume` 接着翻。
翻到 `next: null` 才算 `done`——`q=qqqzzzxxyy` 这种真没有结果的查询，
第一次请求就 `done=1`，0 条，不报错。

> **口径说明**：`items in DB: 11357` 是这一批跑完时的库内总量；
> 后面又跑了几次（resume / 补采），累计到 **17,267**，README 的实测表用的是后者。
> 单次运行新增 11,119 条；库里后来的 17,267 条是多次运行累加的。这两个数字不能混着说。

---

## 2. 运行摘要 `var/runs/run-0009.json`

```json
{
  "run_id": 9,
  "mode": "collect",
  "started_at": "2026-12-08T03:40:19+00:00",
  "targets_started": 2,
  "targets_completed": 0,
  "targets_skipped_done": 0,
  "resumed_targets_skipped": 2,
  "pages_this_run": 4,
  "items_this_run": 96,
  "new_items": 87,
  "duplicates": 9,
  "risk_events": 0,
  "error_events": 0,
  "stop_reason": null,
  "notes": "merge verification",
  "finished_at": "2026-12-08T03:40:30+00:00",
  "duration_seconds": 10.64,
  "calls": 4,
  "latency_p50_ms": 1090.2,
  "latency_p95_ms": 1740.0,
  "exit_code": 0
}
```

`resumed_targets_skipped: 2` 就是"这两个目标是从断点接着跑的"，不是从第一页重来。

---

## 3. 抓包 `var/net/run-0009.jsonl`（节选）

```json
{"ts": "2026-12-08T03:40:21.547+00:00", "label": "search:sword", "method": "GET", "url": "https://api.sketchfab.com/v3/search?count=24&cursor=552&q=sword&type=models", "status": 200, "bytes_in": 106616, "ttfb_ms": 1738.5, "total_ms": 1740.0, "attempt": 1, "note": ""}
{"ts": "2026-12-08T03:40:22.348+00:00", "label": "search:sword", "method": "GET", "url": "https://api.sketchfab.com/v3/search?count=24&cursor=576&q=sword&type=models", "status": 200, "bytes_in": 109487, "ttfb_ms": 789.6, "total_ms": 791.6, "attempt": 1, "note": ""}
```

第一行 `ttfb 1738.5 / total 1740.0` 说明这一页几乎全部时间都在等首字节，
不是下载慢。这个区别只有在把 TTFB 和总耗时分开记的时候才看得见。

注意：**没有 Cookie、没有 Authorization、没有请求头**——这是设计上的选择，
不是脱敏漏了。

---

## 4. 风控停机（`python tools/risk_demo.py --mode 403`）

```
capture: 1 call(s), statuses=[403]
alert: {"kind": "risk_control", "message": "...", "evidence": "HTTP_403: HTTP 403"}
alert: {"kind": "run_stopped",  "message": "...", "evidence": "risk_control:HTTP_403"}
summary: {"run_id": 1, "stop_reason": "risk_control:HTTP_403", "risk_events": 1,
          "error_events": 0, "targets_started": 1, "pages_this_run": 0, "exit_code": 2}
exit code = 2

expect stop -> exit 2: PASS (got 2)
```

关键数字：**`1 call(s)`**。403 之后没有第二次请求，也没有退避重试——
对面已经说不，继续发只是把封禁做实。

对照组 `--mode ok`：`4 call(s), statuses=[200,200,200,200]`，`exit code = 0`。

---

## 5. 测试

```
$ python -m pytest -q
.................................................................          [100%]
65 passed in 0.82s
```

CI 在 Ubuntu / macOS / Windows × Python 3.10 / 3.12 上跑同一套（见 Actions 页）。
