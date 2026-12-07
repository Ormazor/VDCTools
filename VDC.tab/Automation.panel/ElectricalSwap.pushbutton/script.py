# -*- coding: utf-8 -*-
__title__ = "Link Mapper V18.14"
__doc__ = "סינון תלת-מימדי אבסולוטי לפי Scope Box (חותך מוחלט X,Y,Z)"

from pyrevit import forms, revit, DB, script
import math
import json
import os
import tempfile
import io 
import clr

# טעינת ספריות ליבת הממשק של Windows (WPF)
clr.AddReference('PresentationFramework')
clr.AddReference('PresentationCore')
from System.Windows import Thickness, FontWeights, HorizontalAlignment
from System.Windows.Media import Brushes 
from System.Windows.Controls import TextBlock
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
doc_title = doc.Title 
output = script.get_output()
OFFSET_FT = 4.0 / 30.48


def _iv(eid):
    """ElementId -> int on every Revit version.
    Revit 2024+ has .Value; .IntegerValue was removed in Revit 2026."""
    try:
        return eid.Value
    except AttributeError:
        return getattr(eid, "IntegerValue")


# --- מערכת זיכרון חזקה ב-APPDATA ---
APPDATA = os.getenv('APPDATA')
CONFIG_DIR = os.path.join(APPDATA, "PyRevit_LinkMapper")
if not os.path.exists(CONFIG_DIR): 
    os.makedirs(CONFIG_DIR)

CACHE_PATH = os.path.join(CONFIG_DIR, "cache_{}.json".format(doc_title))
ELEV_CACHE_PATH = os.path.join(CONFIG_DIR, "elev_cache_{}.json".format(doc_title))
SETTINGS_PATH = os.path.join(CONFIG_DIR, "settings_{}.json".format(doc_title))

def load_json(path):
    if os.path.exists(path):
        try:
            with io.open(path, 'r', encoding='utf-8') as f: 
                return json.load(f)
        except: 
            return {}
    return {}

def save_json(path, data):
    try:
        with io.open(path, 'w', encoding='utf-8') as f: 
            json.dump(data, f)
    except: 
        pass

# --- פונקציית מיקום מאוחדת ---
def get_positions(el, transform=None):
    loc_pt = None
    if hasattr(el.Location, "Point") and el.Location.Point:
        loc_pt = transform.OfPoint(el.Location.Point) if transform else el.Location.Point
    elif hasattr(el.Location, "Curve") and el.Location.Curve:
        loc_pt = transform.OfPoint(el.Location.Curve.Evaluate(0.5, True)) if transform else el.Location.Curve.Evaluate(0.5, True)

    bbox = el.get_BoundingBox(None)
    if bbox:
        if transform:
            min_pt = transform.OfPoint(bbox.Min)
            max_pt = transform.OfPoint(bbox.Max)
            vis_pt = DB.XYZ((min_pt.X + max_pt.X)/2.0, (min_pt.Y + max_pt.Y)/2.0, (min_pt.Z + max_pt.Z)/2.0)
        else:
            vis_pt = DB.XYZ((bbox.Min.X + bbox.Max.X)/2.0, (bbox.Min.Y + bbox.Max.Y)/2.0, (bbox.Min.Z + bbox.Max.Z)/2.0)
    else:
        vis_pt = None

    return loc_pt, vis_pt

def get_local_pos(el):
    if hasattr(el.Location, "Point") and el.Location.Point:
        return el.Location.Point
    elif hasattr(el.Location, "Curve") and el.Location.Curve:
        return el.Location.Curve.Evaluate(0.5, True)
    bbox = el.get_BoundingBox(None)
    if bbox:
        return (bbox.Min + bbox.Max) / 2.0
    return DB.XYZ.Zero

def is_dup(pt1, pt2):
    if not pt1 or not pt2: return False
    xy_dist = math.sqrt((pt1.X - pt2.X)**2 + (pt1.Y - pt2.Y)**2)
    z_dist = abs(pt1.Z - pt2.Z)
    return (xy_dist < 0.65) and (z_dist < 4.0)

# --- שלב 1: חלון הגדרות מאוחד ---
settings = load_json(SETTINGS_PATH)

def get_setup():
    all_links = DB.FilteredElementCollector(doc).OfClass(DB.RevitLinkInstance).ToElements()
    link_dict = {DB.Element.Name.__get__(l): l for l in all_links}
    
    levels = {l.Name: l for l in DB.FilteredElementCollector(doc).OfClass(DB.Level).ToElements()}
    sbs = {DB.Element.Name.__get__(s): s for s in DB.FilteredElementCollector(doc).OfCategory(DB.BuiltInCategory.OST_VolumeOfInterest)}
    sb_names = ["-- כל הקומה (ללא סקופ בוקס) --"] + sorted(sbs.keys())

    def_link = settings.get("link_name") if settings.get("link_name") in link_dict else (list(link_dict.keys())[0] if link_dict else "")
    def_lvl = settings.get("level_name") if settings.get("level_name") in levels else (list(levels.keys())[0] if levels else "")
    def_sb = settings.get("scope_name") if settings.get("scope_name") in sb_names else sb_names[0]
    
    def_flip = settings.get("flip_180", True)
    def_prevent_dup = settings.get("prevent_duplicates", True)
    def_orphans = settings.get("include_orphans", True)

    components = [
        Label('1. בחר לינק יועץ:'),
        ComboBox('link_name', sorted(link_dict.keys()), default=def_link),
        
        Label('2. בחר קומת יעד:'),
        ComboBox('level_name', sorted(levels.keys()), default=def_lvl),
        
        Label('3. בחר אזור / דירה (Scope Box):'),
        ComboBox('scope_name', sb_names, default=def_sb),
        
        RpwSeparator(),
        CheckBox('prevent_duplicates', '🚫 מנע כפילויות חכמות', default=def_prevent_dup),
        CheckBox('include_orphans', '⚠️ הקפץ אלמנטים "יתומים" (ללא מיקום)', default=def_orphans),
        CheckBox('flip_180', '🔄 הפוך כיוון אלמנטים (180 מעלות)', default=def_flip),
        CheckBox('edit_mappings', '✏️ אפשר עריכת מיפויים שכבר נשמרו', default=False),
        CheckBox('clear_cache', '🗑️ נקה זיכרון מיפויים וגבהים (התחל מחדש)', default=False),
        RpwSeparator(),
        Button('המשך לשלב המיפוי')
    ]
    
    form = FlexForm('הגדרות השתלה - Link Mapper', components)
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
transform = link_inst.GetTotalTransform()

if user_settings.get('clear_cache'):
    save_json(CACHE_PATH, {})
    save_json(ELEV_CACHE_PATH, {})
    forms.alert("זיכרון המיפויים והגבהים נוקה בהצלחה.")

# --- חישוב טווח הגבהים (כגיבוי בלבד) ---
sorted_levels = sorted(all_levels, key=lambda l: l.Elevation)
target_elev = target_level.Elevation
upper_elev = target_elev + (4.0 / 0.3048) 

for i, lvl in enumerate(sorted_levels):
    if lvl.Id == target_level.Id:
        if i + 1 < len(sorted_levels):
            upper_elev = sorted_levels[i+1].Elevation
        break

# --- שלב 2: מנוע לייזר (100% מסתמך על 3D Scope Box) ---
categories = [
    DB.BuiltInCategory.OST_ElectricalFixtures, 
    DB.BuiltInCategory.OST_LightingFixtures, 
    DB.BuiltInCategory.OST_LightingDevices,
    DB.BuiltInCategory.OST_DataDevices,
    DB.BuiltInCategory.OST_CommunicationDevices,
    DB.BuiltInCategory.OST_SecurityDevices,
    DB.BuiltInCategory.OST_FireAlarmDevices
]

groups = {}
for cat in categories:
    for el in DB.FilteredElementCollector(link_doc).OfCategory(cat).WhereElementIsNotElementType():
        
        loc_pt, vis_pt = get_positions(el, transform)
        best_pt = loc_pt if loc_pt else vis_pt
        
        # 1. בדיקת פרמטר קומה (לצורך זיהוי יתומים וללא סקופ בוקס)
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

        if scope_box:
            if best_pt:
                # יש סקופ בוקס ויש לאלמנט מיקום: בדיקת 3D אבסולוטית
                sb_bbox = scope_box.get_BoundingBox(None)
                tol = 0.1 # טולרנס של 3 ס"מ (0.1 רגל)
                
                in_x = (sb_bbox.Min.X - tol) <= best_pt.X <= (sb_bbox.Max.X + tol)
                in_y = (sb_bbox.Min.Y - tol) <= best_pt.Y <= (sb_bbox.Max.Y + tol)
                in_z = (sb_bbox.Min.Z - tol) <= best_pt.Z <= (sb_bbox.Max.Z + tol)
                
                if in_x and in_y and in_z:
                    is_valid = True
                else:
                    continue # נזרק לפח. חרג מהדירה.
            else:
                # יש סקופ בוקס, אבל לאלמנט אין שום גיאומטריה (שבור לחלוטין)
                if user_settings.get('include_orphans') and is_target_level:
                    is_valid = True
                    is_orphan = True
                else:
                    continue
        else:
            # אין סקופ בוקס - הסתמכות על קומה או חיתוך גובה
            z_min = target_elev - 1.64 
            z_max = upper_elev + 3.28 
            spatial_z_match = (z_min <= best_pt.Z <= z_max) if best_pt else False
            
            if is_target_level or spatial_z_match:
                is_valid = True
            elif not has_any_level and user_settings.get('include_orphans'):
                is_valid = True
                is_orphan = True

        if not is_valid:
            continue
            
        el_type = link_doc.GetElement(el.GetTypeId())
        t_name = DB.Element.Name.__get__(el_type) if el_type else "Unknown"
        
        key = "⚠️ [יתום/שבור] {}: {}".format(el.Category.Name, t_name) if is_orphan else "{}: {}".format(el.Category.Name, t_name)
        if key not in groups: 
            groups[key] = []
        groups[key].append(el)

if not groups:
    forms.alert("לא נמצאו אלמנטים בקומה ובאזור שנבחרו.")
    script.exit()

# --- שלב 3: ממשק בחירה שקוף וחכם ---
cache = load_json(CACHE_PATH)
elev_cache = load_json(ELEV_CACHE_PATH)
all_local_types = DB.FilteredElementCollector(doc).OfClass(DB.FamilySymbol).ToElements()
local_options = {"{}: {}".format(t.Family.Name, DB.Element.Name.__get__(t)): t for t in all_local_types}

display_to_key = {}
options_list = []

for key in sorted(groups.keys()):
    clean_key = key.replace("⚠️ [יתום/שבור] ", "")
    cached_val = cache.get(clean_key)
    
    if cached_val and cached_val in local_options:
        display_str = u"✅ | {0} ➔ ממופה ל: {1}".format(key, cached_val)
    else:
        display_str = u"⚠️ | {0} (דרוש מיפוי!)".format(key)
        
    display_to_key[display_str] = key
    options_list.append(display_str)

selected_display_strings = forms.SelectFromList.show(
    options_list, 
    title="נמצאו האלמנטים הבאים. סמן מה תרצה להשתיל:", 
    multiselect=True
)

if not selected_display_strings: 
    script.exit()

final_mapping = {}
for disp_str in selected_display_strings:
    key = display_to_key[disp_str]
    clean_key = key.replace("⚠️ [יתום/שבור] ", "")
    
    if disp_str.startswith(u"✅") and not user_settings.get('edit_mappings'):
        clean_choice = cache.get(clean_key)
        final_mapping[key] = local_options[clean_choice]
    else:
        local_names_list = sorted(local_options.keys())
        
        if disp_str.startswith(u"✅"):
            cached_val = cache.get(clean_key)
            if cached_val in local_names_list:
                local_names_list.remove(cached_val)
                local_names_list.insert(0, u"✅ [השאר מיפוי נוכחי] ➔ " + cached_val)

        choice = forms.SelectFromList.show(
            local_names_list,
            title="בחר מיפוי עבור אלמנט מהלינק:\n" + clean_key,
            button_name="שמור מיפוי זה",
            multiselect=False
        )
        
        if choice:
            if choice.startswith(u"✅"):
                clean_choice = cache.get(clean_key)
            else:
                clean_choice = choice
                
            final_mapping[key] = local_options[clean_choice]
            cache[clean_key] = clean_choice  
        else:
            if not forms.alert("דילגת על מיפוי זה. האם להמשיך הלאה בלעדיו?", ok=True, cancel=True): 
                script.exit()

save_json(CACHE_PATH, cache)

# --- שלב 3.2: מיפוי נתונים ופרמטרים דינמי ---
link_params = set()
for el_list in groups.values():
    if el_list:
        sample_el = el_list[0]
        for p in sample_el.Parameters:
            if p.HasValue and p.Definition:
                link_params.add(p.Definition.Name)

link_params_list = ["-- ללא העתקת נתונים --"] + sorted(list(link_params))

def_source_param = settings.get("source_param", "-- ללא העתקת נתונים --")
if def_source_param not in link_params_list:
    def_source_param = "-- ללא העתקת נתונים --"

def_target_param = settings.get("target_param", "Comments")

param_components = [
    Label('העתקת נתונים (מעגלים, פאנלים וכו\'):'),
    Label('בחר איזה פרמטר להעתיק מהיועץ:'),
    ComboBox('source_param', link_params_list, default=def_source_param),
    RpwSeparator(),
    Label('הקלד את שם הפרמטר המקומי אליו תרצה להדביק:'),
    RpwTextBox('target_param', Text=def_target_param),
    RpwSeparator(),
    Button('המשך לבקרת גבהים')
]

param_form = FlexForm('מיפוי נתונים - Link Mapper', param_components)
param_form.show()

if not param_form.values:
    script.exit()

settings.update(param_form.values)
save_json(SETTINGS_PATH, settings)

source_param_name = param_form.values.get("source_param")
target_param_name = param_form.values.get("target_param")
copy_params_flag = source_param_name != "-- ללא העתקת נתונים --" and bool(target_param_name)

# --- עיבוד נתונים לשלב 3.5 ---
elev_data = {}
for key, target_type in final_mapping.items():
    local_name = DB.Element.Name.__get__(target_type)
    elev_data[key] = {'local_name': local_name, 'instances': []}
    
    for idx, el in enumerate(groups[key]):
        loc_pt, vis_pt = get_positions(el, transform)
        best_link_pt = loc_pt if loc_pt else vis_pt

        p_src = ["ASRV-H-LI", "ASRV-H", "Elevation from Level", "Offset"]
        h_val = None
        for ps in p_src:
            p_link = el.LookupParameter(ps)
            if p_link and p_link.HasValue:
                h_val = p_link.AsDouble()
                break
                
        if best_link_pt:
            expected_h_ft = (h_val if h_val is not None else best_link_pt.Z) + OFFSET_FT
            expected_h_cm = expected_h_ft * 30.48 
        else:
            expected_h_cm = 0.0

        elev_data[key]['instances'].append({
            'idx': idx + 1,
            'id': str(_iv(el.Id)),
            'orig_h_cm': expected_h_cm
        })

# --- שלב 3.5: מסך WPF מותאם אישית ---
XAML_ELEV_FORM = u"""<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="שליטת גבהים פרטנית - Link Mapper" Height="650" Width="550"
        WindowStartupLocation="CenterScreen" FlowDirection="RightToLeft">
    <Grid Margin="15">
        <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>
        
        <StackPanel Grid.Row="0" Margin="0,0,0,10">
            <TextBlock Text="בדיקת גבהים פרטנית לפני השתלה" FontWeight="Bold" FontSize="16" Margin="0,0,0,5"/>
            <TextBlock Text="השאר ריק כדי לשמור על גובה היועץ המקורי, או הזן מספר (בסנטימטרים) כדי לאלץ גובה חדש. המערכת תזכור את בחירותיך לפעם הבאה." TextWrapping="Wrap" FontSize="14"/>
            <Separator Margin="0,10,0,0"/>
        </StackPanel>

        <ScrollViewer Grid.Row="1" VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Disabled" Margin="0,0,0,15">
            <StackPanel Name="MainPanel" />
        </ScrollViewer>

        <Button Grid.Row="2" Content="אשר והתחל השתלה" Height="40" FontSize="14" FontWeight="Bold" Click="submit_click"/>
    </Grid>
</Window>"""

temp_xaml_path = os.path.join(tempfile.gettempdir(), "LinkMapper_ElevForm.xaml")
with io.open(temp_xaml_path, 'w', encoding='utf-8') as f:
    f.write(XAML_ELEV_FORM)

class ElevationOverrideWindow(forms.WPFWindow):
    def __init__(self, xaml_file_name, data_dict, elev_cache):
        forms.WPFWindow.__init__(self, xaml_file_name)
        self.data_dict = data_dict
        self.elev_cache = elev_cache
        self.values = {}
        self.is_cancelled = True
        self.tb_dict = {}
        self._setup_ui()
        
    def _setup_ui(self):
        for key, data in self.data_dict.items():
            local_name = data['local_name']
            clean_key = key.replace("⚠️ [יתום/שבור] ", "")
            
            tb_title = TextBlock()
            tb_title.Text = u"🔘 טיפוס מהלינק: {} ➔ ישותל כ: {}".format(clean_key, local_name)
            tb_title.FontWeight = FontWeights.Bold
            tb_title.FontSize = 14
            tb_title.Margin = Thickness(0, 15, 0, 5)
            self.MainPanel.Children.Add(tb_title)
            
            if "⚠️" in key:
                err_lbl = TextBlock()
                err_lbl.Text = u"❌ אלמנט שבור ביועץ - חובה להזין גובה ידנית!"
                err_lbl.Foreground = Brushes.Red
                err_lbl.Margin = Thickness(0, 0, 0, 5)
                self.MainPanel.Children.Add(err_lbl)
            
            for inst in data['instances']:
                orig_h_rounded = round(inst['orig_h_cm'], 1)
                
                lbl = TextBlock()
                lbl.Text = u"      🔸 מופע מס' {} (ID יועץ: {}) | גובה מקורי: {:.1f} ס\"מ".format(inst['idx'], inst['id'], orig_h_rounded)
                lbl.Margin = Thickness(0, 5, 0, 2)
                self.MainPanel.Children.Add(lbl)
                
                tb = WpfTextBox()
                tb.Margin = Thickness(25, 0, 0, 15)
                tb.Width = 120
                tb.HorizontalAlignment = HorizontalAlignment.Right
                
                orig_h_str = str(orig_h_rounded)
                cached_override = self.elev_cache.get(clean_key, {}).get(orig_h_str, "")
                tb.Text = cached_override
                
                self.MainPanel.Children.Add(tb)
                self.tb_dict["id_{}".format(inst['id'])] = tb
                
            sep = WpfSeparator()
            sep.Margin = Thickness(0, 10, 0, 0)
            self.MainPanel.Children.Add(sep)

    def submit_click(self, sender, args):
        for k, tb in self.tb_dict.items():
            self.values[k] = tb.Text
        self.is_cancelled = False
        self.Close()

elev_form = ElevationOverrideWindow(temp_xaml_path, elev_data, elev_cache)
elev_form.ShowDialog()

if elev_form.is_cancelled:
    script.exit()

elevation_overrides = elev_form.values
output.print_md("---")
output.print_md("# 🚀 מתחיל תהליך השתלה...")
error_log = {}

# --- שלב 4: ביצוע ---
sb_center = DB.XYZ.Zero
if scope_box:
    sb_bbox = scope_box.get_BoundingBox(None)
    if sb_bbox:
        sb_center = (sb_bbox.Min + sb_bbox.Max) / 2.0

with revit.Transaction("Link Mapper Final Execution"):
    count = 0
    skipped_count = 0
    new_element_ids = [] 
    
    for key, target_type in final_mapping.items():
        if not target_type.IsActive: 
            target_type.Activate()
            
        output.print_md("### ממפה: {}".format(key))
        clean_key = key.replace("⚠️ [יתום/שבור] ", "")
        
        existing_pts = []
        if user_settings.get('prevent_duplicates') and target_type.Category:
            existing_els = DB.FilteredElementCollector(doc).OfCategoryId(target_type.Category.Id).WhereElementIsNotElementType().ToElements()
            for ex_el in existing_els:
                l_pt = get_local_pos(ex_el)
                if l_pt: existing_pts.append(l_pt)
        
        for idx, el in enumerate(groups[key]):
            try:
                loc_pt, vis_pt = get_positions(el, transform)
                best_link_pt = loc_pt if loc_pt else vis_pt
                final_pos = best_link_pt if best_link_pt else sb_center
                
                # --- מניעת כפילויות מתוקנת (is_dup) ---
                is_duplicate = False
                if user_settings.get('prevent_duplicates'):
                    for pt in existing_pts:
                        if is_dup(pt, final_pos):
                            is_duplicate = True
                            break
                if is_duplicate:
                    skipped_count += 1
                    continue
                # ------------------------------

                try:
                    new_el = doc.Create.NewFamilyInstance(final_pos, target_type, target_level, DB.Structure.StructuralType.NonStructural)
                except:
                    new_el = doc.Create.NewFamilyInstance(final_pos, target_type, DB.XYZ.BasisX, target_level, DB.Structure.StructuralType.NonStructural)
                
                el_id_str = str(_iv(el.Id))
                tb_key = "id_{}".format(el_id_str)
                user_override_cm = elevation_overrides.get(tb_key, "")
                
                h_val = None
                p_src = ["ASRV-H-LI", "ASRV-H", "Elevation from Level", "Offset"]
                for ps in p_src:
                    p_link = el.LookupParameter(ps)
                    if p_link and p_link.HasValue:
                        h_val = p_link.AsDouble()
                        break
                
                if best_link_pt:
                    orig_h_ft = (h_val if h_val is not None else best_link_pt.Z) + OFFSET_FT
                else:
                    orig_h_ft = h_val if h_val is not None else 0.0
                    
                orig_h_cm = round(orig_h_ft * 30.48, 1)
                orig_h_str = str(orig_h_cm)

                if user_override_cm and user_override_cm.strip() != "":
                    if clean_key not in elev_cache:
                        elev_cache[clean_key] = {}
                    elev_cache[clean_key][orig_h_str] = user_override_cm.strip()
                    
                    try:
                        final_h = float(user_override_cm) / 30.48
                    except ValueError:
                        final_h = orig_h_ft
                else:
                    final_h = orig_h_ft
                
                for pn in ["ASRV-H-LI", "ASRV-H", "Elevation from Level", "Offset"]:
                    p_target = new_el.LookupParameter(pn)
                    if p_target and not p_target.IsReadOnly: 
                        p_target.Set(final_h)
                
                if copy_params_flag:
                    try:
                        p_link_data = el.LookupParameter(source_param_name)
                        p_local_data = new_el.LookupParameter(target_param_name)
                        
                        if p_link_data and p_link_data.HasValue and p_local_data and not p_local_data.IsReadOnly:
                            if p_local_data.StorageType == DB.StorageType.String:
                                val = p_link_data.AsString()
                                if not val:
                                    val = p_link_data.AsValueString()
                                if val:
                                    p_local_data.Set(val)
                            elif p_local_data.StorageType == p_link_data.StorageType:
                                if p_link_data.StorageType == DB.StorageType.Double:
                                    p_local_data.Set(p_link_data.AsDouble())
                                elif p_link_data.StorageType == DB.StorageType.Integer:
                                    p_local_data.Set(p_link_data.AsInteger())
                    except:
                        pass

                if hasattr(el, 'FacingOrientation') and hasattr(new_el, 'FacingOrientation'):
                    target_fwd = transform.OfVector(el.FacingOrientation).Normalize()
                    if el.Mirrored: 
                        target_fwd = target_fwd.Negate()
                    
                    if user_settings.get('flip_180'):
                        target_fwd = target_fwd.Negate()
                    
                    doc.Regenerate() 
                    current_fwd = new_el.FacingOrientation.Normalize()
                    
                    if current_fwd.DistanceTo(target_fwd) > 0.001:
                        axis = DB.Line.CreateBound(final_pos, final_pos + DB.XYZ.BasisZ)
                        angle = current_fwd.AngleTo(target_fwd)
                        
                        cross = current_fwd.CrossProduct(target_fwd).Z
                        if cross < 0:
                            angle = -angle
                            
                        DB.ElementTransformUtils.RotateElement(doc, new_el.Id, axis, angle)
                
                count += 1
                new_element_ids.append(new_el.Id)
                if user_settings.get('prevent_duplicates'):
                    existing_pts.append(final_pos)
                
            except Exception as e:
                err_msg = str(e).split('\n')[0]
                output.print_html(u'<span style="color:red;">❌ שגיאה במופע ID {}: {}</span>'.format(_iv(el.Id), err_msg))
                if err_msg not in error_log: 
                    error_log[err_msg] = 0
                error_log[err_msg] += 1
                continue

save_json(ELEV_CACHE_PATH, elev_cache)

if new_element_ids:
    from System.Collections.Generic import List
    id_list = List[DB.ElementId](new_element_ids)
    revit.uidoc.Selection.SetElementIds(id_list)

output.print_md("---")
summary_msg = u"## 🏁 סיכום פעולה:\n**✅ נוצרו (ונבחרו) בהצלחה:** {} מופעים חדשים.".format(count)
if skipped_count > 0:
    summary_msg += u"\n**🚫 נמנעו כפילויות:** {} מופעים דולגו (כבר קיימים במרחב).".format(skipped_count)
output.print_md(summary_msg)