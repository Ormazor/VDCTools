# -*- coding: utf-8 -*-
__title__ = "View Audit"
__author__ = "VDC"
__doc__ = "Read-only: dumps all views, dependents, scope boxes and levels to a JSON file."

import json
import io
import os

from Autodesk.Revit.DB import *
from pyrevit import forms, script

doc = __revit__.ActiveUIDocument.Document

def _safe(name):
    bad = '\\/:*?"<>|'
    return "".join(("_" if c in bad else c) for c in name)

# Ask the user where to save the JSON (works on any machine - no hardcoded path)
OUT_PATH = forms.save_file(file_ext="json",
                           default_name="view_audit_{}.json".format(_safe(doc.Title)),
                           title="Save View Audit JSON")
if not OUT_PATH:
    script.exit()

output = script.get_output()


def pval(el, bip):
    """Safe built-in parameter read as string."""
    try:
        p = el.get_Parameter(bip)
        if p and p.HasValue:
            if p.StorageType == StorageType.String:
                return p.AsString()
            return p.AsValueString()
    except:
        pass
    return None


def pval_by_name(el, name):
    try:
        p = el.LookupParameter(name)
        if p and p.HasValue:
            if p.StorageType == StorageType.String:
                return p.AsString()
            return p.AsValueString()
    except:
        pass
    return None


def eid(x):
    # Revit 2024+ has .Value; .IntegerValue was removed in Revit 2026
    try:
        return int(x.Value)
    except:
        try:
            return getattr(x, "IntegerValue")
        except:
            return None


# ---------------- levels ----------------
levels = []
for lv in FilteredElementCollector(doc).OfClass(Level).ToElements():
    levels.append({
        "id": eid(lv.Id),
        "name": lv.Name,
        "elevation_m": round(UnitUtils.ConvertFromInternalUnits(lv.Elevation, UnitTypeId.Meters), 4),
    })
levels.sort(key=lambda x: x["elevation_m"])

# ---------------- scope boxes ----------------
scope_boxes = []
for sb in FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_VolumeOfInterest)\
        .WhereElementIsNotElementType().ToElements():
    scope_boxes.append({"id": eid(sb.Id), "name": sb.Name})
scope_boxes.sort(key=lambda x: x["name"])

# ---------------- view templates ----------------
view_templates = []

# ---------------- views ----------------
views = []
all_views = FilteredElementCollector(doc).OfClass(View).ToElements()

# map: view id -> sheet number
sheet_of_view = {}
for vp in FilteredElementCollector(doc).OfClass(Viewport).ToElements():
    try:
        sh = doc.GetElement(vp.SheetId)
        sheet_of_view[eid(vp.ViewId)] = {
            "sheet_number": sh.SheetNumber,
            "sheet_name": sh.Name,
            "detail_number": pval(vp, BuiltInParameter.VIEWPORT_DETAIL_NUMBER),
        }
    except:
        pass

for v in all_views:
    try:
        if v.IsTemplate:
            view_templates.append({
                "id": eid(v.Id),
                "name": v.Name,
                "view_type": str(v.ViewType),
            })
            continue

        primary_id = None
        try:
            pid = v.GetPrimaryViewId()
            if pid is not None and eid(pid) != -1:
                primary_id = eid(pid)
        except:
            pass

        level_name = None
        try:
            if v.GenLevel is not None:
                level_name = v.GenLevel.Name
        except:
            pass

        scope_box = None
        try:
            sp = v.get_Parameter(BuiltInParameter.VIEWER_VOLUME_OF_INTEREST_CROP)
            if sp and sp.HasValue:
                sb_el = doc.GetElement(sp.AsElementId())
                if sb_el is not None:
                    scope_box = sb_el.Name
        except:
            pass

        vt_name = None
        try:
            if eid(v.ViewTemplateId) != -1:
                vt_el = doc.GetElement(v.ViewTemplateId)
                if vt_el is not None:
                    vt_name = vt_el.Name
        except:
            pass

        n_deps = 0
        try:
            n_deps = len(list(v.GetDependentViewIds()))
        except:
            pass

        rec = {
            "id": eid(v.Id),
            "name": v.Name,
            "view_type": str(v.ViewType),
            "level": level_name,
            "scope_box": scope_box,
            "view_template": vt_name,
            "primary_view_id": primary_id,
            "is_dependent": primary_id is not None,
            "dependent_count": n_deps,
            "discipline": pval(v, BuiltInParameter.VIEW_DISCIPLINE),
            "sub_discipline": pval_by_name(v, "Sub-Discipline"),
            "title_on_sheet": pval(v, BuiltInParameter.VIEW_DESCRIPTION),
            "detail_level": str(v.DetailLevel) if hasattr(v, "DetailLevel") else None,
            "scale": v.Scale if hasattr(v, "Scale") else None,
            "crop_active": v.CropBoxActive if hasattr(v, "CropBoxActive") else None,
            "sheet": sheet_of_view.get(eid(v.Id)),
        }
        views.append(rec)
    except:
        pass

views.sort(key=lambda x: (x["level"] or "~", x["name"]))
view_templates.sort(key=lambda x: x["name"])

# ---------------- title block types ----------------
titleblock_types = []
for tb in FilteredElementCollector(doc)\
        .OfCategory(BuiltInCategory.OST_TitleBlocks)\
        .WhereElementIsElementType().ToElements():
    try:
        titleblock_types.append({
            "id": eid(tb.Id),
            "family": tb.FamilyName,
            "type": Element.Name.GetValue(tb),
        })
    except:
        pass

# ---------------- sheets ----------------
sheets = []
for sh in FilteredElementCollector(doc).OfClass(ViewSheet).ToElements():
    try:
        placed = []
        for vpid in sh.GetAllViewports():
            vp = doc.GetElement(vpid)
            if vp is None:
                continue
            pv = doc.GetElement(vp.ViewId)
            rec = {
                "view_id": eid(vp.ViewId),
                "view_name": pv.Name if pv is not None else None,
                "view_type": str(pv.ViewType) if pv is not None else None,
                "detail_number": pval(vp, BuiltInParameter.VIEWPORT_DETAIL_NUMBER),
                "viewport_type": Element.Name.GetValue(doc.GetElement(vp.GetTypeId())),
                "center_ft": [round(vp.GetBoxCenter().X, 4),
                              round(vp.GetBoxCenter().Y, 4)],
            }
            try:
                ol = vp.GetBoxOutline()
                rec["box_min"] = [round(ol.MinimumPoint.X, 4), round(ol.MinimumPoint.Y, 4)]
                rec["box_max"] = [round(ol.MaximumPoint.X, 4), round(ol.MaximumPoint.Y, 4)]
            except:
                pass
            try:
                lo = vp.GetLabelOutline()
                rec["label_min"] = [round(lo.MinimumPoint.X, 4), round(lo.MinimumPoint.Y, 4)]
                rec["label_max"] = [round(lo.MaximumPoint.X, 4), round(lo.MaximumPoint.Y, 4)]
            except:
                pass
            placed.append(rec)

        tb_type = None
        tbs = FilteredElementCollector(doc, sh.Id)\
            .OfCategory(BuiltInCategory.OST_TitleBlocks)\
            .WhereElementIsNotElementType().ToElements()
        for tb in tbs:
            tb_type = {
                "id": eid(tb.GetTypeId()),
                "name": Element.Name.GetValue(doc.GetElement(tb.GetTypeId())),
            }
            try:
                bb = tb.get_BoundingBox(sh)
                if bb is not None:
                    tb_type["box_min"] = [round(bb.Min.X, 4), round(bb.Min.Y, 4)]
                    tb_type["box_max"] = [round(bb.Max.X, 4), round(bb.Max.Y, 4)]
            except:
                pass
            break

        # every instance parameter that carries a value
        sparams = {}
        for prm in sh.Parameters:
            try:
                if not prm.HasValue:
                    continue
                pname = prm.Definition.Name
                if prm.StorageType == StorageType.String:
                    val = prm.AsString()
                elif prm.StorageType == StorageType.ElementId:
                    tgt = doc.GetElement(prm.AsElementId())
                    val = tgt.Name if tgt is not None else None
                else:
                    val = prm.AsValueString()
                if val not in (None, ""):
                    sparams[pname] = {"value": val, "read_only": prm.IsReadOnly}
            except:
                pass

        sheets.append({
            "id": eid(sh.Id),
            "number": sh.SheetNumber,
            "name": sh.Name,
            "is_placeholder": sh.IsPlaceholder,
            "title_block": tb_type,
            "placed_views": placed,
            "parameters": sparams,
        })
    except:
        pass
sheets.sort(key=lambda x: x["number"])

data = {
    "document_title": doc.Title,
    "title_block_types": titleblock_types,
    "sheets": sheets,
    "document_path": doc.PathName,
    "counts": {
        "levels": len(levels),
        "scope_boxes": len(scope_boxes),
        "views": len(views),
        "view_templates": len(view_templates),
        "sheets": len(sheets),
        "title_block_types": len(titleblock_types),
    },
    "levels": levels,
    "scope_boxes": scope_boxes,
    "view_templates": view_templates,
    "views": views,
}

folder = os.path.dirname(OUT_PATH)
if not os.path.isdir(folder):
    os.makedirs(folder)

with io.open(OUT_PATH, "w", encoding="utf-8") as f:
    f.write(json.dumps(data, ensure_ascii=False, indent=1).decode("utf-8")
            if isinstance(json.dumps(data, ensure_ascii=False, indent=1), bytes)
            else json.dumps(data, ensure_ascii=False, indent=1))

output.print_md("### View Audit — done")
output.print_md("**Document:** {}".format(doc.Title))
output.print_md("- Levels: {}".format(len(levels)))
output.print_md("- Scope boxes: {}".format(len(scope_boxes)))
output.print_md("- Views: {}".format(len(views)))
output.print_md("- View templates: {}".format(len(view_templates)))
output.print_md("Saved to: `{}`".format(OUT_PATH))
