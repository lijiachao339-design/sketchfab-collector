"""Idempotency is the whole point: the same page twice must not create rows."""

from __future__ import annotations

from skcollect.store import Store


def item(uid: str = "abc123", name: str = "Chair") -> dict:
    return {
        "uid": uid,
        "name": name,
        "viewerUrl": f"https://sketchfab.com/3d-models/x-{uid}",
        "faceCount": 1234,
        "publishedAt": "2020-01-01T00:00:00",
        "license": {"label": "CC Attribution"},
        "user": {"username": "someone"},
        "thumbnails": {
            "images": [
                {"width": 64, "url": "https://media.example/64.jpg"},
                {"width": 1920, "url": "https://media.example/1920.jpg"},
            ]
        },
    }


def test_upsert_is_idempotent(tmp_path):
    with Store(tmp_path / "t.db") as store:
        run = store.start_run("t")
        uid, new = store.upsert_item(item(), run)
        assert (uid, new) == ("abc123", True)
        _, new_again = store.upsert_item(item(), run)
        assert new_again is False
        assert store.counts()["items"] == 1


def test_upsert_updates_fields_without_duplicating(tmp_path):
    with Store(tmp_path / "t.db") as store:
        run = store.start_run("t")
        store.upsert_item(item(name="old"), run)
        store.upsert_item(item(name="new"), run)
        row = store.conn.execute(
            "SELECT name, thumbnail_url FROM items WHERE uid='abc123'"
        ).fetchone()
        assert row["name"] == "new"
        assert row["thumbnail_url"] == "https://media.example/1920.jpg"
        assert store.counts()["items"] == 1


def test_attachment_registration_is_idempotent(tmp_path):
    with Store(tmp_path / "t.db") as store:
        assert store.add_attachment("https://media.example/a.jpg", "abc123") is True
        assert store.add_attachment("https://media.example/a.jpg", "abc123") is False
        assert store.counts()["attachments_pending"] == 1


def test_resume_cursor_survives(tmp_path):
    with Store(tmp_path / "t.db") as store:
        store.upsert_target("search:chair", "search", "chair")
        store.save_target_progress(
            "search:chair",
            next_cursor="https://next?cursor=2",
            pages_done=3,
            items_seen=72,
            done=False,
        )
        row = store.get_target("search:chair")
        assert row["next_cursor"] == "https://next?cursor=2"
        assert store.pending_targets()[0]["query"] == "chair"

        store.save_target_progress(
            "search:chair", next_cursor=None, pages_done=4, items_seen=96, done=True
        )
        assert store.get_target("search:chair")["done"] == 1
        assert store.pending_targets() == []


def test_finished_target_is_skipped_by_pending(tmp_path):
    with Store(tmp_path / "t.db") as store:
        store.upsert_target("search:lamp", "search", "lamp")
        store.save_target_progress(
            "search:lamp", next_cursor=None, pages_done=1, items_seen=24, done=True
        )
        assert [r["query"] for r in store.pending_targets()] == []
