"""
MTA ბიულეტენების ingest — observation-only.

გამოძახება (workflow-დან):  python mta_ingest.py

აკეთებს:
  1. კითხულობს ყველა PDF-ს mta_bulletins/ ფოლდერიდან
  2. ცნობს ტიპს (actual / storm_warning / forecast) filename/შიგთავსით
  3. აპარსებს mta_parser-ით
  4. ამატებს mta_log.json-ში (dedup ბიულეტენის ნომრით)
  5. actual/storm nowcast-ს ადარებს იმ საათის data.json-ის კონსენსუსს (თუ არსებობს)

⚠️ კონსენსუსში / data.json-ში არ ერევა. ცალკე ფაილია (mta_log.json).
   ჩავარდნა პორტალს არ აზიანებს.
"""

import json, os, glob, sys, logging, re
from collections import Counter
from datetime import datetime, timezone, timedelta

from mta_parser import (parse_mta_pdf, wave_cm_to_m, storm_fields_from_eng, _storm_phenomena,
                        _split_wind_gust, forecast_valid, cancel_fields_from_eng)

TBILISI_TZ   = timezone(timedelta(hours=4))
BULLETIN_DIR = "mta_bulletins"
LOG_FILE     = "mta_log.json"
DATA_FILE    = "data.json"

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%H:%M:%S")
log = logging.getLogger("mta_ingest")


def _subject_from_name(fname: str) -> str:
    """filename-იდან subject-ის მიახლოება (Power Automate ფაილს ბიულეტენის
    სახელით ინახავს; მაგ. 'ფაქტიური_ამინდი_ფოთი_...pdf')."""
    base = os.path.basename(fname).lower()
    if "ფაქტიური" in base or "actual" in base:   return "ფაქტიური ამინდი ფოთი"
    # ⚠ 2026-10-10: გაუქმება აქამდე ჩვეულებრივ გაფრთხილებად ცნობდა —
    #   „საშტორმო“ სახელშიც წერია. 14-ვე გაუქმება storm_warning-ად ჩაიწერა,
    #   საშტორმოს ფანჯრები არასდროს იხურებოდა („ღია: 27“).
    if ("საშტორმო" in base or "storm" in base) and ("გაუქმებ" in base or "cancel" in base):
        return "საშტორმო გაფრთხილების გაუქმება"
    if "საშტორმო" in base or "storm" in base:     return "საშტორმო გაფრთხილება"
    if "პროგნოზი" in base or "forecast" in base or base.startswith("wf"): return "ამინდის პროგნოზი ფოთი"
    return ""   # router შიგთავსით ცდის


def _load_log() -> dict:
    try:
        with open(LOG_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {"entries": []}



def _dt_of(entry):
    """ჩანაწერის დრო datetime-ად. date: '16/09/2026' ან '16 / სექტემბერი / 2026'."""
    ds = (entry.get("date") or "").strip()
    ts = (entry.get("time") or "").strip()
    if not ds or not ts:
        return None
    try:
        parts = [x.strip() for x in ds.split("/")]
        if len(parts) != 3:
            return None
        day = int(parts[0])
        mon = GEO_MONTHS.get(parts[1])
        if mon is None and parts[1].isdigit():
            mon = int(parts[1])
        year = int(parts[2].replace("წ.", "").strip())
        hh, mm = ts.split(":")[0], ts.split(":")[1][:2]
        return datetime(year, mon, day, int(hh), int(mm), tzinfo=TBILISI_TZ)
    except Exception:
        return None


def _build_storm_windows(dblog: dict, portal_hours: dict) -> list:
    """საშტორმოს ფანჯრები: გამოცხადებიდან გაუქმებამდე.

    ═══ რატომ ═══
    MTA-ს საშტორმო ᲛᲓᲒᲝᲛᲐᲠᲔᲝᲑᲘᲡ დეკლარაციაა და არა პირობის გაზომვა.
    ის ძალაში რჩება, სანამ გაუქმება არ გამოვა — ეს კი სინოპტიკოსის
    გადაწყვეტილებაა და დაგვიანებით მოდის. ამასობაში რეალური ამინდი
    უკვე დაწყნარებულია და პორტი მუშაობს ფაქტიური ამინდით.

    სამი სხვადასხვა რამაა და აქამდე ერთმანეთში ერეოდა:
      • ᲞᲘᲠᲝᲑᲐ        — რა ხდება ზღვაზე ახლა (პორტალის ამოცანა)
      • ᲓᲔᲙᲚᲐᲠᲐᲪᲘᲐ    — MTA-ს საშტორმოს ფორმალური სტატუსი
      • ᲒᲐᲓᲐᲬᲧᲕᲔᲢᲘᲚᲔᲑᲐ — მანევრი შესრულდა თუ არა (პორტ-კონტროლი)

    ⚠ ᲗᲣ ᲡᲐᲨᲢᲝᲠᲛᲝ ᲛᲝᲥᲛᲔᲓᲔᲑᲡ ᲓᲐ ᲞᲝᲠᲢᲐᲚᲘ ᲛᲨᲕᲘᲓ ᲞᲘᲠᲝᲑᲔᲑᲡ ᲐᲩᲕᲔᲜᲔᲑᲡ,
      ᲔᲡ ᲐᲕᲢᲝᲛᲐᲢᲣᲠᲐᲓ ᲨᲔᲪᲓᲝᲛᲐ ᲐᲠ ᲐᲠᲘᲡ — შესაძლოა ზუსტად ის მომენტია,
      როცა პორტალი დეკლარაციაზე უფრო სწორია.

    `calm_tail_h` — რამდენი საათი იდგა პორტალი `operational`-ზე
    გაუქმებამდე. ეს არის ის რიცხვი, რომელიც პორტალის ღირებულებას
    რაოდენობრივად ზომავს.
    """
    ents = dblog.get("entries", [])
    warns, cancels = [], []
    for e in ents:
        if e.get("type") not in ("storm_warning", "storm_cancel"):
            continue
        if (e.get("area") or "poti") != "poti":
            continue
        (cancels if e.get("cancels") else warns).append(e)

    by_no = {w.get("bulletin_no"): w for w in warns if w.get("bulletin_no")}
    windows = []
    used = set()

    for c in cancels:
        tgt = c.get("cancels")
        w = by_no.get(tgt)
        t0 = _dt_of(w) if w else None
        t1 = _dt_of(c)
        win = {
            "warning": tgt,
            "cancel": c.get("bulletin_no"),
            "issued": t0.strftime("%Y-%m-%dT%H:%M") if t0 else None,
            "cancelled": t1.strftime("%Y-%m-%dT%H:%M") if t1 else None,
        }
        if t0 and t1:
            win["duration_h"] = round((t1 - t0).total_seconds() / 3600, 1)
            # პორტალის სტატუსი ფანჯრის განმავლობაში
            cur, calm_tail, seen_h = t0, 0, 0
            seq = []
            while cur <= t1:
                st = portal_hours.get(cur.strftime("%Y-%m-%dT%H:00"))
                if st:
                    seen_h += 1
                    seq.append(st)
                cur += timedelta(hours=1)
            if seq:
                win["portal_hours"] = seen_h
                win["portal_statuses"] = dict(Counter(seq))
                for st in reversed(seq):
                    if st == "operational":
                        calm_tail += 1
                    else:
                        break
                win["calm_tail_h"] = calm_tail
        if tgt:
            used.add(tgt)
        windows.append(win)

    # ღია ფანჯრები — გაუქმება ჯერ არ მოსულა
    for w in warns:
        no = w.get("bulletin_no")
        if no and no not in used:
            t0 = _dt_of(w)
            windows.append({
                "warning": no, "cancel": None,
                "issued": t0.strftime("%Y-%m-%dT%H:%M") if t0 else None,
                "cancelled": None, "open": True,
            })

    windows.sort(key=lambda x: x.get("issued") or "")
    return windows


def _save_log(dblog: dict):
    with open(LOG_FILE, "w", encoding="utf-8") as f:
        json.dump(dblog, f, ensure_ascii=False, indent=2)


# "…_10.10.2026წ._05.40_სთ" და "…_23.09.2026წ._შეცვლა_14.05სთ" (შუაში სიტყვა)
_NAME_DT_RE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})\s*წ?\.?[_\s]*(?:[^\d_.]+_)?(\d{2})[._:](\d{2})")


def _dt_from_name(fname: str):
    """"..._10.10.2026წ._05.40_სთ..pdf" → ("10/10/2026", "05:40") ან (None, None)."""
    m = _NAME_DT_RE.search(os.path.basename(fname or ""))
    if not m:
        return None, None
    return f"{m.group(1)}/{m.group(2)}/{m.group(3)}", f"{m.group(4)}:{m.group(5)}"


def _repair_storm_entries(dblog: dict) -> int:
    """ძველი საშტორმო ჩანაწერების გასწორება (იდემპოტენტური).

    ⚠ 2026-10-10: ორი ხარვეზი ჟურნალში დარჩა:
      1. გაუქმებები storm_warning-ად იწერებოდა, თან ნომრად გაუქმებული
         გაფრთხილების ნომერი ეწერებოდა (სახელიდან). ფანჯრები არ იხურებოდა.
      2. საშტორმოს თარიღი/დრო არ იწერებოდა — `_dt_of` None-ს აბრუნებდა.
    PDF-ები წაშლილია, მაგრამ ორივე ფაილის სახელიდან აღდგება.
    """
    n = 0
    for e in dblog.get("entries", []):
        src = e.get("source_file") or ""
        if e.get("type") == "storm_warning" and "გაუქმებ" in src and not e.get("retyped_from"):
            e["type"] = "storm_cancel"
            e["cancels"] = _bulletin_no_from_name(src)
            e["bulletin_no"] = None          # სახელიდან აღებული — გაუქმებულისაა
            e["bulletin_no_source"] = "repaired"
            n += 1
        # 2026-12-01: გაუქმების ახალი ფორმატები (იხ. cancel_fields_from_eng) —
        #   წერტილიანი ნომერი, ერთნიშნა დღე, A.W.-ს ახალი ჩანაწერი. ასევე
        #   საშტორმო, რომელიც სახელის გამო გაუქმებად ჩაიწერა (14/9427).
        if e.get("type") == "storm_cancel" and e.get("text_eng"):
            te = e["text_eng"]
            if not e.get("cancels") and not re.search(r"cancel", te, re.I):
                e["type"] = "storm_warning"
                e.pop("cancels", None)
                e["retyped_from"] = "storm_cancel"
                n += 1
            else:
                cx = cancel_fields_from_eng(te)
                if cx["cancels"] and "/" not in (e.get("cancels") or ""):
                    e["cancels"] = cx["cancels"]
                    n += 1
                allc = sorted(set(cx["cancels_all"]) | ({e["cancels"]} if e.get("cancels") else set()))
                if allc and e.get("cancels_all") != allc:
                    e["cancels_all"] = allc
                    n += 1
                if cx.get("date") and not e.get("date"):
                    e["date"], e["time"] = cx["date"], cx["time"]
                    n += 1
                for area in ("poti", "kulevi"):
                    cur = e.get(area) if isinstance(e.get(area), dict) else {}
                    add = {k: v for k, v in cx[area].items() if k not in cur}
                    if add:
                        cur.update(add)
                        e[area] = cur
                        n += 1
        if e.get("type") in ("storm_warning", "storm_cancel") and not e.get("date"):
            d, t = _dt_from_name(src)
            if d:
                e["date"], e["time"] = d, t
                n += 1
        # 2026-10-11: ქარი "m/s"-ით და ვადა ("until ... October 13") ძველი
        #   პარსერით არ იკითხებოდა. text_eng შენახულია — იქიდან ვავსებთ
        #   მხოლოდ აკლებულ ველებს, არსებულს არ ვეხებით.
        if e.get("type") == "storm_warning" and e.get("text_eng"):
            ex = storm_fields_from_eng(e["text_eng"], (e.get("date"), e.get("time")))
            changed = False
            # 2026-12-04: პროგნოზის ტალღა ფაქტობრივიდან იკითხებოდა — ეს ველი
            #   text_eng-ის პროგნოზის ნაწილიდან გადაიწერება (არა მხოლოდ ივსება).
            fc0 = e.get("forecast") if isinstance(e.get("forecast"), dict) else {}
            _n = lambda v: list(v) if isinstance(v, (list, tuple)) else v
            for k in ("wave_cm", "sea_state"):
                v = ex["forecast"].get(k)
                if v is not None and _n(fc0.get(k)) != _n(v):
                    fc0[k] = _n(v)
                    changed = True
            e["forecast"] = fc0
            for blk in ("forecast", "poti"):
                cur = e.get(blk) if isinstance(e.get(blk), dict) else {}
                for k, v in ex[blk].items():
                    if k not in cur:
                        cur[k] = v
                        changed = True
                e[blk] = cur
            if ex.get("valid_until") and not e.get("valid_until"):
                e["valid_until"] = ex["valid_until"]
                changed = True
            if not e.get("phenomena"):
                ph = _storm_phenomena(e["text_eng"])
                if ph:
                    e["phenomena"] = ph
                    changed = True
            n += changed
        # 2026-10-15: პროგნოზის ქარის უჯრაში ჩაწერილი დაქროლვა
        #   ('10-15 … With gusts 18-23') და კოლონტიტულიანი valid.
        if e.get("type") == "forecast":
            for blk in (e.get("poti") or {}).values():
                if not isinstance(blk, dict):
                    continue
                wind, gust = _split_wind_gust(blk.get("wind_speed"))
                if gust and (wind != blk.get("wind_speed") or list(gust) != blk.get("gust")):
                    blk["wind_speed"], blk["gust"] = wind, list(gust)
                    n += 1
            v = e.get("valid") or ""
            if "სთ-დან" in v:
                fixed = forecast_valid(v)
                if fixed and fixed != v:
                    e["valid"] = fixed
                    n += 1
    return n


def _seen_ids(dblog: dict) -> set:
    return {e.get("bulletin_no") for e in dblog.get("entries", []) if e.get("bulletin_no")}


def _seen_files(dblog: dict) -> set:
    """მეორე ხაზის dedup — ფაილის სახელით.

    თუ ბიულეტენის ნომერი არც PDF-ში წაიკითხა და არც სახელიდან ამოვიდა,
    ერთადერთი, რაც ჩანაწერს აიდენტიფიცირებს, source_file-ია. გაშვება
    შუაში რომ გაწყდეს (_save_log ჩავარდა → PDF-ები არ წაიშალა),
    შემდეგი გაშვება იმავე ფაილს თავიდან არ ჩაწერს.
    """
    return {e.get("source_file") for e in dblog.get("entries", []) if e.get("source_file")}


# ფაილის სახელში ნომერი ყოველთვის დევს: "..._WF_14.6986_26.08.26_22.00_სთ..pdf"
# ან "..._№_14.6970_26.08.2026_წ._16_სთ..pdf"
_BNO_RE = re.compile(r"(WF)?[\s_]*(?:№[\s_]*)?(\d{1,3})[.\-/](\d{3,5})")


def _bulletin_no_from_name(fname: str):
    """ნომრის ამოღება ფაილის სახელიდან — მხოლოდ სათადარიგო გზა.

    ⚠️ საშტორმოს გაუქმებაზე არ გამოიყენება: იქ სახელში გაუქმებული
    გაფრთხილების ნომერი წერია, თავად გაუქმების ჩანაწერისა კი — არა
    (მაგ. სახელში 14.6882, PDF-ში 14/6922). არასწორ ნომერს ჩავწერდით.
    """
    m = _BNO_RE.search(os.path.basename(fname))
    if not m:
        return None
    prefix = "WF" if m.group(1) else ""
    return f"{prefix}{m.group(2)}/{m.group(3)}"


# ქართული თვეები — ბიულეტენის თარიღის გასარჩევად ("26 / აგვისტო / 2026")
GEO_MONTHS = {
    "იანვარი": 1, "თებერვალი": 2, "მარტი": 3, "აპრილი": 4,
    "მაისი": 5, "ივნისი": 6, "ივლისი": 7, "აგვისტო": 8,
    "სექტემბერი": 9, "ოქტომბერი": 10, "ნოემბერი": 11, "დეკემბერი": 12,
}


def _load_portal_now():
    """მიმდინარე data.json-ის current ბლოკი — სათადარიგო ვარიანტი."""
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d.get("current", {}), d.get("meta", {}).get("last_update")
    except Exception:
        return {}, None


def _portal_at(parsed: dict):
    """პორტალის ჩანაწერი ᲑᲘᲣᲚᲔᲢᲔᲜᲘᲡ ᲡᲐᲐᲗᲖᲔ, არა მიმდინარეზე.

    კრიტიკული: MTA ზომავს 04:00-ზე, ingest კი ~05:07-ზე ეშვება. `current`
    ბლოკის გამოყენება ერთსაათიან შეუსაბამობას იწვევდა — შტორმის დროს,
    როცა პირობები სწრაფად იცვლება, ეს შედარებას უაზროდ აქცევს.

    აბრუნებს (portal_dict, matched_time, exact). exact=False ნიშნავს,
    რომ ზუსტი საათი ვერ მოიძებნა და current-ს დავუბრუნდით.
    """
    date_s = (parsed.get("date") or "").strip()
    time_s = (parsed.get("time") or "").strip()

    target = None
    try:
        parts = [x.strip() for x in date_s.split("/")]
        if len(parts) == 3:
            day = int(parts[0])
            # ორი ფორმატი: "26 / აგვისტო / 2026" (ფაქტიური/პროგნოზი)
            # და "26/08/2026" (საშტორმოს გაუქმება).
            mon = GEO_MONTHS.get(parts[1])
            if mon is None and parts[1].isdigit():
                mon = int(parts[1])
            year = int(parts[2].replace("წ.", "").strip())
            hh = int(time_s.split(":")[0])
            if mon and 1 <= mon <= 12:
                target = f"{year:04d}-{mon:02d}-{day:02d}T{hh:02d}:00"
    except Exception:
        target = None

    if target:
        try:
            with open(DATA_FILE, encoding="utf-8") as f:
                d = json.load(f)
            for h in d.get("forecast", []):
                if (h.get("time") or "")[:16] == target:
                    return h, target, True
            log.info(f"პორტალში {target} ვერ მოიძებნა — current-ს ვიყენებ")
        except Exception as exc:
            log.info(f"forecast-ის წაკითხვა ჩავარდა ({exc})")

    cur, cur_t = _load_portal_now()
    return cur, cur_t, False


MILE_KM = 1.852
# MTA ხილვადობას 10 მილზე მეტს არ აღნიშნავს — ეს მაქსიმალური
# სარეპორტო მნიშვნელობაა. სუფთა ამინდში რეალური ხილვადობა
# 30+ კმ-ია, ანუ დიაპაზონი ნაწილებრივია. თუ ამას უგულებელვად
# შევადარებთ, ყოველ მზიან დღეს ცრუ განსხვავებას დავაფიქსირებთ.
VIS_CAP_MILES = 10.0

_DRY = ("no precipitation", "უნალექოდ", "none", "nil")
_WET = ("rain", "shower", "drizzle", "snow", "storm", "thunder",
        "წვიმ", "ჟინჟ", "თოვლ", "ჩქექ")


def _mta_is_dry(text):
    """MTA-ს ნალექის ტექსტი → True (მშრალი) / False (ნალექი) / None.

    თანამიმდევრობა აქ მნიშვნელოვანია: "უნალექოდ" შეიცავს სტრიქონს
    "ნალექ", ამიტომ სველი მარკერი ჿველაზე დროით მოწმდება.
    """
    if text is None:
        return None
    t = str(text).strip().lower()
    if not t:
        return None
    if any(k in t for k in _DRY):
        return True
    if any(k in t for k in _WET):
        return False
    return None


def _circ_delta(a, b):
    """ვექტორული მიმართულებების სხვაობა — მაქსიმუმ 180°.

    350° და 10° ერთმანეთისგან 20°-ითაა დაშორებული, არა 340°-ით.
    """
    try:
        d = abs(float(a) - float(b)) % 360
        return round(min(d, 360 - d), 1)
    except Exception:
        return None


def _fnum(v):
    """ნებისმიერი მნიშვნელობა → float ან None.

    ⚠ 2026-09-16: MTA-ს PDF-ებში რიცხვები ხანდახან ტექსტად მოდის —
    მძიმით ("5,0"), ჰარეებით, ან ერთეულთან ერთად. აქამდე ასეთი ველი
    პირდაპირ გამოკლებაში ხვდებოდა და მთელი გაშვება ვარდებოდა:

        TypeError: unsupported operand type(s) for -: 'str' and 'float'

    შედეგად `_save_log` არ სრულდებოდა და ᲡᲐᲛᲝᲪᲘ ᲩᲐᲜᲐᲬᲔᲠᲘ ᲘᲙᲐᲠᲒᲔᲑᲝᲓᲐ
    ერთი ველის გამო. სწორედ ეს იყო 09-01 → 09-16 ხვრელის მიზეზი.
    """
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        t = str(v).strip().replace(",", ".")
        m = re.search(r"-?\d+(?:\.\d+)?", t)
        return float(m.group()) if m else None
    except Exception:
        return None


def _compare_to_portal(parsed: dict, portal: dict) -> dict:
    """actual/storm nowcast-ის ფოთის ქარი/ტალღა vs პორტალი. მხოლოდ ჩაწერისთვის."""
    cmp = {}
    poti = parsed.get("poti", {})
    # ქარი (actual: wind_max; storm: wind_range hi)
    mta_gust = None
    if poti.get("wind_max") is not None:
        mta_gust = poti["wind_max"]
    elif isinstance(poti.get("wind_range"), (list, tuple)):
        mta_gust = poti["wind_range"][1]
    mta_gust, p_gust = _fnum(mta_gust), _fnum(portal.get("wind_gusts"))
    if mta_gust is not None and p_gust is not None:
        cmp["wind_mta"]    = mta_gust
        cmp["wind_portal"] = p_gust
        # 2026-10-12-დან wind_gusts კალიბრირებულია (×GUST_CALIBRATION);
        # ნედლიც ვინახავთ, რომ ძველ ისტორიასთან შედარება სწორი დარჩეს.
        if portal.get("wind_gusts_raw") is not None:
            cmp["wind_portal_raw"] = portal["wind_gusts_raw"]
        cmp["wind_delta"]  = round(mta_gust - p_gust, 2)

    # საშუალო ქარიც — MTA-ს wind_avg vs პორტალის wind_speed.
    # აქამდე მხოლოდ პიკი ედარებოდა; საშუალო ცალკე სიდიდეა და
    # ტალღის წარმოქმნისთვის სწორედ ის არის განმსაზღვრელი.
    mta_avg, p_avg = _fnum(poti.get("wind_avg")), _fnum(portal.get("wind_speed"))
    if mta_avg is not None and p_avg is not None:
        cmp["wind_avg_mta"]    = mta_avg
        cmp["wind_avg_portal"] = p_avg
        # 2026-10-26-დან wind_speed-იც კალიბრირებულია — ნედლიც ვინახავთ
        if portal.get("wind_speed_raw") is not None:
            cmp["wind_avg_portal_raw"] = portal["wind_speed_raw"]
        cmp["wind_avg_delta"]  = round(mta_avg - p_avg, 2)
    # ტალღა — MTA სმ→მ, დიაპაზონის შუა
    wave_m = wave_cm_to_m(poti.get("wave_cm"))
    if isinstance(wave_m, (list, tuple)):
        mta_wave = round(sum(wave_m) / 2, 2)
    elif isinstance(wave_m, (int, float)):
        mta_wave = wave_m
    else:
        mta_wave = None
    mta_wave, p_wave = _fnum(mta_wave), _fnum(portal.get("wave_height"))
    if mta_wave is not None and p_wave is not None:
        cmp["wave_mta"]    = mta_wave
        cmp["wave_portal"] = p_wave
        # 2026-12-11-დან wave_height კალიბრირებულია (მიმართულებით) — ნედლიც ვინახავთ
        if portal.get("wave_height_raw") is not None:
            cmp["wave_portal_raw"] = portal["wave_height_raw"]
        cmp["wave_delta"]  = round(mta_wave - p_wave, 2)

    # ── მიმართულება (წრფივი) ──
    _md, _pd = _fnum(poti.get("wind_dir")), _fnum(portal.get("wind_direction"))
    if _md is not None and _pd is not None:
        d = _circ_delta(_md, _pd)
        if d is not None:
            cmp["dir_mta"]    = _md
            cmp["dir_portal"] = _pd
            cmp["dir_delta"]  = d

    # ── ხილვადობა: მილი → კმ, წაღების გათვალისწინებით ──
    vm, p_vis = _fnum(poti.get("vis_miles")), _fnum(portal.get("visibility_km"))
    if vm is not None and p_vis is not None:
        vis_km = round(vm * MILE_KM, 2)
        capped = vm >= VIS_CAP_MILES
        cmp["vis_mta_km"]   = vis_km
        cmp["vis_portal_km"] = p_vis
        cmp["vis_capped"]   = capped
        if capped:
            # MTA ამბობს "≥ 18.5 კმ". ღირსებულია მხოლოდ იმ შემთხვევაში,
            # თუ პორტალი ამაზე დაბლავს — ეს ნამდვილი შეუსაბამობაა.
            cmp["vis_flag"] = ("portal_below" if p_vis < vis_km else "ok_capped")
        else:
            cmp["vis_delta"] = round(vis_km - p_vis, 2)

    # ── ნალექი: ორობითი შედარება ──
    dry = _mta_is_dry(poti.get("precip"))
    pp = _fnum(portal.get("precipitation"))
    if dry is not None and pp is not None:
        portal_wet = pp >= 0.1
        cmp["precip_mta"]    = "dry" if dry else "wet"
        cmp["precip_portal"] = round(pp, 2)
        if dry and portal_wet:
            cmp["precip_verdict"] = "false_positive"     # პორტალი აწვიმებდა
        elif (not dry) and (not portal_wet):
            cmp["precip_verdict"] = "false_negative"     # პორტალმა ვერ დაახდინა
        else:
            cmp["precip_verdict"] = "match"

    # ── ტემპერატურები — დიაგნოსტიკური ორიენტირი ──
    # ოპერაციულად უმნიშვნელოა, მაგრამ დიაგნოსტიკურად ძვირფასიანია:
    # თუ ტემპერატურა ზუსტად ემთხვევა და ქარი — არა, მაშინ მოდელი
    # სწორ ადგილს უყურებს და პრობლემა კონკრეტულ პარამეტრშია,
    # არა ბადის წერტილში.
    for mta_k, portal_k, out_k in (("air_temp", "air_temp", "air_temp"),
                                   ("sea_temp", "water_temp", "sea_temp")):
        mv, pv = _fnum(poti.get(mta_k)), _fnum(portal.get(portal_k))
        if mv is not None and pv is not None:
            cmp[f"{out_k}_mta"]   = round(mv, 1)
            cmp[f"{out_k}_portal"] = round(pv, 1)
            cmp[f"{out_k}_delta"] = round(mv - pv, 1)

    return cmp


# ═══════════════════════════════════════════════════════════════
#  Forecast ↔ პორტალი — 6-საათიანი ბლოკებით
# ═══════════════════════════════════════════════════════════════
#
# MTA-ს პროგნოზი დიაპაზონებს იძლევა, არა წერტილოვან მნიშვნელობებს,
# ამიტომ actual-ის ლოგიკა (ერთი საათი ↔ ერთი საათი) აქ არ გამოდგება.
#
# ცხრილის სტრუქტურა: "დღე" და "ღამე" თითო 12 საათია, ხოლო მნიშვნელობებში
# "/" ორ 6-საათიან ქვე-ბლოკს ჰყოფს:
#     day  "125-220/90-160"  →  10:00-16:00 = 125-220 სმ,  16:00-22:00 = 90-160
#     night "70-135/50-100"  →  22:00-04:00 = 70-135,      04:00-10:00 = 50-100
#
# შედარება: პორტალიდან იმავე ფანჯარაზე min/max ვიღებთ და დიაპაზონებს
# ვადარებთ — გადაფარვა, max-ის სხვაობა (ოპერაციულად ეს წყვეტს) და
# შუაწერტილის სხვაობა (სტატისტიკისთვის).

FORECAST_BLOCKS = [
    ("day",   0, 10, 16),   # (პერიოდი, ქვე-ბლოკის ინდექსი, დაწყება, დასრულება)
    ("day",   1, 16, 22),
    ("night", 0, 22, 4),
    ("night", 1, 4, 10),
]


def _parse_range(raw):
    """'6-11' → (6.0, 11.0);  '4' → (4.0, 4.0);  სხვა → None."""
    if raw is None:
        return None
    t = str(raw).strip()
    m = re.match(r"^\s*(\d+(?:[.,]\d+)?)\s*-\s*(\d+(?:[.,]\d+)?)\s*$", t)
    if m:
        return (float(m.group(1).replace(",", ".")), float(m.group(2).replace(",", ".")))
    m = re.match(r"^\s*(\d+(?:[.,]\d+)?)\s*$", t)
    if m:
        v = float(m.group(1).replace(",", "."))
        return (v, v)
    return None


def _split_subblocks(raw):
    """'125-220/90-160' → [(125,220), (90,160)].

    თუ '/' არ არის, ერთივე ქვე-ბლოკს ერთი დიაპაზონი ხვდება — MTA ასე
    აღნიშნავს, რომ მთელ 12 საათზე ერთი პროგნოზია.
    """
    if raw is None:
        return [None, None]
    parts = [x for x in str(raw).split("/")]
    if len(parts) == 1:
        r = _parse_range(parts[0])
        return [r, r]
    return [_parse_range(parts[0]), _parse_range(parts[1])]


def _issue_dt(parsed):
    """ბიულეტენის გამოცემის მომენტი — 'valid' ველიდან, თუ ვერა — ახლანდელი."""
    valid = parsed.get("valid") or ""
    m = re.search(r"(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{4}).{0,12}?(\d{1,2})[:.](\d{2})", valid)
    if m:
        try:
            return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)),
                            int(m.group(4)), int(m.group(5)), tzinfo=TBILISI_TZ)
        except Exception:
            pass
    return datetime.now(TBILISI_TZ)


def _next_window(issue, start_h, end_h):
    """გამოცემის შემდეგ პირველი [start_h, end_h) ფანჯარა.

    ღამის ბლოკები დღის საზღვარს კვეთენ (22→04), ამიტომ დასრულება
    შესაძლოა მომდევნო დღეს იყოს.
    """
    base = issue.replace(minute=0, second=0, microsecond=0)
    start = base.replace(hour=start_h)
    if start < issue:
        start += timedelta(days=1)
    span = (end_h - start_h) % 24 or 24
    return start, start + timedelta(hours=span)


def _portal_window_stats(forecast, t0, t1):
    """პორტალის min/max მოცემულ ფანჯარაზე. აბრუნებს dict ან None."""
    vals = {"wind_speed": [], "wind_gusts": [], "wave_height": [], "visibility_km": []}
    hours = 0
    for h in forecast or []:
        t = (h.get("time") or "")[:16]
        if not t:
            continue
        try:
            dt = datetime.strptime(t, "%Y-%m-%dT%H:%M").replace(tzinfo=TBILISI_TZ)
        except Exception:
            continue
        if not (t0 <= dt < t1):
            continue
        hours += 1
        for k in vals:
            v = h.get(k)
            if v is not None:
                vals[k].append(float(v))
    if hours == 0:
        return None
    out = {"hours": hours}
    for k, arr in vals.items():
        if arr:
            out[k] = (round(min(arr), 2), round(max(arr), 2))
    return out


def _cmp_range(mta, portal):
    """ორი დიაპაზონის შედარება → გადაფარვა, max-სხვაობა, შუაწერტილის სხვაობა."""
    if not mta or not portal:
        return None
    lo_m, hi_m = mta
    lo_p, hi_p = portal
    return {
        "mta": [lo_m, hi_m],
        "portal": [lo_p, hi_p],
        "overlap": not (hi_p < lo_m or lo_p > hi_m),
        "max_delta": round(hi_m - hi_p, 2),          # + → MTA უფრო მაღალი
        "mid_delta": round((lo_m + hi_m) / 2 - (lo_p + hi_p) / 2, 2),
    }


def _compare_forecast_to_portal(parsed: dict) -> dict:
    """MTA-ს პროგნოზი ↔ პორტალი, 6-საათიან ბლოკებზე."""
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            forecast = json.load(f).get("forecast", [])
    except Exception:
        return {}

    poti = parsed.get("poti", {})
    issue = _issue_dt(parsed)
    blocks = []

    for period, idx, sh, eh in FORECAST_BLOCKS:
        src = poti.get(period) or {}
        if not src:
            continue
        t0, t1 = _next_window(issue, sh, eh)
        stats = _portal_window_stats(forecast, t0, t1)
        if not stats:
            continue   # პორტალის ჰორიზონტს სცდება

        wind_r = _split_subblocks(src.get("wind_speed"))[idx]
        wave_r = _split_subblocks(src.get("wave_cm"))[idx]
        if wave_r:
            wave_r = (round(wave_r[0] / 100, 2), round(wave_r[1] / 100, 2))

        entry = {
            "block": f"{period}{idx + 1}",
            "window": f"{t0.strftime('%Y-%m-%dT%H:%M')} → {t1.strftime('%H:%M')}",
            "portal_hours": stats["hours"],
        }
        w = _cmp_range(wind_r, stats.get("wind_speed"))
        if w: entry["wind"] = w
        v = _cmp_range(wave_r, stats.get("wave_height"))
        if v: entry["wave"] = v
        if len(entry) > 3:
            blocks.append(entry)

    if not blocks:
        return {}

    # შემაჯამებელი — რამდენ ბლოკში ემთხვევა დიაპაზონები
    def _rate(key):
        got = [b[key]["overlap"] for b in blocks if key in b]
        return f"{sum(got)}/{len(got)}" if got else None

    return {
        "issued": issue.strftime("%Y-%m-%d %H:%M"),
        "blocks": blocks,
        "wind_overlap": _rate("wind"),
        "wave_overlap": _rate("wave"),
    }


def main():
    if not os.path.isdir(BULLETIN_DIR):
        log.info(f"{BULLETIN_DIR}/ არ არსებობს — გამოსატანი არაფერია.")
        return

    dblog = _load_log()
    repaired = _repair_storm_entries(dblog)
    if repaired:
        log.info(f"საშტორმოს ძველი ჩანაწერები გასწორდა: {repaired}")
    seen  = _seen_ids(dblog)
    seen_f = _seen_files(dblog)

    pdfs = sorted(glob.glob(os.path.join(BULLETIN_DIR, "*.pdf")))
    if not pdfs and not repaired:
        log.info("ახალი PDF არ არის.")
        return

    added = 0
    processed_files = []
    for pdf in pdfs:
        subject = _subject_from_name(pdf)
        try:
            parsed = parse_mta_pdf(pdf, subject)
        except Exception as e:
            log.warning(f"პარსინგი ჩავარდა [{os.path.basename(pdf)}] — {e}")
            continue

        bno = parsed.get("bulletin_no")
        bno_src = "pdf" if bno else None

        # საღამოს პროგნოზებზე ნომერი PDF-ის ტექსტიდან არ იკითხება.
        # ვიღებთ ფაილის სახელიდან, გარდა საშტორმოს გაუქმებისა.
        if not bno and parsed.get("type") != "storm_cancel":
            bno = _bulletin_no_from_name(pdf)
            if bno:
                bno_src = "filename"
                log.info(f"ნომერი სახელიდან: {bno} ({os.path.basename(pdf)})")

        if bno and bno in seen:
            processed_files.append(pdf)   # უკვე გვაქვს — PDF მაინც წასაშლელია
            continue   # უკვე დამუშავებული
        if os.path.basename(pdf) in seen_f:
            processed_files.append(pdf)
            log.info(f"ფაილი უკვე დამუშავებულია: {os.path.basename(pdf)}")
            continue

        entry = {
            "ingested_at": datetime.now(TBILISI_TZ).strftime("%Y-%m-%d %H:%M"),
            "source_file": os.path.basename(pdf),
            **parsed,
        }
        # `**parsed` ცარიელ bulletin_no-ს დააბრუნებდა — სახელიდან
        # ამოღებული ნომერი ამის შემდეგ ჩაიწერება.
        entry["bulletin_no"] = bno
        if bno_src:
            entry["bulletin_no_source"] = bno_src
        if entry.get("type") in ("storm_warning", "storm_cancel") and not entry.get("date"):
            _d, _t = _dt_from_name(pdf)
            if _d:
                entry["date"], entry["time"] = _d, _t
        # actual/storm nowcast → პორტალთან შედარება.
        # პორტალის ჩანაწერი ᲗᲘᲗᲝᲔᲣᲚ ᲑᲘᲣᲚᲔᲢᲔᲜᲖᲔ ცალკე ირჩევა — მისი
        # საკუთარი საათის მიხედვით, არა ingest-ის მომენტის.
        # ⚠ 2026-09-16: შედარება try-ში.
        #
        #   ერთმა ბიულეტენმა `wind_avg`-ში ტექსტი მოიტანა და გაშვება
        #   TypeError-ით ჩავარდა `_compare_to_portal`-ში. `_save_log`
        #   აღარ შესრულდა და ᲡᲐᲛᲝᲪᲘ ᲣᲙᲕᲔ ᲓᲐᲛᲣᲨᲐᲕᲔᲑᲣᲚᲘ ᲩᲐᲜᲐᲬᲔᲠᲘ
        #   ᲓᲐᲘᲙᲐᲠᲒᲐ. ჟურნალი ორ კვირას გაყინული იდგა.
        #
        #   შედარება დამხმარეა და არა ჩაწერის პირობა: თუ ის ჩავარდა,
        #   ბიულეტენი მაინც უნდა ჩაიწეროს — ნედლი მონაცემი მთავარია.
        if parsed.get("type") == "forecast":
            try:
                fc_cmp = _compare_forecast_to_portal(parsed)
                if fc_cmp:
                    entry["vs_portal_forecast"] = fc_cmp
            except Exception as e:
                log.warning(f"პროგნოზის შედარება ჩავარდა "
                            f"[{os.path.basename(pdf)}] — {e}")
                entry["compare_error"] = f"forecast: {e}"

        # storm_cancel შეიცავს ფაქტიურ ამინდს — დამატებითი ground truth
        # წერტილი ორ რეგულარულ ფაქტიურ ბიულეტენს გარდა.
        # ⚠ MTA ᲑᲐᲗᲣᲛᲘᲡ ბიულეტენებსაც აგზავნის იმავე ფოსტაზე და ნომრები
        #   თანმიმდევრულია (ფოთი 14/7588, ბათუმი 14/7589). ბათუმის
        #   მონაცემი ფოთის პორტალს არ უნდა შეედაროს — 55 კმ სხვაობაა.
        #   ჩანაწერი ინახება (`area` ველით), შედარება — არა.
        _area = parsed.get("area")
        if _area and _area != "poti":
            entry["skip_compare"] = f"area={_area}"
            log.info(f"შედარება გამოტოვებულია — აკვატორია: {_area} "
                     f"({os.path.basename(pdf)})")

        if parsed.get("type") in ("actual", "storm_warning", "storm_cancel") \
                and not entry.get("skip_compare"):
            try:
                portal, portal_time, exact = _portal_at(parsed)
                if portal:
                    entry["vs_portal"] = _compare_to_portal(parsed, portal)
                    entry["portal_time"] = portal_time
                    # exact=False → შედარება ერთსაათიან ცდომილებას შეიცავს.
                    # ოქტომბრის სტატისტიკაში ასეთი ჩანაწერები უნდა გამოირიცხოს.
                    entry["portal_hour_exact"] = exact
            except Exception as e:
                log.warning(f"პორტალთან შედარება ჩავარდა "
                            f"[{os.path.basename(pdf)}] — {e}")
                entry["compare_error"] = str(e)

        # თავდაცვითი ნაგულისხმევი: შედარება ველის გარეშე არ უნდა დარჩეს,
        # თორემ ოქტომბრის ფილტრი მას ხმაურთან ერთად გაატარებს.
        if "vs_portal" in entry:
            entry.setdefault("portal_hour_exact", False)

        dblog["entries"].append(entry)
        if bno: seen.add(bno)
        seen_f.add(os.path.basename(pdf))
        added += 1
        processed_files.append(pdf)
        log.info(f"დამატებულია: {parsed.get('type')} #{bno} ({os.path.basename(pdf)})")

    if added or repaired:
        if added:
            dblog["last_ingest"] = datetime.now(TBILISI_TZ).strftime("%Y-%m-%d %H:%M")
        # ── საშტორმოს ფანჯრები ──
        # პორტალის საათობრივი სტატუსი data.json-იდან (მიმდინარე 48 სთ).
        # ძველ ფანჯრებს backfill_compare.py-ის ლოგიკა მოგვიანებით შეავსებს.
        try:
            with open(DATA_FILE, encoding="utf-8") as _f:
                _pd = json.load(_f)
            _ph = {}
            for _h in (_pd.get("forecast") or []):
                _t = (_h.get("time") or "")[:16]
                if _t and _h.get("status"):
                    _ph[_t] = _h["status"]
            _cur = _pd.get("current") or {}
            if _cur.get("time") and _cur.get("status"):
                _ph[_cur["time"][:16]] = _cur["status"]
            dblog["storm_windows"] = _build_storm_windows(dblog, _ph)
            _open = sum(1 for w in dblog["storm_windows"] if w.get("open"))
            log.info(f"საშტორმოს ფანჯარა: {len(dblog['storm_windows'])} "
                     f"(ღია: {_open})")
        except Exception as exc:
            log.warning(f"ფანჯრების აგება ჩავარდა: {exc}")

        _save_log(dblog)
        log.info(f"✓ {added} ახალი ჩანაწერი → {LOG_FILE}")
    else:
        log.info("ახალი ჩანაწერი არ დამატებულა (ყველა უკვე დამუშავებული).")

    # (ბ) წარმატებით დამუშავებული PDF-ები იშლება — mta_log.json ინახავს ყველაფერს.
    # პარსინგ-ჩავარდნილი ფაილები რჩება (ხელით შესამოწმებლად).
    for pdf in processed_files:
        try:
            os.remove(pdf)
            log.info(f"წაშლილია დამუშავებული PDF: {os.path.basename(pdf)}")
        except Exception as e:
            log.warning(f"PDF წაშლა ვერ მოხერხდა [{os.path.basename(pdf)}] — {e}")


if __name__ == "__main__":
    main()
