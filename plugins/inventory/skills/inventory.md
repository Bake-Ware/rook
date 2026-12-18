---
description: Counts of things on hand (pantry, parts, filament, anything), each change kept with who and why.
when: something is used up, bought, counted, or someone asks what is on hand or running low.
---
# Inventory

One list of things on hand; every cap is on worker `hub`. The kind of
inventory is a tag (`pantry`, `parts`, `filament`, `resistor`), not a
separate list.

- **Search before you add** (`inventory.search query=...`, or
  `inventory.list tag=...`), so the same thing is not listed twice. The
  same name in the same place is refused; change that item's count instead.
- **Always give a reason** with `inventory.adjust`: what happened
  ("used 2 for the porch light", "bought a 10-pack"). `delta` for use (-)
  and restock (+); **`set` after a physical count**, so the list matches
  the shelf.
- `inventory.update` changes name, unit, tags, location, low mark, note,
  `expires` or `in_use_by` (needs the current `revision`; null clears
  one); never the count.
- `expires` (YYYY-MM-DD) for food and anything that goes off:
  `inventory.list expiring_before=<date>` lists those, soonest first.
  `in_use_by` says who or what has it (a project, a person, a machine):
  `inventory.list in_use_by=...` lists those.
- `low_at` marks the count at or below which an item is low;
  `inventory.list low=true` lists those. Going low emits `inventory.low`
  once, so a job can tell someone.
- An item is named by its id, its moniker, or its name when only one item
  has it. `inventory.get` shows the last changes; `inventory.history` all.
- `inventory.archive` for something no longer kept (with `restore=true` to
  bring it back); nothing is deleted.
