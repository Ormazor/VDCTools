# -*- coding: utf-8 -*-
__title__ = "Material\nTo Unit"
__author__ = "VDC"
__doc__ = ("Modifies the model: writes the Scope Box (apartment) name into a chosen text "
           "parameter for every element that lies at least 90% inside that Scope Box.")

from pyrevit import revit, DB, forms, script
import sys
from System.Collections.Generic import List # נוסף כדי לתמוך ברשימות של סביבת .NET

# הגדרת משתני מסמך ופלט
doc = revit.doc
uidoc = revit.uidoc
output = script.get_output()

# ==========================================
# פונקציות גיאומטריה מתקדמות (Solid Intersection)
# ==========================================

def get_scope_box_solid(sb_bbox):
    """מייצר גוף תלת-ממדי (Solid) בצורת תיבה מתוך ה-Bounding Box של ה-Scope Box"""
    if not sb_bbox: return None
    
    pt0 = DB.XYZ(sb_bbox.Min.X, sb_bbox.Min.Y, sb_bbox.Min.Z)
    pt1 = DB.XYZ(sb_bbox.Max.X, sb_bbox.Min.Y, sb_bbox.Min.Z)
    pt2 = DB.XYZ(sb_bbox.Max.X, sb_bbox.Max.Y, sb_bbox.Min.Z)
    pt3 = DB.XYZ(sb_bbox.Min.X, sb_bbox.Max.Y, sb_bbox.Min.Z)
    
    loop = DB.CurveLoop()
    loop.Append(DB.Line.CreateBound(pt0, pt1))
    loop.Append(DB.Line.CreateBound(pt1, pt2))
    loop.Append(DB.Line.CreateBound(pt2, pt3))
    loop.Append(DB.Line.CreateBound(pt3, pt0))
    
    height = sb_bbox.Max.Z - sb_bbox.Min.Z
    if height <= 0: return None
    
    # יצירת רשימה בתבנית ש-Revit API מקבל (.NET List)
    loop_list = List[DB.CurveLoop]()
    loop_list.Add(loop)
    
    # שימוש בפקודה הנכונה ליצירת הגיאומטריה
    return DB.GeometryCreationUtilities.CreateExtrusionGeometry(loop_list, DB.XYZ.BasisZ, height)

def get_element_solids(element):
    """מחלץ את הגיאומטריה התלת-ממדית (Solids) מתוך אלמנט"""
    solids = []
    options = DB.Options()
    options.DetailLevel = DB.ViewDetailLevel.Fine
    geom_elem = element.get_Geometry(options)
    
    if geom_elem:
        for geom_obj in geom_elem:
            if isinstance(geom_obj, DB.Solid) and geom_obj.Volume > 0:
                solids.append(geom_obj)
            elif isinstance(geom_obj, DB.GeometryInstance):
                inst_geom = geom_obj.GetInstanceGeometry()
                for inst_obj in inst_geom:
                    if isinstance(inst_obj, DB.Solid) and inst_obj.Volume > 0:
                        solids.append(inst_obj)
    return solids

# ==========================================
# 1. בחירת דירות (Scope Boxes) וייצור גיאומטריה
# ==========================================
all_scope_boxes = DB.FilteredElementCollector(doc).OfCategory(DB.BuiltInCategory.OST_VolumeOfInterest).WhereElementIsNotElementType().ToElements()
if not all_scope_boxes:
    forms.alert("לא נמצאו Scope Boxes במודל.", exitscript=True)

sb_dict = {sb.Name: sb for sb in all_scope_boxes}
selected_sb_names = forms.SelectFromList.show(sorted(sb_dict.keys()), title='1. בחר Scope Boxes לעדכון', multiselect=True)
if not selected_sb_names: sys.exit()

selected_scope_boxes = [sb_dict[name] for name in selected_sb_names]

# הכנת מילון של ה-Solids וה-Outlines של הדירות מראש כדי לחסוך זמן בריצה
sb_data = {}
for sb in selected_scope_boxes:
    bbox = sb.get_BoundingBox(None)
    if bbox:
        solid = get_scope_box_solid(bbox)
        outline = DB.Outline(bbox.Min, bbox.Max)
        if solid:
            sb_data[sb.Name] = {'solid': solid, 'outline': outline}

# ==========================================
# 2. בחירת קטגוריות ופרמטר
# ==========================================
common_categories = {
    "קירות (Walls)": DB.BuiltInCategory.OST_Walls,
    "דלתות (Doors)": DB.BuiltInCategory.OST_Doors,
    "חלונות (Windows)": DB.BuiltInCategory.OST_Windows,
    "ריהוט (Furniture)": DB.BuiltInCategory.OST_Furniture,
    "אינסטלציה (Plumbing Fixtures)": DB.BuiltInCategory.OST_PlumbingFixtures,
    "מודלים כלליים (Generic Models)": DB.BuiltInCategory.OST_GenericModel,
    "רצפות (Floors)": DB.BuiltInCategory.OST_Floors,
    "תקרות (Ceilings)": DB.BuiltInCategory.OST_Ceilings
}

selected_cat_names = forms.SelectFromList.show(common_categories.keys(), title='2. בחר קטגוריות אלמנטים לעדכון', multiselect=True)
if not selected_cat_names: sys.exit()

selected_built_in_cats = [common_categories[name] for name in selected_cat_names]

sample_elem = None
for bic in selected_built_in_cats:
    elem = DB.FilteredElementCollector(doc).OfCategory(bic).WhereElementIsNotElementType().FirstElement()
    if elem:
        sample_elem = elem
        break

if not sample_elem:
    forms.alert("לא נמצאו אלמנטים בקטגוריות אלו במודל.", exitscript=True)

param_names = [p.Definition.Name for p in sample_elem.Parameters if not p.IsReadOnly and p.StorageType == DB.StorageType.String]
if not param_names:
    forms.alert("לא נמצאו פרמטרי טקסט לעריכה באלמנטים אלו.", exitscript=True)

selected_param_name = forms.SelectFromList.show(sorted(list(set(param_names))), title='3. בחר את הפרמטר שאליו יוזן שם הדירה', multiselect=False)
if not selected_param_name: sys.exit()

# ==========================================
# 4. לוגיקת ריצה, חיתוך ועדכון
# ==========================================
output.print_md("# מתחיל תהליך שיוך דירות (Solid Intersection)")
updated_count = 0
failed_count = 0

with revit.Transaction("עדכון דירות חכם - pyRevit"):
    
    for bic in selected_built_in_cats:
        cat_name = DB.LabelUtils.GetLabelFor(bic)
        output.print_md("### סורק קטגוריה: {}".format(cat_name))
        
        for sb_name, data in sb_data.items():
            sb_solid = data['solid']
            sb_outline = data['outline']
            
            # שלב מסנן ראשוני (Fast Filter): מביא רק אלמנטים שנוגעים באזור של ה-Scope Box
            bb_filter = DB.BoundingBoxIntersectsFilter(sb_outline)
            elements_near_sb = DB.FilteredElementCollector(doc).OfCategory(bic).WhereElementIsNotElementType().WherePasses(bb_filter).ToElements()
            
            for elem in elements_near_sb:
                try:
                    elem_solids = get_element_solids(elem)
                    if not elem_solids:
                        continue
                    
                    total_elem_volume = sum([s.Volume for s in elem_solids])
                    if total_elem_volume == 0:
                        continue
                    
                    total_intersect_volume = 0
                    
                    # חיתוך גיאומטריה מדויק - חישוב המפגש בין האלמנט לדירה
                    for e_solid in elem_solids:
                        try:
                            intersect_solid = DB.BooleanOperationsUtils.ExecuteBooleanOperation(e_solid, sb_solid, DB.BooleanOperationsType.Intersect)
                            if intersect_solid:
                                total_intersect_volume += intersect_solid.Volume
                        except Exception:
                            # התעלמות משגיאות מתמטיות של חיתוך גיאומטריות מורכבות במיוחד
                            pass
                    
                    overlap_ratio = total_intersect_volume / total_elem_volume
                    
                    # אם החיתוך הוא 90% ומעלה מהאלמנט
                    if overlap_ratio >= 0.90:
                        param = elem.LookupParameter(selected_param_name)
                        if param and not param.IsReadOnly:
                            param.Set(sb_name)
                            updated_count += 1
                        else:
                            print("Element ID {} in Scope Box {}: Parameter not editable.".format(elem.Id, sb_name))
                            failed_count += 1
                            
                except Exception as e:
                    failed_count += 1
                    print("Error processing Element ID {}: {}".format(elem.Id, str(e)))

# ==========================================
# 5. סיכום
# ==========================================
output.print_md("---")
output.print_md("## סיכום ריצה")
output.print_md("* **עודכנו בהצלחה:** {} אלמנטים".format(updated_count))
if failed_count > 0:
    output.print_md("* **נכשלו / לא עודכנו:** {} אלמנטים (בדוק לוג שגיאות)".format(failed_count))

forms.alert("העדכון הסתיים! עודכנו {} אלמנטים. ראה פירוט מלא בחלון הפלט של pyRevit.", title="סיום סקריפט")