"""skcollect — incremental 3D-model metadata collector.

The public surface that matters for resuming and auditing:

* :class:`~skcollect.store.Store`     — SQLite state machine (runs/targets/items/attachments/events)
* :class:`~skcollect.http.ApiClient`  — HTTP layer that refuses to trust a bare 200
* :class:`~skcollect.pipeline.Pipeline` — cursor pagination + idempotent upsert
"""

__version__ = "0.1.0"
