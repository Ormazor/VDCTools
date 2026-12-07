# -*- coding: utf-8 -*-
__title__ = "VDC Views"
__author__ = "VDC"
__doc__ = ("Any project: pick levels, trades and apartment types. Creates the missing "
           "production views and a dependent view per type under every one of them. "
           "Everything - naming, templates, view family types - is learned from the model.")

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
# Only these two strings are project wording. Everything else is discovered.
PRODUCTION_WORD = u"ייצור"      # marks a production view / template
SEPARATOR = u" - "

# templates whose name contains any of these are never offered as a trade.
# "גבס1" is a stray duplicate of the real gypsum template in several models.
TEMPLATE_IGNORE = [u"גבס1"]
# ------------------------------------------------------------------


def param_by_id(el, pid):
    """A parameter on el by ElementId - works for built-ins and project parameters."""
    try:
        target = _iv(pid)
        for p in el.Parameters:
            if _iv(p.Id) == target:
                return p
    except:
        pass
    return None


def read_param(p):
    """(kind, value) so it can be written onto another element."""
    if p is None or not p.HasValue:
        return None
    try:
        if p.StorageType == StorageType.String:
            v = p.AsString()
            return ("s", v) if v not in (None, u"") else None
        if p.StorageType == StorageType.ElementId:
            eid = p.AsElementId()
            return ("e", eid) if eid is not None and eid != ElementId.InvalidElementId else None
        if p.StorageType == StorageType.Integer:
            return ("i", p.AsInteger())
        if p.StorageType == StorageType.Double:
            return ("d", p.AsDouble())
    except:
        pass
    return None


def write_param(p, packed):
    if p is None or packed is None or p.IsReadOnly:
        return False
    try:
        p.Set(packed[1])
        return True
    except:
        return False


def param_text(p):
    if p is None or not p.HasValue:
        return u"<ריק>"
    try:
        if p.StorageType == StorageType.String:
            return p.AsString() or u"<ריק>"
        return p.AsValueString() or u"<ריק>"
    except:
        return u"<?>"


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


def digits_of(text):
    """The first run of digits in a string, e.g. 'С 04' -> '04'."""
    run = u""
    for ch in text:
        if ch.isdigit():
            run += ch
        elif run:
            break
    return run


def trade_text(template_name):
    """Whatever follows the production word in a template name."""
    i = template_name.find(PRODUCTION_WORD)
    if i < 0:
        return template_name.strip()
    return template_name[i + len(PRODUCTION_WORD):].strip()


def type_code(scope_box_name):
    """'טיפוס B1' -> 'B1',  'Apt A12' -> 'A12',  'B7' -> 'B7'."""
    parts = scope_box_name.strip().split()
    return parts[-1] if len(parts) > 1 else scope_box_name.strip()


# ---- gather ----
all_views = list(FilteredElementCollector(doc).OfClass(View).ToElements())

taken_names = set()
for v in all_views:
    try:
        taken_names.add(v.Name)
    except:
        pass

plans = []
for v in all_views:
    try:
        if (not v.IsTemplate) and isinstance(v, ViewPlan) and v.GenLevel is not None:
            plans.append(v)
    except:
        pass

templates = []
ignored_tpl = []
for v in all_views:
    try:
        if not (v.IsTemplate and PRODUCTION_WORD in v.Name):
            continue
        if any(bad in v.Name for bad in TEMPLATE_IGNORE):
            ignored_tpl.append(v.Name)
            continue
        templates.append(v)
    except:
        pass

if not templates:
    forms.alert(u"לא נמצאו View Templates שמכילים '{}'.\n\n"
                u"הכלי מזהה מלאכות דרך תבניות המבט.".format(PRODUCTION_WORD),
                exitscript=True)

scope_boxes = list(FilteredElementCollector(doc)
                   .OfCategory(BuiltInCategory.OST_VolumeOfInterest)
                   .WhereElementIsNotElementType().ToElements())
if not scope_boxes:
    forms.alert(u"אין Scope Boxes במודל.", exitscript=True)

# a production view is a plan view that carries one of those templates
prod_by_tpl_level = {}      # (tpl_id, level_id) -> view
prod_by_tpl = {}            # tpl_id -> [views]
tpl_ids = set([_iv(t.Id) for t in templates])

for v in plans:
    try:
        if is_dependent(v):
            continue
        tid = v.ViewTemplateId
        if tid is None or tid == ElementId.InvalidElementId:
            continue
        if _iv(tid) not in tpl_ids:
            continue
        prod_by_tpl_level[(_iv(tid), _iv(v.GenLevel.Id))] = v
        prod_by_tpl.setdefault(_iv(tid), []).append(v)
    except:
        pass

# ---- 1. levels ----
levels = list(FilteredElementCollector(doc).OfClass(Level).ToElements())
levels.sort(key=lambda l: l.Elevation)

lvl_label = {}
for l in levels:
    n_prod = len([1 for (t, lid) in prod_by_tpl_level if lid == _iv(l.Id)])
    n_plans = len([1 for v in plans if v.GenLevel.Id == l.Id])
    if n_plans == 0:
        continue
    lvl_label[u"{}   —   {} מבטי ייצור, {} מבטים בסך הכל".format(
        l.Name, n_prod, n_plans)] = l

if not lvl_label:
    forms.alert(u"לא נמצאו רמות עם מבטי תוכנית.", exitscript=True)

picked = forms.SelectFromList.show(
    sorted(lvl_label.keys()),
    title=u"בחר רמות — {}".format(doc.Title),
    button_name=u"המשך", multiselect=True)
if not picked:
    script.exit()
sel_levels = [lvl_label[p] for p in picked]

# ---- 2. trades ----
tpl_label = {}
for t in templates:
    used = len(prod_by_tpl.get(_iv(t.Id), []))
    tpl_label[u"{}   [{}]   —   {} מבטים קיימים".format(
        t.Name, t.ViewType, used)] = t

picked = forms.SelectFromList.show(
    sorted(tpl_label.keys()),
    title=u"בחר מלאכות (תבניות מבט)",
    button_name=u"המשך", multiselect=True)
if not picked:
    script.exit()
sel_templates = [tpl_label[p] for p in picked]

# ---- 3. apartment types ----
used_sb = set()
for v in plans:
    if is_dependent(v):
        sb = scope_box_elem(v)
        if sb is not None:
            used_sb.add(_iv(sb.Id))

sb_label = {}
for sb in sorted(scope_boxes, key=lambda x: x.Name):
    mark = u"  ✓ בשימוש" if _iv(sb.Id) in used_sb else u""
    sb_label[u"{}{}".format(sb.Name, mark)] = sb

picked = forms.SelectFromList.show(
    sorted(sb_label.keys()),
    title=u"בחר טיפוסים (Scope Boxes)",
    button_name=u"המשך", multiselect=True)
if not picked:
    script.exit()
sel_scopes = [sb_label[p] for p in picked]

# ---- 3b. browser organization: what puts a view in the right folder ----
# A new view is born with those parameters empty, so it lands outside the floor
# section. Copy each one from a sibling view that already sits in the right place.
folder_params = []
try:
    org = BrowserOrganization.GetCurrentBrowserOrganizationForViews(doc)
    if org is not None:
        for fi in org.GetFolderItems():
            pid = fi.GetParameterId()
            if pid is not None and pid != ElementId.InvalidElementId:
                folder_params.append(pid)
except:
    pass

# per level: the donor view whose folder values we copy
folder_donor = {}
folder_report = {}
for level in sel_levels:
    donor = None
    for (tid, lid), v in prod_by_tpl_level.items():
        if lid == _iv(level.Id):
            donor = v
            break
    if donor is None:
        for v in plans:
            if v.GenLevel.Id == level.Id and not is_dependent(v):
                donor = v
                break
    folder_donor[_iv(level.Id)] = donor

    vals = []
    for pid in folder_params:
        p = param_by_id(donor, pid) if donor is not None else None
        nm = p.Definition.Name if p is not None else u"?"
        vals.append(u"{} = {}".format(nm, param_text(p)))
    folder_report[_iv(level.Id)] = vals

if folder_params:
    lines = [u"עץ הפרויקט מקבץ מבטים לפי {} פרמטרים.".format(len(folder_params)),
             u"מבט חדש נולד ריק, ולכן הערכים יועתקו ממבט קיים באותה קומה:", u""]
    for level in sel_levels:
        d = folder_donor[_iv(level.Id)]
        lines.append(u"{}:".format(level.Name))
        lines.append(u"   מקור: {}".format(d.Name if d is not None else u"<לא נמצא מבט מקור>"))
        for row in folder_report[_iv(level.Id)]:
            lines.append(u"   {}".format(row))
        lines.append(u"")
    lines.append(u"להמשיך עם השיוך הזה?")
    if not forms.alert(u"\n".join(lines), title=u"שיוך לסקשן הקומה", yes=True, no=True):
        script.exit()

# ---- learn the dependent naming style from the model ----
style = u"FULL"      # "<parent> - <scope box name>"
for v in plans:
    if not is_dependent(v):
        continue
    sb = scope_box_elem(v)
    if sb is None:
        continue
    parent = doc.GetElement(v.GetPrimaryViewId())
    if parent is None or SEPARATOR not in v.Name:
        continue
    suffix = v.Name.rsplit(SEPARATOR, 1)[1].strip()
    if suffix == sb.Name.strip():
        style = u"FULL"
        break
    if suffix == type_code(sb.Name):
        style = u"CODE"
        break


def dep_name(parent_name, sb):
    tail = sb.Name.strip() if style == u"FULL" else type_code(sb.Name)
    return u"{}{}{}".format(parent_name, SEPARATOR, tail)


# ---- name for a production view that does not exist yet ----
sample_prod = None
for lst in prod_by_tpl.values():
    if lst:
        sample_prod = lst[0]
        break


def new_view_name(tpl, level):
    target_d = digits_of(level.Name)

    donors = prod_by_tpl.get(_iv(tpl.Id), [])
    if donors:
        d = donors[0]
        dd = digits_of(d.GenLevel.Name)
        if dd and target_d:
            return d.Name.replace(dd, target_d, 1)

    if sample_prod is not None:
        s = sample_prod.Name
        i = s.find(PRODUCTION_WORD)
        if i >= 0:
            head = s[:i + len(PRODUCTION_WORD)]
            sd = digits_of(sample_prod.GenLevel.Name)
            if sd and target_d:
                head = head.replace(sd, target_d, 1)
            return u"{} {}".format(head.strip(), trade_text(tpl.Name))

    return u"F {} {} {} {}".format(target_d, SEPARATOR.strip(),
                                   PRODUCTION_WORD, trade_text(tpl.Name))


def vft_for(view_type, level):
    for v in plans:
        if v.ViewType == view_type and v.GenLevel.Id == level.Id:
            return v.GetTypeId()
    for v in plans:
        if v.ViewType == view_type:
            return v.GetTypeId()
    return None


# ---- plan ----
to_create = []
problems = []

for level in sel_levels:
    for tpl in sel_templates:
        key = (_iv(tpl.Id), _iv(level.Id))
        if key in prod_by_tpl_level:
            continue
        name = new_view_name(tpl, level)
        if name in taken_names:
            problems.append(u"'{}' — השם כבר תפוס".format(name))
            continue
        vft = vft_for(tpl.ViewType, level)
        if vft is None:
            problems.append(u"אין ViewFamilyType מסוג {} עבור '{}'".format(tpl.ViewType, name))
            continue
        to_create.append({"level": level, "tpl": tpl, "name": name, "vft": vft,
                          "donor": (prod_by_tpl.get(_iv(tpl.Id)) or [None])[0]})
        taken_names.add(name)

if problems:
    forms.alert(u"\n".join(problems) + u"\n\nלא בוצע דבר.", exitscript=True)

n_targets = len(sel_levels) * len(sel_templates)

lines = [u"מודל: {}".format(doc.Title),
         u"רמות ({}): {}".format(len(sel_levels), u", ".join([l.Name for l in sel_levels])),
         u"מלאכות: {}".format(len(sel_templates)),
         u"טיפוסים ({}): {}".format(len(sel_scopes), u", ".join([s.Name for s in sel_scopes])),
         u"סגנון שם לבן: {}".format(u"<אב> - <שם ה-scope box>" if style == u"FULL"
                                    else u"<אב> - <קוד טיפוס>")]
if ignored_tpl:
    lines.append(u"תבניות שהודרו: {}".format(u", ".join(ignored_tpl)))
if folder_params:
    lines.append(u"שיוך לעץ הפרויקט: {} פרמטרים יועתקו ממבט באותה קומה".format(
        len(folder_params)))
lines.append(u"")
lines.append(u"מבטי ייצור חדשים ({}):".format(len(to_create)))
for i in to_create:
    lines.append(u"   + {}".format(i["name"]))
lines.append(u"")
lines.append(u"מבטים תלויים: עד {} × {} = {}".format(
    n_targets, len(sel_scopes), n_targets * len(sel_scopes)))
lines.append(u"(מה שכבר קיים ידולג)")

if not forms.alert(u"\n".join(lines), title=u"אישור", yes=True, no=True):
    script.exit()

# ==================================================================
created_views = []
created_deps = []
skipped = []
failed = []

t = Transaction(doc, "VDC Views - production views and dependents")
t.Start()
try:
    for item in to_create:
        try:
            nv = ViewPlan.Create(doc, item["vft"], item["level"].Id)
            nv.Name = item["name"]
            try:
                nv.ViewTemplateId = item["tpl"].Id
            except Exception as ex:
                failed.append(u"{} template: {}".format(item["name"], ex))

            d = item["donor"]
            if d is not None:
                for setter in (lambda: setattr(nv, "Scale", d.Scale),
                               lambda: setattr(nv, "DetailLevel", d.DetailLevel),
                               lambda: setattr(nv, "Discipline", d.Discipline)):
                    try:
                        setter()
                    except:
                        pass

            # put it in the right folder of the project browser
            donor_fp = folder_donor.get(_iv(item["level"].Id))
            if donor_fp is not None:
                for pid in folder_params:
                    src = param_by_id(donor_fp, pid)
                    packed = read_param(src)
                    if packed is None:
                        continue
                    if not write_param(param_by_id(nv, pid), packed):
                        nm = src.Definition.Name if src is not None else u"?"
                        failed.append(u"{}: לא ניתן לכתוב '{}'".format(nv.Name, nm))

            created_views.append(nv.Name)
            prod_by_tpl_level[(_iv(item["tpl"].Id),
                               _iv(item["level"].Id))] = nv
        except Exception as ex:
            failed.append(u"{}: {}".format(item["name"], ex))

    doc.Regenerate()

    lvl_ids = set([_iv(l.Id) for l in sel_levels])
    tpl_sel_ids = set([_iv(t2.Id) for t2 in sel_templates])
    targets = [v for (tid, lid), v in prod_by_tpl_level.items()
               if lid in lvl_ids and tid in tpl_sel_ids]
    targets.sort(key=lambda x: x.Name)

    for pv in targets:
        try:
            if not pv.CanViewBeDuplicated(ViewDuplicateOption.AsDependent):
                skipped.append(u"{} (לא ניתן לשכפול)".format(pv.Name))
                continue

            have = set()
            for did in pv.GetDependentViewIds():
                dx = doc.GetElement(did)
                if dx is None:
                    continue
                sx = scope_box_elem(dx)
                if sx is not None:
                    have.add(_iv(sx.Id))

            for sb in sel_scopes:
                if _iv(sb.Id) in have:
                    skipped.append(u"{} — {} כבר קיים".format(pv.Name, sb.Name))
                    continue
                name = dep_name(pv.Name, sb)
                if name in taken_names:
                    skipped.append(u"{} — שם תפוס".format(name))
                    continue
                try:
                    did = pv.Duplicate(ViewDuplicateOption.AsDependent)
                    dv = doc.GetElement(did)
                    dv.Name = name
                    p = dv.get_Parameter(BuiltInParameter.VIEWER_VOLUME_OF_INTEREST_CROP)
                    if p is not None and not p.IsReadOnly:
                        p.Set(sb.Id)
                    try:
                        dv.CropBoxActive = True
                    except:
                        pass
                    taken_names.add(name)
                    created_deps.append(name)
                except Exception as ex:
                    failed.append(u"{}: {}".format(name, ex))
        except Exception as ex:
            failed.append(u"{}: {}".format(pv.Name, ex))

    t.Commit()
except Exception as ex:
    t.RollBack()
    forms.alert(u"נכשל, בוצע Rollback מלא:\n{}".format(ex), exitscript=True)

output.print_md("### VDC Views — {}".format(doc.Title))
output.print_md("**מבטי ייצור שנוצרו:** {}".format(len(created_views)))
for n in created_views:
    output.print_md("- `{}`".format(n))
output.print_md("**מבטים תלויים שנוצרו:** {}".format(len(created_deps)))
for n in created_deps:
    output.print_md("- `{}`".format(n))
if skipped:
    output.print_md("**דולגו:** {}".format(len(skipped)))
    for s in skipped:
        output.print_md("- {}".format(s))
if failed:
    output.print_md("**שגיאות:** {}".format(len(failed)))
    for f in failed:
        output.print_md("- {}".format(f))
