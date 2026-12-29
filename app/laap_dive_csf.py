"""Read-only Dive projection. Embedded Dive should use LUMEN's owner adapter;
standalone mode may use its own observation cursor, never its own brain.
"""
import os
import threading

_lock = threading.Lock()


def sync_page(cursor, limit=32):
    try:
        from laap_brain.csf_client import Cursor, read_page
        from laap_brain.csf_checkpoint import Checkpoint
        with _lock:
            initial = Cursor(cursor["brain_id"], cursor["epoch"])
            store = Checkpoint(os.environ["LAAP_CSF_CHECKPOINT"], initial)
            old, _ = store.load()
            if old != Cursor(**cursor):
                raise ValueError("checkpoint mismatch")
            _, page = read_page(os.environ["LAAP_CSF_URL"], os.environ["LAAP_CSF_READ_TOKEN"], old, limit)
            new, frame = store.apply(old, page)
            return {"ok": True, "cursor": vars(new), "frame": frame, "page": page,
                    "shouldDispatchAction": False}
    except Exception:
        return {"ok": False, "status": "unavailable", "shouldDispatchAction": False}
