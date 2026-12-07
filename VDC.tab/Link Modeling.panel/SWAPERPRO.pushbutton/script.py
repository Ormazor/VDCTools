# -*- coding: utf-8 -*-
__title__ = "SWAPERPRO"
__doc__ = "השתלת אלמנטים מלינק יועץ למודל המקומי — בחירת קטגוריות חופשית + View Range"

from pyrevit import forms, revit, DB, script
import math
import json
import os
import tempfile
import io
import clr

import vdc_params   # duplicate-name-safe parameter lookup (prefers Shared)

clr.AddReference('PresentationFramework')
clr.AddReference('PresentationCore')
from System.Windows import Thickness, FontWeights, HorizontalAlignment, VerticalAlignment, GridLength, GridUnitType
from System.Windows.Media import Brushes
from System.Windows.Controls import TextBlock, Grid, ColumnDefinition, RowDefinition
from System.Windows.Controls import TextBox as WpfTextBox
from System.Windows.Controls import Separator as WpfSeparator

try:
    from rpw.ui.forms import FlexForm, Label, ComboBox, Button, CheckBox
    from rpw.ui.forms import TextBox as RpwTextBox
    from rpw.ui.forms import Separator as RpwSeparator
except ImportError:
    forms.alert("שגיאה בטעינת ממשק המשתמש. ודא ש-pyRevit מעודכן.")
    script.exit()

doc = revit.doc
output = script.get_output()
OFFSET_FT = 4.0 / 30.48

HEIGHT_PARAMS = ["ASRV-H-LI", "ASRV-H", "Elevation from Level", "Offset"]


def eid_int(element_id):
    """ElementId → int תואם Revit 2022–2027 (Int32 ו-Int64)."""
    try:
        return int(element_id.Value)
    except AttributeError:
        return int(element_id.IntegerValue)


def _sanitize_filename(name):
    import re
    return re.sub(r'[\\/:*?"<>|]', '_', name)


# --- מערכת זיכרון ב-APPDATA ---
# FIX: guard against missing APPDATA env var
APPDATA = os.getenv('APPDATA') or os.path.expanduser('~')
CONFIG_DIR = os.path.join(APPDATA, "PyRevit_LinkMapper")
if not os.path.exists(CONFIG_DIR):
    os.makedirs(CONFIG_DIR)

_safe_title = _sanitize_filename(doc.Title)
CACHE_PATH = os.path.join(CONFIG_DIR, "cache_{}.json".format(_safe_title))
ELEV_CACHE_PATH = os.path.join(CONFIG_DIR, "elev_cache_{}.json".format(_safe_title))
SETTINGS_PATH = os.path.join(CONFIG_DIR, "settings_{}.json".format(_safe_title))


def load_json(path):
    if os.path.exists(path):
        try:
            with io.open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_json(path, data):
    # FIX: surface IO errors instead of silently swallowing them
    try:
        with io.open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f)
    except Exception as e:
        try:
            output.print_html(
                u'<span style="color:orange;">⚠ שגיאת שמירה ({}): {}</span>'.format(
                    os.path.basename(path), str(e).split('\n')[0]))
        except Exception:
            pass


def _instance_origin(el):
    """Placement point for a family instance even when Location has no Point
    (e.g. face/host-hosted ceiling lights). Returns a point in LINK coords."""
    try:
        if isinstance(el, DB.FamilyInstance):
            t = el.GetTransform()
            if t is not None:
                return t.Origin
    except Exception:
        pass
    return None


def get_positions(el, transform=None):
    loc_pt = None
    loc = el.Location
    if loc is not None and hasattr(loc, "Point") and loc.Point:
        loc_pt = transform.OfPoint(loc.Point) if transform else loc.Point
    elif loc is not None and hasattr(loc, "Curve") and loc.Curve:
        loc_pt = (transform.OfPoint(loc.Curve.Evaluate(0.5, True))
                  if transform else loc.Curve.Evaluate(0.5, True))
    if loc_pt is None:
        # host/face-hosted instances (no Location.Point): use instance origin
        o = _instance_origin(el)
        if o is not None:
            loc_pt = transform.OfPoint(o) if transform else o

    bbox = el.get_BoundingBox(None)
    if bbox:
        if transform:
            min_pt = transform.OfPoint(bbox.Min)
            max_pt = transform.OfPoint(bbox.Max)
            vis_pt = DB.XYZ((min_pt.X + max_pt.X) / 2.0,
                            (min_pt.Y + max_pt.Y) / 2.0,
                            (min_pt.Z + max_pt.Z) / 2.0)
        else:
            vis_pt = DB.XYZ((bbox.Min.X + bbox.Max.X) / 2.0,
                            (bbox.Min.Y + bbox.Max.Y) / 2.0,
                            (bbox.Min.Z + bbox.Max.Z) / 2.0)
    else:
        vis_pt = None

    return loc_pt, vis_pt


def get_local_pos(el):
    loc = el.Location
    if loc is not None and hasattr(loc, "Point") and loc.Point:
        return loc.Point
    elif loc is not None and hasattr(loc, "Curve") and loc.Curve:
        return loc.Curve.Evaluate(0.5, True)
    # host/face-hosted instances (no Location.Point): use instance origin
    o = _instance_origin(el)
    if o is not None:
        return o
    bbox = el.get_BoundingBox(None)
    if bbox:
        return (bbox.Min + bbox.Max) / 2.0
    return DB.XYZ.Zero


def is_dup(pt1, pt2):
    if not pt1 or not pt2:
        return False
    xy_dist = math.sqrt((pt1.X - pt2.X) ** 2 + (pt1.Y - pt2.Y) ** 2)
    z_dist = abs(pt1.Z - pt2.Z)
    return (xy_dist < 0.65) and (z_dist < 1.0)


def get_height_param(el):
    """מחזיר את ערך פרמטר הגובה הראשון שנמצא (Double בלבד), או None."""
    # FIX: guard StorageType before calling AsDouble()
    for ps in HEIGHT_PARAMS:
        p = el.LookupParameter(ps)
        if p and p.HasValue and p.StorageType == DB.StorageType.Double:
            return p.AsDouble()
    return None


def _xy_unit(vec):
    """הטלת וקטור ל-XY מנורמל, או None אם קצר מדי."""
    if vec is None:
        return None
    xy = DB.XYZ(vec.X, vec.Y, 0.0)
    if xy.GetLength() <= 0.01:
        return None
    return xy.Normalize()


def _first_solid(geom):
    if geom is None:
        return None
    for g in geom:
        if isinstance(g, DB.Solid) and g.Volume > 1e-6:
            return g
        if isinstance(g, DB.GeometryInstance):
            found = _first_solid(g.GetInstanceGeometry())
            if found:
                return found
    return None


def get_scope_box_solid(sb):
    """Solid של VolumeOfInterest — תופס גם Scope Box מסובב."""
    if sb is None:
        return None
    opt = DB.Options()
    opt.ComputeReferences = False
    try:
        opt.IncludeNonVisibleObjects = True
    except Exception:
        pass
    try:
        return _first_solid(sb.get_Geometry(opt))
    except Exception:
        return None


def point_in_solid(solid, pt, t=0.1):
    """נקודה בתוך Solid: חיתוך קו אנכי עם הקטעים שבתוך הנפח."""
    if solid is None or pt is None:
        return False
    try:
        opts = DB.SolidCurveIntersectionOptions()
        opts.ResultType = DB.SolidCurveIntersectionMode.CurveSegmentsInside
        line = DB.Line.CreateBound(
            DB.XYZ(pt.X, pt.Y, pt.Z - 500.0),
            DB.XYZ(pt.X, pt.Y, pt.Z + 500.0))
        inter = solid.IntersectWithCurve(line, opts)
        for i in range(inter.SegmentCount):
            crv = inter.GetCurveSegment(i)
            za = crv.GetEndPoint(0).Z
            zb = crv.GetEndPoint(1).Z
            lo, hi = (za, zb) if za <= zb else (zb, za)
            if lo - t <= pt.Z <= hi + t:
                return True
        return False
    except Exception:
        return False


def point_in_oriented_bbox(bbox, pt, t=0.1):
    """בדיקה במערכת הצירים של BoundingBoxXYZ (לא AABB עולמי אם יש Transform)."""
    if not bbox or not pt:
        return False
    try:
        local = bbox.Transform.Inverse.OfPoint(pt)
        return ((bbox.Min.X - t) <= local.X <= (bbox.Max.X + t) and
                (bbox.Min.Y - t) <= local.Y <= (bbox.Max.Y + t) and
                (bbox.Min.Z - t) <= local.Z <= (bbox.Max.Z + t))
    except Exception:
        return ((bbox.Min.X - t) <= pt.X <= (bbox.Max.X + t) and
                (bbox.Min.Y - t) <= pt.Y <= (bbox.Max.Y + t) and
                (bbox.Min.Z - t) <= pt.Z <= (bbox.Max.Z + t))


def show_mapping_dialog(link_element_name, n_instances, all_local_names,
                        current_mapping=None, current_flip=False):
    """חלון WPF מותאם לבחירת מיפוי + checkbox היפוך per-type.
    מחזיר (choice_str, flip_bool) — choice_str=None אם המשתמש דילג."""
    import System.Windows.Markup as _Markup
    import System.Windows as _SW
    from System.Windows.Controls import CheckBox as _WpfCheckBox

    _XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        Title="SWAPERPRO" Width="660" Height="600"
        WindowStartupLocation="CenterScreen"
        FlowDirection="RightToLeft">
  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <Border Grid.Row="0" Background="#0F2D55" Padding="18,14">
      <StackPanel>
        <TextBlock Text="ממפה אלמנט מהלינק:" Foreground="#7EB8F7"
                   FontSize="11" FontWeight="Bold"/>
        <TextBlock Name="lblElement" Foreground="White" FontSize="16"
                   FontWeight="Bold" TextWrapping="Wrap" Margin="0,6,0,0"/>
        <TextBlock Name="lblCount" Foreground="#A8C8F0" FontSize="12"
                   Margin="0,5,0,0"/>
        <TextBlock Name="lblCurrent" Foreground="#FFD54F" FontSize="11"
                   Margin="0,4,0,0" Visibility="Collapsed"/>
      </StackPanel>
    </Border>

    <Border Grid.Row="1" Background="#E8EEF6" Padding="14,7">
      <TextBlock Text="בחר אלמנט מקומי מתאים:" Foreground="#333"
                 FontSize="12" FontWeight="Bold"/>
    </Border>

    <Grid Grid.Row="2" Margin="10,8,10,4">
      <Grid.RowDefinitions>
        <RowDefinition Height="Auto"/>
        <RowDefinition Height="*"/>
      </Grid.RowDefinitions>
      <TextBox Name="txtSearch" Grid.Row="0" Padding="6,5"
               FontSize="13" Margin="0,0,0,6"
               FlowDirection="LeftToRight"/>
      <ListBox Name="lstItems" Grid.Row="1" FontSize="12.5"
               ScrollViewer.HorizontalScrollBarVisibility="Auto"
               FlowDirection="LeftToRight"/>
    </Grid>

    <Border Grid.Row="3" Background="#EBEBEB" Padding="12,8">
      <DockPanel>
        <Button Name="btnSkip" Content="דלג על אלמנט זה"
                DockPanel.Dock="Left" Width="140" Height="30" Margin="0,0,8,0"/>
        <CheckBox Name="chkFlip" Content="היפוך 180° לסוג זה"
                  DockPanel.Dock="Left" VerticalAlignment="Center"
                  Margin="12,0,0,0" FontSize="12"/>
        <Button Name="btnSave" Content="שמור מיפוי"
                DockPanel.Dock="Right" Width="130" Height="30"/>
      </DockPanel>
    </Border>
  </Grid>
</Window>"""

    try:
        win = _Markup.XamlReader.Parse(_XAML)
        lbl_el = win.FindName("lblElement")
        lbl_count = win.FindName("lblCount")
        lbl_current = win.FindName("lblCurrent")
        txt_search = win.FindName("txtSearch")
        lst = win.FindName("lstItems")
        btn_save = win.FindName("btnSave")
        btn_skip = win.FindName("btnSkip")
        chk_flip = win.FindName("chkFlip")

        lbl_el.Text = link_element_name
        lbl_count.Text = u"{} מופעים בקומה".format(n_instances)
        chk_flip.IsChecked = bool(current_flip)

        items = list(all_local_names)
        if current_mapping and current_mapping in items:
            items.remove(current_mapping)
            items.insert(0, u"✅ [השאר מיפוי נוכחי] → " + current_mapping)
            lbl_current.Text = u"מיפוי קיים: " + current_mapping
            lbl_current.Visibility = _SW.Visibility.Visible

        result = [None]

        def _fill(filt=""):
            lst.Items.Clear()
            lo = filt.lower()
            for item in items:
                if lo in item.lower():
                    lst.Items.Add(item)
            if lst.Items.Count > 0:
                lst.SelectedIndex = 0

        _fill()

        def _on_search(s, e):
            _fill(txt_search.Text)

        def _on_save(s, e):
            if lst.SelectedItem:
                result[0] = lst.SelectedItem
                win.Close()

        def _on_skip(s, e):
            win.Close()

        def _on_dbl(s, e):
            if lst.SelectedItem:
                result[0] = lst.SelectedItem
                win.Close()

        txt_search.TextChanged += _on_search
        btn_save.Click += _on_save
        btn_skip.Click += _on_skip
        lst.MouseDoubleClick += _on_dbl

        win.ShowDialog()
        flip_val = bool(chk_flip.IsChecked)
        return result[0], flip_val

    except Exception:
        choice = forms.SelectFromList.show(
            all_local_names,
            title=u"SWAPERPRO — " + link_element_name,
            button_name=u"שמור מיפוי",
            multiselect=False)
        return choice, current_flip


# --- שלב 1: הגדרות ---
settings = load_json(SETTINGS_PATH)
# v2: flip_180 / include_orphans היו True כברירת מחדל וגרמו לדירה דולפת ולאלמנטים הפוכים
if settings.get("_swaperpro_ver", 0) < 2:
    settings["flip_180"] = False
    settings["include_orphans"] = False
    settings["_swaperpro_ver"] = 2
    save_json(SETTINGS_PATH, settings)


def get_setup():
    all_links = DB.FilteredElementCollector(doc).OfClass(DB.RevitLinkInstance).ToElements()
    # FIX: handle duplicate link instance display names instead of silently dropping one
    link_dict = {}
    for _l in all_links:
        _n = DB.Element.Name.__get__(_l)
        if _n in link_dict:
            _n = u"{} [ID:{}]".format(_n, eid_int(_l.Id))
        link_dict[_n] = _l

    levels = {l.Name: l for l in DB.FilteredElementCollector(doc).OfClass(DB.Level).ToElements()}
    sbs = {DB.Element.Name.__get__(s): s for s in
           DB.FilteredElementCollector(doc).OfCategory(DB.BuiltInCategory.OST_VolumeOfInterest)}
    sb_names = [u"-- כל הקומה (ללא סקופ בוקס) --"] + sorted(sbs.keys())

    def_link = settings.get("link_name") if settings.get("link_name") in link_dict else (
        list(link_dict.keys())[0] if link_dict else "")
    def_lvl = settings.get("level_name") if settings.get("level_name") in levels else (
        list(levels.keys())[0] if levels else "")
    def_sb = settings.get("scope_name") if settings.get("scope_name") in sb_names else sb_names[0]
    def_flip = bool(settings.get("flip_180", False))
    def_prevent_dup = settings.get("prevent_duplicates", True)
    def_ceiling_h = str(settings.get("ceiling_h_cm", 340))

    components = [
        Label(u'1. בחר לינק יועץ:'),
        ComboBox('link_name', sorted(link_dict.keys()), default=def_link),
        Label(u'2. בחר קומת יעד:'),
        ComboBox('level_name', sorted(levels.keys()), default=def_lvl),
        Label(u'3. בחר אזור / דירה (Scope Box):'),
        ComboBox('scope_name', sb_names, default=def_sb),
        RpwSeparator(),
        Label(u'גובה תקרת בטון מקסימלי (ס"מ) — לצורך תפיסת גופי תאורה:'),
        RpwTextBox('ceiling_h_cm', Text=def_ceiling_h),
        RpwSeparator(),
        CheckBox('prevent_duplicates', u'מנע כפילויות חכמות', default=def_prevent_dup),
        CheckBox('flip_180', u'הפוך כיוון אלמנטים (180 מעלות) — רק אם המשפחות הפוכות',
                 default=def_flip),
        CheckBox('edit_mappings', u'אפשר עריכת מיפויים שכבר נשמרו', default=False),
        CheckBox('clear_cache', u'נקה זיכרון מיפויים וגבהים (התחל מחדש)', default=False),
        RpwSeparator(),
        Button(u'המשך לשלב המיפוי')
    ]

    form = FlexForm(u'SWAPERPRO — הגדרות השתלה', components)
    form.show()
    if not form.values:
        return None

    settings.update(form.values)
    save_json(SETTINGS_PATH, settings)
    return (link_dict[settings["link_name"]],
            levels[settings["level_name"]],
            sbs.get(settings["scope_name"]),
            list(levels.values()),
            form.values)


setup = get_setup()
if not setup:
    script.exit()

link_inst, target_level, scope_box, all_levels, user_settings = setup
link_doc = link_inst.GetLinkDocument()
if link_doc is None:
    forms.alert(u"הלינק שנבחר אינו טעון. טען אותו לפני הפעלת SWAPERPRO.", exitscript=True)
transform = link_inst.GetTotalTransform()

if user_settings.get('clear_cache'):
    save_json(CACHE_PATH, {})
    save_json(ELEV_CACHE_PATH, {})
    forms.alert(u"זיכרון המיפויים והגבהים נוקה בהצלחה.")

if not scope_box:
    if not forms.alert(
            u"לא נבחר Scope Box.\n"
            u"הכלי יסרוק את כל הקומה — לא דירה בודדת.\n"
            u"להשתלת דירה חובה לבחור Scope Box.",
            title=u"SWAPERPRO — אין דירה",
            ok=True, cancel=True):
        script.exit()

# --- חישוב טווח גבהים (ללא Scope Box) ---
sorted_levels = sorted(all_levels, key=lambda l: l.Elevation)
target_elev = target_level.Elevation
upper_elev = target_elev + (4.0 / 0.3048)
for i, lvl in enumerate(sorted_levels):
    if lvl.Id == target_level.Id:
        if i + 1 < len(sorted_levels):
            upper_elev = sorted_levels[i + 1].Elevation
        break
# Copy elements from the finished floor (0.00) and UP only. A small tolerance
# below FFL keeps floor-mounted elements but excludes the floor below (whose
# ceiling lights sit just under this floor's slab).
_Z_FLOOR_TOL_FT = 0.05 / 0.3048   # 5 cm
fallback_z_min = target_elev - _Z_FLOOR_TOL_FT
fallback_z_max = upper_elev + (0.5 / 0.3048)
# גובה תקרת בטון: מבטיח שאלמנטים כמו גופי תאורה בגובה 310 ס"מ יתפסו
try:
    _ceiling_h_cm = float(settings.get('ceiling_h_cm', 340))
except (ValueError, TypeError):
    _ceiling_h_cm = 340.0
_z_from_ceiling = target_elev + (_ceiling_h_cm / 30.48)
if _z_from_ceiling > fallback_z_max:
    fallback_z_max = _z_from_ceiling

_tr_z = transform.Origin.Z
output.print_md(
    u'**אבחון גבהים:** Z_min={:.3f} ft ({:.1f} cm) | Z_max={:.3f} ft ({:.1f} cm) | '
    u'תקרה_ס"מ={:.0f} → _z_from_ceiling={:.3f} ft | Link-Z-offset={:.3f} ft'.format(
        fallback_z_min, fallback_z_min * 30.48,
        fallback_z_max, fallback_z_max * 30.48,
        _ceiling_h_cm, _z_from_ceiling,
        _tr_z))

# --- בחירת קטגוריות מהלינק ---
output.print_md(u'## SWAPERPRO — סורק קטגוריות מהלינק...')
_SKIP_CATS = {
    u'<Sketch>', u'<Room Separation>', u'<Space Separation>',
    u'Analytical Nodes', u'Analytical Links',
}
link_cat_map = {}
for el in DB.FilteredElementCollector(link_doc).WhereElementIsNotElementType():
    cat = el.Category
    if cat and cat.Name and cat.Name not in link_cat_map and cat.Name not in _SKIP_CATS:
        link_cat_map[cat.Name] = cat.Id

cats_sorted = sorted(link_cat_map.keys())
saved_cats = settings.get('selected_categories', [])
valid_saved = [c for c in saved_cats if c in link_cat_map]

if valid_saved:
    reuse = forms.alert(
        u'הריצה הקודמת השתמשה בקטגוריות:\n• {}\n\nהאם להשתמש באותן קטגוריות?'.format(
            u'\n• '.join(sorted(valid_saved))),
        title=u'SWAPERPRO — קטגוריות',
        options=[u'כן, אותן קטגוריות', u'לא, בחר מחדש'])
    if reuse is None:
        script.exit()
    selected_cats = valid_saved if reuse == u'כן, אותן קטגוריות' else None
else:
    selected_cats = None

if selected_cats is None:
    selected_cats = forms.SelectFromList.show(
        cats_sorted,
        title=u'SWAPERPRO — בחר קטגוריות לסריקה מהלינק',
        button_name=u'המשך',
        multiselect=True)
    if not selected_cats:
        script.exit()

settings['selected_categories'] = list(selected_cats)
save_json(SETTINGS_PATH, settings)
selected_cat_ids = [link_cat_map[c] for c in selected_cats]

# --- Scope Box: נפח דירה (Solid), לא AABB ולא יתומי-קומה ---
tol = 0.1
sb_bbox = scope_box.get_BoundingBox(None) if scope_box else None
sb_solid = get_scope_box_solid(scope_box) if scope_box else None

# הרחב fallback_z_max לגבול Z העליון של הסקופ בוקס + מרווח,
# כדי לתפוס גופי תאורה שנקודתם בגובה התקרה (Z קומת HOST נמוך מ-Z קומת הלינק)
if sb_bbox and (sb_bbox.Max.Z + 1.0) > fallback_z_max:
    fallback_z_max = sb_bbox.Max.Z + 1.0
# NOTE: we intentionally do NOT lower fallback_z_min toward the scope box floor
# — copying is restricted to the finished floor (0.00) and up, so the ceiling
# lights of the floor below (which sit just under this slab) are excluded.

if scope_box and sb_solid is None and sb_bbox is None:
    forms.alert(
        u"הסקופ בוקס שנבחר אינו מחזיר גיאומטריה תקינה.\n"
        u"לא ממשיכים לסריקת כל הקומה — בחר Scope Box אחר או בדוק את הנפח במודל.",
        title=u"שגיאת Scope Box",
        exitscript=True)

if scope_box and sb_solid:
    output.print_md(u'**Scope Box:** {} | סינון לפי נפח (Solid), Volume={:.1f} ft³'.format(
        DB.Element.Name.__get__(scope_box), sb_solid.Volume))
elif scope_box and sb_bbox:
    output.print_md(
        u'**Scope Box:** {} | אין Solid — נפילה ל-BoundingBox מכוון '
        u'| X: {:.1f}–{:.1f} | Y: {:.1f}–{:.1f} | Z: {:.1f}–{:.1f} (ft)'.format(
            DB.Element.Name.__get__(scope_box),
            sb_bbox.Min.X, sb_bbox.Max.X,
            sb_bbox.Min.Y, sb_bbox.Max.Y,
            sb_bbox.Min.Z, sb_bbox.Max.Z))
else:
    output.print_md(u'**Scope Box:** לא נבחר — סורק את כל הקומה')

output.print_md(
    u'**טווח סופי אחרי הרחבת סקופ בוקס:** Z_min={:.3f} ft ({:.1f} cm) | Z_max={:.3f} ft ({:.1f} cm)'.format(
        fallback_z_min, fallback_z_min * 30.48,
        fallback_z_max, fallback_z_max * 30.48))


def _pt_in_apartment(pt):
    """XY לפי גבולות הסקופ בוקס, Z לפי טווח הקומה (רצפה–תקרת בטון).
    כך אלמנטי תאורה שנקודתם בגובה התקרה נתפסים גם כשהם על שפת הסקופ בוקס."""
    if pt is None:
        return False
    # Z: טווח הקומה (fallback_z_min/max כולל מרווח קל)
    if not (fallback_z_min <= pt.Z <= fallback_z_max):
        return False
    # XY: בדיקה בגובה אמצע הקומה — מונע בעיות עם solid שנגמר בתקרה
    _mid_z = (fallback_z_min + fallback_z_max) / 2.0
    _pt_mid = DB.XYZ(pt.X, pt.Y, _mid_z)
    if sb_solid:
        return point_in_solid(sb_solid, _pt_mid, tol)
    if sb_bbox:
        try:
            local = sb_bbox.Transform.Inverse.OfPoint(pt)
        except Exception:
            local = pt
        return ((sb_bbox.Min.X - tol) <= local.X <= (sb_bbox.Max.X + tol) and
                (sb_bbox.Min.Y - tol) <= local.Y <= (sb_bbox.Max.Y + tol))
    return True


# --- שלב 2: איסוף אלמנטים מהלינק ---
output.print_md(u'## SWAPERPRO — מאסף אלמנטים מהלינק...')
groups = {}
n_scanned = 0
n_in = 0
n_out = 0
n_nopt = 0
for cat_id in selected_cat_ids:
    for el in (DB.FilteredElementCollector(link_doc)
               .OfCategoryId(cat_id)
               .WhereElementIsNotElementType()):
        n_scanned += 1
        loc_pt, vis_pt = get_positions(el, transform)
        best_pt = loc_pt if loc_pt else vis_pt

        has_any_level = False
        is_target_level = False
        for param_name in ["Schedule Level", "Level"]:
            p_lvl = el.LookupParameter(param_name)
            if p_lvl and p_lvl.HasValue:
                lvl_str = p_lvl.AsValueString()
                if lvl_str and lvl_str.strip():
                    has_any_level = True
                    if lvl_str == target_level.Name:
                        is_target_level = True
                        break

        is_valid = False
        is_orphan = False

        if not best_pt:
            n_nopt += 1
            continue

        if scope_box:
            if _pt_in_apartment(best_pt):
                is_valid = True
                if not has_any_level:
                    is_orphan = True
            else:
                # אבחון: הדפס 5 ראשונים שנדחו מתאורה
                _cat_name = el.Category.Name if el.Category else ''
                if u'Light' in _cat_name and n_out < 5:
                    _z_fail = best_pt and not (fallback_z_min <= best_pt.Z <= fallback_z_max)
                    output.print_html(
                        u'<span style="color:orange;">⚠ נדחה [{}] Z={:.3f} ft ({:.1f} cm) | '
                        u'Z_fail={} | XY=({})</span>'.format(
                            _cat_name,
                            best_pt.Z if best_pt else -999,
                            (best_pt.Z if best_pt else -999) * 30.48,
                            _z_fail,
                            u'{:.2f},{:.2f}'.format(best_pt.X, best_pt.Y) if best_pt else '?'))
                n_out += 1
                continue
        else:
            spatial_z_match = fallback_z_min <= best_pt.Z <= fallback_z_max
            if is_target_level or spatial_z_match:
                is_valid = True
                if not has_any_level:
                    is_orphan = True
            else:
                n_out += 1
                continue

        if not is_valid:
            continue

        n_in += 1
        el_type = link_doc.GetElement(el.GetTypeId())
        t_name = DB.Element.Name.__get__(el_type) if el_type else "Unknown"
        key = (u"[יתום] {}: {}".format(el.Category.Name, t_name) if is_orphan
               else u"{}: {}".format(el.Category.Name, t_name))
        if key not in groups:
            groups[key] = []
        groups[key].append(el)

# אחד קבוצות יתום עם הקבוצה הרגילה של אותו טיפוס אם קיימת
for _orphan_key in [k for k in list(groups.keys()) if k.startswith(u"[יתום] ")]:
    _base_key = _orphan_key[len(u"[יתום] "):]
    if _base_key in groups:
        groups[_base_key].extend(groups.pop(_orphan_key))

if not groups:
    forms.alert(
        u"לא נמצאו אלמנטים בקומה ובאזור שנבחרו.\n"
        u"נסרקו: {} | בתוך האזור: {} | מחוץ: {} | בלי נקודת הכנסה: {}".format(
            n_scanned, n_in, n_out, n_nopt))
    script.exit()

output.print_md(
    u'נמצאו **{}** טיפוסים, **{}** מופעים סה"כ. '
    u'(נסרקו {}, מחוץ לאזור {}, בלי נקודה {})'.format(
        len(groups), sum(len(v) for v in groups.values()),
        n_scanned, n_out, n_nopt))

# --- שלב 3: מיפוי טיפוסים ---
cache = load_json(CACHE_PATH)
elev_cache = load_json(ELEV_CACHE_PATH)
all_local_types = DB.FilteredElementCollector(doc).OfClass(DB.FamilySymbol).ToElements()
local_options = {u"{}: {}".format(t.Family.Name, DB.Element.Name.__get__(t)): t
                 for t in all_local_types}

display_to_key = {}
options_list = []
for key in sorted(groups.keys()):
    clean_key = key.replace(u"[יתום] ", "")
    cached_val = cache.get(clean_key)
    cached_flip = bool(cache.get(clean_key + u"__flip__", False))
    if cached_val and cached_val in local_options:
        flip_ind = u" ↔" if cached_flip else u""
        display_str = u"✅ | {0} ➔ ממופה ל: {1}{2}".format(key, cached_val, flip_ind)
    else:
        display_str = u"⚠ | {0} (דרוש מיפוי!)".format(key)
    display_to_key[display_str] = key
    options_list.append(display_str)

selected_display_strings = forms.SelectFromList.show(
    options_list,
    title=u"SWAPERPRO — בחר אלמנטים להשתלה:",
    multiselect=True)

if not selected_display_strings:
    script.exit()

final_mapping = {}  # key → (FamilySymbol, flip_bool)
for disp_str in selected_display_strings:
    key = display_to_key[disp_str]
    clean_key = key.replace(u"[יתום] ", "")
    if disp_str.startswith(u"✅") and not user_settings.get('edit_mappings'):
        clean_choice = cache.get(clean_key)
        if clean_choice and clean_choice in local_options:
            cached_flip = bool(cache.get(clean_key + u"__flip__",
                                         user_settings.get('flip_180', False)))
            final_mapping[key] = (local_options[clean_choice], cached_flip)
        else:
            # Cached mapping gone — fall through to manual dialog
            disp_str = u"⚠ | {}".format(key)

    if key not in final_mapping:
        all_local_names = sorted(local_options.keys())
        current_mapping = cache.get(clean_key) if disp_str.startswith(u"✅") else None
        current_flip = bool(cache.get(clean_key + u"__flip__",
                                      user_settings.get('flip_180', False)))
        n_instances = len(groups[key])

        choice, flip_bool = show_mapping_dialog(
            clean_key, n_instances, all_local_names, current_mapping, current_flip)

        if choice:
            if choice.startswith(u"✅ [השאר מיפוי נוכחי]"):
                # FIX: guard against cache entry being absent at this point
                clean_choice = cache.get(clean_key)
                if not clean_choice or clean_choice not in local_options:
                    forms.alert(u"המיפוי השמור אינו תקין. דלג על אלמנט זה.")
                    clean_choice = None
            else:
                clean_choice = choice

            if clean_choice and clean_choice in local_options:
                final_mapping[key] = (local_options[clean_choice], flip_bool)
                cache[clean_key] = clean_choice
                cache[clean_key + u"__flip__"] = flip_bool
            else:
                if not forms.alert(u"דילגת על מיפוי זה. האם להמשיך?", ok=True, cancel=True):
                    script.exit()
        else:
            if not forms.alert(u"דילגת על מיפוי זה. האם להמשיך?", ok=True, cancel=True):
                script.exit()

save_json(CACHE_PATH, cache)

# --- שלב 3.2: מיפוי פרמטרים ---
link_params = set()
for el_list in groups.values():
    if el_list:
        for p in el_list[0].Parameters:
            if p.HasValue and p.Definition:
                link_params.add(p.Definition.Name)

link_params_list = [u"-- ללא העתקת נתונים --"] + sorted(list(link_params))
def_source_param = settings.get("source_param", u"-- ללא העתקת נתונים --")
if def_source_param not in link_params_list:
    def_source_param = u"-- ללא העתקת נתונים --"
def_target_param = settings.get("target_param", "Comments")

param_components = [
    Label(u'העתקת נתונים (מעגלים, פאנלים וכו\'):'),
    Label(u'בחר איזה פרמטר להעתיק מהיועץ:'),
    ComboBox('source_param', link_params_list, default=def_source_param),
    RpwSeparator(),
    Label(u'שם הפרמטר המקומי אליו להדביק:'),
    RpwTextBox('target_param', Text=def_target_param),
    RpwSeparator(),
    Button(u'המשך לבקרת גבהים')
]

param_form = FlexForm(u'SWAPERPRO — מיפוי נתונים', param_components)
param_form.show()
if not param_form.values:
    script.exit()

settings.update(param_form.values)
save_json(SETTINGS_PATH, settings)
source_param_name = param_form.values.get("source_param")
target_param_name = param_form.values.get("target_param")
copy_params_flag = (source_param_name != u"-- ללא העתקת נתונים --"
                    and bool(target_param_name))

def _get_source_param_val(el, param_name):
    """קרא ערך פרמטר מהלינק כטקסט.

    כשיש כפילות שם (למשל שני 'Circuit Number') — מעדיף את הפרמטר ה-Shared
    שהיועץ ממלא, במקום הראשון שנמצא.
    """
    if not param_name:
        return u''
    try:
        p = vdc_params.pick_param(el, [param_name], prefer_shared=True)
        if p and p.HasValue:
            return (p.AsString() or p.AsValueString() or u'').strip()
    except Exception:
        pass
    return u''


def _get_circuit_number(el):
    """קרא מספר מעגל מאלמנט בלינק.

    עדיפות ראשונה: הפרמטר המשותף (Shared) בשם 'Circuit Number' שהיועץ ממלא —
    כי בלינקים מסוימים יש שני שדות באותו שם, ורוצים את זה שהיועץ מזין ידנית.
    אם אין Shared כזה, נופלים ל-MEPModel ואז ל-built-in.
    """
    # דרך 0: פרמטר Shared בשם Circuit Number (הרצוי, גם אם יש כפילות שם)
    try:
        sp = vdc_params.pick_shared_param(el, [u'Circuit Number', u'מספר מעגל'])
        if sp is not None and sp.HasValue:
            val = vdc_params.read_value(sp).strip()
            if val:
                return val
    except Exception:
        pass
    # דרך 1: MEPModel → ElectricalSystems (הכי אמין)
    try:
        mep = el.MEPModel
        if mep is not None:
            systems = list(mep.GetElectricalSystems())
            nums = []
            for sys in systems:
                try:
                    cn = sys.CircuitNumber
                    if cn:
                        nums.append(cn)
                except Exception:
                    pass
            if nums:
                return u', '.join(nums)
    except Exception:
        pass
    # דרך 2: built-in parameter
    for bip in [DB.BuiltInParameter.RBS_ELEC_CIRCUIT_NUMBER,
                DB.BuiltInParameter.RBS_ELEC_CIRCUIT_NAME]:
        try:
            p = el.get_Parameter(bip)
            if p and p.HasValue:
                val = (p.AsString() or p.AsValueString() or u'').strip()
                if val:
                    return val
        except Exception:
            pass
    # דרך 3: לפי שם
    for name in [u'Circuit Number', u'מספר מעגל']:
        try:
            p = el.LookupParameter(name)
            if p and p.HasValue:
                val = (p.AsValueString() or p.AsString() or u'').strip()
                if val:
                    return val
        except Exception:
            pass
    return u'-'


# --- שלב 3.5: נתוני גבהים ---
elev_data = {}
for key, (target_type, _flip) in final_mapping.items():
    local_name = DB.Element.Name.__get__(target_type)
    elev_data[key] = {'local_name': local_name, 'instances': []}
    for idx, el in enumerate(groups[key]):
        loc_pt, vis_pt = get_positions(el, transform)
        best_link_pt = loc_pt if loc_pt else vis_pt
        h_val = get_height_param(el)
        if best_link_pt:
            # FIX: when no height param, use Z relative to target level, not absolute world-Z
            if h_val is not None:
                expected_h_ft = h_val + OFFSET_FT
            else:
                expected_h_ft = (best_link_pt.Z - target_elev) + OFFSET_FT
            expected_h_cm = expected_h_ft * 30.48
        else:
            expected_h_cm = 0.0
        elev_data[key]['instances'].append({
            'idx': idx + 1,
            'id': str(eid_int(el.Id)),
            'orig_h_cm': expected_h_cm,
            'circuit': _get_circuit_number(el),
            'param_val': (_get_source_param_val(el, source_param_name)
                          if copy_params_flag else u''),
        })

# --- ממשק WPF לגבהים ---
XAML_ELEV_FORM = u"""<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="SWAPERPRO — שליטת גבהים" Height="680" Width="820"
        WindowStartupLocation="CenterScreen" FlowDirection="RightToLeft">
    <Grid Margin="15">
        <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>
        <StackPanel Grid.Row="0" Margin="0,0,0,10">
            <TextBlock Text="בדיקת גבהים לפני השתלה" FontWeight="Bold" FontSize="16" Margin="0,0,0,5"/>
            <TextBlock Text="השאר ריק כדי לשמור את גובה היועץ, או הזן מספר בסנטימטרים." TextWrapping="Wrap" FontSize="13"/>
            <Separator Margin="0,10,0,0"/>
        </StackPanel>
        <ScrollViewer Grid.Row="1" VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Disabled" Margin="0,0,0,15">
            <StackPanel Name="MainPanel" />
        </ScrollViewer>
        <Button Grid.Row="2" Content="אשר והתחל השתלה" Height="40" FontSize="14" FontWeight="Bold" Click="submit_click"/>
    </Grid>
</Window>"""

temp_xaml_path = os.path.join(tempfile.gettempdir(), "ElecMapper_ElevForm.xaml")
try:
    with io.open(temp_xaml_path, 'w', encoding='utf-8') as f:
        f.write(XAML_ELEV_FORM)

    class ElevationOverrideWindow(forms.WPFWindow):
        def __init__(self, xaml_file_name, data_dict, elev_cache,
                     param_col_header=u'נתון', show_param_col=False):
            forms.WPFWindow.__init__(self, xaml_file_name)
            self.data_dict = data_dict
            self.elev_cache = elev_cache
            self.param_col_header = param_col_header
            self.show_param_col = show_param_col
            self.values = {}
            self.is_cancelled = True
            self.tb_dict = {}
            self._setup_ui()

        def _make_col_headers(self):
            g = Grid()
            col4_hdr = self.param_col_header if self.show_param_col else u'מעגל'
            for w in [170, 90, 190, 130]:
                cd = ColumnDefinition()
                cd.Width = GridLength(w)
                g.ColumnDefinitions.Add(cd)
            g.Margin = Thickness(0, 4, 0, 3)
            for ci, txt in enumerate([u'אלמנט', u'גובה (ס"מ)', u'Comments', col4_hdr]):
                tb = TextBlock()
                tb.Text = txt
                tb.FontWeight = FontWeights.Bold
                tb.FontSize = 11
                tb.Margin = Thickness(4, 0, 4, 0)
                Grid.SetColumn(tb, ci)
                g.Children.Add(tb)
            return g

        def _make_inst_row(self, inst, clean_key):
            orig_h_rounded = round(inst['orig_h_cm'], 1)
            g = Grid()
            for w in [180, 90, 200, 100]:
                cd = ColumnDefinition()
                cd.Width = GridLength(w)
                g.ColumnDefinitions.Add(cd)
            g.Margin = Thickness(0, 2, 0, 2)

            # עמודה 0: מזהה
            id_lbl = TextBlock()
            id_lbl.Text = u'#{} (ID:{})'.format(inst['idx'], inst['id'])
            id_lbl.VerticalAlignment = VerticalAlignment.Center
            id_lbl.FontSize = 11
            id_lbl.Margin = Thickness(4, 0, 4, 0)
            Grid.SetColumn(id_lbl, 0)
            g.Children.Add(id_lbl)

            # עמודה 1: גובה
            orig_h_str = str(orig_h_rounded)
            cached = self.elev_cache.get(clean_key, {}).get(orig_h_str, "")
            h_tb = WpfTextBox()
            h_tb.Text = cached if cached else u'{:.1f}'.format(orig_h_rounded)
            h_tb.Margin = Thickness(4, 1, 4, 1)
            h_tb.VerticalAlignment = VerticalAlignment.Center
            Grid.SetColumn(h_tb, 1)
            g.Children.Add(h_tb)

            # עמודה 2: Comments (טוען מהקאש לפי טיפוס)
            c_tb = WpfTextBox()
            c_tb.Text = self.elev_cache.get(clean_key, {}).get(u'__comment__', u'')
            c_tb.Margin = Thickness(4, 1, 4, 1)
            c_tb.VerticalAlignment = VerticalAlignment.Center
            Grid.SetColumn(c_tb, 2)
            g.Children.Add(c_tb)

            # עמודה 3: param עריכה (אם copy_params פעיל) או מעגל קריאה בלבד
            if self.show_param_col:
                pv_tb = WpfTextBox()
                pv_tb.Text = inst.get('param_val', u'')
                pv_tb.Margin = Thickness(4, 1, 4, 1)
                pv_tb.VerticalAlignment = VerticalAlignment.Center
                Grid.SetColumn(pv_tb, 3)
                g.Children.Add(pv_tb)
                self.tb_dict[u'id_{}_pv'.format(inst['id'])] = pv_tb
            else:
                circ_lbl = TextBlock()
                circ_lbl.Text = inst.get('circuit', u'-')
                circ_lbl.VerticalAlignment = VerticalAlignment.Center
                circ_lbl.FontSize = 11
                circ_lbl.Margin = Thickness(4, 0, 4, 0)
                Grid.SetColumn(circ_lbl, 3)
                g.Children.Add(circ_lbl)

            self.tb_dict[u'id_{}_h'.format(inst['id'])] = h_tb
            self.tb_dict[u'id_{}_c'.format(inst['id'])] = c_tb
            return g

        def _setup_ui(self):
            for key, data in self.data_dict.items():
                local_name = data['local_name']
                clean_key = key.replace(u"[יתום] ", "")
                tb_title = TextBlock()
                tb_title.Text = u"טיפוס: {} ➔ {}".format(clean_key, local_name)
                tb_title.FontWeight = FontWeights.Bold
                tb_title.FontSize = 14
                tb_title.Margin = Thickness(0, 15, 0, 4)
                self.MainPanel.Children.Add(tb_title)
                if u"יתום" in key:
                    err_lbl = TextBlock()
                    err_lbl.Text = u"אלמנט שבור ביועץ — חובה להזין גובה ידנית!"
                    err_lbl.Foreground = Brushes.Red
                    err_lbl.Margin = Thickness(0, 0, 0, 4)
                    self.MainPanel.Children.Add(err_lbl)
                self.MainPanel.Children.Add(self._make_col_headers())
                for inst in data['instances']:
                    self.MainPanel.Children.Add(self._make_inst_row(inst, clean_key))
                sep = WpfSeparator()
                sep.Margin = Thickness(0, 8, 0, 0)
                self.MainPanel.Children.Add(sep)

        def submit_click(self, sender, args):
            for k, tb in self.tb_dict.items():
                self.values[k] = tb.Text
            self.is_cancelled = False
            self.Close()

    elev_form = ElevationOverrideWindow(
        temp_xaml_path, elev_data, elev_cache,
        param_col_header=source_param_name if copy_params_flag else u'מעגל',
        show_param_col=copy_params_flag)
    elev_form.ShowDialog()
finally:
    try:
        os.remove(temp_xaml_path)
    except Exception:
        pass

if elev_form.is_cancelled:
    script.exit()

elevation_overrides = elev_form.values

# שמור comments לקאש לפי טיפוס — ייטענו אוטומטית לדירה הבאה
for _key, _data in elev_data.items():
    _clean = _key.replace(u"[יתום] ", "")
    for _inst in _data['instances']:
        _cv = elevation_overrides.get(u'id_{}_c'.format(_inst['id']), u'')
        if _cv and _cv.strip():
            if _clean not in elev_cache:
                elev_cache[_clean] = {}
            elev_cache[_clean][u'__comment__'] = _cv.strip()
            break  # מספיק לשמור ערך ראשון לא-ריק לטיפוס
save_json(ELEV_CACHE_PATH, elev_cache)
output.print_md(u"---")
output.print_md(u"## מתחיל תהליך השתלה...")
error_log = {}

# --- שלב 4: ביצוע ---

with revit.Transaction("SWAPERPRO"):
    count = 0
    skipped_count = 0
    no_pt_count = 0
    new_element_ids = []
    total_jobs = sum(len(v) for k, v in groups.items() if k in final_mapping)
    done = 0

    for key, (target_type, type_flip) in final_mapping.items():
        if not target_type.IsActive:
            target_type.Activate()

        output.print_md(u"### ממפה: {}{}".format(key, u" ↔" if type_flip else u""))
        clean_key = key.replace(u"[יתום] ", "")

        existing_pts = []
        if user_settings.get('prevent_duplicates') and target_type.Category:
            # Guard against duplicates of THIS target type only — not the whole
            # category — so electrical lights aren't skipped just because an
            # unrelated (e.g. architectural) fixture already sits at the same
            # spot. Re-running still prevents real duplicates (same type there).
            existing_els = (DB.FilteredElementCollector(doc)
                            .OfCategoryId(target_type.Category.Id)
                            .WhereElementIsNotElementType()
                            .ToElements())
            for ex_el in existing_els:
                try:
                    if ex_el.GetTypeId() != target_type.Id:
                        continue
                except Exception:
                    continue
                l_pt = get_local_pos(ex_el)
                if l_pt:
                    existing_pts.append(l_pt)

        # FIX: collect rotation jobs, apply after single Regenerate per type group
        pending_rotations = []  # (new_el, tgt_facing_xy, tgt_hand_xy)

        for idx, el in enumerate(groups[key]):
            done += 1
            output.update_progress(done, total_jobs)
            try:
                loc_pt, vis_pt = get_positions(el, transform)
                best_link_pt = loc_pt if loc_pt else vis_pt
                if not best_link_pt:
                    no_pt_count += 1
                    continue
                final_pos = best_link_pt

                # בדוק כפילויות רק אם יש נקודת מיקום אמיתית (לא fallback ל-sb_center)
                if user_settings.get('prevent_duplicates') and best_link_pt:
                    if any(is_dup(pt, final_pos) for pt in existing_pts):
                        skipped_count += 1
                        continue

                try:
                    new_el = doc.Create.NewFamilyInstance(
                        final_pos, target_type, target_level,
                        DB.Structure.StructuralType.NonStructural)
                except Exception:
                    new_el = doc.Create.NewFamilyInstance(
                        final_pos, target_type, DB.XYZ.BasisX, target_level,
                        DB.Structure.StructuralType.NonStructural)

                # FIX: register immediately so element is counted/selected
                # even if post-placement steps (height, params, rotation) fail
                count += 1
                new_element_ids.append(new_el.Id)
                if user_settings.get('prevent_duplicates'):
                    existing_pts.append(final_pos)

                # Height + Comments
                el_id_str = str(eid_int(el.Id))
                user_override_cm = elevation_overrides.get(u'id_{}_h'.format(el_id_str), "")
                user_comments = elevation_overrides.get(u'id_{}_c'.format(el_id_str), "")

                h_val = get_height_param(el)
                if best_link_pt:
                    # FIX: use Z relative to target floor, not absolute world-Z.
                    # A param height of ~0 is unreliable for orphan elements
                    # (e.g. ceiling lights with no level -> "Elevation from
                    # Level" reads 0 while the fixture is actually at the
                    # ceiling). In that case fall back to the geometric height,
                    # which is correct for both leveled and orphan elements.
                    geo_h = (best_link_pt.Z - target_elev)
                    if h_val is not None and abs(h_val) > 0.05:
                        orig_h_ft = h_val + OFFSET_FT
                    else:
                        orig_h_ft = geo_h + OFFSET_FT
                else:
                    orig_h_ft = h_val if h_val is not None else 0.0

                orig_h_cm = round(orig_h_ft * 30.48, 1)
                orig_h_str = str(orig_h_cm)

                if user_override_cm and user_override_cm.strip():
                    if clean_key not in elev_cache:
                        elev_cache[clean_key] = {}
                    elev_cache[clean_key][orig_h_str] = user_override_cm.strip()
                    try:
                        final_h = float(user_override_cm) / 30.48
                    except ValueError:
                        final_h = orig_h_ft
                else:
                    final_h = orig_h_ft

                # ASRV-H / ASRV-H-LI על המשפחה המקומית הם ממדים פנימיים, לא גובה הרכבה.
                # תמיד מגדירים גובה דרך "Elevation from Level" על האלמנט המקומי.
                _LOCAL_H_PARAMS = ["Elevation from Level", "Offset"]
                _h_set_pn = None
                for pn in _LOCAL_H_PARAMS:
                    p_target = new_el.LookupParameter(pn)
                    if p_target and not p_target.IsReadOnly:
                        p_target.Set(final_h)
                        _h_set_pn = pn
                        break

                # Comments
                if user_comments and user_comments.strip():
                    try:
                        p_comm = new_el.get_Parameter(DB.BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
                        if p_comm and not p_comm.IsReadOnly:
                            p_comm.Set(user_comments.strip())
                    except Exception:
                        pass

                if copy_params_flag:
                    try:
                        # ערך מהטופס (ערוך ע"י המשתמש) — מחליף העתקה ישירה מהלינק
                        pv_override = elevation_overrides.get(
                            u'id_{}_pv'.format(el_id_str), u'').strip()
                        p_local_data = new_el.LookupParameter(target_param_name)
                        if p_local_data and not p_local_data.IsReadOnly:
                            if pv_override:
                                if p_local_data.StorageType == DB.StorageType.String:
                                    p_local_data.Set(pv_override)
                            else:
                                # fallback: העתק ישירות מהלינק אם הטופס ריק
                                # (מעדיף את הפרמטר ה-Shared כשיש כפילות שם)
                                p_link_data = vdc_params.pick_param(
                                    el, [source_param_name], prefer_shared=True)
                                if p_link_data and p_link_data.HasValue:
                                    if p_local_data.StorageType == DB.StorageType.String:
                                        val = p_link_data.AsString() or p_link_data.AsValueString()
                                        if val:
                                            p_local_data.Set(val)
                                    elif p_local_data.StorageType == p_link_data.StorageType:
                                        if p_link_data.StorageType == DB.StorageType.Double:
                                            p_local_data.Set(p_link_data.AsDouble())
                                        elif p_link_data.StorageType == DB.StorageType.Integer:
                                            p_local_data.Set(p_link_data.AsInteger())
                    except Exception:
                        pass

                # Queue rotation — Facing ואז Hand, אחרי Regenerate; ציר = Location של המופע החדש
                tgt_facing = None
                tgt_hand = None
                if hasattr(el, 'FacingOrientation') and hasattr(new_el, 'FacingOrientation'):
                    tgt_facing = _xy_unit(transform.OfVector(el.FacingOrientation))
                    if tgt_facing and type_flip:
                        tgt_facing = tgt_facing.Negate()
                if hasattr(el, 'HandOrientation'):
                    tgt_hand = _xy_unit(transform.OfVector(el.HandOrientation))
                    if tgt_hand and type_flip:
                        tgt_hand = tgt_hand.Negate()
                if tgt_facing:
                    pending_rotations.append((new_el, tgt_facing, tgt_hand))

            except Exception as e:
                err_msg = str(e).split('\n')[0]
                output.print_html(
                    u'<span style="color:red;">שגיאה במופע ID {}: {}</span>'.format(
                        eid_int(el.Id), err_msg))
                error_log[err_msg] = error_log.get(err_msg, 0) + 1

        # FIX: single Regenerate per type group instead of one per element
        if pending_rotations:
            doc.Regenerate()
            for new_el, tgt_xy, tgt_hand in pending_rotations:
                try:
                    rot_pos = None
                    loc = new_el.Location
                    if loc and hasattr(loc, "Point") and loc.Point:
                        rot_pos = loc.Point
                    if not rot_pos:
                        continue
                    cur_fwd = new_el.FacingOrientation.Normalize()
                    cur_xy = _xy_unit(cur_fwd)
                    if not cur_xy:
                        continue
                    cross_z = cur_xy.X * tgt_xy.Y - cur_xy.Y * tgt_xy.X
                    dot = max(-1.0, min(1.0, cur_xy.DotProduct(tgt_xy)))
                    angle = math.acos(dot)
                    if cross_z < 0:
                        angle = -angle
                    if abs(angle) > 0.001:
                        axis = DB.Line.CreateBound(rot_pos, rot_pos + DB.XYZ.BasisZ)
                        DB.ElementTransformUtils.RotateElement(
                            doc, new_el.Id, axis, angle)
                except Exception as e:
                    err_msg = str(e).split('\n')[0]
                    output.print_html(
                        u'<span style="color:orange;">⚠ סיבוב נכשל ID {}: {}</span>'.format(
                            eid_int(new_el.Id), err_msg))
            doc.Regenerate()
            for new_el, tgt_xy, tgt_hand in pending_rotations:
                if tgt_hand is None:
                    continue
                try:
                    if hasattr(new_el, 'CanFlipHand') and not new_el.CanFlipHand:
                        continue
                    cur_h = _xy_unit(new_el.HandOrientation)
                    if not cur_h:
                        continue
                    if cur_h.DotProduct(tgt_hand) < -0.1:
                        new_el.flipHand()
                except Exception as e:
                    err_msg = str(e).split('\n')[0]
                    output.print_html(
                        u'<span style="color:orange;">⚠ שיקוף Hand נכשל ID {}: {}</span>'.format(
                            eid_int(new_el.Id), err_msg))

save_json(ELEV_CACHE_PATH, elev_cache)

if new_element_ids:
    from System.Collections.Generic import List
    id_list = List[DB.ElementId](new_element_ids)
    revit.uidoc.Selection.SetElementIds(id_list)

output.print_md(u"---")
summary = u"## סיכום:\n**נוצרו (ונבחרו):** {} מופעים.".format(count)
if scope_box:
    summary += u"\n**דירה:** סינון לפי Scope Box (נקודת הכנסה בנפח)."
flipped_types = [k for k, (_, f) in final_mapping.items() if f]
if flipped_types:
    summary += u"\n**היפוך ↔:** {}.".format(u", ".join(flipped_types))
if skipped_count:
    summary += u"\n**דולגו (כפילות):** {} מופעים.".format(skipped_count)
if no_pt_count:
    summary += u"\n**דולגו (ללא נקודת הכנסה):** {} מופעים — אלמנטים ביועץ עם BBox בלבד.".format(no_pt_count)
if error_log:
    summary += u"\n**שגיאות:** {}".format(
        u", ".join(u"{} (x{})".format(k, v) for k, v in error_log.items()))
output.print_md(summary)
