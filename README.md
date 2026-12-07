# VDC Tools – pyRevit Extension

כלי אוטומציה ל-Revit (לשונית **VDC** בסרגל), מבוססי [pyRevit](https://github.com/pyrevitlabs/pyRevit).

## התקנה (פעם אחת)

1. ודא ש-**pyRevit** מותקן (גרסה 4.8 ומעלה, מומלץ 5.x).
2. פתח PowerShell / CMD והרץ:

   ```
   pyrevit extend ui VDCTools https://github.com/Ormazor/VDCTools.git --branch=main
   ```

   > חובה `--branch=main`: בלעדיו pyRevit מחפש ענף בשם `master` ונכשל
   > עם `reference 'refs/remotes/origin/master' not found`.
   > אם ניסיון קודם נכשל, קודם מוחקים את מה שנשאר ממנו:
   > - ב-**CMD** (חלון שחור, `C:\...>`): `rmdir /s /q "%APPDATA%\pyRevit\Extensions\VDCTools.extension"`
   > - ב-**PowerShell** (`PS C:\...>`): `Remove-Item -Recurse -Force "$env:APPDATA\pyRevit\Extensions\VDCTools.extension"`

3. פתח מחדש את Revit (או **pyRevit → Reload**). תופיע לשונית **VDC**.

> חלופה ידנית: הורד ZIP מ-GitHub, חלץ לתיקייה בשם `VDCTools.extension`, ובהגדרות pyRevit
> (**Settings → Custom Extension Directories**) הוסף את התיקייה שמכילה אותה.

## עדכון

כשמתפרסמת גרסה חדשה ב-GitHub: **pyRevit → Update** (בלשונית pyRevit) ואז Reload.
(רק בהתקנה דרך `pyrevit extend`. בהתקנה ידנית – להוריד ZIP מחדש.)

## הכלים

### פאנל Electrical Tagging (תיוג חשמל)

| כפתור | מה עושה | משנה את המודל? |
|---|---|---|
| **Learn Rules** | לומד את שיטת התיוג שלך מתצוגות שכבר תויגו ידנית (משפחת תג + מיקום, לפי קטגוריה). החוקים נשמרים לכל פרויקט. | לא |
| **Auto Tag** | מתייג אוטומטית כל אלמנט חשמל לא-מתויג בתצוגה הפעילה לפי החוקים שנלמדו, ומדווח על אלמנטים שחסר בהם מידע. | כן |
| **Rules Config** | צפייה בחוקים שנלמדו, הפעלה/כיבוי של חוקים, וזיהוי התנגשויות. | לא |
| **Clear My Tags** | מוחק רק תגיות שהכלי הציב. תיוג ידני לא נפגע. | כן |

הסבר מלא: [docs/ElectricalTagging.md](docs/ElectricalTagging.md). דורש Revit 2022 ומעלה.

### פאנל Link Modeling (עבודה עם לינקים)

| כפתור | מה עושה | משנה את המודל? |
|---|---|---|
| **SWAPERPRO** | משתיל אלמנטים מלינק של יועץ למודל המקומי, עם בחירת קטגוריות חופשית ו-View Range. | כן |
| **Link Inspector** | סורק את כל האלמנטים בלינק היועץ ומציג דוח: מיקום, קטגוריה, פרמטרים, BBox. | לא (קריאה בלבד) |

### פאנל Automation

| כפתור | מה עושה | משנה את המודל? |
|---|---|---|
| **VDC Views** | בוחרים קומות, מקצועות וטיפוסי דירות → יוצר תצוגות ייצור חסרות ו-Dependent View לכל טיפוס. שמות, תבניות וסוגי תצוגה נלמדים מהמודל. | כן |
| **VDC Sheets** | גיליון לכל טיפוס דירה לכל מקצוע. מספור/שמות נגזרים מגיליונות ייחוס במודל, בוחר את ה-Title Block הקטן שמתאים, ממרכז את התוכנית וממקם מקראים. | כן |
| **Apartment Tables** | מקרא מספרי דירות לכל טיפוס מתוך קובץ Excel/CSV, ממוקם בכל גיליונות הטיפוס. Shift+Click לשינוי הגדרות. | כן |
| **Keyplan** | בונה משפחת Keyplan (Generic Annotation) מקובץ JSON בתיקייה `keyplans`, עם פרמטר Yes/No לכל דירה להדגשה. שומר rfa וטוען לפרויקט. | טוען משפחה בלבד |
| **Material To Unit** | כותב את שם ה-Scope Box (הדירה) לפרמטר טקסט נבחר בכל אלמנט שנמצא ≥90% בתוכו. | כן |
| **Quantity Takeoff** | שטחי חומרים של קירות (מ"ר) לפי חדרים נבחרים + ייצוא CSV לאקסל. | לא (קריאה בלבד) |
| **View Audit** | מייצא את כל התצוגות, תלויות, Scope Boxes, מפלסים וגיליונות לקובץ JSON. | לא (קריאה בלבד) |

### הנחות לגבי המודל
- **VDC Views / VDC Sheets** מחפשים את המילה `ייצור` בשמות תצוגות/תבניות, ומפריד ` - `.
- **VDC Sheets** משתמש בפרמטרי גיליון: `Sheet Group1`, `Sheet Group2`, `Sheet Apartment`,
  `Sheet Building`, `Sheet Status`, `Sheet Apartment Type`, `Sheet Level`.
- **Keyplan**: לפרויקט חדש – העתק את `keyplans/Einstein.json` ושרטט את קווי המתאר של הדירות.

### הגדרות שנשמרות מקומית
הגדרות ומטמון נשמרים לכל פרויקט ב-`%APPDATA%\PyRevit_ApartmentTables` ו-`%APPDATA%\PyRevit_LinkMapper` (לא בגיט).
חוקי התיוג של Electrical Tagging נשמרים בקובץ הנתונים של pyRevit לכל פרויקט.

### קוד משותף
התיקייה `lib/` מכילה קוד שמשמש כמה כפתורים (`vdc_tagger.py`, `vdc_params.py`). pyRevit טוען אותה אוטומטית.

## עבודה על הקוד (למתחזק)

```
git add .
git commit -m "תיאור השינוי"
git push
```
