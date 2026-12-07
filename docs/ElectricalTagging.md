# VDC Electrical Tagger (pyRevit)

Automates electrical annotation tagging by **learning your manual methodology**
from apartments you already tagged, then applying it to new apartments/views.

## Install / load
Part of the VDCTools extension — see the main [README](../README.md) for
installation. A **VDC** tab appears with an **Electrical Tagging** panel and
four buttons.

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

## Placement (how tags are positioned)
- Tag **text is always horizontal / readable** — it never rotates.
- Tag **position follows the element's facing** (offset *along the wall*,
  perpendicular to facing): devices on top/bottom walls get the tag to the
  **side** (left/right); devices on left/right walls get it **above/below**.
- The distance and default side are **learned**; a tag that would overlap flips
  to the other side of its symbol.
- Tag **type is by category** (one tag type per category), matching the VDC
  methodology — so devices whose exact family wasn't in the learned apartment
  still get the right tag.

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
- `LEADER_MODE` — `'never'` (default) / `'smart'` / `'always'`.
- `ALLOW_CATEGORY_FALLBACK` — tag by category even for unseen families (default True).
- `SKIP_EMPTY_TAGS` — drop tags that render blank/"?" (default True).

## Notes
- Rules are stored **per project** (pyRevit document data file). Copy that JSON
  to reuse across projects — tags resolve by family+type **name**.
- Requires **Revit 2022+** (new `IndependentTag.Create` signature). Tested live
  on Revit 2025.
- The `mcp-servers-for-revit` MCP connection is **not** needed to use this tool —
  run everything from the ribbon.
