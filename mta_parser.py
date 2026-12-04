"""
MTA (საზღვაო ტრანსპორტის სააგენტო) ბიულეტენების პარსერი — ფოთი.
Email: potisinoptika@mta.gov.ge, PDF attachment (ტექსტური, ცხრილური).

ოთხი ტიპი (subject-ით იმიჯნება upstream-ში):
  - "ფაქტიური ამინდი ფოთი"      → actual/nowcast  ★ ground-truth
  - "ამინდის პროგნოზი ფოთი"      → forecast (დილა)
  - "საღამოს ამინდის პროგნოზი"   → forecast (საღამო)
  - "საშტორმო გაფრთხილება"       → storm warning

ეს მოდული აპარსებს PDF-ს და აბრუნებს სტრუქტურირებულ dict-ს.
observation-only: პორტალის კონსენსუსში ჯერ არ ერევა (დაკვირვების ფაზა).
"""

import re
import pdfplumber


# ცხრილის ინგლისური label → ჩვენი გასაღები (ინგლისურით ვიჭერთ — სტაბილურია)
FIELD_MAP = {
    "wind (direction degree)":      "wind_dir",
    "wind (average speed m/s)":     "wind_avg",
    "wind (maximum speed m/s)":     "wind_max",
    "ware height (cm)":             "wave_cm",       # sic: MTA "Ware" (typo მათი მხრიდან)
    "sea state (duglas force)":     "sea_state",     # sic: "Duglas"
    "sea level (cm)":               "sea_level",
    "temperature sea (°c)":         "sea_temp",
    "visibility (miles)":           "vis_miles",
    "temperature air (°c)":         "air_temp",
    "humidity (%)":                 "humidity",
    "atmospheric pressure (mb)":    "pressure",
    # დაემატა 2026-08-26: აქამდე რიცხვით ველებს ვიღებდით მხოლოდ,
    # რის გამოც ნალექი სრულიად გამორცხებოდა — მაშინ როცა სწორედ ის არის
    # არაერთი ცრუ-პოზიტივი/ცრუ-ნეგატივის დასადგენად.
    # მნიშვნელობა ტექსტურია ("No precipitation" / "უნალექოდ"),
    # ამიტომ შედარება ორობითია, არა რიცხვითი.
    "precipitation":                "precip",
    "cloud cover":                  "cloud",
    "rip current":                  "rip_current",
}

# ცხრილში 3 ლოკაცია: ფოთი / ყულევი / ანაკლია. ჩვენ ფოთი გვჭირდება (სვეტი 1).
POTI_COL = 1


def _label_key(cell: str) -> str:
    """ცხრილის პირველი უჯრედი ('ქართული\\nEnglish') → ინგლისური label lowercase."""
    if not cell:
        return ""
    # ბოლო სტრიქონი ინგლისურია
    lines = [l.strip() for l in cell.split("\n") if l.strip()]
    for line in reversed(lines):
        # ინგლისურ ასოს შემცველი სტრიქონი
        if re.search(r"[a-zA-Z]", line):
            return line.lower()
    return lines[-1].lower() if lines else ""


def _num(val: str):
    """'155-225' → (155, 225) დიაპაზონი; '8' → 8.0; '20,2' → 20.2; ცარიელი → None."""
    if not val or not val.strip():
        return None
    val = val.strip()
    # ⚠ MTA ათწილადს ხშირად მძიმით წერს ("20,2", "1015,5"). ადრე ასეთი
    #   მნიშვნელობა ტექსტად რჩებოდა და mta_log.json-ში სტრიქონად იწერებოდა.
    num = val.replace(",", ".")
    m = re.match(r"^(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?)$", num)
    if m:
        return (float(m.group(1)), float(m.group(2)))
    m = re.match(r"^(\d+(?:\.\d+)?)$", num)
    if m:
        return float(m.group(1))
    return val  # ტექსტი (მაგ. ამინდის აღწერა)


def parse_actual_weather(pdf_path: str) -> dict:
    """'ფაქტიური ამინდი ფოთი' PDF → dict ფოთის ველებით.

    აბრუნებს:
      {
        "type": "actual",
        "bulletin_no": "14/5950",
        "date": "26 / ივლისი / 2026",
        "time": "16:00",
        "poti": {wind_dir, wind_avg, wind_max, wave_cm, sea_state, ...}
      }
    """
    out = {"type": "actual", "poti": {}}
    with pdfplumber.open(pdf_path) as pdf:
        page = pdf.pages[0]
        text = page.extract_text() or ""
        tables = page.extract_tables()

    # მეტა — ბიულეტენის ნომერი, თარიღი, საათი
    m = re.search(r"№\s*([\d/]+)", text)
    if m:
        out["bulletin_no"] = m.group(1)
    m = re.search(r"(\d{1,2}\s*/\s*[^\d/]+/\s*\d{4})", text)
    if m:
        out["date"] = m.group(1).strip()
    m = re.search(r"(\d{1,2}:\s*\d{2})", text)
    if m:
        out["time"] = m.group(1).replace(" ", "")

    # ცხრილიდან ფოთის სვეტი
    for table in tables:
        for row in table:
            if not row or len(row) < 2:
                continue
            key = _label_key(row[0])
            if key in FIELD_MAP:
                poti_val = row[POTI_COL] if len(row) > POTI_COL else None
                out["poti"][FIELD_MAP[key]] = _num(poti_val)

    return out


def wave_cm_to_m(wave_cm):
    """(155.0, 225.0) სმ → (1.55, 2.25) მ; ერთი რიცხვი → მეტრი; None → None."""
    if wave_cm is None:
        return None
    # list-იც და tuple-იც: JSON-იდან წაკითხვისას tuple list-ად იქცევა,
    # რის გამოც ეს ფუნქცია None-ს აბრუნებდა და ტალღის შედარება ჩუმად ქრებოდა.
    if isinstance(wave_cm, (list, tuple)):
        if len(wave_cm) < 2:
            return round(float(wave_cm[0]) / 100, 2) if wave_cm else None
        return (round(float(wave_cm[0]) / 100, 2), round(float(wave_cm[1]) / 100, 2))
    if isinstance(wave_cm, (int, float)):
        return round(wave_cm / 100, 2)
    return None


if __name__ == "__main__":
    import sys, json
    path = sys.argv[1] if len(sys.argv) > 1 else \
        "/mnt/user-data/uploads/1785128406815_ფაქტიური_ამინდი_ფოთი___14_5950__26_07_2026_წ_____16_სთ_.pdf"
    result = parse_actual_weather(path)
    # ტალღა მეტრებში დავამატოთ მოხერხებულობისთვის
    if result["poti"].get("wave_cm"):
        result["poti"]["wave_m"] = wave_cm_to_m(result["poti"]["wave_cm"])
    print(json.dumps(result, ensure_ascii=False, indent=2))


# ═══════════════════════════════════════════════════════════════
#  Storm warning პარსერი (თავისუფალი ტექსტი)
# ═══════════════════════════════════════════════════════════════

# კომპასის ტექსტი → გრადუსი. საჭიროა, რადგან საშტორმო
# ბიულეტენებში მიმართულება ასოებითაა ("E", "NE"), არა რიცხვით —
# პორტალთან შედარებისთვის კი გრადუსები გვჭირდება.
COMPASS_DEG = {
    "N": 0.0, "NNE": 22.5, "NE": 45.0, "ENE": 67.5,
    "E": 90.0, "ESE": 112.5, "SE": 135.0, "SSE": 157.5,
    "S": 180.0, "SSW": 202.5, "SW": 225.0, "WSW": 247.5,
    "W": 270.0, "WNW": 292.5, "NW": 315.0, "NNW": 337.5,
}


# ─── ხილვადობა და მოვლენის ტიპი საშტორმო ტექსტიდან ───
# დაემატა 2026-10-10. აქამდე საშტორმოს პარსერი მხოლოდ ქარსა და ზღვას
# ეძებდა. ნისლის გაფრთხილება (14.09, 10.10) ამ ველებს არ შეიცავს და
# ჩანაწერი ცარიელი (`poti: {}`) იწერებოდა — შიგთავსი სრულად იკარგებოდა.
#
# რეალური ფორმატი (14/7539):
#   In the area of Poti-Kulevi In the next 2-3 hours will be remained fog.
#   time to time heavi fog. visibility 0.1-0.5 miles.
#   A.W. Poti - visibility 200 meter.
#   kulevi- 10 miles.
# გაუქმებაში: "a.w. Poti-Kulevi visibility -10 miles."

MILE_KM = 1.852
_NUM = r"(\d+(?:[.,]\d+)?)"
_VIS_RE = re.compile(
    r"visibility\s*[-–:]?\s*" + _NUM + r"(?:\s*[-–]\s*" + _NUM + r")?\s*"
    r"(miles?|meters?|metres?|m\b|km\b)", re.I)


def _vis_to_km(val: str, unit: str) -> float:
    v = float(val.replace(",", "."))
    u = unit.lower()
    if u.startswith("mile"):
        return round(v * MILE_KM, 3)
    if u.startswith("km"):
        return v
    return round(v / 1000.0, 3)


def _parse_vis(fragment: str):
    """პირველი "visibility N[-M] unit" → (km_lo, km_hi, ნედლი ტექსტი) ან None."""
    m = _VIS_RE.search(fragment or "")
    if not m:
        return None
    lo = _vis_to_km(m.group(1), m.group(3))
    hi = _vis_to_km(m.group(2), m.group(3)) if m.group(2) else lo
    return lo, hi, m.group(0).strip()


def _storm_phenomena(text: str) -> list:
    """რა მოვლენაზეა გაფრთხილება. რამდენიმე შეიძლება იყოს ერთდროულად."""
    low = (text or "").lower()
    out = []
    if "fog" in low or "ნისლ" in low:
        out.append("fog")
    elif "mist" in low or "ბურუს" in low:
        out.append("mist")
    if "thunder" in low or "ელჭექ" in low or "ჭექა" in low:
        out.append("thunderstorm")
    if re.search(r"\bwind\b|\bgust", low):
        out.append("wind")
    if re.search(r"\bsea\b|w\.h\.", low):
        out.append("sea")
    return out


def _storm_issued(text: str):
    """"14.09.26წ. 07სთ20წთ." / "15.09.26 წ. 18:35 სთ." → ("14/09/2026", "07:20")."""
    m = re.search(r"(\d{2})\.(\d{2})\.(\d{2,4})\s*წ?\.?\s*(\d{1,2})\s*(?:სთ\.?|[:.])\s*(\d{2})",
                  text or "")
    if not m:
        return None, None
    y = m.group(3)
    y = ("20" + y) if len(y) == 2 else y
    return f"{m.group(1)}/{m.group(2)}/{y}", f"{int(m.group(4)):02d}:{m.group(5)}"


def _english_block(text: str) -> str:
    """ინგლისური ნაწილი "STORM WARNING"-იდან ხელმოწერის თარიღამდე."""
    m = re.search(r"STORM\s+WARNING(.*?)(?:\n\s*\d{1,2}\.\d{1,2}\.\d{2}|$)", text or "", re.S | re.I)
    if not m:
        return ""
    return " ".join(m.group(1).split())[:500]


# ─── ქარი და მოქმედების ვადა ინგლისური ტექსტიდან (2026-10-11) ───
# 14/8372: "easterly winds of 10-15 m/s will persist until the second half
# of October 13, 2026, with occasional gusts of 23-28 m/s.
# A.W (Poti) Wind- Easterly 12-16 m/s." — ერთეული "m/s" (არა "m/sec"),
# მიმართულება სიტყვით. ძველი ნიმუშები ვერცერთს ვერ იჭერდნენ.
_DIR_WORDS = {
    "northerly": "N", "north-easterly": "NE", "northeasterly": "NE",
    "easterly": "E", "south-easterly": "SE", "southeasterly": "SE",
    "southerly": "S", "south-westerly": "SW", "southwesterly": "SW",
    "westerly": "W", "north-westerly": "NW", "northwesterly": "NW",
}
_EN_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"], 1)}
_MS = r"m\s*/\s*s(?:ec)?\.?"


# ⚠ 2026-11-27: ნოემბრიდან MTA ვადას ფარდობითად წერს — "until the morning of
#   26/11/26", "until the end of the day 15", "until the first half of the
#   night of 05", "until the evening". არც ერთი არ იკითხებოდა და ბანერი 48-
#   საათიან fallback-ზე რჩებოდა. პერიოდი მისი ᲑᲝᲚᲝᲡ მიხედვით ითვლება —
#   ბანერი ადრე არ უნდა გაქრეს.
_PERIOD_END = [  # (regex, საათი, ღამეა თუ არა — ღამე მომდევნო დილით მთავრდება)
    # 2026-12-01: 14/10039 — "until the beginning of the night" (ღამის დასაწყისი = დღის ბოლო)
    (r"(?:beginning|start)\s+of\s+(?:the\s+)?night", "23:59", False),
    (r"(?:beginning|start)\s+of\s+(?:the\s+)?day", "12:00", False),
    (r"(?:first\s+half|middle)\s+of\s+(?:the\s+)?day", "15:00", False),
    (r"(?:second\s+half|end)\s+of\s+(?:the\s+)?day", "23:59", False),
    (r"(?:first|second)\s+half\s+of\s+(?:the\s+)?night|end\s+of\s+(?:the\s+)?night", "06:00", True),
    (r"morning", "12:00", False),
    (r"afternoon", "18:00", False),
    (r"evening", "23:59", False),
    (r"night", "06:00", True),
    (r"day", "23:59", False),
]
_REL_UNTIL = re.compile(
    r"until\s+(?:the\s+)?(?P<p>" + "|".join(f"(?:{r})" for r, _, _ in _PERIOD_END) + r")"
    r"(?:\s+(?:of\s+)?(?:the\s+)?(?P<d>\d{1,2})(?:\s*/\s*(?P<m>\d{1,2})\s*/\s*(?P<y>\d{2,4}))?\b)?",
    re.I)


def _relative_until(eng, issued):
    """ფარდობითი ვადა → "YYYY-MM-DD HH:MM". issued — (DD/MM/YYYY, HH:MM) ან None."""
    from datetime import datetime, timedelta
    m = _REL_UNTIL.search(eng or "")
    if not m:
        return None
    phrase = " ".join(m.group("p").lower().split())
    hhmm, is_night = next((h, n) for r, h, n in _PERIOD_END if re.fullmatch(r, phrase))
    hh, mm = map(int, hhmm.split(":"))
    base = None
    if issued and issued[0]:
        try:
            base = datetime.strptime(f"{issued[0]} {issued[1] or '00:00'}", "%d/%m/%Y %H:%M")
        except ValueError:
            base = None
    if m.group("y"):
        y = int(m.group("y")); y += 2000 if y < 100 else 0
        try:
            return datetime(y, int(m.group("m")), int(m.group("d")), hh, mm).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return None
    if base is None:
        return None
    if m.group("d"):
        day = int(m.group("d"))
        y, mo = base.year, base.month
        if day < base.day:                       # შემდეგი თვე
            y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
        try:
            return datetime(y, mo, day, hh, mm).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return None
    cand = base.replace(hour=hh, minute=mm, second=0)
    if cand <= base or (is_night and base.hour >= 6):
        cand += timedelta(days=1)
    return cand.strftime("%Y-%m-%d %H:%M")


def _storm_valid_until(eng: str, issued=None):
    """"until the second half of October 13, 2026" → "2026-10-13 23:59"."""
    m = re.search(r"until\s+(?:the\s+)?(?:(first|second)\s+half\s+of\s+)?([A-Za-z]+)\s+"
                  r"(\d{1,2})(?:st|nd|rd|th)?,?\s*(\d{4})", eng or "", re.I)
    if m and m.group(2).lower() in _EN_MONTHS:
        hhmm = "12:00" if (m.group(1) or "").lower() == "first" else "23:59"
        return f"{m.group(4)}-{_EN_MONTHS[m.group(2).lower()]:02d}-{int(m.group(3)):02d} {hhmm}"
    m = re.search(r"until\s+(\d{1,2})\.(\d{1,2})\.(\d{2,4})", eng or "", re.I)
    if m:
        y = m.group(3) if len(m.group(3)) == 4 else "20" + m.group(3)
        return f"{y}-{int(m.group(2)):02d}-{int(m.group(1)):02d} 23:59"
    return _relative_until(eng, issued)


def _wave_ranges(txt):
    """"wave height: 100-250 cm", "w.h 80-180/ 125-250cm" → [(100,250), (80,250)]."""
    out = []
    for m in re.finditer(r"(?:\bwave\s+height|\bw\.?\s*h\.?)\s*:?\s*\(?\s*([\d\s/-]+?)\s*cm", txt or "", re.I):
        nums = [float(x) for x in re.findall(r"\d+", m.group(1))]
        if len(nums) >= 2:
            out.append((min(nums), max(nums)))
    return out


def storm_fields_from_eng(eng: str, issued=None) -> dict:
    """საშტორმოს ინგლისური ბლოკიდან: პროგნოზის ქარი/დაქროლვა, ფოთის
    ფაქტობრივი ქარი და მოქმედების ვადა. ცარიელი ველები — უბრალოდ აკლია.
    issued — (DD/MM/YYYY, HH:MM), ფარდობითი ვადისთვის ("until the evening")."""
    # ⚠ 2026-11-27: 14/9848-ში დიაპაზონი გრძელი ტირით იყო ("17–20") და
    #   დაქროლვა საერთოდ არ ჩაიწერა. ტირეები ერთ ფორმაზე მოგვყავს.
    eng = re.sub(r"[–—−]", "-", eng or "")
    out = {"forecast": {}, "poti": {}, "valid_until": _storm_valid_until(eng, issued)}
    # ⚠ 2026-12-04: "Actual Weather : Poti : SW 10-15 m/s. Sea 3 (w.h.65-115cm)" —
    #   ეს ფორმა გამყოფად არ ითვლებოდა და ფაქტობრივი ტალღა პროგნოზად იკითხებოდა.
    parts = re.split(r"(?i)\ba\.?\s*w\.?\s*(?=[:(]|poti|wind)|\bactual\s+weather\b",
                     eng or "", maxsplit=1)
    fc_part = parts[0]
    aw_part = parts[1] if len(parts) > 1 else ""

    m = re.search(r"wind\w*\D{0,30}?(\d+)\s*-\s*(\d+)\s*" + _MS, fc_part, re.I)
    if m:
        out["forecast"]["wind_range"] = (float(m.group(1)), float(m.group(2)))
    # ცვლილების ბიულეტენში რამდენიმე ეტაპია ("gusts of 17-20 … From the
    # morning of 25/11/26 … gusts of 22-27") — ვიღებთ ყველაზე ძლიერს.
    gs = [(float(a), float(b or a)) for a, b in
          re.findall(r"gusts?\D{0,20}?(\d+)(?:\s*-\s*(\d+))?\s*" + _MS, fc_part, re.I)]
    if gs:
        g = max(gs, key=lambda r: r[1])
        out["forecast"]["gust_max"] = g[1]
        out["forecast"]["gust_range"] = g
    # ტალღა მხოლოდ პროგნოზის ნაწილიდან; რამდენიმე ეტაპიდან — ყველაზე მაღალი
    # ("100-250 cm … increasing … to 180-350 cm" → 180–350)
    w = _wave_ranges(fc_part)
    if w:
        out["forecast"]["wave_cm"] = max(w, key=lambda r: r[1])
        st = [int(x) for m2 in re.finditer(r"sea(?:\s+state)?\s+(?:of\s+)?([\d\s/-]+)", fc_part, re.I)
              for x in re.findall(r"\d+", m2.group(1)) if int(x) <= 9]
        if st:
            out["forecast"]["sea_state"] = float(max(st))

    i = aw_part.lower().find("poti")
    seg = aw_part[i:] if i >= 0 else ""
    # ფოთის ნაწილი ყულევამდე
    j = seg.lower().find("kulevi")
    seg = seg[:j] if j > 0 else seg
    m = re.search(r"(\d+)\s*-\s*(\d+)\s*" + _MS, seg, re.I)
    if m:
        out["poti"]["wind_range"] = (float(m.group(1)), float(m.group(2)))
        w = re.search(r"\b((?:north|south)-?(?:east|west)erly|easterly|westerly|northerly|southerly)\b", seg, re.I)
        if w:
            out["poti"]["wind_dir_txt"] = _DIR_WORDS.get(w.group(1).lower().replace(" ", ""), "")
        else:
            l = re.search(r"\b([NSEW]{1,3})\s*\d", seg)
            if l:
                out["poti"]["wind_dir_txt"] = l.group(1).upper()
    w = _wave_ranges(seg)
    if w:
        out["poti"]["wave_cm"] = w[0]
    return out


# ═══ გაუქმების ტექსტი (2026-12-01) ═══
# 14/10087: "№14.10039 CANCELLATION The storm warning №14.10039 in the area of
#   Poti-Kulevi is canceled. A.W. (Poti)- Wind Easterly 3-4 m/s. sea state 3
#   (w.h 67-104 cm ) (Kulevi)- Wind Easterly 4-5 m/sec. 1.12.2026წ. 15:30 სთ"
#   ნომერი წერტილით, თარიღი ერთნიშნა დღით, ფაქტობრივი ამინდი ახალ ფორმატში —
#   არც ერთი არ იკითხებოდა და გაუქმება საშტორმოს ვერ ხურავდა.
# 14/9399: სათაურში "N14/9326", ტექსტში "storm warning 14/9325" (MTA-ს
#   შეცდომა; ნამდვილი 14/9326 იყო). ამიტომ ყველა ნახსენები ნომერი ინახება.
_CANCEL_NO_PATS = (
    r"^\s*[№N]?\s*(\d{1,3}[./]\d{3,6})\s+CANCEL",
    r"^\s*[№N]\s*(\d{4,6})\s+CANCEL",
    r"STORM\s+WARNING\s+[№N]?\s*(\d{1,3}[./]\d{3,6})\s+CANCEL",
    r"CANCEL\w*\s+(?:THE\s+)?STORM\s+WARNING\s+[№N]?\s*(\d{1,3}[./]\d{3,6})",
    r"s?h?torm\s+warning\s+[№N]?\s*(\d{1,3}[./]\d{3,6})\b[^.]{0,80}?\bis\s+cancel",
    r"საშტორმო\s+გაფრთხილება\s+№?\s*(\d{1,3}[./]\d{3,6})\s*-?\s*ის\s+გაუქმება",
)
_DATE_TIME_RE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})\s*წ?\.?\s*(\d{1,2})[:.](\d{2})")


def _aw_point(seg):
    """ფაქტობრივი ამინდი ერთ პუნქტზე: ქარი, მიმართულება, ზღვა."""
    out = {}
    m = re.search(r"(\d+)\s*(?:-\s*(\d+))?\s*(?:[NSEW]{1,3}\s*)?m\s*/\s*s", seg, re.I)
    if m:
        lo = float(m.group(1)); hi = float(m.group(2) or lo)
        out["wind_avg"], out["wind_max"] = lo, hi
        w = re.search(r"\b((?:north|south)-?(?:east|west)erly|easterly|westerly|northerly|southerly)\b", seg, re.I)
        d = _DIR_WORDS.get(w.group(1).lower(), "") if w else ""
        if not d:
            l = re.search(r"\b([NSEW]{1,3})\b", seg)
            d = l.group(1).upper() if l else ""
        if d:
            out["wind_dir_txt"] = d
            if d in COMPASS_DEG:
                out["wind_dir"] = COMPASS_DEG[d]
    m = re.search(r"w\.?\s*h\.?\s*\(?\s*(\d+)\s*-\s*(\d+)\s*cm", seg, re.I)
    if m:
        out["wave_cm"] = (float(m.group(1)), float(m.group(2)))
    m = re.search(r"sea(?:\s+state)?\s*[:\-]?\s*(\d+)", seg, re.I)
    if m:
        out["sea_state"] = float(m.group(1))
    return out


def cancel_fields_from_eng(text: str) -> dict:
    """გაუქმების ტექსტიდან: გაუქმებული ნომრები, თარიღი, ფაქტობრივი ამინდი."""
    t = re.sub(r"[–—−]", "-", text or "")
    nos = []
    for pat in _CANCEL_NO_PATS:
        for m in re.finditer(pat, t, re.I | re.M):
            n = m.group(1).replace(".", "/")
            if "/" not in n:
                n = "14/" + n          # "N8529" — სერიის პრეფიქსი გამოტოვებულია
            if n not in nos:
                nos.append(n)
    out = {"cancels": nos[0] if nos else None, "cancels_all": nos, "poti": {}, "kulevi": {}}
    m = _DATE_TIME_RE.search(t)
    if m:
        out["date"] = f"{int(m.group(1)):02d}/{int(m.group(2)):02d}/{m.group(3)}"
        out["time"] = f"{int(m.group(4)):02d}:{m.group(5)}"
    parts = re.split(r"(?i)\ba\.\s*w\.?", t, maxsplit=1)
    if len(parts) > 1:
        aw = parts[1]
        k = re.search(r"kulevi", aw, re.I)
        poti_seg, kul_seg = (aw[:k.start()], aw[k.end():]) if k else (aw, "")
        out["poti"] = _aw_point(poti_seg)
        out["kulevi"] = {k2: v for k2, v in _aw_point(kul_seg).items() if k2.startswith("wind")}
    return out


def parse_storm_cancellation(pdf_path: str) -> dict:
    """'საშტორმო გაფრთხილების გაუქმება' — შეიცავს ფაქტიურ ამინდს.

    ეს დამატებითი ground truth წერტილია — ორ რეგულარულ
    ფაქტიურ ბიულეტენს გარდა (04:20 და 16:20), და ყულევიც ცალკე.

    სტრუქტურა:
      STORM WARNING 14/6882 CANCELATION
      Actual Weather : Poti - E 6-10 m/sec. Sea swell 3 state (W.H. 74-119 cm).
                       Kulevi - NE  2-4 m/sec.
      26.08.2026  09:20

    ⚠ შენიშვნა: ქართულ და ინგლისურ ტექსტში ციფრები ზოგჯერ
    არ ემთხვევა (5-7 vs 6-10). ვიღებთ ინგლისურს — ის უფრო
    სტაბილურად ფორმატირებულია და პარსინგს უკეთესად ეძლევა.
    """
    out = {"type": "storm_cancel", "poti": {}, "kulevi": {}}
    with pdfplumber.open(pdf_path) as pdf:
        text = pdf.pages[0].extract_text() or ""
    out["has_cancel_text"] = bool(re.search(r"cancel", text, re.I))

    m = re.search(r"№\s*([\d/]+)", text)
    if m:
        out["bulletin_no"] = m.group(1)

    # ── აკვატორიის ამოცნობა ──
    # ⚠ დაემატა 2026-09-16. MTA ᲑᲐᲗᲣᲛᲘᲡ ბიულეტენებსაც აგზავნის იმავე
    #   ფოსტაზე, ნომრები კი თანმიმდევრულია (ფოთი 14/7588, ბათუმი 14/7589).
    #   თუ ბათუმის ბიულეტენი ფოთის მონაცემად ჩაიწერება, კალიბრაცია
    #   დაბინძურდება. `area` ველი ამას გამორიცხავს.
    low = text.lower()
    has_poti = ("poti" in low) or ("ფოთ" in text)
    has_batumi = ("batumi" in low) or ("ბათუმ" in text)
    out["area"] = "poti" if has_poti else ("batumi" if has_batumi else "unknown")

    # ── გაუქმებული გაფრთხილების ნომერი ──
    # ᲝᲠᲘ ᲤᲝᲠᲛᲐᲢᲘ გვხვდება:
    #   "STORM WARNING 14/6882 CANCELATION"
    #   "CANCELLATION THE STORM WARNING 14/7589"   ← 2026-09-16-ზე დაფიქსირდა
    # ⚠ 2026-10-10: "№" ნიშანი დაემატა — რეალურ PDF-ში წერია
    #   "STORM WARNING №14/7539 Cancelation" და ძველი ნიმუში ვერ იჭერდა.
    for pat in (r"STORM\s+WARNING\s+№?\s*([\d/]+)\s+CANCEL",
                r"CANCEL\w*\s+(?:THE\s+)?STORM\s+WARNING\s+№?\s*([\d/]+)",
                r"storm\s+warning\s+№?\s*([\d/]+)\s+is\s+cancel",
                r"საშტორმო\s+გაფრთხილება\s+№?\s*([\d/]+)\s*-?\s*ის\s+გაუქმება"):
        m = re.search(pat, text, re.I)
        if m:
            out["cancels"] = m.group(1)
            break
    # ახალი ფორმატები (წერტილიანი ნომერი, რამდენიმე ნომერი) — იხ. cancel_fields_from_eng
    _cx = cancel_fields_from_eng(text)
    if _cx["cancels_all"]:
        if "/" not in (out.get("cancels") or ""):
            out["cancels"] = _cx["cancels"]
        out["cancels_all"] = sorted(set(_cx["cancels_all"]) | ({out["cancels"]} if out.get("cancels") else set()))

    # ── თარიღი და დრო ──
    # "26.08.2026  09:20"  და  "16.09.2026წ. 14:20სთ."
    m = _DATE_TIME_RE.search(text)
    if m:
        out["date"] = f"{int(m.group(1)):02d}/{int(m.group(2)):02d}/{m.group(3)}"
        out["time"] = f"{int(m.group(4)):02d}:{m.group(5)}"

    # ── ფოთი: "Poti - E 6-10 m/sec" ──
    m = re.search(r"Poti\s*[-–:]\s*([NSEW]{1,3})\s*(\d+)\s*-\s*(\d+)\s*m/sec", text, re.I)
    if m:
        d = m.group(1).upper()
        lo, hi = float(m.group(2)), float(m.group(3))
        out["poti"]["wind_dir_txt"] = d
        if d in COMPASS_DEG:
            out["poti"]["wind_dir"] = COMPASS_DEG[d]
        # _compare_to_portal-ის კონტრაქტი: საშუალო და მაქსიმუმი
        out["poti"]["wind_avg"] = lo
        out["poti"]["wind_max"] = hi
    else:
        # ── ალტერნატიული ფორმატი (2026-09-16) ──
        #   "A.W. Wind : NW 3 m/sec."      — ერთი მნიშვნელობა
        #   "A.W. Wind : NW 3-4 m/sec."    — დიაპაზონი
        m = re.search(r"A\.?\s*W\.?\s*Wind\s*[:\-–]\s*([NSEW]{1,3})\s*"
                      r"(\d+)(?:\s*-\s*(\d+))?\s*m/sec", text, re.I)
        if m:
            d = m.group(1).upper()
            lo = float(m.group(2))
            hi = float(m.group(3)) if m.group(3) else lo
            out["poti"]["wind_dir_txt"] = d
            if d in COMPASS_DEG:
                out["poti"]["wind_dir"] = COMPASS_DEG[d]
            out["poti"]["wind_avg"] = lo
            out["poti"]["wind_max"] = hi

    # ── ტალღა: "Sea swell 3 state (W.H. 74-119 cm)" ──
    m = re.search(r"Sea\s+swell\s+(\d+)\s*state\s*\(?\s*W\.?H\.?\s*(\d+)\s*-\s*(\d+)\s*cm",
                  text, re.I)
    if m:
        out["poti"]["sea_state"] = float(m.group(1))
        out["poti"]["wave_cm"] = (float(m.group(2)), float(m.group(3)))
    else:
        # "Sea 3 state. w.h. ( 50-125 cm.)" — პროგნოზის ნაწილი
        m = re.search(r"Sea\s+(\d+)\s*state\.?\s*w\.?h\.?\s*\(?\s*"
                      r"(\d+)\s*-\s*(\d+)\s*cm", text, re.I)
        if m:
            fc_sea = (float(m.group(1)), float(m.group(2)), float(m.group(3)))
        else:
            fc_sea = None
        # "A.W. ... Sea : 3 state." — ფაქტიური ბალიანობა, სიმაღლის გარეშე
        m = re.search(r"Sea\s*[:\-–]\s*(\d+)\s*state", text, re.I)
        if m:
            out["poti"]["sea_state"] = float(m.group(1))
        elif fc_sea:
            out["poti"]["sea_state"] = fc_sea[0]
        if fc_sea:
            out.setdefault("forecast", {})["sea_state"] = fc_sea[0]
            out["forecast"]["wave_cm"] = (fc_sea[1], fc_sea[2])

    # ── ყულევი: "Kulevi - NE  2-4 m/sec" ──
    m = re.search(r"Kulevi\s*[-–:]\s*([NSEW]{1,3})\s*(\d+)\s*-\s*(\d+)\s*m/sec", text, re.I)
    if m:
        d = m.group(1).upper()
        out["kulevi"]["wind_dir_txt"] = d
        if d in COMPASS_DEG:
            out["kulevi"]["wind_dir"] = COMPASS_DEG[d]
        out["kulevi"]["wind_avg"] = float(m.group(2))
        out["kulevi"]["wind_max"] = float(m.group(3))

    # ── ხილვადობა (ნისლის გაუქმება): "a.w. Poti-Kulevi visibility -10 miles" ──
    m = re.search(r"Poti[^\n]*?visibility[^\n]*", text, re.I)
    v = _parse_vis(m.group(0)) if m else None
    if v:
        out["poti"]["vis_km"] = v[0]

    # თარიღი ორნიშნა წლით ("14.09.26წ. 10:00სთ.") ზემოთ არ იჭერდა
    if "date" not in out:
        d, t = _storm_issued(text)
        if d:
            out["date"], out["time"] = d, t
    out["text_eng"] = _english_block(text)
    for area in ("poti", "kulevi"):
        for k, v in _cx[area].items():
            out[area].setdefault(k, v)
    return out


def parse_storm_warning(pdf_path: str) -> dict:
    """'საშტორმო გაფრთხილება' — თავისუფალი ტექსტი, ინგლისური ბლოკიდან ვიღებთ.

    სტრუქტურა:
      In the area of Poti-Kulevi will be ... wind 8-13 m/sec ... gust until to 17 m/sec.
      Sea 4 (w.h. 125-250 cm.).
      a.w. (Poti) Wind- W 6-7 m/sec.        ← nowcast (actual)
      Sea waves 3 (w.h. 89-116 cm).         ← nowcast sea
    """
    out = {"type": "storm_warning", "poti": {}}
    with pdfplumber.open(pdf_path) as pdf:
        text = pdf.pages[0].extract_text() or ""

    m = re.search(r"№\s*([\d/]+)", text)
    if m: out["bulletin_no"] = m.group(1)
    m = re.search(r"(\d{2}\.\d{2}\.\d{2}\s*წ\.\s*\d{1,2}:\d{2})", text)
    if m: out["issued"] = m.group(1).strip()

    # ── forecast ნაწილი (მთელი აკვატორია) ──
    fc = {}
    m = re.search(r"wind\s+(\d+)-(\d+)\s*m/sec.*?gust\s+until\s+to\s+(\d+)\s*m/sec", text, re.I)
    if m:
        fc["wind_range"] = (float(m.group(1)), float(m.group(2)))
        fc["gust_max"] = float(m.group(3))
    m = re.search(r"Sea\s+(\d+)\s*\(w\.h\.\s*(\d+)-(\d+)\s*cm", text, re.I)
    if m:
        fc["sea_state"] = float(m.group(1))
        fc["wave_cm"] = (float(m.group(2)), float(m.group(3)))
    out["forecast"] = fc

    # ── nowcast ნაწილი: a.w. (Poti) ──
    m = re.search(r"a\.w\.\s*\(Poti\)\s*Wind-?\s*([NSEW]{1,2})\s*(\d+)-(\d+)\s*m/sec", text, re.I)
    if m:
        out["poti"]["wind_dir_txt"] = m.group(1).upper()
        out["poti"]["wind_range"] = (float(m.group(2)), float(m.group(3)))
    # Sea waves N (w.h. XX-YY cm) — პირველი "Sea waves" ფოთისაა
    m = re.search(r"Sea\s+waves\s+(\d+)\s*\(w\.h\.\s*(\d+)-(\d+)\s*cm", text, re.I)
    if m:
        out["poti"]["sea_state"] = float(m.group(1))
        out["poti"]["wave_cm"] = (float(m.group(2)), float(m.group(3)))

    # ── ალტერნატიული ფორმატი (14/7588):
    #   "Wind NW/W 6-11 m/sec, with ocasionally gusts 12-15 m/sec."
    #   "Sea 3-4/ 4 state (W.H 80-180/ 125-250cm)"
    #   "A.W. (Poti)- SW 4-5 m/sec."
    if "wave_cm" not in fc:
        m = re.search(r"sea\s+([\d\-/ ]+?)\s*state\s*\(\s*W\.?\s*H\.?\s*"
                      r"([\d\-/ ]+?)\s*cm", text, re.I)
        if m:
            nums = [float(x) for x in re.findall(r"\d+", m.group(2))]
            if len(nums) >= 2:
                fc["wave_cm"] = (min(nums), max(nums))
            st = [float(x) for x in re.findall(r"\d+", m.group(1))]
            if st:
                fc["sea_state"] = max(st)
    # ── ნისლი / ხილვადობა (დაემატა 2026-10-10) ──
    # ინგლისური ბლოკი ორ ნაწილად: პროგნოზი "A.W."-მდე, nowcast — მის შემდეგ.
    eng = _english_block(text)
    out["text_eng"] = eng
    out["phenomena"] = _storm_phenomena(eng or text)
    extra = storm_fields_from_eng(eng, _storm_issued(text))
    # ტალღა/ბალიანობა მთელი ტექსტიდან ფაქტობრივ ნაწილსაც იჭერდა (14/10208:
    # „65–115 სმ“ პროგნოზად) — პროგნოზის ნაწილიდან ამოღებული უპირატესია.
    for k in ("wave_cm", "sea_state"):
        if k in extra["forecast"]:
            fc[k] = extra["forecast"][k]
    for k, v in extra["forecast"].items():
        fc.setdefault(k, v)
    for k, v in extra["poti"].items():
        out["poti"].setdefault(k, v)
    if extra.get("valid_until"):
        out["valid_until"] = extra["valid_until"]
    parts = re.split(r"(?i)\ba\.\s*w\.", eng, maxsplit=1)
    fc_part = parts[0]
    aw_part = parts[1] if len(parts) > 1 else ""
    v = _parse_vis(fc_part)
    if v:
        fc["vis_km"] = (v[0], v[1])
        fc["vis_text"] = v[2]
    i = aw_part.lower().find("poti")
    v = _parse_vis(aw_part[i:]) if i >= 0 else None
    if v:
        out["poti"]["vis_km"] = v[0]

    d, t = _storm_issued(text)
    if d:
        out["date"], out["time"] = d, t

    return out


# ═══════════════════════════════════════════════════════════════
#  Forecast პარსერი (ცხრილი, day/night)
# ═══════════════════════════════════════════════════════════════

FC_FIELD_MAP = {
    "wind (speed m/s)":         "wind_speed",   # value შემდეგ 'note' რიგშია
    "wave height (cm)":         "wave_cm",
    "sea state (duglas force)": "sea_state",
    "visibility (miles)":       "vis_miles",
    # დაემატა 2026-08-26. ⚠ პროგნოზის ცხრილში ეს ეტიკეტები
    # ნაგულისხმევია — რეალურ PDF-ზე გადამოწმებას ისახებს.
    # თუ სახელი არ ემთხვევა, ველი უბრალოდ არ ამოიცნობა —
    # შედარება გამოიტოვება, შეცდომა არ მოხდება.
    "precipitation":            "precip",
    "cloud cover":              "cloud",
}


def _fc_num_pair(val: str):
    """'50-125/ 70-160' → {'lo': (50,125), 'hi': (70,160)} (ორი დიაპაზონი 6სთ-ბლოკებზე);
       '6-11' → (6,11); '3/ 3-4' → {'a':3,'b':(3,4)}. აბრუნებს raw-ს + parsed-ს."""
    if not val or not val.strip():
        return None
    return val.strip()  # raw ვინახავთ; ინტერპრეტაცია მოგვიანებით (day-ს 2 ბლოკი აქვს)


_GUST_IN_CELL = re.compile(r"(?:დაქროლვ\S*|gusts?)\D{0,25}?(\d+(?:[.,]\d+)?)\s*-\s*(\d+(?:[.,]\d+)?)", re.I)


def _split_wind_gust(cell):
    """ქარის უჯრა, რომელშიც დაქროლვაც წერია, ორად იყოფა.

    ⚠ 2026-10-15 (WF14/8540): '10-15\nდაქროლვა\nWith gusts 18-23' —
      დაქროლვა ცალკე 'note' რიგში კი არა, ქარის უჯრაში იყო. ქარის
      დიაპაზონი ვერ იკითხებოდა, დაქროლვად კი მეზობელი 8-13 ჩაიწერა.
    აბრუნებს (ქარის ნედლი სტრიქონი, (lo, hi) ან None).
    """
    raw = _fc_num_pair(cell)
    if not raw:
        return raw, None
    m = _GUST_IN_CELL.search(raw)
    if not m:
        return raw, None
    gust = (_num(m.group(1)), _num(m.group(2)))
    head = raw[:m.start()]
    w = re.match(r"\s*(\d[\d\s.,/-]*\d|\d)", head)
    wind = w.group(1).strip() if w else head.strip()
    return (wind or None), gust


def _set_wind(out, day_val, night_val):
    for col, period in ((day_val, "day"), (night_val, "night")):
        wind, gust = _split_wind_gust(col)
        out["poti"][period]["wind_speed"] = wind
        if gust:
            out["poti"][period]["gust"] = gust


_VALID_START = re.compile(r"\d{1,2}/\d{1,2}/\s*\d{4}\s*წ")
_DATE_RE = re.compile(r"(\d{1,2})/(\d{1,2})/\s*(\d{4})")
_TIME_RE = re.compile(r"(?<![\d/])(\d{1,2})[:.](\d{2})(?!\d)")


def forecast_valid(text):
    """→ '15/10/2026 წ. 10:00 სთ-დან 16/10/2026 წ. 10:00 სთ-მდე'.

    ⚠ 2026-10-15: ძველი regex ქვედა კოლონტიტულის თარიღიდან ('10/15/2026')
      იწყებოდა და მისამართს, ტელეფონს და სხვას იჭერდა. ზოგ PDF-ში კი
      ცხრილის სათაურები ('Poti Kulevi', 'დღე ღამე') თარიღსა და დროს
      შორის ერევა. ამიტომ მონაკვეთს 'წ.'-იანი თარიღიდან 'სთ-მდე'-მდე
      ვჭრით და მასში პირველ/ბოლო თარიღსა და დროს ვიღებთ.
    """
    text = text or ""
    st = _VALID_START.search(text)
    if not st:
        return None
    end = text.find("სთ-მდე", st.start())
    if end < 0:
        return None
    seg = text[st.start():end]
    dates, times = _DATE_RE.findall(seg), _TIME_RE.findall(seg)
    if len(dates) < 2 or len(times) < 2:
        return None
    (d1, m1, y1), (d2, m2, y2) = dates[0], dates[-1]
    (h1, n1), (h2, n2) = times[0], times[-1]
    return (f"{int(d1):02d}/{int(m1):02d}/{y1} წ. {int(h1):02d}:{n1} სთ-დან "
            f"{int(d2):02d}/{int(m2):02d}/{y2} წ. {int(h2):02d}:{n2} სთ-მდე")


def parse_forecast(pdf_path: str) -> dict:
    """'ამინდის პროგნოზი ფოთი' — ცხრილი. ფოთი = სვეტები 1(day),2(night).

    day/night სვეტებში ხშირად '50-125/ 70-160' ორი 6სთ-ბლოკია.
    ნედლ სტრიქონებს ვინახავთ — ინტერპრეტაცია კონსენსუსთან შედარებისას.
    """
    out = {"type": "forecast", "poti": {"day": {}, "night": {}}}
    with pdfplumber.open(pdf_path) as pdf:
        page = pdf.pages[0]
        text = page.extract_text() or ""
        tables = page.extract_tables()

    m = re.search(r"№\s*(WF[\d/]+)", text)
    if m: out["bulletin_no"] = m.group(1)
    v = forecast_valid(text)
    if v: out["valid"] = v

    prev_label = None
    last_field = None
    for table in tables:
        for row in table:
            if not row or len(row) < 3:
                continue
            key = _label_key(row[0])
            # ფოთი: სვეტი 1 = day, სვეტი 2 = night
            day_val   = row[1] if len(row) > 1 else None
            night_val = row[2] if len(row) > 2 else None

            # wind speed მნიშვნელობა შემდეგ 'note' რიგშია (ცხრილის თავისებურება)
            if key in FC_FIELD_MAP:
                fld = FC_FIELD_MAP[key]
                if fld == "wind_speed" and not (day_val or "").strip():
                    prev_label = "wind_speed_pending"
                    continue
                if fld == "wind_speed":
                    _set_wind(out, day_val, night_val)
                else:
                    out["poti"]["day"][fld]   = _fc_num_pair(day_val)
                    out["poti"]["night"][fld] = _fc_num_pair(night_val)
                last_field = fld
            elif key.startswith("note") and prev_label == "wind_speed_pending":
                _set_wind(out, day_val, night_val)
                prev_label = None
            # gust note (Occasional gusts 12-15). ქარის უჯრაში ჩაწერილი
            # დაქროლვა უპირატესია — note მხოლოდ ცარიელ პერიოდს ავსებს.
            elif "note" in key and any("gust" in (c or "").lower() for c in (day_val, night_val)):
                cols = {"day": day_val, "night": night_val}
                g_any = None
                for period, col in cols.items():
                    mm = re.search(r"(\d+)\s*-\s*(\d+)", col or "")
                    if mm and "gust" in (col or "").lower():
                        cols[period] = (float(mm.group(1)), float(mm.group(2)))
                        g_any = g_any or cols[period]
                    else:
                        cols[period] = None
                for period in ("day", "night"):
                    g = cols[period] or g_any
                    if g and not out["poti"][period].get("gust"):
                        out["poti"][period]["gust"] = g
                last_field = None

            # დანარჩენი note-ები — ახლა აღარ იკარგება (დაემატა 2026-08-26).
            #
            # სწორედ აქ ზიბა სინოპტიკოსის თვისებრივი შეფასება, რომელსაც
            # მოდელი ვერ აწარმოებს: "მოსალოდნელია ელჭექა", ადგილობრივი
            # გაძლიერება და სხვ. ვინახავთ ბოლო ველზე მიმაგრებულად.
            elif "note" in key and last_field:
                for col, period in ((day_val, "day"), (night_val, "night")):
                    t = re.sub(r"\s+", " ", (col or "")).strip()
                    if t:
                        out["poti"][period][f"{last_field}_note"] = t
                last_field = None

    return out


def parse_mta_pdf(pdf_path: str, subject: str = "") -> dict:
    """Router — subject-ის მიხედვით სწორ პარსერს ირჩევს."""
    s = (subject or "").lower()
    if "ფაქტიური" in s or "actual" in s:
        return parse_actual_weather(pdf_path)
    # გაუქმება ცალკე ტიპია — სხვა სტრუქტურა აქვს და ფაქტიურ ამინდს შეიცავს
    if "გაუქმებ" in s or "cancel" in s:
        r = parse_storm_cancellation(pdf_path)
        # ⚠ 2026-12-01: 14/9427 ფაილის სახელში „გაუქმება“ ეწერა, PDF კი ჩვეულებრივი
        #   საშტორმო იყო (მოგვიანებით 14/9446-მა გააუქმა). ბანერზე არ გამოჩნდა.
        if not r.get("cancels") and not r.get("has_cancel_text"):
            return parse_storm_warning(pdf_path)
        return r
    if "საშტორმო" in s or "storm" in s:
        return parse_storm_warning(pdf_path)
    if "პროგნოზი" in s or "forecast" in s:
        return parse_forecast(pdf_path)
    # subject უცნობია — ვცდით შიგთავსით
    with pdfplumber.open(pdf_path) as pdf:
        txt = (pdf.pages[0].extract_text() or "").lower()
    if "cancelation" in txt or "cancellation" in txt or "გაუქმებ" in txt:
        return parse_storm_cancellation(pdf_path)
    if "საშტორმო გაფრთხილება" in txt or "storm warning" in txt:
        return parse_storm_warning(pdf_path)
    if "ფაქტიური ამინდი" in txt or "actual weather" in txt:
        return parse_actual_weather(pdf_path)
    if "პროგნოზი" in txt or "forecast" in txt:
        return parse_forecast(pdf_path)
    return {"type": "unknown"}
