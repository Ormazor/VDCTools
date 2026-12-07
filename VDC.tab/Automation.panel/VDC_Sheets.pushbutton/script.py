# -*- coding: utf-8 -*-
__title__ = "VDC Sheets"
__author__ = "VDC"
__doc__ = ("Any project: one sheet per apartment type per trade. Derives numbering, naming "
           "and classification from the model's own reference sheets, picks the smallest "
           "title block the view fits on, centres the plan and parks the legends.")

from Autodesk.Revit.DB import *
from pyrevit import forms, script

doc = __revit__.ActiveUIDocument.Document
output = script.get_output()


def _iv(eid):
    """ElementId -> int on every Revit version.
    Revit 2024+ has .Value; .IntegerValue was removed in Revit 2026."""
    try:
        return eid.Value
    except AttributeError:
        return getattr(eid, "IntegerValue")

# ------------------------------------------------------------------
PRODUCTION_WORD = u"ייצור"
SEPARATOR = u" - "
LEGEND_PREFIX = u"מקרא"          # only views whose name starts with this get copied

# drawing area, in feet. defaults measured on the SHOB title blocks.
STRIP_W = 0.3609        # right-hand strip reserved for legends  (110 mm)
HEADER_H = 0.2155       # header band at the top                 (65 mm)
MARGIN = 0.0164         # breathing room                         (5 mm)
LEGEND_GAP = 0.0328     # between stacked legends                (10 mm)

GROUP_PARAM = u"Sheet Group2"           # used to match a floor sheet to its reference
COPY_FROM_REFERENCE = [u"Sheet Group1", u"Sheet Group2", u"Sheet Apartment"]
COPY_FROM_FLOOR = [u"Sheet Building", u"Sheet Status"]
PARAM_TYPE = u"Sheet Apartment Type"
PARAM_LEVEL = u"Sheet Level"
# ------------------------------------------------------------------

RTL = u"‎‏‪‫‬"


def norm(s):
    if s is None:
        return u""
    out = s
    for ch in RTL:
        out = out.replace(ch, u"")
    return out.strip()


def is_dependent(v):
    try:
        pid = v.GetPrimaryViewId()
        return pid is not None and pid != ElementId.InvalidElementId
    except:
        return False


def scope_box_elem(v):
    try:
        p = v.get_Parameter(BuiltInParameter.VIEWER_VOLUME_OF_INTEREST_CROP)
        if p and p.HasValue:
            return doc.GetElement(p.AsElementId())
    except:
        pass
    return None


def get_str(el, name):
    if el is None:
        return None
    try:
        p = el.LookupParameter(name)
        if p is not None and p.HasValue and p.StorageType == StorageType.String:
            v = p.AsString()
            if v not in (None, u""):
                return v
    except:
        pass
    return None


def set_str(el, name, value):
    if value is None:
        return None
    try:
        p = el.LookupParameter(name)
        if p is None:
            return u"אין פרמטר '{}'".format(name)
        if p.IsReadOnly:
            return u"'{}' לקריאה בלבד".format(name)
        p.Set(value)
        return None
    except Exception as ex:
        return u"'{}': {}".format(name, ex)


def type_code(sb_name):
    parts = sb_name.strip().split()
    return parts[-1] if len(parts) > 1 else sb_name.strip()


def tb_instance(sheet):
    for tb in FilteredElementCollector(doc, sheet.Id)\
            .OfCategory(BuiltInCategory.OST_TitleBlocks)\
            .WhereElementIsNotElementType().ToElements():
        return tb
    return None


def tb_frame(sheet):
    tb = tb_instance(sheet)
    if tb is None:
        return None
    bb = tb.get_BoundingBox(sheet)
    if bb is None:
        return None
    return (bb.Min, bb.Max)


def area_of(frame):
    mn, mx = frame
    return (mn.X + MARGIN, mn.Y + MARGIN, mx.X - STRIP_W - MARGIN, mx.Y - HEADER_H)


def vp_size(vp):
    o = vp.GetBoxOutline()
    return (o.MaximumPoint.X - o.MinimumPoint.X, o.MaximumPoint.Y - o.MinimumPoint.Y)


# ---- gather ----
all_views = list(FilteredElementCollector(doc).OfClass(View).ToElements())
all_sheets = list(FilteredElementCollector(doc).OfClass(ViewSheet).ToElements())

sheet_by_number = {}
for s in all_sheets:
    try:
        sheet_by_number[s.SheetNumber] = s
    except:
        pass

plans = [v for v in all_views
         if (not v.IsTemplate) and isinstance(v, ViewPlan) and v.GenLevel is not None]

view_to_sheet = {}
for s in all_sheets:
    try:
        for vpid in s.GetAllViewports():
            vp = doc.GetElement(vpid)
            if vp is not None:
                view_to_sheet[_iv(vp.ViewId)] = s
    except:
        pass

primaries = [v for v in plans if (not is_dependent(v)) and PRODUCTION_WORD in v.Name]
if not primaries:
    forms.alert(u"לא נמצאו מבטי ייצור.", exitscript=True)

# ---- 1. levels ----
lvl_label = {}
for v in primaries:
    l = v.GenLevel
    lvl_label.setdefault(l.Name, l)

picked = forms.SelectFromList.show(
    sorted(lvl_label.keys()),
    title=u"בחר רמות — {}".format(doc.Title),
    button_name=u"המשך", multiselect=True)
if not picked:
    script.exit()
sel_levels = set([_iv(lvl_label[p].Id) for p in picked])

targets = [v for v in primaries if _iv(v.GenLevel.Id) in sel_levels]

# ---- 2. reference sheets: <prefix>-<trade>-<code> ----
ref_candidates = {}
for s in all_sheets:
    try:
        parts = s.SheetNumber.split(u"-")
        if len(parts) >= 3:
            ref_candidates.setdefault(parts[-1], []).append(s)
    except:
        pass

if not ref_candidates:
    forms.alert(u"לא נמצאו גליונות בתבנית <קידומת>-<מלאכה>-<קוד>.", exitscript=True)

code_label = {}
for code, lst in ref_candidates.items():
    code_label[u"{}   —   {} גליונות".format(code, len(lst))] = code

pick = forms.SelectFromList.show(
    sorted(code_label.keys()),
    title=u"איזו סדרת גליונות משמשת כתבנית לטיפוס?",
    button_name=u"המשך", multiselect=False)
if not pick:
    script.exit()
REF_CODE = code_label[pick]

ref_by_group = {}
for s in ref_candidates[REF_CODE]:
    key = norm(get_str(s, GROUP_PARAM))
    if key:
        ref_by_group[key] = s

# ---- 2b. manual fallback: map production views that are NOT on a floor sheet ----
# In some models (e.g. Einstein) production views are free-floating, not on sheets.
# Ask the user once per trade to pick the matching reference sheet.
unmatched_pvs = [v for v in targets if view_to_sheet.get(_iv(v.Id)) is None]
manual_ref = {}   # _iv(view.Id) -> reference ViewSheet

if unmatched_pvs:
    _ref_label_list = sorted([
        u"{}  —  {}".format(s.SheetNumber, s.Name)
        for s in ref_candidates[REF_CODE]])
    _ref_label_map = {
        u"{}  —  {}".format(s.SheetNumber, s.Name): s
        for s in ref_candidates[REF_CODE]}

    for pv in sorted(unmatched_pvs, key=lambda x: x.Name):
        pick = forms.SelectFromList.show(
            _ref_label_list,
            title=u"'{}'\nאינה על גליון — בחר גליון ייחוס למלאכה זו:".format(pv.Name),
            button_name=u"המשך", multiselect=False)
        if pick is None:
            script.exit()
        manual_ref[_iv(pv.Id)] = _ref_label_map[pick]

# ---- 3. title blocks allowed ----
tb_syms = {}
for sym in FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_TitleBlocks)\
        .WhereElementIsElementType().ToElements():
    try:
        tb_syms[u"{} :: {}".format(sym.FamilyName, Element.Name.GetValue(sym))] = sym
    except:
        pass

picked = forms.SelectFromList.show(
    sorted(tb_syms.keys()),
    title=u"אילו Title Blocks מותר להשתמש בהם? (ייבחר הקטן שמתאים)",
    button_name=u"המשך", multiselect=True)
if not picked:
    script.exit()
allowed_tb = [tb_syms[p] for p in picked]

# ---- 4. build the task list ----
tasks = []
skipped = []
problems = []

for pv in sorted(targets, key=lambda x: x.Name):
    floor_sheet = view_to_sheet.get(_iv(pv.Id))

    # --- derive ref + prefix/trade ---
    if _iv(pv.Id) in manual_ref:
        # production view not on a floor sheet: use the user-assigned reference
        ref = manual_ref[_iv(pv.Id)]
        rp = ref.SheetNumber.split(u"-")
        prefix, trade = u"-".join(rp[:-2]), rp[-2]
    else:
        group_val = get_str(floor_sheet, GROUP_PARAM) if floor_sheet else None
        ref = ref_by_group.get(norm(group_val)) if group_val else None

        if ref is not None:
            rp = ref.SheetNumber.split(u"-")
            prefix, trade = u"-".join(rp[:-2]), rp[-2]
        elif floor_sheet is not None:
            fp = floor_sheet.SheetNumber.split(u"-")
            if len(fp) < 4:
                problems.append(u"'{}': אין גליון ייחוס, ומספר '{}' לא בתבנית".format(
                    pv.Name, floor_sheet.SheetNumber))
                continue
            prefix, trade = u"-".join(fp[:-2]), fp[-2]
        else:
            problems.append(u"'{}' לא מוצב על גליון — אין ממה לגזור מספור".format(pv.Name))
            continue

    for did in pv.GetDependentViewIds():
        dv = doc.GetElement(did)
        if dv is None:
            continue
        sb = scope_box_elem(dv)
        if sb is None:
            skipped.append(u"{} (אין scope box)".format(dv.Name))
            continue
        code = type_code(sb.Name)
        number = u"{}-{}-{}".format(prefix, trade, code)
        if number in sheet_by_number:
            skipped.append(u"גליון {} כבר קיים".format(number))
            continue

        if ref is not None and ref.Name.strip().endswith(REF_CODE):
            name = ref.Name.strip()[:-len(REF_CODE)] + code
        elif ref is not None:
            name = u"{} {}".format(ref.Name.strip(), code)
        else:
            name = u"{} {}".format(floor_sheet.Name.strip(), code)

        params = {PARAM_TYPE: code, PARAM_LEVEL: pv.GenLevel.Name.strip()}
        for pn in COPY_FROM_FLOOR:
            params[pn] = get_str(floor_sheet, pn)
        for pn in COPY_FROM_REFERENCE:
            params[pn] = get_str(ref, pn)

        legends = []
        if ref is not None:
            for vpid in ref.GetAllViewports():
                vp = doc.GetElement(vpid)
                if vp is None:
                    continue
                lv = doc.GetElement(vp.ViewId)
                if lv is not None and lv.ViewType == ViewType.Legend \
                        and lv.Name.strip().startswith(LEGEND_PREFIX):
                    legends.append(lv)

        tasks.append({"number": number, "name": name, "view": dv,
                      "params": params, "legends": legends})
        sheet_by_number[number] = None

if problems:
    forms.alert(u"\n".join(problems) + u"\n\nלא בוצע דבר.", exitscript=True)
if not tasks:
    forms.alert(u"אין מה ליצור.\n\n" + u"\n".join(skipped[:30]), exitscript=True)

lines = [u"מודל: {}".format(doc.Title),
         u"סדרת ייחוס: {}".format(REF_CODE),
         u"Title Blocks מותרים: {}".format(len(allowed_tb)), u""]
lines.append(u"גליונות שייווצרו ({}):".format(len(tasks)))
for i in tasks:
    leg = u", ".join([l.Name for l in i["legends"]]) or u"ללא מקרא"
    lines.append(u"   {}  |  {}".format(i["number"], i["name"]))
    lines.append(u"        מבט: {}   מקרא: {}".format(i["view"].Name, leg))
if skipped:
    lines.append(u"")
    lines.append(u"מדולגים ({}):".format(len(skipped)))
    for s in skipped[:40]:
        lines.append(u"   - {}".format(s))

if not forms.alert(u"\n".join(lines), title=u"אישור", yes=True, no=True):
    script.exit()

# ==================================================================
created = []
failed = []

t = Transaction(doc, "VDC Sheets - per type")
t.Start()
try:
    # measure every allowed title block once
    tb_area = {}
    scratch = []
    for sym in allowed_tb:
        try:
            s = ViewSheet.Create(doc, sym.Id)
            scratch.append(s)
            fr = tb_frame(s)
            if fr is None:
                continue
            x0, y0, x1, y1 = area_of(fr)
            tb_area[_iv(sym.Id)] = (x1 - x0, y1 - y0, sym)
        except Exception as ex:
            failed.append(u"מדידת title block: {}".format(ex))
    for s in scratch:
        try:
            doc.Delete(s.Id)
        except:
            pass
    if not tb_area:
        raise Exception(u"לא נמדד אף Title Block")

    ladder = sorted(tb_area.values(), key=lambda a: a[0] * a[1])
    smallest = ladder[0][2]

    for item in tasks:
        try:
            sheet = ViewSheet.Create(doc, smallest.Id)
            sheet.SheetNumber = item["number"]
            sheet.Name = item["name"]
            for pn, pv2 in item["params"].items():
                err = set_str(sheet, pn, pv2)
                if err:
                    failed.append(u"{} {}".format(item["number"], err))

            if not Viewport.CanAddViewToSheet(doc, sheet.Id, item["view"].Id):
                # find which sheet already holds this view
                existing_host = view_to_sheet.get(_iv(item["view"].Id))
                if existing_host is not None:
                    failed.append(u"{}: '{}' כבר מוצב על גליון {}".format(
                        item["number"], item["view"].Name,
                        existing_host.SheetNumber))
                else:
                    failed.append(u"{}: לא ניתן להציב '{}'".format(
                        item["number"], item["view"].Name))
                continue
            plan_vp = Viewport.Create(doc, sheet.Id, item["view"].Id, XYZ(0, 0, 0))
            w, h = vp_size(plan_vp)

            chosen = None
            for aw, ah, sym in ladder:
                if w <= aw and h <= ah:
                    chosen = sym
                    break
            if chosen is None:
                chosen = ladder[-1][2]
                failed.append(u"{}: המבט {:.3f}x{:.3f} לא נכנס גם לגדול ביותר".format(
                    item["number"], w, h))

            cur = tb_instance(sheet)
            if cur is None or cur.GetTypeId() != chosen.Id:
                if cur is not None:
                    doc.Delete(cur.Id)
                doc.Create.NewFamilyInstance(XYZ(0, 0, 0), chosen, sheet)

            fr = tb_frame(sheet)
            if fr is None:
                failed.append(u"{}: אין title block".format(item["number"]))
                continue
            x0, y0, x1, y1 = area_of(fr)
            plan_vp.SetBoxCenter(XYZ((x0 + x1) / 2.0, (y0 + y1) / 2.0, 0))

            mn, mx = fr
            cx = mx.X - STRIP_W / 2.0
            cy = mx.Y - HEADER_H
            for lv in item["legends"]:
                if not Viewport.CanAddViewToSheet(doc, sheet.Id, lv.Id):
                    continue
                lvp = Viewport.Create(doc, sheet.Id, lv.Id, XYZ(cx, cy, 0))
                lw, lh = vp_size(lvp)
                lvp.SetBoxCenter(XYZ(cx, cy - lh / 2.0, 0))
                cy = cy - lh - LEGEND_GAP

            created.append((item["number"], item["name"],
                            Element.Name.GetValue(chosen)))
        except Exception as ex:
            failed.append(u"{}: {}".format(item["number"], ex))

    t.Commit()
except Exception as ex:
    t.RollBack()
    forms.alert(u"נכשל, בוצע Rollback מלא:\n{}".format(ex), exitscript=True)

output.print_md("### VDC Sheets — {}".format(doc.Title))
output.print_md("**גליונות שנוצרו:** {}".format(len(created)))
for num, name, tb in created:
    output.print_md("- `{}` — {}  ·  **{}**".format(num, name, tb))
if skipped:
    output.print_md("**דולגו:** {}".format(len(skipped)))
    for s in skipped:
        output.print_md("- {}".format(s))
if failed:
    output.print_md("**שגיאות:** {}".format(len(failed)))
    for f in failed:
        output.print_md("- {}".format(f))
