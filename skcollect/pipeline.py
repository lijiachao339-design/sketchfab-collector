"""Cursor pagination + idempotent persistence.

Invariants this module keeps:

1. After every successful page the cursor is written to SQLite, so a kill costs
   exactly one page.
2. Re-running a target that is already finished is a no-op.
3. A page that comes back empty three times in a row stops the run and marks it
   ``alarm`` instead of silently finishing "successfully".
4. A risk signal (403 / persistent 429 / block page) stops the **whole run**, not
   just the current target — continuing would keep hammering a site that has
   already said no.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from .config import Settings
from .http import ApiClient, ChallengeError, SilentFailure
from .risk import RiskControlDetected
from .risk import detect as detect_risk
from .store import Store
from .waf import bootstrap


@dataclass(slots=True)
class TargetResult:
    target_id: str
    pages: int = 0  # cumulative for this target
    pages_this_run: int = 0  # pages fetched during this run
    items: int = 0  # cumulative
    items_this_run: int = 0
    new_items: int = 0
    duplicates: int = 0
    errors: int = 0
    done: bool = False
    resumed: bool = False  # had a saved cursor when this run started
    aborted: str | None = None
    seen_uids: list[str] = field(default_factory=list)


class Pipeline:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        client: ApiClient,
        *,
        run_id: int,
    ) -> None:
        self.settings = settings
        self.store = store
        self.client = client
        self.run_id = run_id
        self._bootstrapped_once = False
        self.stopped: str | None = None

    # -- one target --------------------------------------------------------
    async def run_target(
        self,
        query: str,
        *,
        max_pages: int = 10,
        kind: str = "search",
    ) -> TargetResult:
        target_id = f"{kind}:{query}"
        self.store.upsert_target(target_id, kind, query)
        row = self.store.get_target(target_id)
        assert row is not None

        res = TargetResult(target_id=target_id)
        if row["done"]:
            res.done = True
            res.pages = int(row["pages_done"])
            res.items = int(row["items_seen"])
            self.store.event(self.run_id, "info", "target_skipped_done", target_id)
            return res

        url = self._first_url(query)
        if row["next_cursor"]:
            url = str(row["next_cursor"])
            res.pages = int(row["pages_done"])
            res.items = int(row["items_seen"])
            res.resumed = True
            self.store.event(self.run_id, "info", "target_resumed", f"{target_id} cursor={url}")

        empty_streak = 0

        while url and res.pages_this_run < max_pages:
            first_page = res.pages == 0
            try:
                body = await self.client.get_json(url, label=target_id, acceptable_empty=first_page)
            except ChallengeError:
                if self._bootstrapped_once:
                    res.aborted = "waf_challenge_unrecoverable"
                    self.store.event(self.run_id, "error", "abort_waf", target_id)
                    break
                self._bootstrapped_once = True
                self.store.event(self.run_id, "warn", "waf_bootstrap", "launching real browser")
                await bootstrap(self.settings.state, query=query)
                self.client.reload_cookies()
                continue
            except RiskControlDetected as exc:
                res.aborted = f"risk_control:{exc.signal.kind}"
                self.stopped = res.aborted
                self.store.event(self.run_id, "error", "abort_risk", f"{target_id} {exc.signal}")
                break
            except SilentFailure as exc:
                empty_streak += 1
                res.errors += 1
                self.store.event(self.run_id, "error", "silent_failure", f"{target_id}: {exc}")
                if empty_streak >= self.settings.empty_page_limit:
                    res.aborted = "empty_results_alarm"
                    self.store.event(self.run_id, "error", "abort_empty", target_id)
                    break
                await self.client.sleep(1.0)
                continue

            results = body.get("results") or []
            if not results:
                # First page + no cursor handed back == the query genuinely has
                # no matches. That is an answer, not a failure. Anywhere else,
                # an empty page in the middle of a cursor walk is the API lying.
                if first_page and not body.get("next"):
                    self.store.save_target_progress(
                        target_id,
                        next_cursor=None,
                        pages_done=res.pages,
                        items_seen=res.items,
                        done=True,
                    )
                    res.done = True
                    self.store.event(self.run_id, "info", "empty_query_ok", target_id)
                    break
                empty_streak += 1
                self.store.event(
                    self.run_id, "warn", "empty_page", f"{target_id} page={res.pages + 1}"
                )
                if empty_streak >= self.settings.empty_page_limit:
                    res.aborted = "empty_page_alarm"
                    self.store.event(self.run_id, "error", "abort_empty", target_id)
                    break
                # Do NOT advance the cursor on an empty page: walking forward
                # would skip whatever the page was supposed to contain.
                await self.client.sleep(1.0)
                continue
            else:
                empty_streak = 0

            for item in results:
                if not isinstance(item, dict) or "uid" not in item:
                    res.errors += 1
                    self.store.event(self.run_id, "error", "bad_item", str(item)[:120])
                    continue
                uid, was_new = self.store.upsert_item(item, self.run_id)
                res.items += 1
                res.items_this_run += 1
                if was_new:
                    res.new_items += 1
                    res.seen_uids.append(uid)
                    thumb = self._best_thumb(item)
                    if thumb:
                        self.store.add_attachment(thumb, uid)
                else:
                    res.duplicates += 1

            res.pages += 1
            res.pages_this_run += 1
            url = body.get("next")
            # Write progress *after* the page is committed: this is the whole
            # difference between "resumable" and "restart from zero".
            self.store.save_target_progress(
                target_id,
                next_cursor=url,
                pages_done=res.pages,
                items_seen=res.items,
                done=not url,
            )
            res.done = not url

        if not res.done and res.aborted:
            self.store.save_target_progress(
                target_id,
                next_cursor=url,
                pages_done=res.pages,
                items_seen=res.items,
                done=False,
            )
        return res

    # -- thumbnails --------------------------------------------------------
    async def download_pending(self, limit: int = 50) -> tuple[int, int]:
        ok = failed = 0
        for row in self.store.pending_attachments(limit=limit):
            if self.stopped:
                break
            url, uid = row["url"], row["item_uid"]
            try:
                await self.client.bucket.acquire()
                t0 = time.perf_counter()
                resp = await self.client.client.get(
                    url, headers={"User-Agent": self.settings.user_agents[0]}
                )
                total_ms = (time.perf_counter() - t0) * 1000
                self.client._capture(
                    label=f"thumb:{uid}",
                    url=url,
                    resp=resp,
                    total_ms=total_ms,
                    attempt=1,
                    status=resp.status_code,
                )
                if resp.status_code in (403, 429):
                    signal = detect_risk(resp.status_code, resp.headers, resp.content)
                    if signal is not None:
                        self.stopped = f"risk_control:{signal.kind}"
                        self.store.event(
                            self.run_id, "error", "abort_risk", f"thumb:{uid} {signal}"
                        )
                        self.store.mark_attachment(url, "failed", signal.kind)
                        failed += 1
                        break
                if resp.status_code != 200 or not resp.content:
                    raise SilentFailure(f"thumb {resp.status_code} len={len(resp.content)}")
                out = self.settings.thumb_dir / f"{uid}.jpg"
                out.write_bytes(resp.content)
                self.store.mark_attachment(url, "ok")
                ok += 1
            except ChallengeError:
                self.store.event(self.run_id, "error", "thumb_challenge", uid)
                self.store.mark_attachment(url, "failed", "challenge")
                failed += 1
            except Exception as exc:  # noqa: BLE001
                self.store.event(
                    self.run_id, "error", "thumb_failed", f"{uid}: {type(exc).__name__}"
                )
                self.store.mark_attachment(url, "failed", type(exc).__name__)
                failed += 1
        return ok, failed

    # -- helpers -----------------------------------------------------------
    def _first_url(self, query: str) -> str:
        return (
            f"{self.settings.api_base}/search?type=models"
            f"&count={self.settings.page_size}&q={quote(query)}"
        )

    @staticmethod
    def _best_thumb(item: dict[str, Any]) -> str | None:
        images = ((item.get("thumbnails") or {}).get("images")) or []
        best = max(
            (i for i in images if isinstance(i, dict)),
            key=lambda i: i.get("width") or 0,
            default=None,
        )
        return (best or {}).get("url")
