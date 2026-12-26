"""File contents the hub does not keep (Bake, 25 December: "Yeah, make that change.").

A plugin's manifest may list, under `unkept`, the caps whose results carry file contents, each
with the result's field that holds them: {"file.read": "content"}. A cap is listed by the plugin
it is named after and by no other (plugins.read_manifest). Every other cap is kept as always.

For a call on a listed cap that went well, the journal entry and the call's stream say that the
contents were left out and how many characters they were, and keep the rest of the result: the
size, the hash. An error is kept whole. For a listed cap that opens a stream, the stream's own
record is that note for each piece of output or input.

Whoever made the call still gets all of it. A reply it reads off a stream (a big result's pieces,
a long call's reply, a listed stream's output) is held for it in a file under <data>/passing until
it has read it (streams.py), and then deleted. What nobody ever reads is deleted when the hub next
starts. That folder is in no backup, and nothing in it is ever in the database.
"""

import json
import re
import shutil

FOLDER = "passing"
_STRING = re.compile(r'[^"\\]*(?:\\.[^"\\]*)*', re.DOTALL)      # a JSON string's text, up to its closing quote
MOST = 65_536      # characters of a big result's other fields worth remembering for its journal entry


def note(count):
    """What stands where `count` characters (or bytes) of file contents were left out."""
    return f"(file contents, not kept: {count:,} long)"


def kept(reply, field, others=None, count=0):
    """The reply of a listed cap as the hub records it. For a result that came in pieces, `others`
    is its other fields (Pieces.others) and `count` its length."""
    if not isinstance(reply, dict) or reply.get("type") != "result":
        return reply                                    # an error, or stream_open: as it is
    result = reply.get("result")
    if reply.get("parts"):
        if others is None:
            return reply                                # it says only how many pieces there were
        result = dict(others, **{field: note(count)})
    elif isinstance(result, dict) and isinstance(result.get(field), str):
        result = dict(result, **{field: note(len(result[field]))})
    elif result is not None:                            # not the shape it is said to have: none of it
        result = {field: note(len(json.dumps(result, ensure_ascii=False)))}
    return dict(reply, result=result)


class Pieces:
    """Reads a big result's JSON text as its pieces go by, and remembers all of it but the string in
    `field`: at the end `others()` is the result's other fields, and `count` how long the string was."""

    def __init__(self, field):
        # A quote inside a JSON string is always escaped, so this finds a field's name and never text in a string.
        self._start = re.compile(re.escape(json.dumps(field)) + r'\s*:\s*"')
        self._rest = ""             # the text without the field's string; None once that is too much to remember
        self._where = "before"      # the field's string: before, inside or after
        self._escaped = False       # the last piece ended between a backslash and what it escapes
        self.count = 0

    def add(self, text):
        if self._rest is None:
            self.count += len(text)
            return
        if self._where == "before":
            text, self._rest = self._rest + text, ""
            found = self._start.search(text)
            if found is None:
                return self._remember(text)
            self._rest, text, self._where = text[:found.end()], text[found.end():], "inside"
        if self._where == "inside" and text:
            end = _STRING.match(text, 1 if self._escaped else 0).end()
            self._escaped = text[end:] == "\\"
            self.count += end + self._escaped
            if end == len(text) or self._escaped:
                return
            text, self._where = text[end:], "after"
        self._remember(text)

    def _remember(self, text):
        self._rest += text
        if len(self._rest) > MOST:
            self.count, self._rest = self.count + len(self._rest), None

    def others(self):
        try:
            found = json.loads(self._rest or "null")
        except ValueError:          # the result was cut off
            found = None
        return found if isinstance(found, dict) else {}


class Passing:
    """What is held for a caller to read off a stream, one file for each entry of the stream."""

    def __init__(self, state_dir):
        self.root = state_dir / FOLDER

    def empty(self):
        """At start: whatever an earlier run of the hub still held has no one to read it now."""
        shutil.rmtree(self.root, ignore_errors=True)

    def hold(self, stream, position, data):
        folder = self.root / stream
        for made in (self.root, folder):
            made.mkdir(mode=0o700, exist_ok=True)
        path = folder / str(position)
        path.touch(mode=0o600)
        path.write_bytes(data)

    def get(self, stream, position):
        """The entry's data, or None when it was never held, or has gone."""
        try:
            return (self.root / stream / str(position)).read_bytes()
        except FileNotFoundError:
            return None

    def drop(self, stream, before=None):
        """Delete what is held of a stream: the entries below `before`, or all of it."""
        folder = self.root / stream
        if not folder.is_dir():
            return
        if before is None:
            shutil.rmtree(folder, ignore_errors=True)
            return
        for path in folder.iterdir():
            if int(path.name) < before:
                path.unlink(missing_ok=True)
