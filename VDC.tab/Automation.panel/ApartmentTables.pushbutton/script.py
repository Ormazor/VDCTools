# -*- coding: utf-8 -*-
__title__ = "Apartment\nTables"
__doc__ = """מקרא (Legend) מספרי דירות לכל טיפוס, ממוקם בכל גליונות הטיפוס.
הנתונים נקראים מטבלת מספרי הדירות של הפרויקט (Excel/CSV): טבלת קומות × דירות עם תאים כמו 'דירה F 2106',
או רשימה עם עמודות טיפוס, דירה, (קומה), (סיומת גליון).
טיפוס שלא נמצא לו גליון - הכלי שואל פעם אחת לאיזו סיומת גליון הוא שייך וזוכר.
הרצה חוזרת מעדכנת את המקראים לפי הקובץ ומוסיפה לגליונות חדשים. לא מזיז טבלאות קיימות.
Shift+Click - שינוי הגדרות (קובץ נתונים, תחילית גליונות, פינה מועדפת)."""

from pyrevit import revit, DB, script, forms
import csv
import io
import json
import math
import os
import re
import time
import traceback
import zipfile
import xml.etree.ElementTree as ET

try:
    from pyrevit import EXEC_PARAMS
    CONFIG_MODE = EXEC_PARAMS.config_mode
except Exception:
    CONFIG_MODE = False

doc = revit.doc
output = script.get_output()

# --- הגדרות קבועות ---
VIEW_NAME = u"מספרי דירות - טיפוס {}"
VIEW_SCALE = 50
EDGE_MM = 10.0              # מרחק מינימלי מקצה הגליון
CLEARANCE_MM = 5.0          # מרווח מינימלי מאלמנטים אחרים בגליון
GRID_MM = 10.0              # רזולוציית החיפוש של מקום פנוי (קטן יותר = מדויק יותר אבל איטי)
COL_FLOOR_MM = 20.0
COL_APT_MM = 30.0
ROW_MM = 7.0
TITLE_ROW_MM = 9.0
TEXT_MM = 2.5
TITLE_TEXT_MM = 3.5

CORNERS = [
    (u"שמאל למעלה", "top-left"),
    (u"ימין למעלה", "top-right"),
    (u"שמאל למטה", "bottom-left"),
    (u"ימין למטה", "bottom-right"),
]

# שמות עמודות מוכרים בקובץ הנתונים
COL_NAMES = {
    "type": [u"טיפוס", u"סוג", u"טיפוס דירה", "type", "unit type"],
    "apt": [u"דירה", u"מספר דירה", u"מס' דירה", "apartment", "apt", "unit", "number"],
    "floor": [u"קומה", "floor", "level"],
    "suffix": [u"סיומת גליון", u"סיומת", u"גליון", "sheet suffix", "suffix", "sheet"],
}


# --- הגדרות לכל פרויקט, נשמרות ב-APPDATA ---
APPDATA = os.getenv('APPDATA')
CONFIG_DIR = os.path.join(APPDATA, "PyRevit_ApartmentTables")
if not os.path.exists(CONFIG_DIR):
    os.makedirs(CONFIG_DIR)
SETTINGS_PATH = os.path.join(CONFIG_DIR, u"settings_{}.json".format(re.sub(r'[\\/:*?"<>|]', "_", doc.Title)))


def load_settings():
    if os.path.exists(SETTINGS_PATH):
        try:
            with io.open(SETTINGS_PATH, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_settings(data):
    with io.open(SETTINGS_PATH, 'w', encoding='utf-8') as f:
        f.write(json.dumps(data, ensure_ascii=False))


def ask_settings(old):
    path = forms.pick_file(files_filter="Excel / CSV (*.xlsx;*.csv)|*.xlsx;*.csv",
                           init_dir=os.path.dirname(old.get("data_file", "")) or "",
                           title=u"קובץ מספרי דירות: טיפוס, דירה, (קומה), (סיומת גליון)")
    if not path:
        return None
    xlsx_sheet = None
    if path.lower().endswith(".xlsx"):
        names = [n for n, _ in xlsx_sheets(path)]
        if len(names) > 1:
            xlsx_sheet = forms.CommandSwitchWindow.show(names, message=u"באיזה גליון אקסל נמצאת טבלת מספרי הדירות?")
            if not xlsx_sheet:
                return None
    prefix = forms.ask_for_string(
        default=old.get("prefix", ""),
        prompt=u"תחילית מספרי הגליונות (למשל VDC-T1-). השאר ריק לכל הגליונות.\n"
               u"גליון מתאים לטיפוס לפי החלק האחרון במספר, אחרי המקף האחרון (VDC-T1-PL-N → N).",
        title=u"תחילית גליונות")
    if prefix is None:
        return None
    corner = forms.CommandSwitchWindow.show([c[0] for c in CORNERS], message=u"פינה מועדפת לטבלה חדשה בגליון:")
    if not corner:
        return None
    data = {"data_file": path, "xlsx_sheet": xlsx_sheet, "prefix": prefix.strip(),
            "corner": dict(CORNERS)[corner],
            # התאמות טיפוס -> סיומת גליון שנבחרו ידנית; נשמרות כל עוד קובץ הנתונים לא הוחלף
            "suffix_map": old.get("suffix_map", {}) if old.get("data_file") == path else {}}
    save_settings(data)
    return data


settings = load_settings()
if CONFIG_MODE or not settings or not os.path.exists(settings.get("data_file", "")):
    settings = ask_settings(settings)
    if not settings:
        script.exit()

SHEET_PREFIX = settings["prefix"]
PLACE_CORNER = settings["corner"]


# --- קריאת קובץ הנתונים ---
def read_csv(path):
    with io.open(path, 'r', encoding='utf-8-sig') as f:
        text = f.read()
    first = text.split("\n", 1)[0]
    delim = max([",", ";", "\t"], key=first.count)
    return [row for row in csv.reader(text.splitlines(), delimiter=str(delim))]


XL_NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
REL_NS = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
PKG_NS = '{http://schemas.openxmlformats.org/package/2006/relationships}'


def xlsx_sheets(path):
    """[(שם גליון אקסל, קובץ ה-xml שלו)] לפי הסדר בחוברת"""
    z = zipfile.ZipFile(path)
    rels = {}
    for r in ET.fromstring(z.read('xl/_rels/workbook.xml.rels')).iter(PKG_NS + 'Relationship'):
        target = r.get('Target').lstrip('/')
        rels[r.get('Id')] = target if target.startswith('xl/') else 'xl/' + target
    return [(s.get('name'), rels.get(s.get(REL_NS + 'id')))
            for s in ET.fromstring(z.read('xl/workbook.xml')).iter(XL_NS + 'sheet')]


def read_xlsx(path, sheet=None):
    ns = XL_NS
    z = zipfile.ZipFile(path)
    names = z.namelist()
    shared = []
    if 'xl/sharedStrings.xml' in names:
        for si in ET.fromstring(z.read('xl/sharedStrings.xml')).iter(ns + 'si'):
            shared.append(u"".join(t.text or u"" for t in si.iter(ns + 't')))
    sheets = xlsx_sheets(path)
    sheet_name = dict(sheets).get(sheet) or sheets[0][1]
    rows = []
    for row in ET.fromstring(z.read(sheet_name)).iter(ns + 'row'):
        cells = {}
        for c in row.iter(ns + 'c'):
            letters = re.match(r'[A-Z]+', c.get('r', 'A')).group(0)
            col = 0
            for ch in letters:
                col = col * 26 + ord(ch) - 64
            kind = c.get('t')
            if kind == 'inlineStr':
                val = u"".join(t.text or u"" for t in c.iter(ns + 't'))
            else:
                v = c.find(ns + 'v')
                val = v.text if v is not None and v.text else u""
                if kind == 's' and val:
                    val = shared[int(val)]
                elif re.match(r'^-?\d+\.0+$', val):
                    val = val.split(".")[0]
            cells[col - 1] = val
        if cells:
            rows.append([cells.get(i, u"") for i in range(max(cells) + 1)])
    return rows


FLOOR_RE = re.compile(u"(?:קומה|floor|level)\\s*(-?\\d+)", re.I | re.U)
NUM_RE = re.compile(u"(?<!\\d)(\\d{3,5})(?!\\d)", re.U)
LATIN_RE = re.compile(u"^[A-Za-z][A-Za-z0-9]*$", re.U)
STOP_WORDS = [u"דירה", u"דירת", u"דירות", "apt", "apt.", "apartment", "unit"]


def parse_apartment_cell(text):
    """'דירה F 2106' / 'PH3 2203' / 'דירה 804 גן 1' -> (טיפוס, דירה), אחרת None"""
    if FLOOR_RE.search(text):
        return None
    nums = NUM_RE.findall(text)
    if len(nums) != 1:
        return None
    rest = NUM_RE.sub(u" ", text, count=1)
    tokens = [tk.strip(u"-:,.\"'()") for tk in rest.split()]
    tokens = [tk for tk in tokens if tk and tk.lower() not in STOP_WORDS]
    latin = [tk for tk in tokens if LATIN_RE.match(tk)]
    # אות/קוד לטיני (F, PH3) הוא הטיפוס; אחרת מה שנשאר בעברית (גן 1)
    typ = latin[0].upper() if latin else u" ".join(tokens)
    return (typ, nums[0]) if typ else None


def load_from_list(rows, cols):
    """טבלה רגילה: שורה לכל דירה עם עמודות טיפוס/דירה/(קומה)/(סיומת)"""
    def cell(r, key):
        i = cols.get(key)
        return r[i] if i is not None and i < len(r) else u""

    for r in rows:
        typ, apt = cell(r, "type"), cell(r, "apt")
        if typ and apt:
            yield typ, apt, cell(r, "floor"), cell(r, "suffix")


def load_from_grid(rows):
    """טבלת מספרי דירות של הפרויקט (קומות × דירות): כל תא כמו 'דירה F 2106',
    הקומה נלקחת מתא 'קומה N' באותה שורה אם יש"""
    for r in rows:
        floor = u""
        for c in r:
            m = FLOOR_RE.search(c)
            if m:
                floor = m.group(1)
                break
        for c in r:
            parsed = parse_apartment_cell(c)
            if parsed:
                yield parsed[0], parsed[1], floor, u""


def load_apartments(path, sheet=None):
    """מחזיר [(טיפוס, סיומת גליון, [(דירה, קומה), ...])] לפי סדר ההופעה בקובץ"""
    rows = read_xlsx(path, sheet) if path.lower().endswith(".xlsx") else read_csv(path)
    rows = [[(c or u"").strip() for c in r] for r in rows if any((c or u"").strip() for c in r)]
    if not rows:
        return []
    header = [h.lower() for h in rows[0]]
    cols = {}
    for key, names in COL_NAMES.items():
        for i, h in enumerate(header):
            if h in [n.lower() for n in names]:
                cols[key] = i
                break
    if "type" in cols and "apt" in cols:
        records = load_from_list(rows[1:], cols)
    else:
        records = load_from_grid(rows)

    order, data = [], {}
    for typ, apt, floor, suffix in records:
        if typ not in data:
            order.append(typ)
            data[typ] = {"suffix": u"", "apts": [], "seen": set()}
        if suffix:
            data[typ]["suffix"] = suffix
        if apt in data[typ]["seen"]:
            continue
        data[typ]["seen"].add(apt)
        if not floor and apt.isdigit() and len(apt) >= 3:
            floor = str(int(apt) // 100)
        data[typ]["apts"].append((apt, floor))
    return [(t, data[t]["suffix"] or t, data[t]["apts"]) for t in order]


def apt_key(a):
    return (0, int(a[0]), u"") if a[0].isdigit() else (1, 0, a[0])


# --- כלים ---
def mm_to_ft(mm):
    return mm / 304.8


def paper(mm):
    # מידה על הנייר -> מידה במקרא בקנה מידה VIEW_SCALE
    return mm_to_ft(mm) * VIEW_SCALE


def norm(s):
    return s.upper().replace(" ", "")


def pick_text_type(size_mm):
    best, best_diff = None, None
    for t in DB.FilteredElementCollector(doc).OfClass(DB.TextNoteType):
        p = t.get_Parameter(DB.BuiltInParameter.TEXT_SIZE)
        if not p:
            continue
        diff = abs(p.AsDouble() * 304.8 - size_mm)
        if best is None or diff < best_diff:
            best, best_diff = t, diff
    return best


def add_line(view, x1, y1, x2, y2):
    doc.Create.NewDetailCurve(view, DB.Line.CreateBound(DB.XYZ(x1, y1, 0), DB.XYZ(x2, y2, 0)))


def add_text(view, x, y, text, type_id):
    opts = DB.TextNoteOptions(type_id)
    opts.HorizontalAlignment = DB.HorizontalTextAlignment.Center
    opts.VerticalAlignment = DB.VerticalTextAlignment.Middle
    DB.TextNote.Create(doc, view.Id, DB.XYZ(x, y, 0), text, opts)


def table_texts(label, apts):
    texts = [VIEW_NAME.format(label), u"מספר דירה", u"קומה"]
    for apt, floor in apts:
        texts.append(apt)
        if floor:
            texts.append(floor)
    return sorted(texts)


def legend_texts(view):
    notes = DB.FilteredElementCollector(doc).OwnedByView(view.Id).OfClass(DB.TextNote)
    return sorted(n.Text.strip() for n in notes)


def clear_legend(view):
    # רק הקווים והטקסטים של הטבלה עצמה
    ids = [e.Id for e in DB.FilteredElementCollector(doc).OwnedByView(view.Id)
           if isinstance(e, (DB.TextNote, DB.DetailCurve))]
    for eid in ids:
        if doc.GetElement(eid) is not None:
            doc.Delete(eid)


def build_table(view, label, apts, text_id, title_id):
    w_floor = paper(COL_FLOOR_MM)
    w = w_floor + paper(COL_APT_MM)
    row = paper(ROW_MM)
    title_h = paper(TITLE_ROW_MM)
    rows = len(apts) + 1
    bottom = -(title_h + rows * row)

    # קווים אופקיים
    add_line(view, 0, 0, w, 0)
    y = -title_h
    for _ in range(rows + 1):
        add_line(view, 0, y, w, y)
        y -= row
    # קווים אנכיים
    add_line(view, 0, 0, 0, bottom)
    add_line(view, w, 0, w, bottom)
    add_line(view, w_floor, -title_h, w_floor, bottom)

    add_text(view, w / 2.0, -title_h / 2.0, VIEW_NAME.format(label), title_id)
    y = -title_h - row / 2.0
    add_text(view, w_floor + (w - w_floor) / 2.0, y, u"מספר דירה", text_id)
    add_text(view, w_floor / 2.0, y, u"קומה", text_id)
    for apt, floor in apts:
        y -= row
        add_text(view, w_floor + (w - w_floor) / 2.0, y, apt, text_id)
        if floor:
            add_text(view, w_floor / 2.0, y, floor, text_id)


def type_name(el):
    p = el.get_Parameter(DB.BuiltInParameter.SYMBOL_NAME_PARAM)
    if p and p.AsString():
        return p.AsString()
    try:
        return el.Name
    except Exception:
        return ""


_no_title = []


def no_title_type(vp):
    # סוגי ה-viewport זהים לכל המקראים - מחפשים פעם אחת
    if not _no_title:
        _no_title.append(_find_no_title(vp))
    return _no_title[0]


def _find_no_title(vp):
    for tid in vp.GetValidTypes():
        name = type_name(doc.GetElement(tid))
        low_name = name.lower()
        if "no title" in low_name or u"ללא" in name or "notitle" in low_name.replace(" ", ""):
            return tid
    return None


class SheetGrid(object):
    """רשת תפוסה של הגליון - כל תא מסומן אם יש בו אלמנט, קו של כותרת או viewport"""

    def __init__(self, sb):
        self.x0, self.y0 = sb.Min.U, sb.Min.V
        self.cell = mm_to_ft(GRID_MM)
        self.cols = int((sb.Max.U - sb.Min.U) / self.cell) + 1
        self.rows = int((sb.Max.V - sb.Min.V) / self.cell) + 1
        self.occ = [0] * (self.cols * self.rows)

    def cell_of(self, x, y):
        i = int((x - self.x0) / self.cell)
        j = int((y - self.y0) / self.cell)
        return min(max(i, 0), self.cols - 1), min(max(j, 0), self.rows - 1)

    def mark_rect(self, x0, y0, x1, y1):
        i0, j0 = self.cell_of(x0, y0)
        i1, j1 = self.cell_of(x1, y1)
        for j in range(j0, j1 + 1):
            row = j * self.cols
            for i in range(i0, i1 + 1):
                self.occ[row + i] = 1

    def segment_cells(self, p, q):
        steps = int(math.hypot(q.X - p.X, q.Y - p.Y) / (self.cell / 2.0)) + 1
        cells = set()
        for k in range(steps + 1):
            f = float(k) / steps
            i, j = self.cell_of(p.X + (q.X - p.X) * f, p.Y + (q.Y - p.Y) * f)
            cells.add(j * self.cols + i)
        return cells

    def find(self, w, h):
        """מרכז המקום הפנוי הקרוב ביותר לפינה המועדפת, או None"""
        cols, rows = self.cols, self.rows
        cw = int(math.ceil(w / self.cell))
        ch = int(math.ceil(h / self.cell))
        e = int(math.ceil(mm_to_ft(EDGE_MM) / self.cell))
        imax, jmax = cols - e - cw, rows - e - ch
        if imax < e or jmax < e:
            return None
        # סכום מצטבר דו-ממדי - בדיקת מלבן פנוי ב-O(1)
        w1 = cols + 1
        s = [0] * (w1 * (rows + 1))
        for j in range(rows):
            acc = 0
            row, up, cur = j * cols, j * w1, (j + 1) * w1
            for i in range(cols):
                acc += self.occ[row + i]
                s[cur + i + 1] = s[up + i + 1] + acc
        left, top = "left" in PLACE_CORNER, "top" in PLACE_CORNER
        best = None
        # שורות לפי מרחק מהפינה המועדפת - עוצרים כשאי אפשר כבר למצוא מקום קרוב יותר
        row_order = range(jmax, e - 1, -1) if top else range(e, jmax + 1)
        for j in row_order:
            dj = (jmax - j) if top else (j - e)
            if best is not None and dj >= best[0]:
                break
            lo, hi = j * w1, (j + ch) * w1
            for i in range(e, imax + 1):
                if s[hi + i + cw] - s[lo + i + cw] - s[hi + i] + s[lo + i]:
                    continue
                d = ((i - e) if left else (imax - i)) + dj
                if best is None or d < best[0]:
                    best = (d, i, j)
        if best is None:
            return None
        _, i, j = best
        return DB.XYZ(self.x0 + (i + cw / 2.0) * self.cell, self.y0 + (j + ch / 2.0) * self.cell, 0)


TB_CAT = DB.ElementId(DB.BuiltInCategory.OST_TitleBlocks)
_tb_cache = {}


def titleblock_cells(tb, sheet, grid):
    # הכותרת מכסה את כל הגליון, לכן חוסמים רק את הקווים שלה (מסגרת וטבלת הכותרת) ולא את ה-bbox
    loc = tb.get_BoundingBox(sheet)
    if loc is None:
        return set()
    key = (tb.GetTypeId().ToString(), round(loc.Min.X, 4), round(loc.Min.Y, 4),
           round(grid.x0, 4), round(grid.y0, 4), grid.cols, grid.rows)
    if key in _tb_cache:
        return _tb_cache[key]
    cells = set()
    opts = DB.Options()
    opts.View = sheet

    def collect(geom):
        for g in geom:
            if isinstance(g, DB.GeometryInstance):
                collect(g.GetInstanceGeometry())
            elif isinstance(g, DB.Curve):
                pts = list(g.Tessellate())
                for a, b in zip(pts, pts[1:]):
                    cells.update(grid.segment_cells(a, b))
            elif isinstance(g, DB.PolyLine):
                pts = list(g.GetCoordinates())
                for a, b in zip(pts, pts[1:]):
                    cells.update(grid.segment_cells(a, b))

    geom = tb.get_Geometry(opts)
    if geom:
        collect(geom)
    _tb_cache[key] = cells
    return cells


def sheet_grid(sheet):
    sb = sheet.Outline
    grid = SheetGrid(sb)
    sheet_area = (sb.Max.U - sb.Min.U) * (sb.Max.V - sb.Min.V)
    # OwnedByView הוא פילטר מהיר - בלי חישוב נראות של הגליון
    for el in DB.FilteredElementCollector(doc).OwnedByView(sheet.Id).WhereElementIsNotElementType():
        if el.Category is None:
            continue
        if el.Category.Id.Equals(TB_CAT):
            for c in titleblock_cells(el, sheet, grid):
                grid.occ[c] = 1
            continue
        if isinstance(el, DB.Viewport):
            outlines = [el.GetBoxOutline()]
            try:
                outlines.append(el.GetLabelOutline())
            except Exception:
                pass
            for o in outlines:
                grid.mark_rect(o.MinimumPoint.X, o.MinimumPoint.Y, o.MaximumPoint.X, o.MaximumPoint.Y)
            continue
        try:
            bb = el.get_BoundingBox(sheet)
        except Exception:
            bb = None
        if bb is None:
            continue
        # אלמנט פנימי שמכסה את כל הגליון אינו מכשול אמיתי
        if (bb.Max.X - bb.Min.X) * (bb.Max.Y - bb.Min.Y) > 0.8 * sheet_area:
            continue
        grid.mark_rect(bb.Min.X, bb.Min.Y, bb.Max.X, bb.Max.Y)
    return grid


def place(sheet, view, rows, center=None):
    """ממקם את הטבלה במיקום נתון או במקום פנוי; מחזיר 'replaced' / 'auto' / 'nospace'"""
    bw = mm_to_ft(COL_FLOOR_MM + COL_APT_MM)
    bh = mm_to_ft(TITLE_ROW_MM + rows * ROW_MM)
    if center is not None:
        status = "replaced"
    else:
        c2 = 2 * mm_to_ft(CLEARANCE_MM)
        center, status = sheet_grid(sheet).find(bw + c2, bh + c2), "auto"
    if center is None:
        sb, m = sheet.Outline, mm_to_ft(EDGE_MM)
        cx = sb.Min.U + m + bw / 2.0 if "left" in PLACE_CORNER else sb.Max.U - m - bw / 2.0
        cy = sb.Max.V - m - bh / 2.0 if "top" in PLACE_CORNER else sb.Min.V + m + bh / 2.0
        center, status = DB.XYZ(cx, cy, 0), "nospace"
    vp = DB.Viewport.Create(doc, sheet.Id, view.Id, center)
    tid = no_title_type(vp)
    if tid:
        vp.ChangeTypeId(tid)
    return status


# --- נתונים ---
try:
    APARTMENTS = load_apartments(settings["data_file"], settings.get("xlsx_sheet"))
except Exception as ex:
    output.print_md(u"**לא ניתן לקרוא את קובץ הנתונים:** {}\n\n{}".format(settings["data_file"], ex))
    script.exit()
if not APARTMENTS:
    output.print_md(u"**לא נמצאו מספרי דירות בקובץ.** הכלי מזהה טבלת קומות × דירות (תאים כמו 'דירה F 2106') "
                    u"או רשימה עם עמודות טיפוס ודירה.")
    script.exit()

# --- איתור גליונות: <תחילית>...-<סיומת טיפוס>, לפי החלק האחרון במספר הגליון ---
sheets_by_suffix = {}
for s in DB.FilteredElementCollector(doc).OfClass(DB.ViewSheet):
    num = norm(s.SheetNumber)
    if SHEET_PREFIX and not num.startswith(norm(SHEET_PREFIX)):
        continue
    if "-" in num:
        sheets_by_suffix.setdefault(num.rsplit("-", 1)[1], []).append(s)

prefix = VIEW_NAME.format(u"")
legends = [v for v in DB.FilteredElementCollector(doc).OfClass(DB.View)
           if not v.IsTemplate and v.ViewType == DB.ViewType.Legend]
legend_by_name = dict((v.Name, v) for v in legends if v.Name.startswith(prefix))

# גליונות שכבר יש עליהם מקרא מספרי דירות - לא מזיזים אותו.
# טבלאות ישנות כמבט הכנה (גרסה קודמת של הכלי) - מוחלפות במקרא באותו מיקום בדיוק.
sheets_with_table = set()
drafting_pos = {}       # גליון -> מרכז טבלת מבט ההכנה
drafting_sheets = {}    # מבט הכנה -> הגליונות שהוא ממוקם עליהם
for vp in DB.FilteredElementCollector(doc).OfClass(DB.Viewport):
    v = doc.GetElement(vp.ViewId)
    if v is None or not v.Name.startswith(prefix):
        continue
    sid = vp.SheetId.ToString()
    if v.ViewType == DB.ViewType.Legend:
        sheets_with_table.add(sid)
    elif v.ViewType == DB.ViewType.DraftingView:
        drafting_pos[sid] = vp.GetBoxCenter()
        drafting_sheets.setdefault(v.Id.ToString(), (v.Id, set()))[1].add(sid)
for v in DB.FilteredElementCollector(doc).OfClass(DB.ViewDrafting):
    if not v.IsTemplate and v.Name.startswith(prefix):
        drafting_sheets.setdefault(v.Id.ToString(), (v.Id, set()))

text_type = pick_text_type(TEXT_MM)
title_type = pick_text_type(TITLE_TEXT_MM)
if text_type is None:
    output.print_md(u"**לא נמצא סוג טקסט בפרויקט.**")
    script.exit()
if not legends:
    output.print_md(u"**אין בפרויקט אף מקרא (Legend).** צור מקרא ריק אחד (View > Legends > Legend) והרץ שוב.")
    script.exit()

# --- תכנון: אילו גליונות צריכים טבלה (לפני הטרנזקציה, כדי לדעת כמה עבודה יש) ---
# טיפוס שהסיומת שלו לא תואמת אף גליון (למשל 'גן 1' מול GN1) - שואלים פעם אחת ושומרים
suffix_map = settings.setdefault("suffix_map", {})
SKIP = u"(דלג - אין לטיפוס הזה גליונות)"
direct = set(norm(s) for _, s, _ in APARTMENTS if norm(s) in sheets_by_suffix)
free = sorted(k for k in sheets_by_suffix if k not in direct)
asked = False
for label, suffix, apts in APARTMENTS:
    if norm(suffix) in sheets_by_suffix or label in suffix_map or not free:
        continue
    choice = forms.CommandSwitchWindow.show(
        free + [SKIP], message=u"לא נמצאו גליונות לטיפוס '{}'. לאיזו סיומת גליון הוא שייך?".format(label))
    if not choice:
        script.exit()
    suffix_map[label] = u"" if choice == SKIP else choice
    if choice != SKIP:
        free.remove(choice)
    asked = True
if asked:
    save_settings(settings)

plan, missing, used = [], [], set()
for label, suffix, apts in APARTMENTS:
    apts = sorted(apts, key=apt_key)
    if suffix_map.get(label) == u"":
        continue
    suffix = suffix_map.get(label) or suffix
    sheets = sheets_by_suffix.get(norm(suffix), [])
    if not sheets:
        missing.append(u"{} ({})".format(label, suffix) if suffix != label else label)
        continue
    used.add(norm(suffix))
    counts = {"exists": 0, "replaced": 0, "auto": 0, "nospace": 0, "updated": False}
    todo = []
    for sheet in sorted(sheets, key=lambda s: s.SheetNumber):
        if sheet.Id.ToString() in sheets_with_table:
            counts["exists"] += 1
        else:
            todo.append(sheet)
    plan.append((label, apts, counts, todo))


class Cancelled(Exception):
    pass


def get_legend(label, apts):
    """המקרא של הטיפוס - קיים (ומעודכן לפי הקובץ אם השתנה) או חדש"""
    name = VIEW_NAME.format(label)
    # שם חלופי - למקרה שמבט הכנה ישן עדיין תופס את השם
    alt_name = name + u" - מקרא"
    view = legend_by_name.get(name) or legend_by_name.get(alt_name)
    if view is not None:
        if legend_texts(view) == table_texts(label, apts):
            return view, False
        clear_legend(view)
    else:
        # Duplicate (ללא Detailing) יוצר מקרא ריק
        view = doc.GetElement(legends[0].Duplicate(DB.ViewDuplicateOption.Duplicate))
        try:
            view.Name = name
        except Exception:
            view.Name = alt_name
        view.Scale = VIEW_SCALE
        legend_by_name[view.Name] = view
    build_table(view, label, apts, text_type.Id, title_type.Id)
    return view, True


def run_plan(pb):
    total = max(1, sum(len(p[3]) for p in plan))
    n = 0
    for label, apts, counts, todo in plan:
        # מקרא אחד לטיפוס, ממוקם בכל גליונות הטיפוס - עריכה במקום אחד מתעדכנת בכולם
        view, changed = get_legend(label, apts)
        counts["updated"] = changed and counts["exists"] > 0
        for sheet in todo:
            if pb.cancelled:
                raise Cancelled()
            sid = sheet.Id.ToString()
            status = place(sheet, view, len(apts) + 1, drafting_pos.get(sid))
            counts[status] += 1
            sheets_with_table.add(sid)
            if status == "nospace":
                no_space.append(sheet.SheetNumber)
            n += 1
            pb.update_progress(n, total)
        done.append((label, counts, len(apts)))


start = time.time()
done, no_space = [], []
t = DB.Transaction(doc, "Apartment number tables")
t.Start()
try:
    with forms.ProgressBar(title=u"טבלאות מספרי דירות ({value}/{max_value}) - אפשר לבטל", cancellable=True) as pb:
        run_plan(pb)

    # מחיקת מבטי ההכנה הישנים - רק כשבכל הגליונות שלהם כבר יש מקרא
    deleted, kept_drafting = 0, []
    for vid, vsheets in drafting_sheets.values():
        v = doc.GetElement(vid)
        if v is None:
            continue
        if vsheets <= sheets_with_table:
            doc.Delete(vid)
            deleted += 1
        else:
            kept_drafting.append(v.Name)

    # מקראים שקיבלו שם חלופי כי מבט ההכנה תפס את השם - מקבלים את השם הרגיל
    for view in legend_by_name.values():
        if view.Name.endswith(u" - מקרא"):
            try:
                view.Name = view.Name[:-len(u" - מקרא")]
            except Exception:
                pass

    t.Commit()
except Cancelled:
    t.RollBack()
    output.print_md(u"**בוטל - לא בוצעו שינויים.**")
    script.exit()
except Exception as ex:
    t.RollBack()
    output.print_md(u"**שגיאה - לא בוצעו שינויים:** {}".format(ex))
    output.print_code(traceback.format_exc())
    script.exit()

output.print_md(u"## טבלאות מספרי דירות ({:.0f} שניות)".format(time.time() - start))
output.print_md(u"קובץ נתונים: {} · תחילית: {} · (Shift+Click לשינוי)".format(
    settings["data_file"], SHEET_PREFIX or u"כל הגליונות"))
for label, counts, count in done:
    line = u"- טיפוס **{}** ({} דירות): {} כבר היו קיימות, {} הוחלפו במקרא באותו מיקום, {} נוספו במקום פנוי, {} ללא מקום פנוי".format(
        label, count, counts["exists"], counts["replaced"], counts["auto"], counts["nospace"])
    if counts["updated"]:
        line += u" · **המקרא עודכן לפי הקובץ - כדאי לבדוק שהטבלה לא דורסת**"
    output.print_md(line)
if deleted:
    output.print_md(u"**מבטי הכנה ישנים שהוחלפו ונמחקו:** {}".format(deleted))
if kept_drafting:
    output.print_md(u"**מבטי הכנה שלא נמחקו (יש להם גליון ללא מקרא):** {}".format(u", ".join(kept_drafting)))
if no_space:
    output.print_md(u"**לא נמצא מקום פנוי - הטבלה מוקמה בפינה, יש לבדוק ידנית:** {}".format(u", ".join(no_space)))
if missing:
    output.print_md(u"**לא נמצאו גליונות עבור:** {}".format(u", ".join(missing)))
unused = sorted(k for k in sheets_by_suffix if k not in used)
if unused and SHEET_PREFIX:
    more = u" ועוד {}".format(len(unused) - 30) if len(unused) > 30 else u""
    output.print_md(u"**סיומות גליון ללא טבלה:** {}{}".format(u", ".join(unused[:30]), more))
