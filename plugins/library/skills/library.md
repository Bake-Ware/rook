---
description: A place to keep and find works of any kind (writing, images, CAD, audio, video, documents), with every version kept.
when: something is to be kept, found again, changed with its history, or a folder of files is to be cataloged.
---
# Library

Works of any kind, each with its files, details and versions. Every cap is
on worker `hub`. A work is named by its id, its moniker, or its name when
only one work has it.

- **Search before you add** (`library.search query=...`, or
  `library.list kind=... tag=...`). Search looks at names, tags, notes,
  fields, details, and the words inside writing.
- `library.add name=... files=[...]` copies files or folders in; the
  originals stay. Files on another machine: give `worker`.
- **A change is a new version**: `library.save id=... reason=... files=[...]`.
  Say why in the reason; it is kept. The files are laid over the ones that
  are there; `remove` leaves some out, `only` keeps just the new ones.
  Without `files` it saves what was edited in the work's own folder.
- `library.history` lists the versions (1, 2, 3 ...), `library.compare`
  says what changed between two, `library.restore` brings an old one back
  as a new version. Nothing is ever lost or deleted; `library.archive`
  puts a work away.
- **To read a file**: `library.open id=... file=...` gives its path on the
  library's worker, for any version; read it there with `file.read`. To
  work on files elsewhere: `library.checkout id=... to=<folder> worker=...`,
  then `library.save` with that folder.
- Tags, a note and any `fields` of your own (`{"author": "...", "year":
  1998}`) go with a work: `library.update`.
- **To go on in two ways**: `library.branch id=... name=... reason=...`
  starts a branch, from the newest version or an older one (`version`).
  Name it in `library.save`, and in every cap that takes a version;
  without it they mean `main`. The work's own folder, lists and searches
  have `main` only.
- **To bring them together**: `library.merge id=... branch=... reason=...`
  makes one new version. If both changed the same passage, picture or
  field, you get `questions` instead, and nothing has changed. Each shows
  both readings. Call again with `answers` ({the question's id: `"this"`,
  `"that"`, `"both"`, `{"text": ...}` ...}) and the `seen` that came with
  them. Which picture or wording is better is the person's to say: ask.
  To go on with a branch instead of `main`: `library.make-main`.
- A **collection** is an ordered list of works, from any library (an
  album, a series, a project): `library.collection name=... works=[...]`,
  `library.collect` to change it, `library.collections` to see them.
- `library.link id=... to=... as="cover of"` ties two works together, or
  a work to an inventory item (`inventory=true`).
- `library.preview` gives a small picture of an image, film, PDF, album
  cover or 3MF.
- `library.transfer id=... library=...` moves a work to another library
  with all its versions; `copy=true` makes a second one there.
- Many at once: `library.import path=<folder> every=folder|file|name`.
  Safe to run again.

**Two sorts of library** (`library.libraries` shows them):

- A normal one keeps the files and all their versions.
- One marked `in_place` only catalogs files where they are, such as a
  folder of films. It has no copy and no versions of them: `library.check`
  says which are missing or changed. To keep versions of one, add its
  files to a normal library.

`library.create` makes one (a name, a worker, a folder). Ask the person
which sort they want when a folder has files in it already. When a
library's worker is offline its works can still be listed and searched,
but not opened or changed.
