"""A stand-in phone for notify's tests (cutover brief P4): notification.post, kept in
WORKER.data/posted.json so the test can read what arrived."""

import json

from rook_worker import Cap


async def post(args):
    path = WORKER.data / "posted.json"  # noqa: F821
    posted = json.loads(path.read_text()) if path.exists() else []
    posted.append(args)
    path.write_text(json.dumps(posted))
    return {"posted": True}


CAPS = {"notification.post": Cap("Post a notification (a stand-in phone).", {
    "type": "object", "required": ["text"], "properties": {"text": {"type": "string"}, "title": {"type": "string"}}},
    post)}
