"""W6 delivery documents: the router, its schemas and its capability map.

The seam with Donatello's lane is one invariant, the icon lane's generalized: **the
route owns authorization, the streamed byte cap, `If-Match`, the lock, idempotency and
the audit row; `backend/app/document_storage.py` owns what the bytes mean.** Nothing
here inspects document bytes, and nothing in `document_storage` reads a socket, commits
or raises HTTP.
"""
