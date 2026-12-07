# -*- coding: utf-8 -*-
__title__ = "Keyplan"
__author__ = "VDC"
__doc__ = ("Any project: builds a KEYPLAN annotation family from a JSON outline "
           "(keyplans folder). One Yes/No parameter per apartment toggles its red "
           "highlight over a grey floor outline. Saves the .rfa and loads it into the "
           "open project. Does not touch existing elements.")

# What it does (plain words):
#   1. You pick a building definition (JSON) - e.g. keyplans\Einstein.json.
#   2. A new Generic Annotation family is created in memory from the metric template.
#   3. Every apartment gets a grey region (always shown) and a red region on top whose
#      visibility is driven by a Yes/No instance parameter named after the apartment.
#   4. You choose where to save the .rfa; it is then loaded into the open project.
#   The open project is modified only by loading the new family.

import io
import os
import json

from System import Byte
from Autodesk.Revit.DB import *
from pyrevit import forms, script

app = __revit__.Application
doc = __revit__.ActiveUIDocument.Document
output = script.get_output()

MM = 1.0 / 304.8                      # Revit works in feet; 1 mm on paper = this many feet
HERE = os.path.dirname(__file__)
KEYPLAN_DIR = os.path.join(HERE, "keyplans")


# ------------------------------------------------------------------ helpers
def find_template():
    """Locate 'Metric Generic Annotation.rft' (falls back to the imperial one, then a picker)."""
    roots = []
    try:
        if app.FamilyTemplatePath:
            roots.append(app.FamilyTemplatePath)
            roots.append(os.path.dirname(app.FamilyTemplatePath))
    except Exception:
        pass
    roots.append(r"C:\ProgramData\Autodesk\RVT {}\Family Templates".format(app.VersionNumber))
    for wanted in (u"Metric Generic Annotation.rft", u"Generic Annotation.rft"):
        for root in roots:
            if not root or not os.path.isdir(root):
                continue
            for folder, _dirs, files in os.walk(root):
                if wanted in files:
                    return os.path.join(folder, wanted)
    return forms.pick_file(file_ext="rft", title="Pick the Generic Annotation family template")


def rgb(values):
    return Color(Byte(int(values[0])), Byte(int(values[1])), Byte(int(values[2])))


def solid_fill_id(fdoc):
    for fp in FilteredElementCollector(fdoc).OfClass(FillPatternElement):
        try:
            if fp.GetFillPattern().IsSolidFill:
                return fp.Id
        except Exception:
            pass
    # none in the template - create one
    pat = FillPattern("Solid fill", FillPatternTarget.Drafting, FillPatternHostOrientation.ToView)
    return FillPatternElement.Create(fdoc, pat).Id


def base_region_type(fdoc):
    """Any FilledRegionType to duplicate. If the template has none, copy one from the project."""
    t = FilteredElementCollector(fdoc).OfClass(FilledRegionType).FirstElement()
    if t is not None:
        return t
    src = FilteredElementCollector(doc).OfClass(FilledRegionType).FirstElement()
    if src is None:
        raise Exception("No filled region type found in the template or the project.")
    from System.Collections.Generic import List
    ids = List[ElementId]([src.Id])
    new_ids = ElementTransformUtils.CopyElements(doc, ids, fdoc, Transform.Identity, CopyPasteOptions())
    return fdoc.GetElement(list(new_ids)[0])


def make_region_type(fdoc, base, name, color, fill_id):
    t = base.Duplicate(name)
    t.ForegroundPatternId = fill_id
    t.ForegroundPatternColor = color
    try:
        t.BackgroundPatternId = ElementId.InvalidElementId
    except Exception:
        pass
    try:
        t.IsMasking = False
    except Exception:
        pass
    return t


def make_text_type(fdoc, size_mm):
    base = FilteredElementCollector(fdoc).OfClass(TextNoteType).FirstElement()
    if base is None:
        return None
    t = base.Duplicate("Keyplan {} mm".format(size_mm))
    for bip, val in ((BuiltInParameter.TEXT_SIZE, size_mm * MM),
                     (BuiltInParameter.TEXT_STYLE_BOLD, 1),
                     (BuiltInParameter.TEXT_BACKGROUND, 1)):      # 1 = transparent
        try:
            t.get_Parameter(bip).Set(val)
        except Exception:
            pass
    return t


def family_view(fdoc):
    """The single drawing view of an annotation family."""
    skip = (ViewType.ProjectBrowser, ViewType.SystemBrowser, ViewType.Undefined,
            ViewType.Internal, ViewType.Schedule)
    for v in FilteredElementCollector(fdoc).OfClass(View):
        if not v.IsTemplate and v.ViewType not in skip:
            return v
    raise Exception("No drawing view found in the family template.")


def make_loop(points):
    """Closed boundary as the IList<CurveLoop> FilledRegion.Create expects."""
    from System.Collections.Generic import List
    loop = CurveLoop()
    n = len(points)
    for i in range(n):
        a = points[i]
        b = points[(i + 1) % n]
        if a.DistanceTo(b) > 1e-6:
            loop.Append(Line.CreateBound(a, b))
    return List[CurveLoop]([loop])


# ------------------------------------------------------------------ 1. read the definition
json_path = forms.pick_file(file_ext="json", init_dir=KEYPLAN_DIR, title="Pick the building keyplan definition")
if not json_path:
    script.exit()

with io.open(json_path, "r", encoding="utf-8") as f:
    spec = json.load(f)

units = spec.get("units") or []
if not units:
    forms.alert("The JSON has no 'units'.", exitscript=True)

scale = float(spec.get("mm_per_unit", 0.125)) * MM
y_down = bool(spec.get("y_down", True))

# centre the drawing on the family origin
all_pts = [p for u in units for p in u["poly"]]
min_x = min(p[0] for p in all_pts)
max_x = max(p[0] for p in all_pts)
min_y = min(p[1] for p in all_pts)
max_y = max(p[1] for p in all_pts)
cx = (min_x + max_x) / 2.0
cy = (min_y + max_y) / 2.0


def to_xyz(p):
    x = (p[0] - cx) * scale
    y = (p[1] - cy) * scale
    if y_down:
        y = -y
    return XYZ(x, y, 0)


# ------------------------------------------------------------------ 2. build the family
template = find_template()
if not template:
    script.exit()

fdoc = app.NewFamilyDocument(template)
made = []
t = Transaction(fdoc, "Build keyplan")
try:
    t.Start()

    view = family_view(fdoc)

    # remove the template's instruction notes, if any
    for tn in list(FilteredElementCollector(fdoc).OfClass(TextNote).ToElementIds()):
        try:
            fdoc.Delete(tn)
        except Exception:
            pass

    fill_id = solid_fill_id(fdoc)
    base_t = base_region_type(fdoc)
    grey_t = make_region_type(fdoc, base_t, "Keyplan Base", rgb(spec.get("base_rgb", [217, 217, 217])), fill_id)
    red_t = make_region_type(fdoc, base_t, "Keyplan Highlight", rgb(spec.get("highlight_rgb", [255, 0, 0])), fill_id)
    text_t = make_text_type(fdoc, float(spec.get("text_size_mm", 2.5)))

    fm = fdoc.FamilyManager
    if fm.CurrentType is None:
        fm.NewType("Default")

    # grey layer first (drawn underneath), red layer second
    loops = {}
    for u in units:
        pts = [to_xyz(p) for p in u["poly"]]
        loops[u["name"]] = pts
        FilledRegion.Create(fdoc, grey_t.Id, view.Id, make_loop(pts))

    for u in units:
        name = u["name"]
        region = FilledRegion.Create(fdoc, red_t.Id, view.Id, make_loop(loops[name]))
        # one Yes/No instance parameter per apartment -> drives the red region's visibility
        fp = fm.AddParameter(name, GroupTypeId.Graphics, SpecTypeId.Boolean.YesNo, True)
        fm.Set(fp, 0)
        fm.AssociateElementParameterToFamilyParameter(region.get_Parameter(BuiltInParameter.IS_VISIBLE_PARAM), fp)
        made.append(name)

    # extra outlines (core, corridors) as plain lines
    for outline in spec.get("outlines") or []:
        pts = [to_xyz(p) for p in outline]
        for i in range(len(pts)):
            a = pts[i]
            b = pts[(i + 1) % len(pts)]
            if a.DistanceTo(b) > 1e-6:
                fdoc.FamilyCreate.NewDetailCurve(view, Line.CreateBound(a, b))

    # apartment labels, always visible
    if text_t is not None:
        opts = TextNoteOptions(text_t.Id)
        opts.HorizontalAlignment = HorizontalTextAlignment.Center
        try:
            opts.VerticalAlignment = VerticalTextAlignment.Middle
        except Exception:
            pass
        for u in units:
            lab = u.get("label")
            if lab is None:
                xs = [p[0] for p in u["poly"]]
                ys = [p[1] for p in u["poly"]]
                lab = [(min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0]
            TextNote.Create(fdoc, view.Id, to_xyz(lab), u["name"], opts)

    t.Commit()
except Exception as ex:
    if t.HasStarted() and not t.HasEnded():
        t.RollBack()
    fdoc.Close(False)
    forms.alert("Building the keyplan failed:\n{}".format(ex), exitscript=True)

# ------------------------------------------------------------------ 3. save and load
fam_name = spec.get("family_name") or os.path.splitext(os.path.basename(json_path))[0]
save_path = forms.save_file(file_ext="rfa", default_name=fam_name, title="Save keyplan family")
if not save_path:
    fdoc.Close(False)
    script.exit()

sao = SaveAsOptions()
sao.OverwriteExistingFile = True
fdoc.SaveAs(save_path, sao)
fdoc.Close(False)

loaded = False
if not doc.IsFamilyDocument:
    lt = Transaction(doc, "Load keyplan family")
    lt.Start()
    try:
        loaded = doc.LoadFamily(save_path)
        lt.Commit()
    except Exception as ex:
        lt.RollBack()
        output.print_md("**Load failed:** {}".format(ex))

# ------------------------------------------------------------------ 4. report
output.print_md("## Keyplan built")
output.print_md("- Family saved: `{}`".format(save_path))
output.print_md("- Apartments (Yes/No parameters): **{}**".format(", ".join(made)))
if doc.IsFamilyDocument:
    output.print_md("- Open document is a family, so nothing was loaded.")
elif loaded:
    output.print_md("- Loaded into **{}**. Place it from Annotate > Symbol.".format(doc.Title))
else:
    output.print_md("- Not loaded (a family with this name is probably already in the project). "
                    "Use Insert > Load Family and choose *Overwrite* to update it.")
