# -*- coding: utf-8 -*-
__title__ = "Quantity\nTakeoff"
__author__ = "VDC"
__doc__ = "Read-only: wall material areas (m2) per selected room, with optional CSV export for Excel."

from Autodesk.Revit.DB import *
from pyrevit import forms, script
import csv
import codecs # מודול לטיפול בקידוד שפה

doc = __revit__.ActiveUIDocument.Document

def process_takeoff():
    # 1. בחירת חדרים
    rooms = FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_Rooms).WhereElementIsNotElementType().ToElements()
    valid_rooms = [r for r in rooms if r.Area > 0]
    
    room_map = {}
    for r in valid_rooms:
        r_num = r.Number
        r_name = r.get_Parameter(BuiltInParameter.ROOM_NAME).AsString()
        r_comm_param = r.get_Parameter(BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
        r_comm = r_comm_param.AsString() if r_comm_param and r_comm_param.HasValue else ""
        
        display_name = '{}: {} ({})'.format(r_num, r_name, r_comm)
        room_map[display_name] = r
    
    selected_display = forms.SelectFromList.show(sorted(room_map.keys()), title='בחר חדרים', multiselect=True)
    if not selected_display: return
    selected_rooms = [room_map[n] for n in selected_display]

    # 2. הגדרת טווח חיפוש (5 ס"מ)
    OFFSET_FT = UnitUtils.ConvertToInternalUnits(0.05, UnitTypeId.Meters)
    results_data = []
    all_materials_found = set()

    # 3. סריקה גיאומטרית
    with forms.ProgressBar(title='מחשב כמויות...', total=len(selected_rooms)) as pb:
        for i, room in enumerate(selected_rooms):
            bbox = room.get_BoundingBox(None)
            if not bbox: continue
            
            outline = Outline(bbox.Min - XYZ(OFFSET_FT, OFFSET_FT, 0), bbox.Max + XYZ(OFFSET_FT, OFFSET_FT, 0))
            filter = BoundingBoxIntersectsFilter(outline)
            potential_elements = FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_Walls).WherePasses(filter).ToElements()

            # נתוני חדר
            r_num = room.Number
            r_name = room.get_Parameter(BuiltInParameter.ROOM_NAME).AsString()
            r_comm_param = room.get_Parameter(BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
            r_comm = r_comm_param.AsString() if r_comm_param and r_comm_param.HasValue else ""

            for el in potential_elements:
                mat_ids = el.GetMaterialIds(False)
                for m_id in mat_ids:
                    mat = doc.GetElement(m_id)
                    m_name = mat.Name
                    all_materials_found.add(m_name)
                    
                    actual_area_sqft = el.GetMaterialArea(m_id, False)
                    # הערכת שטח יחסית לחדר (למניעת כפילויות)
                    area_m2 = UnitUtils.ConvertFromInternalUnits(actual_area_sqft, UnitTypeId.SquareMeters)
                    
                    if area_m2 > 0.05:
                        results_data.append({
                            'num': r_num,
                            'name': r_name,
                            'room_comment': r_comm,
                            'material': m_name,
                            'area': area_m2
                        })
            pb.update_progress(i + 1)

    # 4. בחירת חומרים
    selected_mats = forms.SelectFromList.show(sorted(list(all_materials_found)), title='בחר חומרים', multiselect=True)
    if not selected_mats: return
    selected_mats_set = set(selected_mats)

    # 5. סיכום
    summary = {}
    for r in results_data:
        if r['material'] in selected_mats_set:
            key = (r['num'], r['name'], r['room_comment'], r['material'])
            summary[key] = summary.get(key, 0) + r['area']

    final_table = [[k[0], k[1], k[2], k[3], "{:.2f}".format(v)] for k, v in summary.items()]

    # 6. תצוגה
    output = script.get_output()
    output.print_table(table_data=final_table, columns=['חדר', 'שם חדר', 'דירה/הערה', 'חומר', 'שטח (מ"ר)'])

    # 7. ייצוא מתוקן לאקסל (CSV עם BOM לעברית)
    if forms.alert('לייצא לאקסל?', yes=True, no=True):
        path = forms.save_file(file_ext='csv', default_name='VDC_Report_Hebrew_Fix.csv')
        if path:
            # שימוש ב-utf-8-sig מוסיף את ה-BOM שפותר את הריבועים והסימנים המוזרים
            with codecs.open(path, 'w', encoding='utf-8-sig') as f:
                writer = csv.writer(f)
                writer.writerow(['Room Number', 'Room Name', 'Comment', 'Material', 'Area_m2'])
                for row in final_table:
                    # המרה ליוניקוד לפני כתיבה
                    writer.writerow([unicode(s) for s in row])
            forms.toast("הקובץ נשמר ותוקן לעברית!")

if __name__ == '__main__':
    process_takeoff()