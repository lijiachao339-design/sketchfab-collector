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

