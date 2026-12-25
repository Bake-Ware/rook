"""library, the part on the library's machine (Bake, 25 Dec 2026): it keeps works and their versions in a folder.

One cap, `library.work`, called by the hub part and by nothing else: `{"do": <operation>, ...}`. The hub part
says who acts and where the library is; this part does all that touches files. A refusal is an answer,
`{"refused": {code, message, next}}`, so that the caller gets it as it is.

A stored library is a folder with one folder in it for each work:

    <library>/<Work name>/           the work's current files (branch main), as ordinary files
                         .rook-library.json   its id, name, kind, tags, note and fields, versioned with the files
                         .git        every version: a commit each, tagged v1, v2, ... (gitattributes: bytes as they are),
                                     and its branches; versions are numbered across them, so a number always names one
    <library>/.cache/                old versions laid out for reading, by hash, previews, and the index: safe to delete
    <library>/.moved/                the folders of works that were moved to another library, each as it was

It is plain Git: a person can use it without Rook, and a clone of a work's folder has all of it.

How a version is made, so that a crash at any point leaves the last whole one: its files and its commit are
written into .git, where nothing points at them; then its number and its branch move to it in one step (`git
update-ref --stdin`, one transaction); then the folder is brought to it. `.git/rook/laid` says which version the
folder was last brought to, so a folder that was cut off half-way is finished at the next call, and a file somebody
edited in it since is never overwritten: `save` without files makes a version of such edits.

Two writes to a work wait for each other on a lock (flock) that holds between processes; so do two that make or name a
work in one library. An in-place library has none of this: its files are looked at and nothing is written in its folder.
"""

import asyncio
import contextlib
import csv
import hashlib
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree

try:
    import fcntl
except ImportError:          # Windows
    fcntl = None

from rook_worker import Cap

try:
    import java  # noqa: F401  (Chaquopy's: only in the Rook Android app)
    ANDROID = True
except ImportError:
    ANDROID = False

META = ".rook-library.json"       # in each work: what it is called and is, versioned with its files
HERE = ".library.json"            # in a stored library's folder: its id
CACHE = ".cache"
MAIN = "main"
WHAT = ("name", "kind", "tags", "note", "fields", "main", "origin", "position", "links")     # what META holds beside the id
WORKER = globals().get("WORKER")


class Refused(Exception):
    """Nothing was done, and why: (code, message, what to try next)."""


# ------------------------------------------------------------------ what a file is

# Each kind's file types, the one to show first first. A type in none of them is stored all the same, as `other`.
KINDS = {
    "cad": "step stp f3d f3z 3mf stl obj iges igs brep dxf dwg fcstd scad sldprt sldasm ipt iam 3dm blend gltf glb ply sat x_t",
    "video": "mp4 mkv mov webm avi m4v wmv mpg mpeg ts m2ts flv ogv 3gp",
    "audio": "flac wav mp3 m4a ogg opus aac aiff aif wma mid midi",
    "document": "pdf docx odt doc rtf epub mobi azw3 pptx odp ppt xlsx ods xls djvu ps",
    "writing": "md markdown txt rst org tex fountain html htm adoc textile",
    "image": "psd xcf svg png jpg jpeg webp gif tif tiff heic heif avif bmp raw dng cr2 cr3 nef arw kra ai eps ico",
    "dataset": "csv tsv json jsonl ndjson parquet sqlite sqlite3 db xml yaml yml toml h5 hdf5 feather arrow npy npz",
}
KIND_OF = {ext: kind for kind, exts in KINDS.items() for ext in exts.split()}
RANK = {ext: n for exts in KINDS.values() for n, ext in enumerate(exts.split())}
# Read as text: its words are searchable, and two versions of it have a readable difference.
TEXT = set(KINDS["writing"].split()) | set("srt vtt lrc scad csv tsv json jsonl yaml yml toml xml ini cfg log py js css sh c h cpp "
                                           "rs go java kt sql ino gcode dxf svg".split())
PROSE = set(KINDS["writing"].split()) | {"srt", "vtt", "lrc"}      # compared word by word, and its text is in the search
PACKED = set("f3d f3z 3mf mp4 mkv mov webm avi m4v wmv mpg mpeg ts m2ts flv flac mp3 m4a ogg opus aac wma docx odt epub pptx odp "
             "xlsx ods png jpg jpeg webp gif heic heif avif zip gz xz zst 7z rar parquet npz".split())    # does not get smaller
TYPES = mimetypes.MimeTypes()
for _type, _exts in {"model/step": "step stp", "model/stl": "stl", "model/3mf": "3mf", "model/obj": "obj", "model/iges": "iges igs",
                     "image/vnd.dxf": "dxf", "application/vnd.autodesk.fusion360": "f3d f3z", "text/markdown": "md markdown",
                     "audio/flac": "flac", "audio/mp4": "m4a", "audio/opus": "opus", "video/x-matroska": "mkv", "image/heic": "heic",
                     "image/avif": "avif", "image/webp": "webp", "application/epub+zip": "epub", "text/csv": "csv", "video/webm": "webm",
                     "text/plain": "txt lrc scad", "application/x-subrip": "srt", "text/vtt": "vtt"}.items():
    for _ext in _exts.split():
        TYPES.add_type(_type, f".{_ext}")


def ext_of(name):
    return PurePosixPath(name).suffix[1:].lower()


def media_type(name):
    return TYPES.guess_type(PurePosixPath(name).name)[0] or "application/octet-stream"


def kind_of(names):
    """The kind of a work from its files: the one most of them have, and on a tie the first in KINDS."""
    kinds = [KIND_OF.get(ext_of(n), "other") for n in names]
    order = [*KINDS, "other"]
    known = [k for k in kinds if k != "other"] or kinds
    return min(set(known), key=lambda k: (-known.count(k), order.index(k))) if known else "other"


def main_of(names, kind, title):
    """The file to show first: of the work's kind, called as the work is, the type best to open, nearest the top."""
    def key(name):
        path = PurePosixPath(name)
        return (KIND_OF.get(ext_of(name), "other") != kind, path.stem.casefold() != title.casefold(),
                not path.name.casefold().startswith(title.casefold()), RANK.get(ext_of(name), 99), len(path.parts), name)
    return min(names, key=key) if names else None


# ---- readers: a file's path -> its details. Each is small; READERS says which type has which.

class NoTool(Exception):
    """A program that is not on this machine: its name."""


def _run(tool, *args):
    exe = shutil.which(tool)
    if exe is None:
        raise NoTool(tool)
    done = subprocess.run([exe, *args], capture_output=True, stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        raise ValueError(f"{tool}: " + (done.stderr.decode("utf-8", "replace").strip().splitlines() or ["it failed"])[-1])
    return done.stdout.decode("utf-8", "replace")


def read_writing(path):
    text = Path(path).read_text("utf-8", errors="replace")
    if ext_of(str(path)) in ("html", "htm"):
        title = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
        heads = re.findall(r"<h[1-6][^>]*>(.*?)</h[1-6]>", text, re.S | re.I)
        heads, text = [re.sub(r"<[^>]+>", "", h).strip() for h in heads], re.sub(r"<[^>]+>", " ", text)
        title = title.group(1).strip() if title else None
    else:
        title = re.match(r"---\n.*?^title:\s*[\"']?(.+?)[\"']?\s*$.*?^---$", text, re.S | re.M)
        title = title.group(1) if title else None
        heads = [h.strip().rstrip("#").strip() for h in re.findall(r"^#{1,6}\s+(.+)$", re.sub(r"^```.*?^```", "", text, flags=re.S | re.M),
                                                                   re.M)]
    first = next((line.strip() for line in text.splitlines() if line.strip()), None)
    return {"title": title or (heads or [first])[0], "words": len(re.findall(r"\w+(?:['’]\w+)*", text)), "headings": heads}


def _degrees(text, side):
    """EXIF's 52/1, 30/1, 0/1 with N or S as degrees."""
    parts = [float(a) / float(b or 1) for a, b in re.findall(r"(\d+(?:\.\d+)?)(?:/(\d+))?", text)][:3]
    found = sum(p / 60 ** n for n, p in enumerate(parts))
    return round(-found if side.strip().upper() in ("S", "W") else found, 6) if parts else None


def read_image(path):
    asked = {"width": "%w", "height": "%h", "format": "%m", "taken": "%[EXIF:DateTimeOriginal]", "make": "%[EXIF:Make]",
             "model": "%[EXIF:Model]", "lat": "%[EXIF:GPSLatitude]", "ns": "%[EXIF:GPSLatitudeRef]", "lon": "%[EXIF:GPSLongitude]",
             "ew": "%[EXIF:GPSLongitudeRef]"}
    form = "\\n".join(asked.values()) + "\\n"
    tool = ["identify"] if shutil.which("identify") else ["magick", "identify"]
    got = dict(zip(asked, _run(*tool, "-quiet", "-format", form, f"{path}[0]").split("\n")))
    taken = re.match(r"(\d{4}):(\d\d):(\d\d) (\S+)", got["taken"])
    camera = got["model"] if got["model"].startswith(got["make"].split(" ")[0]) else f"{got['make']} {got['model']}".strip()
    return {"width": int(got["width"]), "height": int(got["height"]), "format": got["format"],
            "taken": "{}-{}-{} {}".format(*taken.groups()) if taken else None, "camera": camera or None,
            "position": {"latitude": _degrees(got["lat"], got["ns"]), "longitude": _degrees(got["lon"], got["ew"])}
            if got["lat"] and got["lon"] else None}


def read_svg(path):
    root = next(ElementTree.iterparse(path, events=("start",)))[1]
    size = [re.match(r"[\d.]+", root.get(side) or "") for side in ("width", "height")]
    box = (root.get("viewBox") or "").replace(",", " ").split()
    width, height = [float(m.group()) for m in size] if all(size) else map(float, box[2:4]) if len(box) == 4 else (None, None)
    return {"width": width, "height": height, "format": "SVG"}


def _probe(path):
    said = json.loads(_run("ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)))
    form, streams = said.get("format", {}), said.get("streams", [])
    tags = {k.lower(): v for s in [*streams, form] for k, v in (s.get("tags") or {}).items()}
    length = form.get("duration")
    return {"seconds": round(float(length), 2) if length else None, "format": form.get("format_name")}, streams, tags


def read_audio(path):
    said, streams, tags = _probe(path)
    sound = next((s for s in streams if s.get("codec_type") == "audio"), {})
    return {"title": tags.get("title"), "artist": tags.get("artist"), "album": tags.get("album"), **said,
            "codec": sound.get("codec_name")}


def read_video(path):
    said, streams, tags = _probe(path)
    seen = next((s for s in streams if s.get("codec_type") == "video"), {})
    where = re.match(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)", tags.get("location") or
                     tags.get("com.apple.quicktime.location.iso6709") or "")
    return {"title": tags.get("title"), **said, "width": seen.get("width"), "height": seen.get("height"),
            "video_codec": seen.get("codec_name"), "taken": tags.get("creation_time"),
            "audio_codec": next((s.get("codec_name") for s in streams if s.get("codec_type") == "audio"), None),
            "position": {"latitude": float(where.group(1)), "longitude": float(where.group(2))} if where else None}


def read_pdf(path):
    said = dict(line.split(":", 1) for line in _run("pdfinfo", "-enc", "UTF-8", str(path)).splitlines() if ":" in line)
    return {"title": said.get("Title", "").strip() or None, "author": said.get("Author", "").strip() or None,
            "pages": int(said["Pages"]) if "Pages" in said else None}


def read_office(path):
    """docx, pptx, xlsx, odt, odp, ods, epub: a zip whose description names the title, and sometimes the pages."""
    found = {}
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            if name in ("docProps/core.xml", "docProps/app.xml", "meta.xml") or name.endswith(".opf"):
                for el in ElementTree.fromstring(z.read(name)).iter():
                    tag, text = el.tag.rsplit("}", 1)[-1], (el.text or "").strip()
                    if tag in ("title", "creator") and text:
                        found.setdefault({"creator": "author"}.get(tag, tag), text)
                    elif tag in ("Pages", "Slides") and text.isdigit():
                        found["pages"] = int(text)
                    elif tag == "document-statistic":
                        found.update({"pages": int(v) for k, v in el.attrib.items() if k.endswith("page-count")})
    return {"title": found.get("title"), "author": found.get("author"), "pages": found.get("pages")}


class _Box:
    """The bounding size of points as they come."""

    def __init__(self):
        self.low, self.high = [float("inf")] * 3, [float("-inf")] * 3

    def add(self, point):
        for n, v in enumerate(point):
            if v < self.low[n]:
                self.low[n] = v
            if v > self.high[n]:
                self.high[n] = v

    def size(self):
        return [round(b - a, 3) for a, b in zip(self.low, self.high)] if self.low[0] <= self.high[0] else None


def read_stl(path):
    box, size = _Box(), os.path.getsize(path)
    with open(path, "rb") as f:
        head = f.read(84)
        count = struct.unpack("<I", head[80:84])[0] if len(head) == 84 else 0
        if size == 84 + 50 * count:
            while chunk := f.read(50 * 20_000):
                for v in struct.iter_unpack("<12x9fxx", chunk):
                    box.add(v[:3]), box.add(v[3:6]), box.add(v[6:])
            return {"format": "STL, binary", "triangles": count, "size": box.size()}
    count = 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            words = line.split()
            if words[:1] == ["vertex"]:
                box.add(map(float, words[1:4]))
                count += 1
    return {"format": "STL, text", "triangles": count // 3, "size": box.size()}


def read_obj(path):
    box, faces = _Box(), 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("v "):
                box.add(map(float, line.split()[1:4]))
            faces += line.startswith("f ")
    return {"format": "OBJ", "faces": faces, "size": box.size()}


def read_step(path):
    """What can be had without a CAD kernel: the schema, the unit, and how many solids and surfaces it holds."""
    schema, unit, solids, shells, last = None, None, 0, 0, ""
    with open(path, encoding="latin-1") as f:
        while chunk := f.read(1 << 20):
            text = last + chunk
            schema = schema or (re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", text) or [None, None])[1]
            unit = unit or (re.search(r"LENGTH_UNIT\s*\(\s*\)[^;]*?SI_UNIT\s*\(\s*(\.\w+\.|\$)\s*,\s*\.METRE\.", text) or [None, None])[1]
            for name in ("MANIFOLD_SOLID_BREP", "BREP_WITH_VOIDS"):
                solids += text.count(f"={name}(") + text.count(f"= {name}(")
            shells += text.count("=SHELL_BASED_SURFACE_MODEL(") + text.count("= SHELL_BASED_SURFACE_MODEL(")
            last = text[-30:] if not re.search(r"(SOLID_BREP|WITH_VOIDS|SURFACE_MODEL)\($", text[-30:]) else ""
    return {"format": f"STEP, {schema.split(' ')[0]}" if schema else "STEP", "bodies": solids, "surfaces": shells or None,
            "unit": {".MILLI.": "mm", ".CENTI.": "cm", "$": "m"}.get(unit)}


def read_3mf(path):
    box, objects, unit, moved = _Box(), 0, None, False
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            if name.lower().endswith(".model"):
                with z.open(name) as f:
                    for _, el in ElementTree.iterparse(f):
                        tag = el.tag.rsplit("}", 1)[-1]
                        if tag == "vertex":
                            box.add((float(el.get("x")), float(el.get("y")), float(el.get("z"))))
                        elif tag == "mesh":
                            objects += 1
                        elif tag in ("item", "component"):
                            moved = moved or bool(el.get("transform"))
                        elif tag == "model":
                            unit = unit or el.get("unit")
                        if tag in ("vertex", "triangle", "vertices", "triangles"):
                            el.clear()
    return {"format": "3MF", "bodies": objects, "unit": unit, "size": None if moved and objects > 1 else box.size()}


def read_dxf(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = [line.strip() for _, line in zip(range(20_000), f)]
    found = {}
    for at, line in enumerate(lines):
        if line in ("$EXTMIN", "$EXTMAX", "$ACADVER", "$INSUNITS"):
            found[line] = lines[at + 2:at + 7:2]
        if line == "ENDSEC":
            break
    with contextlib.suppress(KeyError, ValueError, IndexError):
        low, high = [[float(v) for v in found[k][:2]] for k in ("$EXTMIN", "$EXTMAX")]
        if low[0] <= high[0]:
            found["size"] = [round(b - a, 3) for a, b in zip(low, high)]
    return {"format": f"DXF, {found['$ACADVER'][0]}" if found.get("$ACADVER") else "DXF", "size": found.get("size"),
            "unit": {"1": "in", "4": "mm", "5": "cm", "6": "m"}.get((found.get("$INSUNITS") or [""])[0])}


def read_table(path):
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
        rows = csv.reader(f, delimiter="\t" if ext_of(str(path)) == "tsv" else ",")
        columns = next(rows, [])
        return {"columns": columns, "rows": sum(1 for _ in rows)}


def read_sqlite(path):
    with contextlib.closing(sqlite3.connect(f"{Path(path).absolute().as_uri()}?mode=ro&immutable=1", uri=True)) as db:
        return {"tables": [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]}


READERS = {**dict.fromkeys(KINDS["writing"].split(), read_writing), **dict.fromkeys(set(KINDS["image"].split()) - {"ai", "eps", "kra"}, read_image),
           "svg": read_svg,
           **dict.fromkeys(KINDS["audio"].split(), read_audio), **dict.fromkeys(KINDS["video"].split(), read_video),
           "pdf": read_pdf, **dict.fromkeys("docx pptx xlsx odt odp ods epub".split(), read_office),
           "stl": read_stl, "obj": read_obj, "step": read_step, "stp": read_step, "3mf": read_3mf, "dxf": read_dxf,
           "f3d": lambda path: {"format": "Fusion archive"}, "f3z": lambda path: {"format": "Fusion archive, with its parts"},
           "csv": read_table, "tsv": read_table, "sqlite": read_sqlite, "sqlite3": read_sqlite, "db": read_sqlite}


def details(path, name):
    """(what the reader for this type of file says, the tool it lacked or None). Never fails: a file that is
    not what its name says has no details, and says why."""
    reader = READERS.get(ext_of(name))
    if reader is None:
        return {}, None
    try:
        with tempfile.TemporaryDirectory() as folder:       # a plain name: ImageMagick reads meaning into %, [, : and *
            link = Path(folder) / f"file.{ext_of(name)}"
            os.symlink(os.path.abspath(path), link)
            return {k: v for k, v in reader(link).items() if v not in (None, "", [])}, None
    except NoTool as e:
        return {}, str(e)
    except Exception as e:          # noqa: BLE001 - whatever is wrong with the file, it is kept
        return {"unreadable": f"{type(e).__name__}: {e}"[:300]}, None


# ------------------------------------------------------------------ names and paths

def file_name(name):
    """A file's name inside a work, checked: a relative path with /, that stays in the work."""
    parts = PurePosixPath(name.replace("\\", "/") if os.name == "nt" else name).parts
    if not parts or name.startswith("/") or ".." in parts or any(p.lower() == ".git" for p in parts) or "\0" in name \
            or parts[0] == META:
        raise Refused("bad_name", f"{name!r} is not a name a file in a work can have.",
                      "Give a relative path such as drawings/front.step: no .., no .git, not starting with /.")
    return "/".join(parts)


def folder_name(name):
    """The folder a work of this name gets: the name, less what a folder's name cannot hold."""
    clean = re.sub(r'[\x00-\x1f/\\]|[<>:"|?*]' if os.name == "nt" else r"[\x00-\x1f/]", "-", name).strip().rstrip(". ")
    return clean.lstrip(".")[:120].strip() or "work"


def _sha256(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else _digest(f)


def _digest(f):
    digest = hashlib.sha256()
    while chunk := f.read(1 << 20):
        digest.update(chunk)
    return digest.hexdigest()


def gather(sources):
    """The files that `sources` name, as ({name in the work: path}, what was left out). A source is a path, or
    {"path", "as"}. A file goes in under its own name, a folder's files under theirs within it."""
    found, skipped = {}, []

    def take(name, path):
        name = file_name(name)
        if name in found and found[name] != path:
            raise Refused("same_name", f"Two of the files would be {name} in the work: {found[name]} and {path}.",
                          "Give one of them another name with {\"path\": ..., \"as\": ...}.")
        found[name] = path

    for source in sources:
        path, name = (source, None) if isinstance(source, str) else (source["path"], source.get("as"))
        path = os.path.expanduser(path)
        if not os.path.isabs(path):
            raise Refused("bad_path", f"{path!r} is not a whole path.", "Give paths from the root, such as /home/me/drawing.step.")
        if os.path.isdir(path):
            for folder, folders, files in os.walk(path):
                rel = os.path.relpath(folder, path).replace(os.sep, "/")
                for sub in sorted(folders):
                    if sub == ".git" or os.path.islink(os.path.join(folder, sub)):
                        folders.remove(sub)
                        skipped.append(os.path.join(folder, sub))
                folders.sort()
                for file in sorted(files):
                    full = os.path.join(folder, file)
                    if not os.path.isfile(full) or (rel == "." and file == META):       # a broken link, a socket
                        skipped.append(full)
                        continue
                    take("/".join(p for p in ((name or ""), "" if rel == "." else rel, file) if p), full)
        elif os.path.isfile(path):
            take(name or os.path.basename(path), path)
        else:
            raise Refused("not_found", f"There is no file or folder {path} on {_me()}.", "Check the path with file.list, or name "
                          "the worker the files are on with `worker`.")
    return found, skipped


def _me():
    return getattr(WORKER, "name", None) or "this machine"


# ------------------------------------------------------------------ locks

_local, _guard = {}, threading.Lock()


@contextlib.contextmanager
def locked(path):
    """One at a time on `path` (a lock file), whichever process or thread asks: the others wait. The system lets
    go of it when a process dies."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if fcntl is None:
        with _guard:
            mine = _local.setdefault(str(path), threading.Lock())
        with mine:
            yield
        return
    held = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(held, fcntl.LOCK_EX)
        yield
    finally:
        os.close(held)


# ------------------------------------------------------------------ git

ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C.UTF-8"}
SETTINGS = ("core.hooksPath=/dev/null", "core.bigFileThreshold=50m", "core.quotePath=false", "gc.auto=0", "core.fsync=committed,reference",
            "core.precomposeUnicode=false", "core.autocrlf=false")


class Repo:
    """One work's folder: its files, and its versions in .git."""

    def __init__(self, folder):
        self.folder, self.git_dir = Path(folder), Path(folder) / ".git"

    def git(self, *args, stdin=None, check=True, env=None, settings=()):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | ENV | {
            "GIT_INDEX_FILE": str(self.git_dir / "rook" / "index")} | (env or {})
        done = subprocess.run(["git", *(x for s in (*SETTINGS, *settings) for x in ("-c", s)), "--git-dir", str(self.git_dir),
                               "--work-tree", str(self.folder), *args], input=stdin, capture_output=True, env=env,
                              cwd=self.folder)
        if check and done.returncode != 0:
            raise RuntimeError(f"git {args[0]} in {self.folder}: {done.stderr.decode('utf-8', 'replace').strip()}")
        return done.stdout if check else done

    def text(self, *args, **more):
        return self.git(*args, **more).decode("utf-8", "surrogateescape").strip()

    @classmethod
    def make(cls, folder, work):
        repo = cls(folder)
        repo.folder.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "-b", MAIN, str(folder)], check=True, capture_output=True,
                       env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | ENV | {"GIT_TEMPLATE_DIR": ""})
        (repo.git_dir / "info").mkdir(exist_ok=True)
        # Bytes go in and come out as they are, whatever a .gitattributes among the files says.
        (repo.git_dir / "info" / "attributes").write_text("* -text -eol -filter -ident -working-tree-encoding\n")
        (repo.git_dir / "rook").mkdir()
        (repo.git_dir / "rook" / "id").write_text(work)
        return repo

    def ours(self, name, value=None):
        """A line of Rook's own in .git/rook: `laid` (the commit the folder was brought to), `turn`."""
        path = self.git_dir / "rook" / name
        if value is None:
            return path.read_text().strip() if path.exists() else None
        part = path.with_suffix(".part")
        part.write_text(value)
        os.replace(part, path)

    def store(self, files):
        """The files ({name: path}) as Git objects: {name: (mode, object)}."""
        out = {}
        for packed in (False, True):
            some = [(n, p) for n, p in files.items() if (ext_of(n) in PACKED) == packed]
            settings = ("core.looseCompression=0", "core.compression=0") if packed else ()
            lines = [(n, p) for n, p in some if "\n" not in str(p)]
            if lines:
                said = self.git("hash-object", "-w", "--no-filters", "--stdin-paths", settings=settings,
                                stdin=b"".join(os.fsencode(p) + b"\n" for _, p in lines)).decode().split()
                out.update({n: (_mode(p), o) for (n, p), o in zip(lines, said)})
            for name, path in some:
                if "\n" in str(path):
                    out[name] = (_mode(path), self.text("hash-object", "-w", "--no-filters", "--", str(path), settings=settings))
        return out

    def store_own(self, names):
        """As `store`, for files that lie in the folder itself: one reading of each, which leaves them in our index too."""
        for packed in (False, True):
            some = [n for n in names if (ext_of(n) in PACKED) == packed]
            if some:
                self.git("update-index", "--add", "-z", "--stdin", stdin=b"".join(os.fsencode(n) + b"\0" for n in some),
                         settings=("core.looseCompression=0", "core.compression=0") if packed else ())
        staged = self.staged()
        return {n: staged[n] for n in names}

    def staged(self):
        """What our index has: {name: (mode, object)} of the version the folder was last brought to."""
        out = {}
        for line in self.git("ls-files", "-s", "-z").split(b"\0"):
            if line:
                facts, name = line.split(b"\t", 1)
                out[os.fsdecode(name)] = tuple(facts.decode().split(" ")[:2])
        return out

    def touched(self):
        """The files in the folder that differ from our index, or are not in it, by their size and dates as Git tells: a file
        that is not named here need not be read to know what it holds."""
        return {os.fsdecode(n) for n in self.git("ls-files", "-z", "-m", "-d", "-o").split(b"\0") if n}

    def tree(self, entries):
        """A tree of {name: (mode, object)}."""
        index = self.git_dir / "rook" / "making"
        env = {"GIT_INDEX_FILE": str(index)}
        try:
            lines = b"".join(f"{mode} {obj}\t".encode() + os.fsencode(name) + b"\0" for name, (mode, obj) in entries.items())
            self.git("update-index", "-z", "--index-info", stdin=lines, env=env)
            made = self.text("write-tree", env=env)
        finally:
            index.unlink(missing_ok=True)
        if len(self.entries(made)) != len(entries):       # git leaves out a name it will not have, saying little
            raise Refused("bad_name", "One of the files has a name that Git does not take, or a file has the name of a folder.",
                          "Give the files other names with {\"path\": ..., \"as\": ...}.")
        return made

    def entries(self, tree):
        """{name: (mode, object)} of a tree or commit."""
        out = {}
        for line in self.git("ls-tree", "-r", "-z", "--full-tree", tree).split(b"\0"):
            if line:
                facts, name = line.split(b"\t", 1)
                mode, _, obj = facts.decode().split(" ")
                out[os.fsdecode(name)] = (mode, obj)
        return out

    def refs(self):
        """({branch: commit}, {commit: version number})."""
        branches, versions = {}, {}
        for line in self.text("for-each-ref", "--format=%(objectname) %(refname)", "refs/heads", "refs/tags").splitlines():
            obj, ref = line.split(" ", 1)
            if ref.startswith("refs/heads/"):
                branches[ref[11:]] = obj
            elif re.fullmatch(r"refs/tags/v\d+", ref):
                versions[obj] = int(ref[11:])
        return branches, versions

    def commit(self, tree, parents, reason, who, at=None):
        name = re.sub(r"[<>\n\r\0]", " ", who).strip() or "Rook"
        stamp = f"{int(at or time.time())} +0000"
        env = {f"GIT_{role}_{k}": v for role in ("AUTHOR", "COMMITTER")
               for k, v in (("NAME", name), ("EMAIL", "library@rook"), ("DATE", stamp))}
        return self.text("commit-tree", tree, *(x for p in parents for x in ("-p", p)), "-F", "-", env=env,
                         stdin=reason.encode("utf-8", "replace"))

    def publish(self, branch, commit, before, more=""):
        """The one step in which a version comes to be: its number and its branch (and `more`), all or nothing."""
        number = max(self.refs()[1].values(), default=0) + 1
        zero = "0" * len(commit)
        self.git("update-ref", "--stdin", stdin=f"start\ncreate refs/tags/v{number} {commit}\n"
                 f"update refs/heads/{branch} {commit} {before or zero}\n{more}prepare\ncommit\n".encode())
        return number

    def log(self, *which):
        """Commits, newest first: {commit, parents, who, at, reason, files: {name: A, M or D}}."""
        raw = self.git("log", "--topo-order", "--no-renames", "--name-status", "--diff-merges=first-parent", "-z",
                       "--format=%x01%H%x02%P%x02%an%x02%at%x02%B%x02", *which, "--")
        out = []
        for one in raw.split(b"\x01")[1:]:
            commit, parents, who, at, reason, rest = one.split(b"\x02", 5)
            words = [w.strip(b"\n") for w in rest.split(b"\0")]
            words = [w for w in words if w]
            out.append({"commit": commit.decode(), "parents": parents.decode().split(), "who": who.decode("utf-8", "replace"),
                        "at": int(at), "reason": reason.decode("utf-8", "replace").strip(),
                        "files": {os.fsdecode(n): s.decode() for s, n in zip(words[::2], words[1::2])}})
        return out

    def cat(self, obj):
        return self.git("cat-file", "blob", obj)

    def write_out(self, obj, path, mode="100644"):
        """An object's bytes into the file `path`, whole or not at all."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        part = self.git_dir / "rook" / f"part-{uuid.uuid4().hex}"
        try:
            with open(part, "wb") as out:
                subprocess.run(["git", "--git-dir", str(self.git_dir), "cat-file", "blob", obj], stdout=out, check=True,
                               env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | ENV)
            part.chmod(0o755 if mode == "100755" else 0o644)
            os.replace(part, path)
        finally:
            part.unlink(missing_ok=True)


def _mode(path):
    return "100755" if os.stat(path).st_mode & 0o100 and os.name != "nt" else "100644"


# ------------------------------------------------------------------ a library, and the index beside it

class Library:
    """A library's folder on this machine. `state` holds what can be made again: the cache of old versions, and an
    index of what is known of each file by its hash and of the words in each work."""

    def __init__(self, root, library, in_place):
        self.root, self.id, self.in_place = Path(os.path.expanduser(root)), library, in_place
        if not self.root.is_absolute():
            raise Refused("bad_path", f"{root!r} is not a whole path.", "Give the library's folder from the root.")
        self.state = Path(WORKER.data) / library if in_place else self.root / CACHE

    def ready(self):
        """Refuse a library whose folder is not there (a disk that is not mounted, say), before anything is made."""
        if not self.root.is_dir() or (not self.in_place and not (self.root / HERE).is_file()):
            raise Refused("library_missing", f"The library's folder {self.root} is not there on {_me()}, or is not this library.",
                          "Mount its disk or put the folder back; library.change gives the library another location.")
        if not self.in_place and json.loads((self.root / HERE).read_text("utf-8")).get("id") != self.id:
            raise Refused("library_missing", f"The folder {self.root} on {_me()} holds another library.",
                          "Give this library its right location with library.change.")
        return self

    @contextlib.contextmanager
    def index(self):
        self.state.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.state / "index.sqlite", timeout=600, isolation_level=None)
        try:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("CREATE TABLE IF NOT EXISTS facts (sha256 TEXT, ext TEXT, body TEXT, PRIMARY KEY (sha256, ext))")
            db.execute("CREATE TABLE IF NOT EXISTS objects (object TEXT PRIMARY KEY, sha256 TEXT, size INTEGER)")
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(work UNINDEXED, file UNINDEXED, text)")
            yield db
        finally:
            db.close()

    def facts(self, db, name, path, sha256=None, size=None, obj=None):
        """What the catalog says of a file: name, size, sha256, media type, kind, details."""
        sha256 = sha256 or _sha256(path)
        row = db.execute("SELECT body FROM facts WHERE sha256 = ? AND ext = ?", (sha256, ext_of(name))).fetchone()
        if row:
            found, lacked = json.loads(row[0]), None
        else:
            found, lacked = details(path, name)
            if lacked is None:
                db.execute("INSERT OR REPLACE INTO facts VALUES (?, ?, ?)", (sha256, ext_of(name), json.dumps(found)))
        size = os.path.getsize(path) if size is None else size
        if obj:
            db.execute("INSERT OR REPLACE INTO objects VALUES (?, ?, ?)", (obj, sha256, size))
        return {"name": name, "size": size, "sha256": sha256, "media_type": media_type(name),
                "kind": KIND_OF.get(ext_of(name), "other"), "details": found, **({"tool_missing": lacked} if lacked else {})}

    # ---- the works in it

    def works(self):
        """The folder of every work in the library: {id: folder's name}."""
        out = {}
        for path in sorted(self.root.iterdir()):
            mark = path / ".git" / "rook" / "id"
            if not path.name.startswith(".") and mark.is_file():
                out[mark.read_text().strip()] = path.name
        return out

    def find(self, work, folder):
        """A work's repository. `folder` is where the catalog has it; a folder somebody renamed is found all the same."""
        for name in (folder, None):
            name = name or self.works().get(work)
            mark = self.root / name / ".git" / "rook" / "id" if name else None
            if mark and mark.is_file() and mark.read_text().strip() == work:
                return Repo(self.root / name)
        raise Refused("work_missing", f"The work's folder {folder} is not in {self.root} on {_me()}.",
                      "library.check says what is missing; put the folder back from a copy.")

    def names(self):
        """{name, case ignored: id} of the works, as the file in each one's folder has it."""
        out = {}
        for work, folder in self.works().items():
            try:
                name = json.loads((self.root / folder / META).read_text("utf-8"))["name"]
            except (OSError, ValueError, KeyError, TypeError):      # a person has been at it: Git has the right one
                name = _meta(Repo(self.root / folder), MAIN)["name"]
            out[name.casefold()] = work
        return out


def _meta(repo, commit):
    done = repo.git("cat-file", "blob", f"{commit}:{META}", check=False)
    found = json.loads(done.stdout) if done.returncode == 0 else {}
    # The id is the repository's: a copy of a work has the versions of the one it was copied from, with that one's id in them.
    return {"name": repo.folder.name, "tags": [], "fields": {}, **found, "id": repo.ours("id")}


def _meta_text(meta):
    keep = {k: meta[k] for k in ("id", *WHAT) if meta.get(k) not in (None, "", [], {}, False)}
    return json.dumps(keep, ensure_ascii=False, indent=2) + "\n"


# ------------------------------------------------------------------ the folder and the versions

def settle(repo):
    """Before anything else on a work, under its lock: finish what a crash cut off, and give a version number to a commit
    a person made with Git. Returns (branches, versions)."""
    for left in [*(repo.git_dir / "rook").glob("*.lock"), *(repo.git_dir / "rook").glob("part-*")]:
        left.unlink(missing_ok=True)        # from a write of ours that died
    for left in [*(repo.git_dir / "refs").rglob("*.lock"), *repo.git_dir.glob("packed-refs.lock"), *repo.git_dir.glob("HEAD.lock")]:
        for _ in range(20):                 # a person's git may hold it for a moment; one that died holds it for good
            if left.exists():
                time.sleep(0.1)
        left.unlink(missing_ok=True)
    branches, versions = repo.refs()
    plain = [c for c in branches.values() if c not in versions]
    if plain:
        for one in reversed(repo.log(*branches.values(), *(f"^{c}" for c in versions))):
            repo.text("tag", f"v{max(versions.values(), default=0) + 1}", one["commit"])
            versions[one["commit"]] = max(versions.values(), default=0) + 1
    if repo.ours("laid") != branches.get(MAIN):
        lay(repo, branches[MAIN])
    return branches, versions


def lay(repo, commit):
    """Bring the folder to `commit`, leaving alone every file edited since it was last brought to a version. Returns
    the names left alone."""
    laid = repo.ours("laid")
    before, after = repo.entries(laid) if laid else {}, repo.entries(commit)
    changed = [n for n in {*before, *after} if before.get(n) != after.get(n)]
    left, staged, touched = [], repo.staged(), repo.touched()
    for name in sorted(changed, key=lambda n: (n in after, n)):       # what goes away first: a folder may become a file
        path = repo.folder / name
        there = os.path.lexists(path)
        if there and (path.is_dir() and not path.is_symlink()):
            left.append(name)
            continue
        if there and name not in touched and staged.get(name) == after.get(name):
            continue                            # it is that already
        if there and name in touched:
            obj = repo.text("hash-object", "--no-filters", "--", str(path))
            if obj == (after.get(name) or (None, None))[1]:
                path.chmod(0o755 if after[name][0] == "100755" else 0o644)
                continue
            if obj != (before.get(name) or (None, None))[1]:
                left.append(name)               # edited here since: it stays, as an edit of the new version
                continue
        if name in after:
            repo.write_out(after[name][1], path, after[name][0])
        elif there:
            path.unlink()
            for folder in path.relative_to(repo.folder).parents:
                if str(folder) == ".":
                    break
                with contextlib.suppress(OSError):
                    (repo.folder / folder).rmdir()
    moved = [n for n in {*staged, *after} if staged.get(n) != after.get(n)]     # only these: Git need not read the others again
    lines = [f"{after[n][0]} {after[n][1]}\t" if n in after else f"0 {'0' * 40}\t" for n in moved]
    repo.git("update-index", "-z", "--index-info", stdin=b"".join(f.encode() + os.fsencode(n) + b"\0" for f, n in zip(lines, moved)))
    repo.git("update-index", "-q", "--refresh", check=False)
    if not (repo.git_dir / "index.lock").exists():      # and the index that `git status` uses, for a person who looks
        shutil.copyfile(repo.git_dir / "rook" / "index", repo.git_dir / "rook" / "theirs")
        os.replace(repo.git_dir / "rook" / "theirs", repo.git_dir / "index")
    repo.ours("laid", commit)
    return left


def edits(repo):
    """What was changed in the folder since its version: {name: path, or None for a file that is gone}."""
    known, out = repo.entries(MAIN), {}
    for name in repo.touched():
        path = repo.folder / name
        if not os.path.lexists(path):
            out[name] = None
        elif path.is_file() and (name not in known or known[name] !=
                                 (_mode(path), repo.text("hash-object", "--no-filters", "--", str(path)))):
            out[name] = path
    return out


def describe(lib, repo, db=None, branch=MAIN):
    """A work as the catalog keeps it: its newest version on main, its files with their facts, its branches."""
    if db is None:
        with lib.index() as db:
            return describe(lib, repo, db, branch)
    branches, versions = repo.refs()
    commit = branches[branch]
    meta, files, lacked, touched = _meta(repo, commit), [], set(), repo.touched()
    for name, (mode, obj) in sorted(repo.entries(commit).items()):
        if name != META:
            files.append(known(lib, repo, db, name, mode, obj, touched if branch == MAIN else None))
            lacked.add(files[-1].pop("tool_missing", None))
    names = [f["name"] for f in files]
    kind = meta.get("kind") or kind_of(names)
    [last], first = repo.log("-1", commit), repo.log("--max-parents=0", MAIN)[-1]
    if not meta.get("position"):
        for f in files:
            if f["details"].pop("position", None):
                f["details"]["has_position"] = True
    return {"id": meta["id"], "name": meta["name"], "folder": repo.folder.name, "kind": kind, "kind_set": bool(meta.get("kind")),
            "tags": meta["tags"], "note": meta.get("note"), "fields": meta["fields"], "origin": meta.get("origin"), "links": meta.get("links") or [],
            "position": bool(meta.get("position")), "files": files,
            "main": meta["main"] if meta.get("main") in names else main_of(names, kind, meta["name"]),
            "version": versions[commit], "versions": max(versions.values()), "turn": int(repo.ours("turn") or 0),
            "saved": last["at"], "saved_by": last["who"], "reason": last["reason"], "created": first["at"], "creator": first["who"],
            "branches": {n: versions[c] for n, c in branches.items()}, "heads": branches, "archived_branches": put_away(repo),
            **({"tools_missing": sorted(lacked - {None})} if lacked - {None} else {})}


def known(lib, repo, db, name, mode, obj, touched=None):
    """The facts of a stored file, read again from its bytes only when the index does not have them. With `touched`, it is
    of the version the folder holds."""
    row = db.execute("SELECT o.sha256, o.size, f.body FROM objects o JOIN facts f ON f.sha256 = o.sha256 AND f.ext = ? "
                     "WHERE o.object = ?", (ext_of(name), obj)).fetchone()
    if row:
        return {"name": name, "size": row[1], "sha256": row[0], "media_type": media_type(name),
                "kind": KIND_OF.get(ext_of(name), "other"), "details": json.loads(row[2])}
    path = repo.folder / name
    if touched is None or name in touched:
        path = lib.state / "reading" / uuid.uuid4().hex / f"file.{ext_of(name)}"
        repo.write_out(obj, path)
        try:
            return lib.facts(db, name, path, obj=obj)
        finally:
            shutil.rmtree(path.parent, ignore_errors=True)
    return lib.facts(db, name, path, obj=obj)


def reindex(repo, db, work):
    """The words of a work's current writing, for library.search."""
    rows = []
    for name, (_, obj) in repo.entries(MAIN).items():
        if ext_of(name) in PROSE:
            rows.append((work, name, repo.cat(obj).decode("utf-8", "replace")))
    db.execute("BEGIN IMMEDIATE")
    db.execute("DELETE FROM words WHERE work = ?", (work,))
    db.executemany("INSERT INTO words VALUES (?, ?, ?)", rows)
    db.execute("COMMIT")


def put_away(repo):
    """The branches that are archived."""
    return json.loads(repo.ours("archived") or "[]")


def writable(repo, branch):
    if branch in put_away(repo):
        raise Refused("archived", f"The branch {branch} is archived.", f"Bring it back with library.archive branch={branch} restore=true, or use another.")
    return branch


def version(lib, repo, branch, entries, meta, reason, who, state, parents=None, more=""):
    """Make a version of `entries` ({name: (mode, object)}) with `meta` on `branch`, unless nothing differs. Returns
    (the number or None, the names left alone in the folder). `parents` are given for a branch, which starts as the version
    it comes from is, and for a merge; `more` are changes of branches that belong to the same step."""
    branches, _ = state
    note = repo.text("hash-object", "-w", "--stdin", stdin=_meta_text(meta).encode("utf-8"))
    tree = repo.tree({**{n: e for n, e in entries.items() if n != META}, META: ("100644", note)})
    before = branches.get(branch)
    if before and parents is None and tree == repo.text("rev-parse", f"{before}^{{tree}}"):
        return None, []
    commit = repo.commit(tree, parents or ([before] if before else []), reason, who)
    number = repo.publish(branch, commit, before, more)
    repo.ours("turn", str(int(repo.ours("turn") or 0) + 1))
    left = lay(repo, commit) if branch == MAIN else []
    with lib.index() as db:
        reindex(repo, db, meta["id"])
    return number, [n for n in left if n != META]


@contextlib.contextmanager
def at_work(lib, args):
    """A work's repository, locked and settled: (repo, (branches, versions))."""
    repo = lib.find(args["work"], args["folder"])
    with locked(repo.git_dir / "rook" / "lock"):
        yield repo, settle(repo)


def pick(repo, state, args, key="version"):
    """The commit a caller means: `version` (a number), or the newest of `branch` (main unless given)."""
    branches, versions = state
    number, branch = args.get(key), args.get("branch") or MAIN
    if branch not in branches:
        raise Refused("unknown_branch", f"This work has no branch {branch}.", f"It has {', '.join(sorted(branches))}.")
    if number is None:
        return branches[branch]
    for commit, n in versions.items():
        if n == number:
            return commit
    raise Refused("unknown_version", f"This work has no version {number}.", f"It has versions 1 to {max(versions.values())}; "
                  "library.history says what each is.")


# ------------------------------------------------------------------ the operations

def do_open(lib, args):
    """Make a library's folder, or take one that is a library already."""
    root = lib.root
    if lib.in_place:
        if not root.is_dir():
            raise Refused("not_found", f"There is no folder {root} on {_me()}.", "Give a folder that is there.")
        return {"folder": str(root), "files": sum(1 for _ in lib_files(root))}
    if (root / HERE).is_file():
        return {"folder": str(root), "id": json.loads((root / HERE).read_text("utf-8"))["id"]}
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise Refused("not_empty", f"{root} on {_me()} has files in it already.",
                      "To catalog those files where they are, unchanged and without versions, give in_place true. To keep versions, "
                      "give a folder that is empty or not there yet, then library.import this one into it.")
    try:
        (root / CACHE).mkdir(parents=True, exist_ok=True)
        (root / HERE).write_text(json.dumps({"id": lib.id, "what": "A Rook library: each folder is a work, plain Git."}) + "\n", "utf-8")
    except OSError as e:
        raise Refused("cannot_write", f"{root} on {_me()} cannot be made: {e.strerror}.", "Give a folder that worker's user can write to, "
                      "or have it made for that user.") from None
    return {"folder": str(root), "id": lib.id}


def _new_meta(args, work, name):
    given = {k: args.get(k) for k in WHAT}
    return {**given, "id": work, "name": name, "tags": args.get("tags") or [],
            "fields": {k: v for k, v in (args.get("fields") or {}).items() if v is not None}}


def _make(lib, work, name, files, args, names):
    """One new work, under the library's lock: built beside the others, and moved into place whole."""
    if not files:
        raise Refused("no_files", f"There are no files for {name}.", "Give files: paths of files or folders.")
    parent = lib.root / CACHE / "making"
    shutil.rmtree(parent / work, ignore_errors=True)
    parent.mkdir(parents=True, exist_ok=True)
    try:
        repo = Repo.make(parent / work, work)
        copies = {}
        for file, path in files.items():
            copies[file] = repo.folder / file
            copies[file].parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, copies[file])
            copies[file].chmod(0o755 if _mode(path) == "100755" else 0o644)
        if args.get("main"):
            args = dict(args, main=_among(args["main"], files))
        version(lib, repo, MAIN, repo.store_own(list(copies)), _new_meta(args, work, name), args["reason"], args["who"], ({}, {}))
        folder, n = folder_name(name), 1
        while (lib.root / folder).exists():
            n += 1
            folder = f"{folder_name(name)} ({n})"
        os.rename(repo.folder, lib.root / folder)
    except BaseException:
        shutil.rmtree(parent / work, ignore_errors=True)
        with lib.index() as db:
            db.execute("DELETE FROM words WHERE work = ?", (work,))
        raise
    names[name.casefold()] = work
    return Repo(lib.root / folder)


def _among(name, files):
    if name not in files:
        raise Refused("unknown_file", f"There is no file {name} in the work.", "Its files: " + ", ".join(sorted(files)) + ".")
    return name


def _taken(name, where):
    return Refused("duplicate", f"{where} has a work called {name} already.",
                   "To add a version to it, use library.save; for another work, give another name.")


def _free(lib, work, name, old):
    """Refuse a new name that another work of the library has."""
    if name.casefold() != old.casefold() and lib.names().get(name.casefold(), work) != work:
        raise _taken(name, "The library")


def do_add(lib, args):
    if lib.in_place:
        return _place(lib, args)
    files, skipped = gather(args["files"])
    with locked(lib.root / CACHE / "lock"):
        names = lib.names()
        if args["name"].casefold() in names:
            raise _taken(args["name"], "The library")
        repo = _make(lib, args["work"], args["name"], files, args, names)
    return {"work": describe(lib, repo), **({"skipped": skipped} if skipped else {})}


def do_save(lib, args):
    """A new version: of the files given, laid over the ones the branch has (or `only` them), less those in `remove`;
    or, given none, of what was edited in the work's folder."""
    branch, given = args.get("branch") or MAIN, args.get("files")
    files, skipped = gather(given) if given else ({}, [])
    with at_work(lib, args) as (repo, state):
        commit = pick(repo, state, {"branch": writable(repo, branch)})
        entries, meta = repo.entries(commit), _meta(repo, commit)
        if given or args.get("remove"):
            for name in args.get("remove") or ():
                del entries[_among(name, entries)]
            if args.get("only"):
                entries = {}
            entries.update(repo.store(files))
        elif branch != MAIN:
            raise Refused("no_files", f"The work's folder holds branch main, so {branch} needs files.", "Give files: paths of files or folders.")
        else:
            found = edits(repo)
            found.pop(META, None)
            for name, path in found.items():
                if path is None:
                    entries.pop(name, None)
            entries.update(repo.store({n: p for n, p in found.items() if p is not None}))
        if not [n for n in entries if n != META]:
            raise Refused("no_files", "That would leave the work with no files.", "Keep one, or put the work away with library.archive.")
        number, left = version(lib, repo, branch, entries, meta, args["reason"], args["who"], state)
        return _wrote(lib, repo, number, left, branch, skipped)


def _wrote(lib, repo, number, left=(), branch=MAIN, skipped=()):
    said = {"work": describe(lib, repo), "saved": number is not None, "branch": branch,
            "version": number if number is not None else repo.refs()[1][repo.refs()[0][branch]]}
    if left:
        said["edited"] = sorted(left)
    if skipped:
        said["skipped"] = list(skipped)
    return said


def do_update(lib, args):
    """Name, kind, tags, note, fields, links, main file: a version too, so that they have a history and merge."""
    changes, branch = args["changes"], args.get("branch") or MAIN
    with locked(lib.root / CACHE / "lock"), at_work(lib, args) as (repo, state):
        commit = pick(repo, state, {"branch": writable(repo, branch)})
        entries, meta = repo.entries(commit), _meta(repo, commit)
        old = meta["name"]
        for key, value in changes.items():
            if key == "fields":
                meta["fields"] = {k: v for k, v in {**meta["fields"], **(value or {})}.items() if v is not None}
            elif key in ("link", "unlink"):
                to = value["to"] if key == "link" else value
                meta["links"] = [x for x in meta.get("links") or [] if x["to"] != to] + ([value] if key == "link" else [])
            elif key == "main" and value is not None:
                meta["main"] = _among(value, entries)
            else:
                meta[key] = value
        meta["tags"] = meta["tags"] or []
        _free(lib, args["work"], meta["name"], old)
        number, left = version(lib, repo, branch, entries, meta, args["reason"], args["who"], state)
        return _wrote(lib, _renamed(lib, repo, branch, old, meta["name"]), number, left, branch)


def _renamed(lib, repo, branch, old, name):
    """The work, its folder named after it as well when main has given it another name and that folder is free."""
    folder = lib.root / folder_name(name)
    if branch != MAIN or name == old or folder.exists():
        return repo
    os.rename(repo.folder, folder)
    return Repo(folder)


def do_restore(lib, args):
    branch = args.get("branch") or MAIN
    with at_work(lib, args) as (repo, state):
        old, now = pick(repo, state, {"version": args["version"]}), pick(repo, state, {"branch": writable(repo, branch)})
        number, left = version(lib, repo, branch, repo.entries(old), _meta(repo, now), args["reason"], args["who"], state)
        return dict(_wrote(lib, repo, number, left, branch), restored=args["version"])


def do_get(lib, args):
    """A work as it is now, read from its files; the catalog follows it."""
    with at_work(lib, args) as (repo, state):
        commit = pick(repo, state, args)
        said = {"work": describe(lib, repo), "edited": sorted(n for n in edits(repo) if n != META)}
        if commit != state[0][MAIN]:
            said["files"] = _files(lib, repo, commit)
            said["version"] = state[1][commit]
            meta = _meta(repo, commit)
            said["about"] = {k: meta.get(k) for k in ("name", "tags", "note", "fields")}
        return said


def _files(lib, repo, commit):
    with lib.index() as db:
        out = [known(lib, repo, db, n, m, o) for n, (m, o) in sorted(repo.entries(commit).items()) if n != META]
    for f in out:
        f.pop("tool_missing", None)
        if f["details"].pop("position", None):
            f["details"]["has_position"] = True
    return out


def do_history(lib, args):
    with at_work(lib, args) as (repo, state):
        branches, versions = state
        which = [pick(repo, state, args)] if args.get("branch") else list(branches.values())
        out = []
        for one in repo.log(*which):
            files = {n: s for n, s in one["files"].items() if n != META}
            said = {"version": versions[one["commit"]], "at": one["at"], "who": one["who"], "why": one["reason"],
                    "added": [n for n, s in files.items() if s == "A"], "changed": [n for n, s in files.items() if s in "MT"],
                    "removed": [n for n, s in files.items() if s == "D"], "from": [versions[p] for p in one["parents"]],
                    "commit": one["commit"]}
            if META in one["files"] and one["parents"]:
                said["about"] = _differ(_meta(repo, one["parents"][0]), _meta(repo, one["commit"]))
            out.append(said)
        newest = {}
        for name, commit in branches.items():
            newest.setdefault(versions[commit], []).append(name)
        for one in out:
            if one["version"] in newest:
                one["newest_of"] = sorted(newest[one["version"]])
        return {"versions": sorted(out, key=lambda v: -v["version"])}


def _differ(a, b):
    """What changed of a work beside its files: {what: [before, after]}."""
    return {k: [a.get(k), b.get(k)] for k in WHAT if (a.get(k) or None) != (b.get(k) or None)}


def do_compare(lib, args):
    with at_work(lib, args) as (repo, state):
        sides = []
        for end in ("from", "to"):          # a version's number, or a branch's name for its newest
            which = args.get(end)
            commit = pick(repo, state, {"branch": which} if isinstance(which, str) and not which.isdigit() else {"version": which and int(which)})
            sides.append((commit, repo.entries(commit), _meta(repo, commit)))
        (a, old, meta_a), (b, new, meta_b) = sides
        if args.get("file"):
            _among(args["file"], {**old, **new})
        out = {"from": state[1][a], "to": state[1][b], "about": _differ(meta_a, meta_b), "added": [], "removed": [], "changed": []}
        with lib.index() as db:
            for name in sorted({*old, *new} - {META}):
                if args.get("file") not in (None, name) or old.get(name) == new.get(name):
                    continue
                if name not in old or name not in new:
                    out["added" if name in new else "removed"].append(name)
                    continue
                one = {"file": name}
                before, after = (known(lib, repo, db, name, *side[name]) for side in (old, new))
                one["size"] = [before["size"], after["size"]]
                x, y = ({k: v for k, v in f["details"].items() if k != "position"} for f in (before, after))
                one["details"] = {k: [x.get(k), y.get(k)] for k in sorted({*x, *y}) if x.get(k) != y.get(k)}
                if ext_of(name) in TEXT and not args.get("no_text"):
                    how = ["--word-diff=plain"] if ext_of(name) in PROSE else []
                    diff = repo.git("diff", "--no-color", "--no-ext-diff", "--text", *how, a, b, "--", f":(literal){name}").decode("utf-8", "replace")
                    one["text"] = diff[diff.find("@@"):] if "@@" in diff else ""
                out["changed"].append(one)
        return out


def do_path(lib, args):
    """Where files of a version can be read with the file caps: the folder itself when it holds that version, else the
    library's cache, by hash. `file` for one; without, every one."""
    if lib.in_place:
        return _placed_path(lib, args)
    with at_work(lib, args) as (repo, state):
        commit = pick(repo, state, args)
        entries = {n: e for n, e in repo.entries(commit).items() if n != META}
        if args.get("file"):
            entries = {args["file"]: entries[_among(args["file"], entries)]}
        edited, out = edits(repo) if commit == state[0][MAIN] else None, []
        with lib.index() as db:
            for name, (mode, obj) in sorted(entries.items()):
                facts = known(lib, repo, db, name, mode, obj)
                facts.pop("tool_missing", None), facts["details"].pop("position", None)
                path = repo.folder / name
                if edited is None or name in edited:
                    path = lib.state / "files" / facts["sha256"][:2] / facts["sha256"] / PurePosixPath(name).name
                    if not path.is_file() or path.stat().st_size != facts["size"]:
                        repo.write_out(obj, path, mode)
                out.append(dict(facts, path=str(path)))
        return {"version": state[1][commit], "files": out}


def do_checkout(lib, args):
    """The files of a version into a folder on this machine. Nothing there is replaced unless `overwrite`."""
    found = do_path(lib, args)
    to = Path(os.path.expanduser(args["to"]))
    if not to.is_absolute():
        raise Refused("bad_path", f"{args['to']!r} is not a whole path.", "Give the folder from the root.")
    if not lib.in_place and (to.resolve() == lib.root.resolve() or lib.root.resolve() in to.resolve().parents):
        raise Refused("bad_path", f"{to} is inside the library.", "Give a folder outside it; library.save puts files into a work.")
    clash = [f["name"] for f in found["files"] if (to / f["name"]).exists()
             and ((to / f["name"]).is_dir() or _sha256(to / f["name"]) != f["sha256"])]
    if clash and not args.get("overwrite"):
        raise Refused("exists", f"{to} has other files called {', '.join(clash)}.", "Give another folder, or overwrite true to replace them.")
    for f in found["files"]:
        target = to / f["name"]
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(f".rook-part-{uuid.uuid4().hex[:8]}")
        try:
            shutil.copyfile(f["path"], part)
            os.replace(part, target)
        finally:
            part.unlink(missing_ok=True)
    return {"version": found["version"], "to": str(to), "files": [f["name"] for f in found["files"]],
            "size": sum(f["size"] for f in found["files"])}


# ---- branches: a work may go on in more than one way

def branch_name(name, branches):
    """A new branch's name, checked: Git's rules, and nothing that could be taken for a version's number or a folder."""
    if not re.fullmatch(r"(?![-.@])(?!.*\.\.)(?!.*@\{)[^\s/~^:?*\[\\\x00-\x1f\x7f]+(?<!\.lock)(?<!\.)", name) or name.isdigit():
        raise Refused("bad_name", f"{name!r} is not a name a branch can have.", "Give one word, such as night or lower-voice: no spaces and no /, and not a number.")
    twin = next((b for b in branches if b.casefold() == name.casefold()), None)     # two names a Mac's disk would take for one
    if twin:
        raise Refused("duplicate", f"The work has a branch {twin} already.", "Save to it, or give another name.")
    return name


def do_branch(lib, args):
    """A new branch, starting as the version it is made from. Its first version keeps who made it and why."""
    with at_work(lib, args) as (repo, state):
        start, name = pick(repo, state, args), branch_name(args["name"], state[0])
        number, _ = version(lib, repo, name, repo.entries(start), _meta(repo, start), args["reason"], args["who"], state, parents=[start])
        return dict(_wrote(lib, repo, number, branch=name), made_from=state[1][start])


def do_branches(lib, args):
    with at_work(lib, args) as (repo, (branches, versions)):
        out, away = [], put_away(repo)
        for name in sorted(branches, key=lambda n: (n != MAIN, n)):
            [last] = repo.log("-1", branches[name])
            one = {"branch": name, "version": versions[branches[name]], "at": last["at"], "who": last["who"], "why": last["reason"]}
            if name != MAIN:        # what a merge would bring, one way and the other
                missing, new = repo.text("rev-list", "--left-right", "--count", f"{branches[MAIN]}...{branches[name]}").split()
                one.update(not_in_main=int(new), only_in_main=int(missing))
            out.append(dict(one, archived=True) if name in away else one)
        return {"branches": out}


def do_promote(lib, args):
    """Make a branch the main one: main goes on from it, and what was main stays as a branch of its own."""
    branch = args["branch"]
    with locked(lib.root / CACHE / "lock"), at_work(lib, args) as (repo, state):
        branches, versions = state
        if branch == MAIN:
            raise Refused("is_main", "That branch is main already.", "Name another; library.branches lists them.")
        new, old = pick(repo, state, {"branch": writable(repo, branch)}), branches[MAIN]
        keep = branch_name(args.get("keep_as") or f"main-until-v{versions[old]}", {**branches, branch: None})
        meta, called = _meta(repo, new), _meta(repo, old)["name"]
        base = repo.git("merge-base", old, new, check=False).stdout.decode().strip()
        if base and meta["name"] == _meta(repo, base)["name"]:
            meta["name"] = called           # the work was renamed since they parted, and the branch was not: the name stays
        _free(lib, args["work"], meta["name"], called)
        number, left = version(lib, repo, MAIN, repo.entries(new), meta, args["reason"], args["who"], state, parents=[new],
                               more=f"create refs/heads/{keep} {old}\ndelete refs/heads/{branch} {new}\n")
        return dict(_wrote(lib, _renamed(lib, repo, MAIN, called, meta["name"]), number, left), old_main=keep)


def do_archive_branch(lib, args):
    branch, back = args["branch"], args.get("restore")
    with at_work(lib, args) as (repo, state):
        pick(repo, state, {"branch": branch})
        if branch == MAIN:
            raise Refused("is_main", "main cannot be archived.", "Archive the work itself, or make another branch main first with library.make-main.")
        away = {*put_away(repo)} - {branch} | (set() if back else {branch})
        repo.ours("archived", json.dumps(sorted(away)))
        repo.ours("turn", str(int(repo.ours("turn") or 0) + 1))
        return {"work": describe(lib, repo)}


# ---- merging: what one side alone changed is taken; what both changed is merged when it can be, else asked

def merge_text(before, this, that):
    """Two readings of a text that began as `before`: a list of str, and of (this, before, that) where both changed the same
    passage. None when they are not text."""
    try:
        for side in (before, this, that):
            side.decode("utf-8")
    except UnicodeDecodeError:
        return None
    size = 20
    while any(mark * size in side for side in (before, this, that) for mark in (b"<", b"|", b"=", b">")):
        size *= 2
    with tempfile.TemporaryDirectory() as folder:
        for name, side in (("this", this), ("before", before), ("that", that)):
            (Path(folder) / name).write_bytes(side)
        done = subprocess.run(["git", "merge-file", "-p", "--diff3", f"--marker-size={size}", "-L", "this", "-L", "before", "-L", "that", "this", "before", "that"],
                              cwd=folder, capture_output=True, env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | ENV)
    if done.returncode > 127:
        return None                 # Git takes it for binary: a NUL in it
    marks, out, inside = [m * size for m in (b"<", b"|", b"=", b">")], [b""], None
    for line in done.stdout.splitlines(keepends=True):
        at = next((n for n, m in enumerate(marks) if line.startswith(m)), None)
        if at is None:
            if inside is None:
                out[-1] += line
            else:
                out[-1][inside] += line
        elif at == 0:
            out.append([b"", b"", b""])
            inside = 0
        elif at == 3:
            out[-1], inside = tuple(out[-1]), None
            out.append(b"")
        else:
            inside = at
    return [tuple(p.decode("utf-8") for p in part) if isinstance(part, tuple) else part.decode("utf-8") for part in out if part != b""]


# How two changed readings of a file are merged, by its type; a type that is not here is chosen whole.
MERGERS = dict.fromkeys(TEXT - {"svg", "dxf", "xml", "gcode"}, merge_text)


class Questions:
    """What a merge cannot tell by itself, and the caller's answers. Each question has an id that stays the same as long as
    neither branch moves: file:<name>, file:<name>#<passage>, field:<name>, about:<what>."""

    def __init__(self, answers):
        self.answers, self.used, self.open = answers, set(), []

    def ask(self, id, choices, **about):
        """The answer to one, or None when it has none yet (it is then among the open ones)."""
        self.used.add(id)
        answer = self.answers.get(id)
        kind = answer if isinstance(answer, str) else next(iter(answer), None) if isinstance(answer, dict) and len(answer) == 1 else None
        if answer is None:
            self.open.append({"id": id, **about, "answers": choices})
        elif kind not in choices:
            raise Refused("bad_answer", f"{answer!r} is no answer to {id}.", "Answer with " + ", ".join(
                c if c in ("this", "that", "both") else "{\"%s\": ...}" % c for c in choices) + ".")
        elif kind in ("both_as", "text", "file") and not isinstance(answer[kind], str):
            raise Refused("bad_answer", f"{kind} of {id} is not text.", f"Give {{\"{kind}\": \"...\"}}.")
        return answer

    def value(self, id, settled, value, this, that, before, fits, what):
        """A value both sides have: the settled one, or the answer's. `fits` says whether one the caller made up will do."""
        if settled:
            return value
        answer = self.ask(id, ["this", "that", "value"], this=this, that=that, before=before)
        if not isinstance(answer, dict):
            return {"this": this, "that": that}.get(answer)
        if not fits(answer["value"]):
            raise Refused("bad_answer", f"{answer['value']!r} will not do for {id}.", f"Give {{\"value\": {what}}}.")
        return answer["value"]

    def done(self):
        extra = sorted(set(self.answers) - self.used)
        if extra:
            raise Refused("bad_answer", f"There is no question {', '.join(extra)}.", "The questions: " + (", ".join(sorted(self.used)) or "none") + ".")


def _three(before, this, that):
    """The side to take when at most one changed it: (True, the value), or (False, None) when both did."""
    if this == that or that == before:
        return True, this
    return (True, that) if this == before else (False, None)


def merge_about(questions, before, this, that):
    """Name, kind, note, tags, fields: each by the same rule."""
    out = dict(this)
    for key in WHAT:
        if key in ("tags", "fields", "links"):
            continue
        b, o, t = (side.get(key) or None for side in (before, this, that))
        out[key] = questions.value(f"about:{key}", *_three(b, o, t), o, t, b, *(
            (lambda v: v is None or v == "other" or v in KINDS, "one of the kinds, or null to tell it from the files") if key == "kind" else
            (lambda v: isinstance(v, str) and v.strip(), "a name") if key == "name" else
            (lambda v: v is None or isinstance(v, str), "text, or null")))
    for key in ("tags", "links"):       # each by itself: there when a side put it there and the other did not take it away
        b, o, t = (side.get(key) or [] for side in (before, this, that))
        out[key] = [x for x in o if x in t or x not in b] + [x for x in t if x not in o and x not in b]
    out["fields"] = {}
    for key in dict.fromkeys([*this["fields"], *that["fields"]]):
        b, o, t = (side["fields"].get(key) for side in (before, this, that))
        value = questions.value(f"field:{key}", *_three(b, o, t), o, t, b, lambda v: v is None or isinstance(v, (str, int, float)), "text, a number, or null for none")
        if value is not None:
            out["fields"][key] = value
    return out


def merge_files(lib, repo, questions, before, this, that, from_branch):
    """The files of a merge: {name: (mode, object)}."""
    out, names = {}, {*before, *this, *that} - {META}
    with lib.index() as db:
        def look(name, entry):
            if entry is None:
                return "removed"
            facts = known(lib, repo, db, name, *entry)
            return {"size": facts["size"], "sha256": facts["sha256"], "details": {k: v for k, v in facts["details"].items() if k != "position"}}

        def blob(text, mode):
            return mode, repo.text("hash-object", "-w", "--stdin", stdin=text.encode("utf-8"))

        for name in sorted(names):
            b, o, t = before.get(name), this.get(name), that.get(name)
            settled, entry = _three(b, o, t)
            if not settled and o and t and o[1] == t[1]:
                settled, entry = True, o                    # the same bytes; only whether it may be run differs
            whole = f"file:{name}"
            if not settled and whole not in questions.answers and o and t and ext_of(name) in MERGERS:
                parts = MERGERS[ext_of(name)](repo.cat(b[1]) if b else b"", repo.cat(o[1]), repo.cat(t[1]))
                if parts is not None:
                    text = _passages(questions, name, parts, repo.cat(o[1]).decode("utf-8"), repo.cat(t[1]).decode("utf-8"))
                    if text is not None:
                        out[name] = blob(text, t[0] if b and b[0] == o[0] else o[0])
                    continue
            if not settled:
                both = o is not None and t is not None
                answer = questions.ask(whole, ["this", "that", *(["both", "both_as"] if both else []), "file", *(["text"] if ext_of(name) in TEXT else [])],
                                       this=look(name, o), that=look(name, t), before=look(name, b) if b else None)
                if answer is None:
                    continue
                if answer == "this" or answer == "that":
                    entry = o if answer == "this" else t
                elif answer == "both" or "both_as" in answer:
                    path, entry = PurePosixPath(name), o
                    other = file_name(answer["both_as"]) if isinstance(answer, dict) else str(path.with_name(f"{path.stem} ({from_branch}){path.suffix}"))
                    if other in names or other in out:
                        raise Refused("same_name", f"There is a file {other} in the work already.", f"Answer {whole} with {{\"both_as\": another name}}.")
                    out[other] = t
                elif "file" in answer:
                    path = os.path.expanduser(answer["file"])
                    if not os.path.isfile(path):
                        raise Refused("not_found", f"There is no file {path} on {_me()}.", "Give the whole path of the file to use.")
                    entry = repo.store({name: path})[name]
                else:
                    entry = blob(answer["text"], (o or t)[0])
            if entry is not None:
                out[name] = entry
    return out


def _passages(questions, name, parts, this, that):
    """A text put together from what was merged and the answers to its passages, or None while one is open."""
    text, count, open_ones = "", 0, False
    for n, part in enumerate(parts):
        if isinstance(part, str):
            text += part
            continue
        count += 1
        o, b, t = part
        above = next((line for line in reversed(text.splitlines()) if line.strip()), None)
        answer = questions.ask(f"file:{name}#{count}", ["this", "that", "both", "text"], file=name, after=above, before=b, this=o, that=t)
        if answer is None:
            open_ones = True
            text += o
            continue
        chosen = {"this": o, "that": t, "both": o + t}[answer] if isinstance(answer, str) else answer["text"]
        if chosen and not chosen.endswith("\n"):
            chosen += "\n"
        side = that if answer in ("that", "both") else this
        if n == len(parts) - 1 and not side.endswith("\n"):
            chosen = chosen.removesuffix("\n").removesuffix("\r")      # that text ends without one, and Git put one in
        text += chosen
    return None if open_ones else text


def do_merge(lib, args):
    """What one branch has made since they parted, into another, as a version that remembers both. Until every question
    is answered nothing is changed, and nothing is held: a branch may move meanwhile, and then this says so."""
    from_branch, into = args["branch"], args.get("into") or MAIN
    with locked(lib.root / CACHE / "lock"), at_work(lib, args) as (repo, state):
        a, b = pick(repo, state, {"branch": writable(repo, into)}), pick(repo, state, {"branch": from_branch})
        if from_branch == into:
            raise Refused("same_branch", f"{into} cannot be merged into itself.", "Name two branches; library.branches lists them.")
        now, answers = {"this": state[1][a], "that": state[1][b]}, args.get("answers") or {}
        if answers and not args.get("seen"):
            raise Refused("bad_args", "Answers need `seen`: the versions the questions were about.", "Pass back `seen` as the questions came with it.")
        if args.get("seen") not in (None, now):
            seen = args["seen"]
            raise Refused("moved", f"A branch has a newer version since those questions: {into} is at version {now['this']} (they were about {seen.get('this')}), "
                          f"{from_branch} at {now['that']} (about {seen.get('that')}). Nothing was changed.", "Call library.merge again without answers for the questions as they are now.")
        base = repo.git("merge-base", a, b, check=False).stdout.decode().strip()
        if base == b:
            return dict(_wrote(lib, repo, None, branch=into), merged=True, note=f"{into} has all of {from_branch} already, so there is nothing to merge.")
        questions, before = Questions(answers), repo.entries(base) if base else {}
        meta = merge_about(questions, _meta(repo, base) if base else {"tags": [], "fields": {}}, _meta(repo, a), _meta(repo, b))
        entries = merge_files(lib, repo, questions, before, repo.entries(a), repo.entries(b), from_branch)
        questions.done()
        if questions.open:
            return {"merged": False, "questions": questions.open, "seen": now}
        called = _meta(repo, a)["name"]
        _free(lib, args["work"], meta["name"], called)
        number, left = version(lib, repo, into, entries, meta, args["reason"], args["who"], state, parents=[a, b])
        return dict(_wrote(lib, _renamed(lib, repo, into, called, meta["name"]), number, left, into), merged=True, **{"from": [now["this"], now["that"]]})


# ---- a work to another library, with its whole history

def do_pack(lib, args):
    """All of a work's versions and branches in one file, for the other library's worker."""
    with at_work(lib, args) as (repo, (branches, versions)):
        edited = sorted(n for n in edits(repo) if n != META)
        if edited and args.get("whole"):
            raise Refused("edited", f"In {repo.folder} there are edits that no version has: {', '.join(edited)}.", "Make a version of them with library.save (no files), then move the work.")
        path = lib.state / "outgoing" / args["stay"] / "work.bundle"
        path.parent.mkdir(parents=True, exist_ok=True)
        # Between two machines it pays to look for what files have in common; on one it only takes time.
        repo.git("bundle", "create", "-q", str(path), "--branches", "--tags", settings=("core.bigFileThreshold=1m", "core.compression=0")
                 if args.get("near") else ("core.bigFileThreshold=50m",))
        return {"path": str(path), "heads": branches, "versions": len(versions), "archived": put_away(repo), "turn": int(repo.ours("turn") or 0)}


def do_unpack(lib, args):
    """A work made from what `pack` wrote: the same work, or a copy with an id of its own. Git checks every byte by its hash."""
    work, parent = args["work"], lib.root / CACHE / "making"
    shutil.rmtree(parent / work, ignore_errors=True)
    parent.mkdir(parents=True, exist_ok=True)
    try:
        repo = Repo.make(parent / work, work)
        repo.git("fetch", "-q", "--update-head-ok", "--no-write-fetch-head", args["path"], "refs/heads/*:refs/heads/*", "refs/tags/*:refs/tags/*")
        repo.ours("archived", json.dumps(args["archived"]))
        repo.ours("turn", str(args["turn"] + 1))
        with locked(lib.root / CACHE / "lock"):
            state = settle(repo)
            if state[0] != args["heads"]:
                raise RuntimeError("the work that came is not the one that was sent")
            there = lib.works().get(work)
            if there:                   # a move that was cut off after this step
                if Repo(lib.root / there).refs()[0] != args["heads"]:
                    raise Refused("duplicate", f"{lib.root / there} on {_me()} is this work too, at other versions.", "Look at both folders; put one of them somewhere else.")
                shutil.rmtree(parent / work)
                repo = Repo(lib.root / there)
            else:
                name = args.get("name") or _meta(repo, MAIN)["name"]
                if name.casefold() in lib.names():
                    raise _taken(name, "The library")
                if args.get("copy"):
                    version(lib, repo, MAIN, repo.entries(MAIN), dict(_meta(repo, MAIN), name=name), args["reason"], args["who"], state)
                folder, n = folder_name(name), 1
                while (lib.root / folder).exists():
                    n += 1
                    folder = f"{folder_name(name)} ({n})"
                os.rename(repo.folder, lib.root / folder)
                repo = Repo(lib.root / folder)
            with lib.index() as db:
                reindex(repo, db, work)
            return {"work": describe(lib, repo)}
    except BaseException:
        shutil.rmtree(parent / work, ignore_errors=True)
        raise


def do_aside(lib, args):
    """The last step of a move: the folder the work leaves is put in .moved, whole, unless it has changed since it was packed.
    With `drop`, the other way: what `unpack` just made is taken away again, as the work stays where it was."""
    with locked(lib.root / CACHE / "lock"), at_work(lib, args) as (repo, (branches, _)):
        if branches != args["heads"]:
            raise Refused("moved", "The work got a new version while it was on its way.", "Nothing was moved. Call library.transfer again.")
        if args.get("drop"):
            to = lib.root / CACHE / "making" / args["work"]
        else:
            to = lib.root / ".moved" / f"{repo.folder.name} {time.strftime('%Y-%m-%d %H%M%S')}"
            if [n for n in edits(repo) if n != META]:
                raise Refused("edited", f"Files in {repo.folder} were edited while the work was on its way.", "Nothing was moved. Make a version of them with library.save, then call library.transfer again.")
        to.parent.mkdir(exist_ok=True)
        os.rename(repo.folder, to)
        with lib.index() as db:
            db.execute("DELETE FROM words WHERE work = ?", (args["work"],))
        if args.get("drop"):
            shutil.rmtree(to)
        return {"left_at": str(to)}


# ---- previews: a small picture of a file, made once and kept in the cache by the file's hash

def picture_image(path, size, out):
    _magick(f"{path}[0]", size, out)


def _magick(source, size, out):
    _run("magick" if shutil.which("magick") else "convert", source, "-auto-orient", "-thumbnail", f"{size}x{size}>", "-background", "white", "-flatten", "-quality", "82", str(out))


def picture_video(path, size, out):
    fit = f"scale='min({size},iw)':'min({size},ih)':force_original_aspect_ratio=decrease"
    _run("ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", "-vf", f"thumbnail,{fit}", "-frames:v", "1", "-q:v", "4", "-y", str(out))


def picture_audio(path, size, out):
    """The cover inside it, when it has one."""
    _run("ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", "-vf", f"scale='min({size},iw)':-2", "-frames:v", "1", "-q:v", "4", "-y", str(out))


def picture_pdf(path, size, out):
    _run("pdftoppm", "-f", "1", "-singlefile", "-scale-to", str(size), "-jpeg", str(path), str(out.with_suffix("")))


def picture_packed(path, size, out):
    """The small picture the program that wrote it put in: 3MF and the office formats have a place for one."""
    with zipfile.ZipFile(path) as z:
        inside = [i for i in z.infolist() if re.search(r"(^|/)thumbnails?[^/]*\.(png|jpe?g)$", i.filename, re.I) or re.match(r"Metadata/(plate_1|top_1)\.png$", i.filename)]
        if not inside:
            raise ValueError("it has no picture in it")
        found = out.with_name("inside" + PurePosixPath(inside[0].filename).suffix.lower())
        found.write_bytes(z.read(inside[0]))
    _magick(str(found), size, out)


# Which of them makes one, by the file's type; a type that is not here has none yet.
PICTURES = {**dict.fromkeys("psd xcf png jpg jpeg webp gif tif tiff heic heif avif bmp dng cr2 cr3 nef arw".split(), picture_image),
            **dict.fromkeys(set(KINDS["video"].split()), picture_video), **dict.fromkeys("flac mp3 m4a ogg opus".split(), picture_audio),
            "pdf": picture_pdf, **dict.fromkeys("3mf docx pptx xlsx odt odp ods".split(), picture_packed)}


def do_preview(lib, args):
    """A JPEG no larger than `size` each way: of `file`, or of the main file or else the first that has one."""
    if lib.in_place:
        names = [f["name"] for f in args["files"]]
    else:
        with at_work(lib, args) as (repo, state):
            names = [n for n in repo.entries(pick(repo, state, args)) if n != META]
    if args.get("file"):
        names = [_among(args["file"], names)]
    can, said = sorted((n for n in names if ext_of(n) in PICTURES), key=lambda n: (n != args.get("main"), n)), None
    for name in can:
        [found] = do_path(lib, dict(args, file=name))["files"]
        sha256 = _sha256(found["path"]) if found.get("changed_since_cataloged") else found["sha256"]
        kept = lib.state / "previews" / sha256[:2] / f"{sha256}-{args['size']}.jpg"
        if not kept.is_file():
            with tempfile.TemporaryDirectory() as folder:
                link, out = Path(folder) / f"file.{ext_of(name)}", Path(folder) / "out.jpg"
                os.symlink(os.path.abspath(found["path"]), link)
                try:
                    PICTURES[ext_of(name)](link, args["size"], out)
                    if not out.is_file():
                        raise ValueError("nothing came of it")
                except NoTool as e:
                    said = f"{name}: {_me()} does not have {e}."
                    continue
                except Exception as e:          # noqa: BLE001 - whatever is wrong with the file, it has no preview
                    said = f"{name}: {e}"[:300]
                    continue
                kept.parent.mkdir(parents=True, exist_ok=True)
                part = kept.with_name(f"{kept.name}.{uuid.uuid4().hex}")
                shutil.copyfile(out, part)
                os.replace(part, kept)
        return {"file": name, "path": str(kept), "media_type": "image/jpeg", "size": kept.stat().st_size, "of": sha256}
    raise Refused("no_preview", said or f"No preview can be made of {args.get('file') or 'any file of this work'} yet.", "library.open gives the paths of the files themselves.")


def do_find(lib, args):
    """Which works' writing holds every word, with the passage."""
    with lib.index() as db:
        rows = db.execute("SELECT work, file, snippet(words, 2, '', '', ' ... ', 24) FROM words WHERE words MATCH ? ORDER BY rank",
                          (args["match"],)).fetchall()
    return {"found": [{"work": w, "file": f, "text": " ".join(t.split())} for w, f, t in rows]}


def do_check(lib, args):
    """Look at everything. Stored: each work's versions whole (git fsck) and its folder; what the catalog lacks comes
    with it. In place: each file there and as it was."""
    if lib.in_place:
        return _check_placed(lib, args)
    out = {"works": [], "problems": [], "missing": []}
    there = lib.works()
    wanted = args.get("works") or {}
    out["missing"] = [w for w in wanted if w not in there]
    for work, folder in there.items():
        if args.get("only") and work != args["only"]:
            continue
        try:
            with at_work(lib, {"work": work, "folder": folder}) as (repo, _):
                bad = repo.git("fsck", "--no-dangling", "--no-progress", "--connectivity-only" if args.get("quick") else "--full", check=False)
                if bad.returncode:
                    out["problems"].append({"work": work, "folder": folder, "says": (bad.stderr or bad.stdout).decode("utf-8", "replace")[:2000]})
                    continue
                with lib.index() as db:
                    reindex(repo, db, work)
                    said = describe(lib, repo, db)
                changed = sorted(n for n in edits(repo) if n != META)
                out["works"].append(dict(said, **({"edited": changed} if changed else {})))
        except Exception as e:      # noqa: BLE001 - one broken work does not hide the others
            out["problems"].append({"work": work, "folder": folder, "says": str(e)[:2000]})
    for name in ("making", "incoming", "outgoing", "reading"):          # left by something that was cut off
        for left in (lib.state / name).glob("*") if not args.get("only") else ():
            if time.time() - left.stat().st_mtime > 86_400:
                shutil.rmtree(left, ignore_errors=True)
    return out


def do_forget(lib, args):
    """The staging folder of files that came from another worker, done with."""
    for where in ("incoming", "outgoing"):
        folder = lib.state / where / args["incoming"]
        if folder.parent == lib.state / where:
            shutil.rmtree(folder, ignore_errors=True)
    return {}


# ---- many at once

def _groups(root, every):
    """The works a folder tree holds: {(folder in it, name): [paths]}. `folder`: each folder that has files; `file`: each
    file; `name`: files side by side that share a name (Case.step, Case.stl, Case.visible.step)."""
    out = {}
    for path in lib_files(root):
        rel = path.relative_to(root)
        if every == "folder":
            key = (str(rel.parent.parent), rel.parent.name or root.name)
        elif every == "file":
            key = (str(rel.parent), rel.stem)
        else:
            key = (str(rel.parent), rel.name)
        out.setdefault(key, []).append(path)
    if every == "file":     # two files called alike but for their type are two works
        out = {(where, name if len(paths) == 1 else p.name): [p] for (where, name), paths in out.items() for p in paths}
    if every == "name":
        stems = {}
        for where, name in out:
            stems.setdefault(where, set()).add(PurePosixPath(name).stem)
        grouped = {}
        for (where, name), paths in out.items():
            short = min((s for s in stems[where] if name.startswith(s + ".")), key=len)
            grouped.setdefault((where, short), []).extend(paths)
        out = grouped
    return out


def lib_files(root):
    """Every file under a folder, in order; links to folders, .git and files called .something are left out."""
    for folder, folders, files in os.walk(root):
        folders[:] = sorted(d for d in folders if not d.startswith(".") and not os.path.islink(os.path.join(folder, d)))
        for name in sorted(files):
            if not name.startswith(".") and os.path.isfile(os.path.join(folder, name)):
                yield Path(folder) / name


def do_import(lib, args):
    root = Path(os.path.expanduser(args["path"]))
    if not root.is_dir():
        raise Refused("not_found", f"There is no folder {root} on {_me()}.", "Give a folder that is there.")
    if lib.in_place and lib.root != root and lib.root not in root.parents:
        raise Refused("bad_path", f"{root} is not in this library's folder {lib.root}.", "An in-place library catalogs the files under its own "
                      "folder; make another library for another folder.")
    if args.get("works"):
        wanted = [dict(w, origin=w.get("origin") or w["name"], files=[{"path": str(root / f), "as": os.path.basename(f)} if isinstance(f, str)
                       else dict(f, path=str(root / f["path"])) for f in w["files"]]) for w in args["works"]]
    else:
        groups = _groups(root, args.get("every") or "folder")
        seen = {}
        for _, name in groups:
            seen[name.casefold()] = seen.get(name.casefold(), 0) + 1
        wanted = []
        for (where, name), paths in sorted(groups.items()):
            origin = str(PurePosixPath(where, name)) if where != "." else name
            wanted.append({"name": name if seen[name.casefold()] == 1 or where == "." else f"{name} ({where})", "origin": origin,
                           "files": [str(p) for p in paths]})
    out = {"made": [], "already": [], "different": [], "not_made": [], "works": []}
    have = args.get("have") or ()            # an in-place library's names, which the catalog alone has
    with locked(lib.state / "lock"):
        names = {} if lib.in_place else lib.names()
        for one in wanted:
            name = one["name"].strip()
            try:
                files, skipped = gather(one["files"])
                about = {**{k: args.get(k) for k in ("kind", "note", "position")}, **one, "tags": [*(args.get("tags") or []), *(one.get("tags") or [])],
                         "fields": {**(args.get("fields") or {}), **(one.get("fields") or {})}, "reason": args["reason"], "who": args["who"], "name": name}
                if lib.in_place:
                    if name.casefold() in have:         # library.check looks at those again
                        out["already"].append(name)
                        continue
                    work = str(uuid.uuid4())
                    out["works"].append(dict(_place(lib, dict(about, work=work, files=one["files"]))["work"], id=work))
                    out["made"].append(name)
                    continue
                work = names.get(name.casefold())
                if work is None:
                    repo = _make(lib, str(uuid.uuid4()), name, files, about, names)
                    out["made"].append(name)
                else:
                    repo = lib.find(work, None)
                    with locked(repo.git_dir / "rook" / "lock"):
                        settle(repo)
                        now = {n: o for n, (_, o) in repo.entries(MAIN).items() if n != META}
                        same = set(now) == set(files) and all(repo.text("hash-object", "--no-filters", "--", str(p)) == now[n] for n, p in files.items())
                    out["already" if same else "different"].append(name)
                out["works"].append(describe(lib, repo))
                if skipped:
                    out.setdefault("skipped", []).extend(skipped)
            except (Refused, OSError) as e:
                out["not_made"].append({"name": name, "says": e.args[1] if isinstance(e, Refused) else str(e)})
    return out


# ---- in place: looked at, never written

def _place(lib, args):
    """A work of files where they are. The catalog at the hub is all there is of it."""
    files, skipped = gather(args["files"])
    out, lacked = [], set()
    with lib.index() as db:
        for name, path in files.items():
            real = Path(path)
            if lib.root not in real.parents:
                raise Refused("bad_path", f"{path} is not in this library's folder {lib.root}.", "An in-place library catalogs only files "
                              "under its own folder. To keep a copy with versions, add the file to a stored library.")
            stat = real.stat()
            facts = lib.facts(db, real.relative_to(lib.root).as_posix(), real)
            lacked.add(facts.pop("tool_missing", None))
            if facts["details"].get("position") and not args.get("position"):
                facts["details"] = {**{k: v for k, v in facts["details"].items() if k != "position"}, "has_position": True}
            out.append(dict(facts, modified=stat.st_mtime))
            _words(db, args["work"], facts["name"], real)
    if not out:
        raise Refused("no_files", "There are no files there.", "Give files: paths of files or folders.")
    names, title = [f["name"] for f in out], args["name"]
    kind = args.get("kind") or kind_of(names)
    first = args.get("main")
    if first:
        first = next((n for n in names if first in (n, str(lib.root / n), PurePosixPath(n).name)), None) or _among(first, names)
    return {"work": {"name": title, "kind": kind, "kind_set": bool(args.get("kind")), "tags": args.get("tags") or [], "note": args.get("note"),
                     "fields": {k: v for k, v in (args.get("fields") or {}).items() if v is not None}, "origin": args.get("origin"),
                     "position": bool(args.get("position")), "files": out, "main": first or main_of(names, kind, title),
                     **({"tools_missing": sorted(lacked - {None})} if lacked - {None} else {})}, **({"skipped": skipped} if skipped else {})}


def _words(db, work, name, path):
    """The words of a file in place, for library.search."""
    if ext_of(name) in PROSE:
        db.execute("DELETE FROM words WHERE work = ? AND file = ?", (work, name))
        db.execute("INSERT INTO words VALUES (?, ?, ?)", (work, name, path.read_text("utf-8", errors="replace")))


def _placed_path(lib, args):
    files = {f["name"]: f for f in args["files"]}
    if args.get("file"):
        files = {args["file"]: files[_among(args["file"], files)]}
    out = []
    for name, f in files.items():
        path = lib.root / name
        if not path.is_file():
            raise Refused("not_found", f"{path} is not there any more on {_me()}.", "library.check says what is missing or changed.")
        out.append(dict(f, path=str(path), size=path.stat().st_size,
                        **({} if path.stat().st_mtime == f["modified"] else {"changed_since_cataloged": True})))
    return {"version": None, "files": out}


def _check_placed(lib, args):
    out = {"missing": [], "changed": [], "same": 0}
    with lib.index() as db:
        for work, f in ((work, f) for work, files in args["placed"].items() for f in files):
            path = lib.root / f["name"]
            if not path.is_file():
                out["missing"].append({"work": work, "file": f["name"]})
                continue
            stat = path.stat()
            looks = stat.st_size == f["size"] and stat.st_mtime == f["modified"]
            if (looks and not args.get("full")) or (stat.st_size == f["size"] and _sha256(path) == f["sha256"]):
                out["same"] += 1
                _words(db, work, f["name"], path)       # a library that came to this machine has none here yet
            else:
                out["changed"].append({"work": work, "file": f["name"], "size": [f["size"], stat.st_size]})
    return out


OPERATIONS = {"open": do_open, "add": do_add, "save": do_save, "update": do_update, "restore": do_restore, "get": do_get,
              "history": do_history, "compare": do_compare, "path": do_path, "checkout": do_checkout, "find": do_find,
              "branch": do_branch, "branches": do_branches, "promote": do_promote, "archive_branch": do_archive_branch, "merge": do_merge,
              "pack": do_pack, "unpack": do_unpack, "aside": do_aside, "preview": do_preview,
              "check": do_check, "import": do_import, "forget": do_forget}


def _work(args):
    lib = Library(args["folder_of_library"], args["library"], args.get("in_place", False))
    try:
        if args["do"] != "open":
            lib.ready()
        return OPERATIONS[args["do"]](lib, args)
    except Refused as e:
        code, message, after = e.args
        return {"refused": {"code": code, "message": message, "next": after}}


async def work(args):
    return await asyncio.to_thread(_work, args)


CAPS = {} if ANDROID or shutil.which("git") is None else {
    "library.work": Cap("The library plugin's own cap on its machine; use the hub's library.* caps instead.",
                        {"type": "object", "required": ["do", "library", "folder_of_library"]}, work),
}
