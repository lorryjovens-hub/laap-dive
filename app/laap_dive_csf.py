"""CSF read adapter for a Dive body; caller owns its projection/cursor.

Use the same reviewed AGI csf_client package as the desktop host. This is
deliberately not a tool exposed to a model and never executes replayed actions.
"""
import os


def sync_page(cursor, limit=32):
    try:
        from laap_brain.csf_client import Cursor, read_page
        new, page = read_page(os.environ["LAAP_CSF_URL"], os.environ["LAAP_CSF_READ_TOKEN"],
                              Cursor(**cursor), limit)
        return {"ok": True, "cursor": vars(new), "page": page, "shouldDispatchAction": False}
    except Exception:
        return {"ok": False, "status": "unavailable", "shouldDispatchAction": False}
