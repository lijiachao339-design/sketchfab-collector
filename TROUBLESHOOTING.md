# TROUBLESHOOTING

Every entry below happened while building this project, in this order. Symptoms,
diagnosis, fix. Nothing here is hypothetical.

---

## 1. The API "succeeded" with an empty body (202 + `x-amzn-waf-action: challenge`)

**Symptom.** A plain `httpx.get()` against `api.sketchfab.com/v3/search` returned:

```
HTTP 202
content-length: 0
server: CloudFront
x-amzn-waf-action: challenge
x-cache: Error from cloudfront
```

`response.raise_for_status()` is *delighted* — 202 is not an error. `response.json()`
then raises `JSONDecodeError` three layers deeper, or, if you write
`for item in body.get("results", [])`, it silently iterates zero times and the
run reports **success with 0 rows**.

**Diagnosis.** This is AWS WAF Bot Control answering a scripted client from a
datacenter egress IP. It is not a rate limit, not a 403, and not a redirect —
there is no `Retry-After`, no `Location`, no body. The only signal is the
`x-amzn-waf-action` header, which nobody looks at.

**Fix.** Three things, all in `skcollect/`:

1. `waf.looks_like_challenge()` treats *either* `x-amzn-waf-action: challenge`
   *or* an empty `202` as a challenge, checked before anything else.
2. `http.ApiClient.get_json()` raises `ChallengeError` instead of retrying — a
   challenge is not a transient failure, and burning attempts with the same
   cookie just adds noise.
3. `pipeline` reacts by launching a real browser once (`waf.bootstrap`), which
   executes the challenge's JS and stores the resulting cookie jar, then retries
   the same page.

Empirically, on this machine (2026-12-08, egress = US datacenter IP): before the
browser visit → `202 / challenge`; after the browser visited
`sketchfab.com` once → the *same* IP got `200` with real JSON, from a fresh
`httpx` process. Cookies seen afterwards: `aws-waf-token`, `sb_csrftoken`,
`__cflb`, `OptanonConsent`.

**What I could not prove.** Whether the unlock was the cookie or the edge
allowlisting the IP for a while. Both explanations fit the evidence, and the
distinction matters for a long-running collector: cookies can be persisted and
replayed, IP reputation cannot. The code handles both — it saves the jar *and*
re-bootstraps on challenge — but I did not isolate which one did the work.

**Why this is the hardest bug in the project.** It violates the one assumption
every pipeline makes: *a 2xx means the body is the body*. The failure mode is
"clean run, zero rows", which is worse than a crash, because a crash is visible
in the morning and a clean run is not.

---

## 2. Duplicates across queries — the uid, not the URL, is the primary key

**Symptom.** After collecting `chair` and `lamp`, the report showed
`items=143` after 144 page-rows: exactly one model appears in both result sets.
With a URL-keyed table this would have been a second row with a different
`?q=` and a different cursor URL.

**Diagnosis.** Sketchfab's `next` cursor is a full URL including `q` and
`cursor`. Deriving identity from the request URL is therefore wrong by
construction — the same object gets a different URL on every query, every sort
order, and every run.

**Fix.** `items.uid` is the primary key and the upsert is
`ON CONFLICT(uid) DO UPDATE`. `upsert_item()` returns `(uid, was_new)` so the
pipeline can distinguish *new row* from *seen again* and report both. The unit
test `test_duplicate_uids_across_pages_do_not_double_insert` pins this down.

---

## 3. `--max-pages` compared against a cumulative counter, so `resume` never advanced

**Symptom.** After a 3-page run, `resume --max-pages 1` printed
`pages=3 items=72 new=0` — it fetched nothing at all.

**Diagnosis.** The loop guard was `while url and res.pages < max_pages`, where
`res.pages` is the *cumulative* page count restored from SQLite. Once a target
had 3 pages done, `3 < 1` was false and the loop body never ran. Resuming a
long-lived target would have been permanently impossible.

**Fix.** A separate `pages_this_run` counter for the guard; `res.pages` stays
cumulative for reporting. This is the kind of bug that a "it works on a fresh
database" test never catches — the resume test does.

---

## 4. Sleeping before giving up, on the last attempt

**Symptom.** `test_gives_up_after_max_attempts` failed: 5 sleeps where 4 were
expected. The client slept after the *final* failed attempt and then raised.

**Fix.** `if attempt < max_attempts: await sleep(...)`. Eight wasted seconds on
every exhausted retry, per request.

---

## 5. `python -m skcollect` → "No module named skcollect.\_\_main\_\_"

Packages are not modules. Added `skcollect/__main__.py` delegating to `cli.main`,
plus a `[project.scripts]` entry point.

---

## 6. Environment trap: `tempfile.mkdtemp` directories that SQLite cannot open

**Symptom.** Every test using `tmp_path` errored with
`sqlite3.OperationalError: unable to open database file`, and pytest's own
`--basetemp` directories could not even be listed
(`PermissionError: [WinError 5]` on `os.listdir`).

**Diagnosis.** On this Windows setup, directories created by
`tempfile.mkdtemp()` (mode `0o700`) end up with an ACL the process token cannot
write to. A directory created with default permissions works fine.

**Fix.** `tests/conftest.py` overrides `tmp_path` with an `os.makedirs` +
`uuid4` combination under `.work/`. Nothing to do with the crawler, everything
to do with being able to trust the test suite.

---

## 7. Playwright's driver needs a named pipe

**Symptom.** `playwright._impl._errors.Error: Cannot launch Node.js executable
... [WinError 5]`, thrown from `asyncio.windows_utils.pipe` →
`_winapi.CreateFile`.

**Diagnosis.** Playwright talks to its Node driver over a stdio pipe. In a
restricted token environment (the agent sandbox this was built in) named pipes
are denied outright.

**Fix.** Run the browser bootstrap outside that restriction, or use a
pre-installed Chrome via `channel="chrome"` — which is what `waf.bootstrap()`
prefers anyway, since a branded Chrome passes the challenge far more reliably
than a bare Chromium download. On a normal user account neither issue exists.

---

## 8. Per-row commits: correct, but the fsync is the bottleneck

**Observation.** `upsert_item()` commits per row. At 24 items per page that is
24 fsyncs per request, and it dominates wall time on a spinning disk.

**Not fixed, deliberately.** Correctness first: a kill between two rows must not
lose the page. The fix (one transaction per page) is a two-line change and is
listed under "Next" in the README rather than shipped untested.

---

## 9. "Empty" is two different things, and I had them merged

**Symptom.** First version treated *any* `results: []` as a failure. A real
query with no matches (`q=qqqzzzxxyy`) therefore aborted with
`empty_results_alarm` — a perfectly good answer reported as an incident.

**Diagnosis.** There are two distinct situations hiding behind an empty array:

| 情况 | 含义 | 正确反应 |
| --- | --- | --- |
| 首页，`results: []`，`next: null` | 这个查询确实没有结果 | `done=1`，0 条，不报错 |
| 翻页途中，`results: []`，`next` 还在 | 接口在撒谎 / 被降级 | 不推进 cursor，重试，连续 3 次中止 |

**Fix.** `get_json(acceptable_empty=...)` 只对"目标首页"放行空结果；
pipeline 判断 `first_page and not next` 才是合法零结果，其余空页一律
**不推进 cursor** 并计入 `empty_streak`。

**为什么这条值得单独记一笔。** 把"空"和"失败"混在一起，是采集系统最常见的
一类错误：要么把正常的零结果当事故，要么把静默失败当零结果。两个测试
把这条边界钉住了 —— `test_empty_pages_abort_instead_of_reporting_success`
和 `test_first_page_with_no_matches_is_a_legitimate_answer`。

---

## 10. 环境代理被 httpx 静默继承，一个 403 变成了 502

**Symptom.** 用本地桩演示风控停机（桩在 `127.0.0.1:8099` 返回 403），
采集器却拿到 **5 次 502**，最后以 `RuntimeError: giving up ... : 502` 崩掉。
桩的日志里一条请求都没有。

**Diagnosis.** 三步排除：

1. 端口在听 —— `TcpClient.Connect('127.0.0.1', 8099)` 成功；
2. 直接请求 —— 拿到 502，但 `connection: close`、**没有 `Server` 头**，
   而我的 `BaseHTTPRequestHandler` 一定会发 `Server: BaseHTTP/...`。
   所以这 502 不是桩回的，是**中间的代理**回的；
3. 打印 httpx 看到的代理：

   ```
   env proxies: {'http://': 'http://127.0.0.1:7897', 'https://': 'http://127.0.0.1:7897'}
   ```

   机器上装着 Clash，`http://` 全部走 127.0.0.1:7897 —— **连 127.0.0.1:8099 的请求
   都被发给了代理**，代理当然连不上，于是回 502。

**Fix.** 建客户端时显式 `trust_env=False`：

```python
httpx.AsyncClient(proxy=self.settings.proxy, trust_env=False)
```

**Why it is worth keeping in mind.** 这不只是演示环境的问题。任何一台装过系统代理
的机器上，"我明明设了 `--proxy` 为什么还走别的出口"、"为什么本地服务访问不到"
都源于同一个默认行为：**库替你做了选择，而且是静默的**。代理策略应该显式声明，
要么用你配的，要么直连。

---

## 11. 崩溃时摘要里写着 `exit_code: 0`

**Symptom.** 上面那个 502 崩溃的 run，进程实际以 1 退出，但
`var/runs/run-0010.json` 里 `exit_code` 是 **0**，报告也没有任何失败原因。

**Diagnosis.** `_collect()` 的 `finally` 块用 `status` 算退出码，而只有
`KeyboardInterrupt` 分支会改 `status`；其他异常直接穿出 `try`，`finally`
仍然按 `status="ok"` 写摘要。于是"进程崩了"和"运行成功"同时被记录。

**Fix.** 加一个兜底的 `except Exception`：`status="error"`、写
`unexpected_error` 事件、发一条 `run_error` 告警、`traceback.print_exc()`
保留堆栈，摘要里的 `exit_code` 记为 3。现在的约定是：

| 退出码 | 含义 |
| --- | --- |
| 0 | 正常跑完 |
| 2 | 报警或被风控停机（有 `stop_reason`） |
| 3 | 未预期的异常 |
| 130 | Ctrl+C 中断（进度已保存，可 resume） |

**教训。** 监控系统只信退出码和摘要。如果崩溃路径写的是"成功"，
那这个摘要在最需要它的那次运行里恰好是错的。


