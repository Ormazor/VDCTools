# -*- coding: utf-8 -*-
__title__ = "Link\nInspector"
__doc__ = "סורק את כל האלמנטים בלינק היועץ ומציג דוח מפורט עם מיקום, קטגוריה, פרמטרים ו-BBox"

from pyrevit import forms, revit, DB, script
import math

import vdc_params   # duplicate-name-safe parameter lookup (prefers Shared)

doc = revit.doc
output = script.get_output()

def eid_int(eid):
    try:
        return int(eid.Value)
    except AttributeError:
        return int(eid.IntegerValue)

# --- בחר לינק ---
all_links = list(DB.FilteredElementCollector(doc).OfClass(DB.RevitLinkInstance).ToElements())
if not all_links:
    forms.alert(u"לא נמצאו לינקים בפרויקט.", exitscript=True)

link_dict = {}
for l in all_links:
    n = DB.Element.Name.__get__(l)
    if n in link_dict:
        n = u"{} [{}]".format(n, eid_int(l.Id))
    link_dict[n] = l

chosen = forms.SelectFromList.show(
    sorted(link_dict.keys()),
    title=u"Link Inspector — בחר לינק",
    button_name=u"סרוק",
    multiselect=False)
if not chosen:
    script.exit()

link_inst = link_dict[chosen]
link_doc  = link_inst.GetLinkDocument()
if not link_doc:
    forms.alert(u"הלינק אינו טעון.", exitscript=True)

transform = link_inst.GetTotalTransform()

# --- בחר scope box (אופציונלי) ---
sbs = {DB.Element.Name.__get__(s): s for s in
       DB.FilteredElementCollector(doc).OfCategory(DB.BuiltInCategory.OST_VolumeOfInterest)}
sb_names = [u"-- כל הלינק (ללא סינון) --"] + sorted(sbs.keys())
chosen_sb = forms.SelectFromList.show(
    sb_names,
    title=u"Link Inspector — סנן לפי Scope Box (אופציונלי)",
    button_name=u"המשך",
    multiselect=False)
if chosen_sb is None:
    script.exit()

scope_box = sbs.get(chosen_sb)
sb_bbox   = scope_box.get_BoundingBox(None) if scope_box else None
tol = 0.5  # ft — tolerance rakhav le-diagnostics

def in_sb(pt):
    if not sb_bbox or not pt:
        return True  # no filter
    return ((sb_bbox.Min.X - tol) <= pt.X <= (sb_bbox.Max.X + tol) and
            (sb_bbox.Min.Y - tol) <= pt.Y <= (sb_bbox.Max.Y + tol) and
            (sb_bbox.Min.Z - tol) <= pt.Z <= (sb_bbox.Max.Z + tol))

# --- סרוק ---
output.print_md(u"# Link Inspector — {}".format(chosen))
if sb_bbox:
    output.print_md(u"**Scope Box:** {} | X:{:.2f}–{:.2f} Y:{:.2f}–{:.2f} Z:{:.2f}–{:.2f} (ft)".format(
        chosen_sb,
        sb_bbox.Min.X, sb_bbox.Max.X,
        sb_bbox.Min.Y, sb_bbox.Max.Y,
        sb_bbox.Min.Z, sb_bbox.Max.Z))

HEIGHT_PARAMS = ["ASRV-H-LI", "ASRV-H", "Elevation from Level", "Offset"]
REPORT_PARAMS = HEIGHT_PARAMS + ["Schedule Level", "Level", "Panel", "Circuit Number",
                                  "Comments", "Mark", "Type Comments"]

all_els = list(DB.FilteredElementCollector(link_doc).WhereElementIsNotElementType().ToElements())
output.print_md(u"סה\"כ אלמנטים בלינק: **{}**".format(len(all_els)))

rows = []
no_loc  = 0
outside = 0
inside  = 0

for el in all_els:
    cat = el.Category
    cat_name = cat.Name if cat else u"(ללא קטגוריה)"

    # מיקום
    loc_pt = vis_pt = None
    try:
        if hasattr(el.Location, "Point") and el.Location.Point:
            loc_pt = transform.OfPoint(el.Location.Point)
        elif hasattr(el.Location, "Curve") and el.Location.Curve:
            loc_pt = transform.OfPoint(el.Location.Curve.Evaluate(0.5, True))
    except Exception:
        pass

    bbox = None
    try:
        raw = el.get_BoundingBox(None)
        if raw:
            mn = transform.OfPoint(raw.Min)
            mx = transform.OfPoint(raw.Max)
            vis_pt = DB.XYZ((mn.X+mx.X)/2, (mn.Y+mx.Y)/2, (mn.Z+mx.Z)/2)
            bbox = (raw.Min, raw.Max)
    except Exception:
        pass

    best_pt = loc_pt if loc_pt else vis_pt

    if not best_pt:
        no_loc += 1

    # סינון לפי scope box
    if sb_bbox and best_pt and not in_sb(best_pt):
        outside += 1
        continue

    inside += 1

    # type name
    el_type = None
    try:
        el_type = link_doc.GetElement(el.GetTypeId())
    except Exception:
        pass
    type_name = DB.Element.Name.__get__(el_type) if el_type else u"N/A"
    family_name = el_type.Family.Name if (el_type and hasattr(el_type, 'Family') and el_type.Family) else u"N/A"

    # Mirrored?
    mirrored = u""
    try:
        if hasattr(el, 'Mirrored') and el.Mirrored:
            mirrored = u"✓"
    except Exception:
        pass

    # פרמטרים
    param_vals = {}
    for pn in REPORT_PARAMS:
        # GetParameters-based: when a name is duplicated (e.g. two
        # "Circuit Number" fields), prefer the Shared one with a value
        p = vdc_params.pick_param(el, [pn], prefer_shared=True)
        if p and p.HasValue:
            try:
                if p.StorageType == DB.StorageType.Double:
                    param_vals[pn] = u"{:.3f}".format(p.AsDouble())
                elif p.StorageType == DB.StorageType.Integer:
                    param_vals[pn] = str(p.AsInteger())
                else:
                    param_vals[pn] = p.AsValueString() or p.AsString() or u""
            except Exception:
                param_vals[pn] = u"?"

    loc_str = u"({:.3f}, {:.3f}, {:.3f})".format(loc_pt.X, loc_pt.Y, loc_pt.Z) if loc_pt else u"—"
    vis_str = u"({:.3f}, {:.3f}, {:.3f})".format(vis_pt.X, vis_pt.Y, vis_pt.Z) if vis_pt else u"—"
    bbox_str = u"[{:.3f},{:.3f},{:.3f}]→[{:.3f},{:.3f},{:.3f}]".format(
        bbox[0].X, bbox[0].Y, bbox[0].Z,
        bbox[1].X, bbox[1].Y, bbox[1].Z) if bbox else u"—"

    rows.append({
        'id': eid_int(el.Id),
        'cat': cat_name,
        'family': family_name,
        'type': type_name,
        'loc': loc_str,
        'vis': vis_str,
        'bbox_raw': bbox_str,
        'mirrored': mirrored,
        'params': param_vals,
    })

output.print_md(u"\n**בתוך הסקופ:** {} | **מחוץ:** {} | **ללא נקודה:** {}".format(
    inside, outside, no_loc))

# --- הדפס טבלה ---
output.print_md(u"\n---\n## פירוט אלמנטים בתוך האזור\n")

# group by category
from collections import defaultdict
by_cat = defaultdict(list)
for r in rows:
    by_cat[r['cat']].append(r)

for cat_name in sorted(by_cat.keys()):
    cat_rows = by_cat[cat_name]
    output.print_md(u"### {} ({} מופעים)".format(cat_name, len(cat_rows)))

    table_data = []
    headers = [u"ID", u"Family", u"Type", u"LocationPoint (host)", u"BBox-center (host)",
               u"BBox-Raw (link)", u"Mirror",
               u"Sched.Level", u"Height-Param", u"H-val(ft)"]

    for r in cat_rows:
        h_param = u""
        h_val   = u""
        for hp in HEIGHT_PARAMS:
            if hp in r['params']:
                h_param = hp
                h_val   = r['params'][hp]
                break
        lvl = r['params'].get("Schedule Level") or r['params'].get("Level") or u""
        table_data.append([
            str(r['id']),
            r['family'],
            r['type'],
            r['loc'],
            r['vis'],
            r['bbox_raw'],
            r['mirrored'],
            lvl,
            h_param,
            h_val,
        ])

    output.print_table(table_data, columns=headers)
    output.print_md(u"")

output.print_md(u"\n---\n**סיום סריקה.**")
