"""browser-ext (cutover brief B4): agents act in a Chrome a person already uses, through the Rook
extension. The caps are the worker part's (worker.py): the browser is on the computer of the worker that
links to it. The hub part is two things:

- the skill `browser-ext`, for agents (`agent.skill {name: browser-ext}`);
- the extension itself, served as a zip at /browser-ext/extension.zip (plugin.http, docs/plugins.md):
  browser-ext.setup on a worker fetches it from here and unpacks it next to the native host it writes,
  and a person can download it here too. It is the folder extension/ of this plugin, zipped as it is at
  each request, so installing the plugin again serves the new extension at once. Its code is public (it
  is in the repository), so the path needs no sign-in, as /knock does not."""

import io
import zipfile
from pathlib import Path


def _zipped(folder):
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(folder).as_posix())
    return blob.getvalue()


def setup(plugin):
    plugin.skill("browser-ext", "skills/browser-ext.md")
    folder = Path(plugin.folder) / "extension"

    @plugin.http("/browser-ext/extension.zip")
    async def extension(call, request):
        if request["method"] not in ("GET", "HEAD"):
            return 405, {"error": "GET the extension"}, {"Allow": "GET, HEAD"}
        return 200, _zipped(folder), {"Content-Type": "application/zip",
                                      "Content-Disposition": 'attachment; filename="rook-extension.zip"'}
