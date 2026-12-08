# VDC Electrical Tagger (pyRevit)

Automates electrical annotation tagging by **learning your manual methodology**
from apartments you already tagged, then applying it to new apartments/views.

## Install / load
Part of the VDCTools extension — see the main [README](../README.md) for
installation. A **VDC** tab appears with an **Electrical Tagging** panel and
six buttons.

## Workflow
1. **Learn Rules** — open (or multi-select) a tagged view and run it. It scans
   every `IndependentTag`, and learns, per element category: which tag
   family/type you use, and *how far along the wall* you place the tag (see
   Placement). If a rule set already exists it asks **Merge** (accumulate,
   learn apartment by apartment) or **Replace**. A report lists the rules,
   sample counts, and conflicts.
2. **Auto Tag** — open an untagged plan/section/detail view and run it. Every
   untagged electrical/lighting element is tagged **by category** at the learned
   position. The report breaks results down **by category** and lists any
   **elements needing data** (see below).
3. **Rules Config** — enable/disable rules, inspect conflicts, or open the rules
   file for advanced edits.
4. **Clear My Tags** — removes only the tags this tool placed (marked internally
   `VDC_AUTOTAG`); your manual tags are never touched.

5. **Copy Tags** — open the untagged plan (e.g. A13), run it, pick the tagged
   reference plan of the same apartment type (e.g. A2). Each element is matched
   to its twin (same family/type, same facing, same position after the
   automatic shift between apartments) and gets **exactly** the same tag type,
   position, orientation and leader. Elements with no twin can optionally be
   tagged by the learned rules.

6. **Learn Corrections** — after Auto Tag / Copy Tags, move or change the type
   of **only** the tags you don't like in that plan, then run it (active view,
   doesn't change the model). Moved tags become strong examples, tags you left
   alone weak ones, and a changed tag type becomes the type for that element
   signature. Re-running on the same plan updates instead of duplicating. Each
   plan you correct makes the next one better.

## Learning by example (most similar situation)
Every tag in a learned or corrected plan is stored as an **example** together
with the device's surroundings: nearest neighbouring device to each side along
the wall, in front of it, and how many devices touch it (devices behind the
wall are ignored). A new tag goes where you put it for the **same family in
the most similar surroundings** (mirrored if the neighbours are on the other
side). Weights: your correction 5, your own tag 2, reference tag 1, auto tag
you accepted 0.5. Families without examples use the per-family median below.
The tool records where it left each tag (`vdc_autotags` file) so it can tell
what you moved. **Replace all** in Learn Rules keeps your corrections.

## Placement (how tags are positioned)
- Rules (v3) store, per facing direction (0/90/180/270°), where the **tag
  box** sits relative to the device: distance of its near edge from the wall
  and its centre along the wall (medians, side voted). This is measured in the
  device's own frame, so it works for any wall direction.
- **Layout pass** (`LAYOUT_ENABLED`): each new tag goes to its learned spot,
  or the nearest free spot that slides along the wall or further into the
  room (never toward the wall). Free means: at least `_TAG_GAP_MM` (10 mm)
  from any other tag, and covering a drawn device symbol by no more than
  `_SYMBOL_TOL_MM` (40 mm) — both calibrated on the A2 plan. Dense clusters
  are placed first. Existing tags in the view are treated as fixed.
- The symbol outline is the union of nested parts (GEWISS stacks), else the
  view's symbolic lines, else a 130 mm square — not the family bounding box,
  which includes the 3D body.
- Tag **type**: chosen by family + type **and whether the element has a
  Comment** (with Comment → the "Comment" tag variant), then same family,
  then category (last resort).
- **Comment value** decides the type when you taught it to: if in the
  reference plan a specific Comment (e.g. "מזגן") consistently got a different
  tag type than the rest of its family, or you changed the tag type of such an
  element and ran **Learn Corrections**, that type is used for every element
  of that family with **that exact Comment** (other comments are unaffected).
- Wall devices: tag goes *into the room* along the facing direction plus a
  voted side offset. Lighting fixtures and ceilings ignore facing (fixed world
  offset; ceiling tags sit on a point inside the ceiling outline).
- Never tagged: nested sub-components (e.g. GEWISS boxes/plates) and
  families that were visible but untagged in the learned plan.
- Tags have no Comments parameter, so created tags are recorded in a
  per-project `vdc_autotags` file that **Clear My Tags** reads.
- Rules files from v2 have no direction data — re-run **Learn Rules** with
  **Replace all**.

## "Elements needing data"
A tag shows `?` on screen when the element is missing the value the tag
displays (e.g. mounting height "H = "). The tool **removes** such empty tags so
the drawing stays clean, and lists those elements in the report under
**Elements needing data**. Fill the missing parameter on those elements, then
re-run **Auto Tag** and they get a real tag. Whole categories with no rule
(e.g. appliances you don't tag) are left untagged by design.

## Tuning (`lib/vdc_tagger.py`, top of file)
- `ELEC_BICS` — which categories are taggable.
- `PLACE_MODE` — `'oriented'` (default), `'right'`, or `'learned'`.
- `_CLEAR_GAP_MULT` — how far past the symbol the tag sits.
- `LEADER_MODE` — `'learned'` (default) / `'never'` / `'smart'` / `'always'`.
- `TRANSFER_TOL` — Copy Tags match tolerance in feet (default 1.0 ≈ 30 cm).
- `LAYOUT_ENABLED` — run the layout pass (default True).
- `_SYMBOL_TOL_MM` / `_TAG_GAP_MM` — how far a tag may cover a symbol / the
  minimum gap between tags (at 1:25; scaled with the view scale).
- `ALLOW_CATEGORY_FALLBACK` — tag by category even for unseen families (default True).
- `SKIP_EMPTY_TAGS` — drop tags that render blank/"?" (default True).

## Notes
- Rules are stored **per project** (pyRevit document data file). Copy that JSON
  to reuse across projects — tags resolve by family+type **name**.
- Requires **Revit 2022+** (new `IndependentTag.Create` signature). Tested live
  on Revit 2025.
- The `mcp-servers-for-revit` MCP connection is **not** needed to use this tool —
  run everything from the ribbon.
