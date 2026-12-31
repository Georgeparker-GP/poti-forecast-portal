"""
ფოთის პორტი — ამინდის კონსენსუს-ბექენდი
==========================================
გაშვება:  python fetch.py
შედეგი:   data.json

წყაროები:
  1. Open-Meteo / best_match  (უფასო)
  2. Open-Meteo / GFS         (უფასო)
  3. Open-Meteo / ICON-EU     (უფასო)
  4. Open-Meteo / ECMWF       (უფასო, ნამდვილი ECMWF IFS HRES 9კმ — open-data 2025 ოქტომბრიდან)
  5. Open-Meteo Marine        (უფასო)
  6. yr.no / MET Norway       (უფასო, გასაღები არ სჭირდება)
  7. Stormglass.io            (უფასო გასაღებით, 10req/დღე)
  8. OpenWeatherMap           (უფასო გასაღებით)

  [გათავისუფლებული] Windy.com — Point Forecast API ლიცენზირების მიზეზით
  ECMWF-ს არასდროს გასცემს, და უფასო tier შეგნებულად "დანოისებულ" მონაცემს
  აბრუნებს (production-ისთვის არ ვარგა). იხ. fetch_windy()-ის თავზე კომენტარი.

გასაღებები (Windows: set, Mac/Linux: export):
  STORMGLASS_API_KEY   ← stormglass.io
  OWM_API_KEY          ← openweathermap.org
  TELEGRAM_BOT_TOKEN   ← @BotFather-დან
  TELEGRAM_CHAT_ID     ← შენი chat ID
"""

import html, json, math, os, logging, time, sys, pathlib, re
from datetime import datetime, timedelta, timezone

import requests
import urllib3
# ⚠ 2026-09-16: verify=False მოხსნილია — სერტიფიკატები
#   ისევ მოწმდება. disable_warnings() აღარ საჭიროა.
# urllib3.disable_warnings()
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

def _session():
    s = requests.Session()
    r = Retry(
        total=3,
        read=3,                        # ReadTimeout-ზეც გაიმეოროს (ადრე ეს არ იყო!)
        connect=3,
        backoff_factor=2,              # 0წმ, 2წმ, 4წმ შუალედებით
        status_forcelist=[500, 502, 503, 504],
        allowed_methods=["GET", "POST"],
        raise_on_status=False,
    )
    s.mount("https://", HTTPAdapter(max_retries=r))
    return s

requests_session = _session()

# ─────────────────────────────────────────────
LOCATION   = {"name": "ფოთის პორტი", "lat": 42.15, "lon": 41.67, "timezone": "Asia/Tbilisi"}
TBILISI_TZ = timezone(timedelta(hours=4))   # საქართველოს დროის ზონა (UTC+4, DST არ აქვს)

FORECAST_HOURS      = 48
# ⚠ 2026-09-16 აუდიტი: პარსერები პირველ 48 ჩანაწერს იღებდნენ — ანუ
#   ᲨᲣᲐᲦᲐᲛᲘᲓᲐᲜ. 20:00 საათზე წინ მხოლოდ 28 საათი რჩებოდა და
#   „48-საათიანი პროგნოზი“ ნახევრად წარსული იყო.
#   API-დან 72 საათი მოდის (forecast_days=3); ახლა ყველა ინახება,
#   ხოლო წინ მიმავალი ფანჯარა მიმდინარე საათიდან ითვლება
#   (`build_output`-ის `fwd`). ასე 48 სთ ᲧᲝᲕᲔᲚᲗᲕᲘᲡ სრულია.
PARSE_HOURS         = 72
DAILY_FORECAST_DAYS = 7   # კვირის ხედი — დღიური აგრეგატები, საათობრივი ჩაშლის გარეშე
REQUEST_TIMEOUT     = 30  # 15→30წმ: Open-Meteo timeout-ის წინააღმდეგ
OUTPUT_FILE         = "data.json"
STATUS_CACHE        = "status_cache.json"
SOS_CACHE           = "sos_cache.json"
SQUALL_CACHE        = "squall_cache.json"

# ─── შკვალის ალერტის ზღვრები ────────────────────────────────────────────
SQUALL_GUST_FACTOR   = 8.0   # WMO: gusts − wind_speed ≥ 8 მ/წმ
SQUALL_DELTA         = 6.0   # Delta T: gusts[next] − gusts[now] ≥ 6 მ/წმ
SQUALL_ABS           = 12.0  # Absolute: gusts[next] ≥ 12 მ/წმ (warning ზღვარი)
SQUALL_PRECIP        = 2.0   # Convective: precip[next] ≥ 2 მმ/სთ
# წნევის ვარდნა — შკვალის კლასიკური მაუწყებელი.
# მნიშვნელოვანია ტენდენცია, არა აბსოლუტური მნიშვნელობა:
# საპორტო ოპერაციებზე თავად წნევა გავლენას არ ახდენს.
SQUALL_PRESSURE_DROP = 1.5   # წნევის ვარდნა ≥ 1.5 hPa ერთ საათში
STORMGLASS_CACHE    = "stormglass_cache.json"
YR_NO_CACHE         = "yr_cache.json"
STORMGLASS_INTERVAL = 3
YR_NO_INTERVAL      = 1   # yr.no ყოველ საათში განახლდება

# ═══ საოპერაციო ზღვრები — MTA-ს ნამდვილი ლიმიტები ═══
#
# 2026-08-22 ცვლილება. აქამდე ზღვრები "კალიბრირებული" იყო 0.82 კოეფიციენტით
# (21.5 × 0.82 = 17.5), რაც კონსენსუსის ანაკლებას უნდა დაებალანსებინა.
# ორი პრობლემა:
#   1. backend-ს `vessel` საფეხური საერთოდ არ ჰქონდა — 17.5-ს ზემოთ ყველაფერი
#      პირდაპირ `suspended`-ში ვარდებოდა. 17.7 მ/წმ დაქროლვა "საოპერაციო
#      შეჩერებად" ცხადდებოდა, მაშინ როცა MTA-ს მიხედვით ეს გემების
#      მანევრირების შეზღუდვაა.
#   2. დაფარული ზღვარი გაუმჭვირვალეა: პორტალზე ეწერა "≥21.5", ირთვებოდა 17.7-ზე.
#
# ახალი პრინციპი: ზღვრები = MTA-ს ოფიციალური ლიმიტები, უცვლელად.
# ანაკლების პრობლემა უნდა გადაწყდეს გაზომვის დონეზე (მოდელების კალიბრაცია),
# და არა ზღვრების ჩუმი დაწევით.
# ⚠ 2026-10-13: ბორნის საფეხური (10 მ/წმ) მოხსნილია. პრაქტიკაში ბორნები
#   გემებთან ერთად იზღუდება და ერთად იხსნება — ცალკე საფეხური ცრუ
#   „შეზღუდვას“ აჩვენებდა 10–17 მ/წმ ქარზე. სტატუსი ახლა სამსაფეხურიანია:
#   operational → vessel (≥17) → suspended (≥21.5).
THRESHOLDS = {
    "wind_vessel":    17.0,   # გემების მანევრირება შეზღუდულია
    "wind_suspended": 21.5,   # ამწეები + გემების მანევრირება შეჩერებულია (ამწის ანემომეტრზე, ~25 მ)
    "crane_height_factor": 1.09,  # 10 მ → 25 მ დაქროლვა (იხ. CRANE_HEIGHT_FACTOR)
    # 2026-12-08: ყვითელი ზონა — მხოლოდ გაფრთხილება, სტატუსს არ ცვლის. მოდელი
    #   ტალღას ~2-ჯერ ანაკლებს (05.12: მოდელი 0.9, რეალური 1.6–2.5 — ნავიგაცია
    #   დაიკეტა; 30.11: მოდელი 1.2, რეალური 1.1–1.8 — ღია). საცდელი რეჟიმი.
    #   მეორე პირობა (MTA-ს ფაქტობრივი ≥1.5) — docs/pending/vessel-risk-mta-wave.md
    # ⚠ 2026-12-11: ზღვრები რეალურ (კალიბრირებულ) ტალღაზეა — იხ. WAVE_CAL_SEA.
    #   ადრე 1.2 / 1.5 მოდელის ნედლ მნიშვნელობაზე იყო; ×1.4 → 1.7 / 2.1, ანუ
    #   ზღვიდან მოსულ ტალღაზე სტატუსი იგივე რჩება.
    "wave_vessel_warn": 1.70,  # ტალღა → „შესაძლებელია გემების მანევრირების შეზღუდვა“
    "wave_height":     2.10,  # ტალღა → გემების მანევრირება შეზღუდულია. დაწეულია 2.0-დან
                              # განზრახ: ტალღის კონსენსუსი სისტემატურად ანაკლებს.
    # ⚠ 2026-12-17: ჰისტერეზისი. ტალღით გამოწვეული 🟠 მანამ რჩება, სანამ
    #   ტალღა ამ ზღვარზე დაბლა არ ჩამოვა (და არა 2.1-მდე). Port Control
    #   ~2.0–2.1-ზე კეტავს, ხსნის კი ზღვის დაწყნარებისას: 09.12 ~1.7,
    #   14.12 1.70, 17.12 ~1.75 (ზღვიდან ქარი). იხ. _apply_wave_hysteresis.
    "wave_vessel_exit": 1.70,
    # ⚠ 2026-12-31: MTA-ს ფაქტობრივი ტალღა (დიაპაზონის შუა) → ყვითელი გაფრთხილება.
    #   შტორმის შემდგომ ადიდებას მოდელი ~30%-ით ანაკლებს: 31.12 04:00 MTA
    #   1.56–2.46 მ, პორტალი 1.46 მ, ნავიგაცია 02:05-დან დაკეტილი. სტატუსს არ ცვლის.
    #   30.11 (შუა 1.45) ღია · 05.12 (1.63), 30.12 (2.13), 31.12 (2.01) — დაკეტილი.
    "mta_wave_warn": 1.50,
    # ⚠ 2026-12-07: ტალღა ადრე 1.5 მ-ზე „საოპერაციო შეჩერებას“ რთავდა.
    #   ოპერაციების მიხედვით ტალღა მხოლოდ გემების მანევრირებაზე მოქმედებს —
    #   3 მ ტალღაც არ აჩერებს ამწეებს (05.12: ნავიგაცია დაიკეტა, ამწეები
    #   მუშაობდა). ამიტომ ტალღა მხოლოდ `vessel`-ს რთავს, `suspended`-ს — არასდროს.
    # ნისლი — ᲝᲠᲘ ᲖᲦᲕᲐᲠᲘ. 2026-09-14-მდე ერთი იყო (1.0 კმ) და ორივე
    # ოპერაცია ერთდროულად ჩერდებოდა. რეალურად:
    #   • გემების მანევრირება ᲣᲤᲠᲝ ᲐᲓᲠᲔ იზღუდება — ნავიგაციაა,
    #     მანძილები დიდია;
    #   • ამწე უფრო ინტენსიურ ნისლს უძლებს — მეამწესა და ტრიუმს შორის
    #     ათეულობით მეტრია. ფაქტობრივად წყდება მაშინ, როცა მეამწე
    #     ტრიუმს ვეღარ ხედავს.
    # რიცხვები ფოთის საოპერაციო პრაქტიკიდანაა.
    # 2026-10-08 კალიბრაცია: 120 → 150 მ. ჩანაწერები: 08.10 — 140 მ,
    # მანევრირება შეჩერდა (პორტალი 20 მ-ით ჩამოსცდა); 20.09 — ~350 მ და
    # 21.09 — 997 მ, მანევრირება გრძელდებოდა. ნამდვილი ზღვარი 140–350 მ-ს
    # შორისაა; 150 ყველაზე მცირე ცვლილებაა, რომელიც სამივეს ეთანხმება.
    "vis_vessel":      0.15,  # 150 მ — გემების მანევრირება იზღუდება
    "vis_cranes":      0.08,  #  80 მ — ამწე ჩერდება
}

# ═══ დაქროლვის კალიბრაცია (2026-10-12) ═══
# მოდელები ძლიერ ქარს სისტემატურად ანაკლებენ. MTA-ს ფაქტობრივ
# ბიულეტენებთან 51 ზუსტი (საათით დამთხვეული) შედარებიდან, MTA-ს
# მაქსიმუმი ≥10 მ/წმ — 10 შემთხვევა, MTA/პორტალი მედიანა ≈1.43.
# კატეგორიის (ოპერაციული/ბორანი/გემები/შეჩერება) სიზუსტე:
#   ×1.0 → 42 სწორი, 0 ზედმეტი, 9 ნაკლები
#   ×1.3 → 43 სწორი, 4 ზედმეტი, 4 ნაკლები   ← არჩეული
#   ×1.4 → 41 სწორი, 7 ზედმეტი, 3 ნაკლები
# ×1.3-ის 4 ზედმეტი ყველა „ბორნის“ დონეზეა და ზღვართან ახლოს (MTA 8–9 მ/წმ);
# გემების/შეჩერების დონეზე ცრუ განგაში არც ერთი. სექტორული კოეფიციენტისთვის
# მონაცემი ჯერ ცოტაა (აღმოსავლეთი — 3 ზუსტი შემთხვევა).
# ნედლი მნიშვნელობა `wind_gusts_raw`-ში ინახება; 1.0 კალიბრაციას თიშავს.
GUST_CALIBRATION = 1.3

# ═══ აღმოსავლეთის ძლიერი ქარი და ამწის სიმაღლე (2026-10-15) ═══
# 11–15.10-ის სამ ეპიზოდზე (ამწეების შეჩერება მომხმარებლის მიერაა
# დადასტურებული) ×1.3 შეჩერებას ვერცერთხელ იჭერდა. MTA-ს ზუსტ
# შედარებებში აღმოსავლეთის ძლიერ ქარზე შეფარდება 1.10–1.83-ია (მედ. 1.61).
# ამწის ზღვრით 19.7 მ/წმ (10 მ), 17 შეჩერების საათზე:
#   აღმ. ×1.3 → 5/17, ცრუ 0 · ×1.4 → 8/17, ცრუ 1 · ×1.6 → 14/17, ცრუ/ნაადრევი 7
# შეთანხმებული „შუალედური გზა“: სტატუსი ×1.4-ით, ხოლო ×1.6-ის დონეზე —
# მხოლოდ გაფრთხილება „შესაძლებელია ამწეების შეჩერება“ (სტატუსს არ ცვლის).
EAST_SECTOR          = (45.0, 135.0)   # აღმოსავლეთის სექტორი, გრადუსი
EAST_STRONG_RAW      = 10.0            # მოდელის ნედლი დაქროლვა, საიდანაც ითვლება „ძლიერად“
GUST_CAL_EAST_STRONG = 1.4             # სტატუსისთვის
CRANE_WARN_FACTOR    = 1.6             # მხოლოდ ადრეული გაფრთხილებისთვის

# ⚠ 2026-12-30: ფრონტის გაფრთხილება. 30.12 08:00-ზე ამწეები გაჩერდა, როცა ქარი
#   ორ საათში E → S → W გადავიდა; სამხრეთზე ზოგადი ×1.3 მოქმედებს და პორტალი
#   🔴-ს 11:00-მდე არ აჩვენებდა. MTA-ს გაზომვებით სამხრეთისთვის საკუთარი
#   კოეფიციენტი არ იკვეთება (3–7 შემთხვევა, 0.97–3.41): დიდ სხვაობებს ფრონტის
#   დროის შეცდომა იძლევა. 40 დღეში ≥90° შემობრუნება + დაქროლვა ≥15 ექვსჯერ
#   იყო; 09.12, 16.12 (3.5 სთ ადრე), 30.12 — ამწეები გაჩერდა.
#   სტატუსს არ ცვლის — მხოლოდ „შესაძლებელია ამწეების შეჩერება“ (crane_risk).
FRONT_DIR_CHANGE = 90.0   # მიმართულების ცვლილება ფანჯარაში, გრადუსი
FRONT_WINDOW_H   = 2      # ±2 საათი საათის ირგვლივ (სულ 5 საათი)
FRONT_GUST_MIN   = 15.0   # კალიბრირებული დაქროლვა, მ/წმ

# ═══ დასავლეთის ქარი (2026-12-04) ═══
# 04.12 14:00–15:30 ამწეები დასავლეთის ქარზე (275–280°) გაჩერდა, პორტალი კი
# ×1.3-ით 16.1-ს აჩვენებდა (ზღვარი 10 მ-ზე 19.7). MTA-ს ძლიერ ქარზე (≥15)
# დასავლეთის სექტორში MTA/მოდელი მედიანა 1.50-ია (8 შემთხვევა), აღმოსავლეთში
# 1.28 (13) — დასავლეთს მოდელები მეტად ანაკლებენ. მომხმარებლის გადაწყვეტილებით
# ამ ეტაპზე ×1.47, ქარის სიძლიერის მიუხედავად; „შესაძლო შეჩერების“
# გაფრთხილება (×1.6) ჯერ მხოლოდ აღმოსავლეთზე რჩება. დაკვირვების ქვეშაა.
WEST_SECTOR          = (225.0, 315.0)   # SW → W → NW
GUST_CAL_WEST        = 1.47

# ამწის ანემომეტრი ~25 მ სიმაღლეზეა და შეჩერება მყისიერ დაქროლვაზე ≥21.5 მ/წმ
# ხდება. დაქროლვის ვერტიკალური პროფილით (α≈0.095) 25 მ / 10 მ ≈ 1.09, ანუ
# 10-მეტრიან ქარზე ამწის ზღვარი ≈ 19.7 მ/წმ. ოფიციალური 21.5 უცვლელია —
# იცვლება მხოლოდ ის, რომ მოდელის 10-მეტრიანი დაქროლვა ამწის სიმაღლეზე გადაითვლება.
CRANE_HEIGHT_FACTOR  = THRESHOLDS["crane_height_factor"]

# ═══ ტალღის კალიბრაცია (2026-12-11) ═══
# MTA-ს 99 ფაქტობრივ გაზომვასთან (საათით დამთხვეული) შედარებით მოდელის
# ტალღის შეცდომა ტალღის მიმართულებაზეა დამოკიდებული:
#   ზღვიდან (180°→270°→10°), n=79: MTA/მოდელი 1.37; ×1.4 — ყველა სიმაღლეზე
#     უმჯობესდება (≥1 მ: 0.76 → 0.35 მ), დაბალზე არ აჭარბებს;
#   ხმელეთის მხრიდან (10°–180°, აღმოსავლეთის ქარი), n=20: MTA/მოდელი ~0.4 —
#     ქარი ზღვას სანაპიროსთან „აწყნარებს“; საუკეთესო კოეფიციენტი 0.4.
#     მომხმარებლის გამოცდილებით აღმოსავლეთის ქარზე ნავიგაცია ტალღის გამო
#     არასდროს შეზღუდულა — მთავარი საფრთხე დაქროლვაა.
# საერთო შეცდომა: 0.39 მ → 0.25 მ. ნედლი მნიშვნელობა `wave_height_raw`-შია.
WAVE_CAL_SEA  = 1.4
WAVE_CAL_LAND = 0.4
WAVE_SEA_FROM, WAVE_SEA_TO = 180.0, 10.0     # ზღვის სექტორი (საათის ისრით, 0°-ის გავლით)


def _wave_factor(direction) -> float:
    """ტალღის მიმართულება (საიდან მოდის) → კოეფიციენტი. უცნობზე — ზღვის (ფრთხილი)."""
    if direction is None:
        return WAVE_CAL_SEA
    d = float(direction) % 360
    return WAVE_CAL_SEA if (d >= WAVE_SEA_FROM or d <= WAVE_SEA_TO) else WAVE_CAL_LAND


# ⚠ 2026-12-11: აღმოსავლეთის ×1.4 მხოლოდ ამწის შემოწმებაზეა. MTA-ს 68 გაზომვით
#   აღმოსავლეთის ქარზე 10 მ-ის დაქროლვა მოდელს 1.25–1.27-ჯერ აღემატება
#   (ნებისმიერ სიძლიერეზე) — ეს ×1.3-ია. ×1.4 ამწის ანემომეტრის (25 მ,
#   ღია ექსპოზიცია) გაჩერებებით დადგინდა და იქ მუშაობს; გემების ზღვარზე
#   (17) კი აჭარბებდა: 11.12 14:00 პორტი გაიხსნა, პორტალი 17.08-ით 🟠-ს
#   აჩვენებდა (×1.3-ით 15.9). ამიტომ ეკრანზე და გემებზე ×1.3, ამწეზე ×1.4.
def _calibrate_gust(raw, direction):
    """ნედლი დაქროლვა → (კალიბრირებული 10 მ-ზე — ეკრანი და გემები, აღმოსავლეთის ძლიერია თუ არა)."""
    if raw is None:
        return None, False
    east_strong = (direction is not None and EAST_SECTOR[0] <= direction <= EAST_SECTOR[1]
                   and raw >= EAST_STRONG_RAW)
    west = direction is not None and WEST_SECTOR[0] <= direction <= WEST_SECTOR[1]
    k = GUST_CAL_WEST if west else GUST_CALIBRATION
    return raw * k, east_strong


def _crane_gust(raw, direction):
    """ამწის შემოწმების დაქროლვა (10 მ-ის ეკვივალენტი): აღმოსავლეთის ძლიერზე ×1.4, სხვა — როგორც ეკრანზე."""
    g, east_strong = _calibrate_gust(raw, direction)
    if g is None:
        return None
    return raw * GUST_CAL_EAST_STRONG if east_strong else g

BASE_WEIGHTS = {
    "best_match": 0.22, "gfs": 0.13, "icon_eu": 0.09, "ecmwf": 0.25,
    "yr_no": 0.13, "stormglass": 0.17, "owm": 0.08,
}
WAVE_WEIGHTS = {"marine": 0.55, "stormglass": 0.45}

# ─── დაკვირვების ფაზა: DWD wave მოდელები (EWAM + GWAM) ────────────────────
# ეს მოდელები ჯერ მხოლოდ models_now-ში იწერება (observation-only), კონსენსუსზე
# გავლენა არ აქვთ. EWAM მაღალრეზოლუციური ევროპული, GWAM გლობალური DWD-ის.
# ~2-3 კვირის მონაცემის შემდეგ შევადარებთ რეალურ დაკვირვებას და მხოლოდ მაშინ
# გადავწყვეტთ, ჩავრთოთ თუ არა კონსენსუსში (WAVE_WEIGHTS-ის გადანაწილებით).
WAVE_MODELS = ["ewam", "gwam"]

STORMGLASS_API_KEY = os.environ.get("STORMGLASS_API_KEY", "")
WINDY_API_KEY      = os.environ.get("WINDY_API_KEY",      "")
OWM_API_KEY        = os.environ.get("OWM_API_KEY",        "")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID   = os.environ.get("TELEGRAM_CHAT_ID",   "")

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%H:%M:%S")
log = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════
#  1.  API მოთხოვნები
# ═══════════════════════════════════════════════════════════════

def fetch_open_meteo_daily():
    """7-დღიანი დღიური აგრეგატები (არა საათობრივი) — კვირის ხედისთვის."""
    params = {
        "latitude": LOCATION["lat"], "longitude": LOCATION["lon"],
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,"
                 "wind_speed_10m_max,wind_gusts_10m_max,wind_direction_10m_dominant,weather_code",
        "wind_speed_unit": "ms",
        "forecast_days": DAILY_FORECAST_DAYS,
        "timezone": LOCATION["timezone"],
        "cell_selection": "sea",
    }
    try:
        r = requests_session.get("https://api.open-meteo.com/v1/forecast",
                         params=params, timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
        log.info("Open-Meteo Daily ✓")
        return r.json()
    except Exception as e:
        log.warning(f"Open-Meteo Daily ✗ — {e}")
        return None


def fetch_open_meteo_marine_daily():
    """7-დღიანი ტალღის მაქს. სიმაღლე."""
    params = {
        "latitude": LOCATION["lat"], "longitude": LOCATION["lon"],
        "daily": "wave_height_max,wave_period_max,wave_direction_dominant",
        "forecast_days": DAILY_FORECAST_DAYS,
        "timezone": LOCATION["timezone"],
    }
    try:
        r = requests_session.get("https://marine-api.open-meteo.com/v1/marine",
                         params=params, timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
        log.info("Open-Meteo Marine Daily ✓")
        return r.json()
    except Exception as e:
        log.warning(f"Open-Meteo Marine Daily ✗ — {e}")
        return None


def fetch_open_meteo_atmosphere(model: str):
    params = {
        "latitude": LOCATION["lat"], "longitude": LOCATION["lon"],
        # relative_humidity_2m / dew_point_2m — ჰიგროსკოპული ტვირთისთვის
        # (კარბამიდი და სხვა სასუქები). ზღვარი განზრახვედ არ არის
        # დაძებნილი: კონკრეტული მნიშვნელობა ტვირთის დოკუმენტაციიდან
        # და IMSBC კოდექსიდან მოდის, გადაწყვეტილება კი კაპიტნისაა.
        # surface_pressure — შკვალის დეტექტორისთვის (ტენდენცია, არა აბს.).
        "hourly": "wind_speed_10m,wind_gusts_10m,wind_direction_10m,"
                  "temperature_2m,apparent_temperature,precipitation,visibility,weather_code,"
                  "relative_humidity_2m,dew_point_2m,surface_pressure",
        "wind_speed_unit": "ms",
        "forecast_days": 3,           # 72h ქაჩავს, 48h გამოვიყენებთ
        "timezone": LOCATION["timezone"],
        "cell_selection": "sea",      # ნაგულისხმევი 'land' შინაგან/დაცულ წერტილს
                                       # არჩევდა — სანაპირო პორტისთვის ღია წყლის
                                       # grid-cell უფრო რეალურ ექსპოზიციას მისცემს
    }
    if model != "best_match":
        params["models"] = model
    try:
        r = requests_session.get("https://api.open-meteo.com/v1/forecast",
                         params=params, timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
        log.info(f"Open-Meteo [{model}] ✓")
        return r.json()
    except Exception as e:
        log.warning(f"Open-Meteo [{model}] ✗ — {e}")
        return None


def fetch_open_meteo_marine():
    params = {
        "latitude": LOCATION["lat"], "longitude": LOCATION["lon"],
        "hourly": "wave_height,wave_period,wave_direction,"
                  "wind_wave_height,wind_wave_period,"
                  "swell_wave_height,swell_wave_period,swell_wave_direction",
        "forecast_days": 3,
        "timezone": LOCATION["timezone"],
    }
    try:
        r = requests_session.get("https://marine-api.open-meteo.com/v1/marine",
                         params=params, timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
        log.info("Open-Meteo Marine ✓")
        return r.json()
    except Exception as e:
        log.warning(f"Open-Meteo Marine ✗ — {e}")
        return None


def fetch_wave_models():
    """DWD EWAM + GWAM ტალღის მოდელები — DAKVIRVEBIS ფაზა (observation-only).

    ერთ Marine API call-ში models=ewam,gwam. Open-Meteo თითო მოდელს ცალკე
    სვეტად აბრუნებს სუფიქსით (მაგ. wave_height_ewam, wave_height_gwam).

    ⚠️ კონსენსუსზე გავლენა არ აქვს — მხოლოდ models_now-ში იწერება git-ისტორიისთვის.
    EWAM/GWAM გლობალურ/ევროპულ ბადეზეა; შავ ზღვაზე ერთ-ერთმა შეიძლება null
    დააბრუნოს — ეს დასაშვებია, parse ცალკე ამუშავებს თითოეულს.
    """
    params = {
        "latitude": LOCATION["lat"], "longitude": LOCATION["lon"],
        "hourly": "wave_height,wave_period,wave_direction,"
                  "swell_wave_height,swell_wave_period",
        "models": ",".join(WAVE_MODELS),
        "forecast_days": 3,
        "timezone": LOCATION["timezone"],
    }
    try:
        r = requests_session.get("https://marine-api.open-meteo.com/v1/marine",
                         params=params, timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
        log.info(f"Wave models [{','.join(WAVE_MODELS)}] ✓")
        return r.json()
    except Exception as e:
        log.warning(f"Wave models ✗ — {e}")
        return None


def fetch_stormglass():
    if not STORMGLASS_API_KEY:
        log.info("Stormglass გამოტოვებულია (STORMGLASS_API_KEY არ არის)")
        return None
    cached = _load_stormglass_cache()
    if cached:
        log.info("Stormglass ✓ (კეშიდან)")
        return cached
    now   = datetime.now(timezone.utc)
    start = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    end   = (now + timedelta(hours=PARSE_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    params = {
        "lat": LOCATION["lat"], "lng": LOCATION["lon"],
        "params": "waveHeight,wavePeriod,waveDirection,swellHeight,"
                  "swellPeriod,windSpeed,windDirection,gust,"
                  "visibility,waterTemperature,currentSpeed",
        "start": start, "end": end,
    }
    try:
        r = requests.get("https://api.stormglass.io/v2/weather/point",
                         params=params,
                         headers={"Authorization": STORMGLASS_API_KEY},
                         timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
        data = r.json()
        _save_stormglass_cache(data)
        log.info("Stormglass ✓ (API-დან)")
        return data
    except Exception as e:
        log.warning(f"Stormglass ✗ — {e}")
        return None


# ⚠️ Windy მთავარი კონსენსუსიდან გათავისუფლებულია (main()-ში არ გამოიძახება) — ორი მიზეზით:
# 1. Windy-ის Point Forecast API ლიცენზირების მიზეზით ECMWF-ს არასდროს გასცემს
#    (დაფიქსირებულია Windy-ის საკუთარ pricing-გვერდზე — "ECMWF model is not
#    included in point forecast due to licensing conditions", ფასიან გეგმაშიც).
#    ანუ "model": "ecmwf" მოთხოვნა ყოველთვის 400 Bad Request-ით ჩავარდება.
# 2. თუ WINDY_API_KEY უფასო "Testing" tier-ისაა — Windy-ის documentation პირდაპირ
#    წერს: "Returns randomly shuffled and slightly modified data — Development
#    purpose only, not intended for production". ანუ თუნდაც სწორი model-ით
#    (gfs/iconEu/gfsWave) გაშვებულიყო, მონაცემი შეგნებულად "დანოისებული" იქნებოდა —
#    არ ვარგა საოპერაციო გადაწყვეტილებისთვის.
# რეალური ECMWF ახლა Open-Meteo-დან მოდის (fetch_open_meteo_atmosphere("ecmwf_ifs")) —
# უფასო, ნამდვილი, 9კმ რეზოლუციით (ECMWF-მა open-data გახსნა 2025 ოქტომბრიდან).
# ფუნქცია ქვემოთ შენარჩუნებულია მხოლოდ საინფორმაციოდ/მომავლისთვის.
def fetch_windy():
    if not WINDY_API_KEY:
        log.info("Windy გამოტოვებულია (WINDY_API_KEY არ არის)")
        return None
    payload = {
        "lat": LOCATION["lat"], "lon": LOCATION["lon"],
        "model": "ecmwf",
        "parameters": ["wind", "windGust", "waves", "precip"],
        "levels": ["surface"],
        "key": WINDY_API_KEY,
    }
    try:
        r = requests.post("https://api.windy.com/api/point-forecast/v2",
                          json=payload, timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
        log.info("Windy/ECMWF ✓")
        return r.json()
    except Exception as e:
        log.warning(f"Windy ✗ — {e}")
        return None


def fetch_openweathermap():
    if not OWM_API_KEY:
        log.info("OpenWeatherMap გამოტოვებულია (OWM_API_KEY არ არის)")
        return None
    params = {"lat": LOCATION["lat"], "lon": LOCATION["lon"],
              "appid": OWM_API_KEY, "units": "metric", "cnt": 40}
    try:
        r = requests.get("https://api.openweathermap.org/data/2.5/forecast",
                         params=params, timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
        log.info("OpenWeatherMap ✓")
        return r.json()
    except Exception as e:
        log.warning(f"OpenWeatherMap ✗ — {e}")
        return None


def fetch_yr_no():
    """
    yr.no / MET Norway Locationforecast API — სრულიად უფასო, გასაღები არ სჭირდება.
    Norwegian Meteorological Institute — ECMWF გლობალური მოდელი.
    წესი: User-Agent სავალდებულოა, კეში — ყოველ 1 საათში.
    """
    cached = _load_yr_cache()
    if cached:
        log.info("yr.no ✓ (კეშიდან)")
        return cached

    headers = {
        "User-Agent": (
            "PotiPortalForecast/1.0 "
            "github.com/Georgeparker-GP/poti-forecast-portal"
        )
    }
    params = {
        "lat": round(LOCATION["lat"], 4),
        "lon": round(LOCATION["lon"], 4),
    }
    try:
        r = requests.get(
            "https://api.met.no/weatherapi/locationforecast/2.0/compact",
            params=params,
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )
        r.raise_for_status()
        data = r.json()
        _save_yr_cache(data)
        log.info("yr.no ✓ (API-დან)")
        return data
    except Exception as e:
        log.warning(f"yr.no ✗ — {e}")
        return None


# ═══════════════════════════════════════════════════════════════
#  2.  Stormglass კეში
# ═══════════════════════════════════════════════════════════════

def _load_stormglass_cache():
    try:
        with open(STORMGLASS_CACHE, encoding="utf-8") as f:
            c = json.load(f)
        age = (datetime.now() - datetime.fromisoformat(c["_cached_at"])).total_seconds() / 3600
        if age < STORMGLASS_INTERVAL:
            log.info(f"Stormglass კეში: {age:.1f}სთ ძველი")
            return c["data"]
    except (FileNotFoundError, KeyError, ValueError):
        pass
    return None


def _save_stormglass_cache(data):
    try:
        with open(STORMGLASS_CACHE, "w", encoding="utf-8") as f:
            json.dump({"_cached_at": datetime.now().isoformat(), "data": data},
                      f, ensure_ascii=False)
    except Exception as e:
        log.warning(f"კეშის შენახვა ✗ — {e}")


def _load_yr_cache():
    try:
        with open(YR_NO_CACHE, encoding="utf-8") as f:
            c = json.load(f)
        age = (datetime.now() - datetime.fromisoformat(c["_cached_at"])).total_seconds() / 3600
        if age < YR_NO_INTERVAL:
            log.info(f"yr.no კეში: {age:.1f}სთ ძველი")
            return c["data"]
    except (FileNotFoundError, KeyError, ValueError):
        pass
    return None


def _save_yr_cache(data):
    try:
        with open(YR_NO_CACHE, "w", encoding="utf-8") as f:
            json.dump({"_cached_at": datetime.now().isoformat(), "data": data},
                      f, ensure_ascii=False)
    except Exception as e:
        log.warning(f"yr.no კეშის შენახვა ✗ — {e}")


# ═══════════════════════════════════════════════════════════════
#  3.  პარსინგი
# ═══════════════════════════════════════════════════════════════

def parse_open_meteo_daily(raw, days=DAILY_FORECAST_DAYS):
    if not raw or "daily" not in raw:
        return []
    d = raw["daily"]
    n = min(days, len(d.get("time", [])))
    return [
        {
            "date":      d["time"][i],
            "temp_max":  _safe(d.get("temperature_2m_max", []), i, default=None),
            "temp_min":  _safe(d.get("temperature_2m_min", []), i, default=None),
            "precip_sum": _safe(d.get("precipitation_sum", []), i),
            "wind_max":  _safe(d.get("wind_speed_10m_max", []), i),
            "gust_max":  _safe(d.get("wind_gusts_10m_max", []), i),
            "wind_dir":  _safe(d.get("wind_direction_10m_dominant", []), i, default=None),
            "weather_code": _safe(d.get("weather_code", []), i, default=None),
        }
        for i in range(n)
    ]


def parse_marine_daily(raw, days=DAILY_FORECAST_DAYS):
    if not raw or "daily" not in raw:
        return []
    d = raw["daily"]
    n = min(days, len(d.get("time", [])))
    return [
        {"date": d["time"][i], "wave_max": _safe(d.get("wave_height_max", []), i),
         "wave_dir": _safe(d.get("wave_direction_dominant", []), i, default=None)}
        for i in range(n)
    ]


def build_daily_summary(daily_atmo, daily_marine):
    """ანაერთებს ატმოსფერულ + ტალღის დღიურ მონაცემებს, სტატუსს ანგარიშობს დღის
    მაქსიმუმებზე დაყრდნობით (ხილვადობის აგრეგატი Open-Meteo-ს daily-ში არ არსებობს,
    ამიტომ ეს განზომილება დღიურ სტატუსში არ ფასდება)."""
    wave_by_date = {w["date"]: w for w in daily_marine}
    result = []
    for a in daily_atmo:
        _wm = wave_by_date.get(a["date"]) or {}
        wave_max_raw = _wm.get("wave_max", 0.0) or 0.0
        # იგივე ტალღის კალიბრაცია; მიმართულება — ტალღის, თუ არა — ქარის
        _wd = _wm.get("wave_dir") if _wm.get("wave_dir") is not None else a.get("wind_dir")
        wave_max = round(wave_max_raw * _wave_factor(_wd), 2)
        # იგივე კალიბრაცია, რაც საათობრივზე — თორემ კვირის ხედი სხვა ვერდიქტს მისცემდა
        gust, _ = _calibrate_gust(a["gust_max"], a.get("wind_dir"))
        cgust = _crane_gust(a["gust_max"], a.get("wind_dir"))
        k = (gust / a["gust_max"]) if gust and a["gust_max"] else 1.0
        wind = a["wind_max"] * k if a["wind_max"] is not None else None
        status, alerts = _compute_status(wind, gust, wave_max, 999, crane_gust=cgust)
        result.append({**a, "gust_max": _r(gust) if gust is not None else None,
                       "crane_gust": _r(cgust) if cgust is not None else None,
                       "wind_max": _r(wind) if wind is not None else None,
                       "wind_max_raw": a["wind_max"],
                       "gust_max_raw": a["gust_max"], "wave_max": wave_max,
                       "wave_max_raw": wave_max_raw,
                       "status": status, "alerts": alerts})
    return result


def parse_open_meteo_atmosphere(raw, hours=PARSE_HOURS):
    h = raw["hourly"]
    return [
        {
            "time":           h["time"][i],
            "wind_speed":     _safe(h["wind_speed_10m"], i),
            "wind_gusts":     _safe(h["wind_gusts_10m"], i),
            "wind_direction": _safe(h.get("wind_direction_10m", []), i),
            "precipitation":  _safe(h["precipitation"], i),
            # ⚠ default=None და არა 0.0: null ხილვადობა 0.0 კმ-ად
            #   იქცეოდა და suspended-ს რთავდა. უცნობი მონაცემი ნისლი
            #   არ არის — `_vis_pool` None-ს ისედაც გამოტოვებს.
            "visibility_km":  _safe(h["visibility"], i, scale=0.001, default=None),
            "weather_code":   _safe(h.get("weather_code", []), i, default=0),
            "humidity":       _safe(h.get("relative_humidity_2m", []), i),
            "dew_point":      _safe(h.get("dew_point_2m", []), i),
            "pressure":       _safe(h.get("surface_pressure", []), i),
            "air_temp":       _safe(h.get("temperature_2m", []), i, default=None),
            "feels_like":     _safe(h.get("apparent_temperature", []), i, default=None),
        }
        for i in range(min(hours, len(h["time"])))
    ]


def parse_open_meteo_marine(raw, hours=PARSE_HOURS):
    h = raw["hourly"]
    return [
        {
            "time":                  h["time"][i],
            "wave_height":           _safe(h["wave_height"], i),
            "wave_period":           _safe(h["wave_period"], i),
            "wave_direction":        _safe(h["wave_direction"], i),
            "wind_wave_height":      _safe(h.get("wind_wave_height", []), i),
            "wind_wave_period":      _safe(h.get("wind_wave_period", []), i),
            "swell_wave_height":     _safe(h.get("swell_wave_height", []), i),
            "swell_wave_period":     _safe(h.get("swell_wave_period", []), i),
            "swell_wave_direction":  _safe(h.get("swell_wave_direction", []), i),
        }
        for i in range(min(hours, len(h["time"])))
    ]


def parse_wave_models(raw, hours=PARSE_HOURS):
    """DWD EWAM/GWAM პარსინგი — DAKVIRVEBIS ფაზა.

    Open-Meteo multi-model პასუხში თითო მოდელი ცალკე სვეტია სუფიქსით:
      wave_height_ewam, wave_period_ewam, swell_wave_height_ewam, ...
      wave_height_gwam, ...

    დაბრუნება: dict per model → საათობრივი სია. მოდელი, რომელიც null-ს
    აბრუნებს (შავ ზღვაზე grid არ ფარავს), გამოტოვდება.
    """
    if not raw or "hourly" not in raw:
        return {}
    h = raw["hourly"]
    times = h.get("time", [])
    n = min(hours, len(times))
    out = {}
    for model in WAVE_MODELS:
        wh_key = f"wave_height_{model}"
        wp_key = f"wave_period_{model}"
        wd_key = f"wave_direction_{model}"
        sh_key = f"swell_wave_height_{model}"
        sp_key = f"swell_wave_period_{model}"
        wh_list = h.get(wh_key)
        # თუ სვეტი საერთოდ არ არსებობს ან სულ null-ია — მოდელი შავ ზღვას არ ფარავს
        if not wh_list or all(v is None for v in wh_list[:n]):
            log.info(f"Wave model [{model}] — მონაცემი არ არის (grid არ ფარავს)")
            continue
        series = []
        for i in range(n):
            series.append({
                "time":              times[i],
                "wave_height":       _safe(wh_list, i),
                "wave_period":       _safe(h.get(wp_key, []), i),
                "wave_direction":    _safe(h.get(wd_key, []), i),
                "swell_wave_height": _safe(h.get(sh_key, []), i),
                "swell_wave_period": _safe(h.get(sp_key, []), i),
            })
        out[model] = series
    return out


def _sg_time(raw: str) -> str:
    """Stormglass-ის ISO დრო → თბილისის ლოკალური "YYYY-MM-DDTHH:MM".

    SG აბრუნებს timezone-aware ISO-ს ("...+00:00"). მისი მოჭრა
    დროის სარტყლის გარეშე 4-საათიან აცდენას იძლევა.
    """
    if not raw:
        return ""
    try:
        t = raw.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(t)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TBILISI_TZ).strftime("%Y-%m-%dT%H:%M")
    except Exception:
        return raw[:16].replace(" ", "T")


def parse_stormglass(raw, hours=PARSE_HOURS):
    result = []
    for entry in raw.get("hours", [])[:hours]:
        def sg(key, default=0.0):
            """დაკარგული მნიშვნელობა → default.

            ⚠ ხილვადობაზე default=None: 0.0 კმ ნისლს ნიშნავს და
              მონაცემის არქონა შეჩერებას რთავდა.
            """
            d = entry.get(key, {})
            if not isinstance(d, dict): return default
            for src in ["sg", "noaa", "icon", "dwd", "meto"]:
                if src in d and d[src] is not None:
                    return round(float(d[src]), 3)
            vals = [v for v in d.values() if v is not None]
            return round(float(vals[0]), 3) if vals else default

        result.append({
            # ⚠ 2026-09-16 აუდიტი: დრო 4 საათით აცდენილი იყო.
            #   Stormglass აბრუნებს "2026-09-16T12:00:00+00:00" (UTC).
            #   [:16]-ით იჭრებოდა "2026-09-16T12:00" და ლოკალურად
            #   ითვლებოდა — თბილისში ეს 16:00-ია. ანუ ტალღის ერთ-ერთი
            #   ხუთი წყარო მთელი დროის განმავლობაში 4 საათით იყო
            #   გადაწეული და ᲧᲕᲔᲚᲐ ᲨᲔᲓᲐᲠᲔᲑᲐᲡ ᲐᲑᲘᲜᲫᲣᲠᲔᲑᲓᲐ.
            "time":           _sg_time(entry.get("time", "")),
            # ⚠ ქარზე default=None: დაკარგული ველი 0.0-ად იქცეოდა და
            #   დეგრადირებულ აუზში რეალურ შტილად ითვლებოდა, რაც საშუალოს
            #   ამცირებდა. `_wavg`, veto და მიმართულება None-ს გამოტოვებენ.
            "wind_speed":     sg("windSpeed", default=None),
            "wind_gusts":     sg("gust", default=None),
            "wind_direction": sg("windDirection", default=None),
            # ⚠ ნალექი მოთხოვნაში არ შედის. ადრე 0.0 ეწერა და ეს
            #   „მშრალი“ ხმა კონსენსუსში ითვლებოდა — ანუ დაკარგული
            #   პარამეტრი უნალექობის მტკიცებულებად აღიქმებოდა.
            #   None → precip_pool-ში არ ხვდება.
            "precipitation":  None,
            "visibility_km":  sg("visibility", default=None),
            "wave_height":    sg("waveHeight"),
            "wave_period":    sg("wavePeriod"),
            "wave_direction": sg("waveDirection"),
            "swell_height":   sg("swellHeight"),
            "swell_period":   sg("swellPeriod"),
            "water_temp":     sg("waterTemperature"),
            "current_speed":  sg("currentSpeed"),
        })
    return result


def parse_windy(raw, hours=PARSE_HOURS):
    ts_list   = raw.get("ts", [])
    u_list    = raw.get("wind_u-surface", [])
    v_list    = raw.get("wind_v-surface", [])
    gust_list = raw.get("gust-surface",  [])
    wave_list = raw.get("waves-surface", [])
    prec_list = raw.get("precip-surface", raw.get("past_precip-surface", []))

    result = []
    for i in range(min(hours, len(ts_list))):
        dt  = datetime.utcfromtimestamp(ts_list[i] / 1000) + timedelta(hours=4)
        u   = u_list[i] if i < len(u_list) else 0.0
        v   = v_list[i] if i < len(v_list) else 0.0
        spd = round(math.sqrt(u**2 + v**2), 2)
        # მეტეოროლოგიური მიმართულება (საიდან ქრის)
        wdir = round((270 - math.degrees(math.atan2(v, u))) % 360, 1)
        result.append({
            "time":           dt.strftime("%Y-%m-%dT%H:00"),
            "wind_speed":     spd,
            "wind_gusts":     round(gust_list[i], 2) if i < len(gust_list) else spd,
            "wind_direction": wdir,
            "precipitation":  round(prec_list[i],  2) if i < len(prec_list) else 0.0,
            "visibility_km":  10.0,
            "wave_height":    round(wave_list[i],  2) if i < len(wave_list) else 0.0,
        })
    return result


def parse_openweathermap(raw, hours=PARSE_HOURS):
    result = []
    for entry in raw.get("list", [])[:16]:
        dt_str = entry["dt_txt"]
        wind   = entry["wind"]
        rain   = entry.get("rain", {}).get("3h", 0.0) / 3.0
        vis    = entry.get("visibility", 10000) / 1000.0
        for offset in range(3):
            # OWM-იც UTC-ს აბრუნებს — იგივე გასწორება
            dt = (datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S")
                  .replace(tzinfo=timezone.utc)
                  .astimezone(TBILISI_TZ) + timedelta(hours=offset))
            result.append({
                "time":           dt.strftime("%Y-%m-%dT%H:%M"),
                "wind_speed":     round(wind["speed"], 2),
                "wind_gusts":     round(wind.get("gust", wind["speed"]), 2),
                "wind_direction": round(wind.get("deg", 0), 1),
                "precipitation":  round(rain, 2),
                "visibility_km":  round(vis, 2),
                "weather_code":   entry["weather"][0]["id"],
            })
    return result[:hours]


def parse_yr_no(raw, hours=PARSE_HOURS):
    """
    yr.no compact პასუხი:
      properties.timeseries[]:
        time                                    — UTC timestamp
        data.instant.details.wind_speed         — მ/წმ
        data.instant.details.wind_from_direction — გრადუსი
        data.instant.details.fog_area_fraction  — % (ხილვადობის proxy)
        data.next_1_hours.details.precipitation_amount — მმ
    
    შენიშვნა: yr.no-ს compact-ში wind gusts არ არის →
    ქარის კონსენსუსში მხოლოდ wind_speed და wind_direction მონაწილეობს.
    """
    result = []
    timeseries = raw.get("properties", {}).get("timeseries", [])

    # ═══ ნალექის ინტერვალის გასწორება ═══
    # ⚠ 2026-09-16 აუდიტი: ორი წყარო ᲡᲮᲕᲐᲓᲐᲡᲮᲕᲐ ᲘᲜᲢᲔᲠᲕᲐᲚᲡ ნიშნავს
    #   ერთი და იმავე დროის ნიშნულით:
    #     Open-Meteo — ᲬᲘᲜᲐ საათის ჯამი   (T−1 → T)
    #     yr.no next_1_hours — ᲛᲝᲛᲓᲔᲕᲜᲝ საათისა (T → T+1)
    #   ანუ yr.no-ს T-ზე მოცემული ნალექი Open-Meteo-ს T+1-ს შეესაბამება.
    #   შეწონილ საშუალოში ისინი ერთ საათს ეჯახებოდნენ და 1 სთ-ით
    #   აცდენილი სიგნალი „თანხმობას“ ამახინჯებდა — ეს პირდაპირ
    #   კვებავს ჟურნალში დაფიქსირებულ false positive-ებს.
    #
    #   ᲒᲐᲡᲬᲝᲠᲔᲑᲐ: yr.no-ს ნალექი ერთი საათით წინ იწევს — T-ის
    #   მნიშვნელობად ვიღებთ T−1-ის `next_1_hours`-ს. პირველ ჩანაწერს
    #   წინამორბედი არ ჰყავს, ამიტომ მისი ნალექი None-ია და პულიდან
    #   ვარდება (ყალბი ნული აღარ ემატება).
    def _prev_precip(idx):
        if idx == 0:
            return None
        d = timeseries[idx - 1].get("data", {}).get("next_1_hours", {}).get("details", {})
        v = d.get("precipitation_amount")
        return round(float(v), 2) if v is not None else None

    # ნალექის ტიპი იმავე ინტერვალიდან, საიდანაც ნალექი (წინა ჩანაწერის next_1_hours):
    # "…snow…" → 73 (WMO თოვლი), "…sleet…" → 68 (წვიმა და თოვლი). სხვა — None.
    def _prev_wcode(idx):
        if idx == 0:
            return None
        sym = (timeseries[idx - 1].get("data", {}).get("next_1_hours", {})
               .get("summary", {}).get("symbol_code") or "")
        return 73 if "snow" in sym else 68 if "sleet" in sym else None

    for _i, entry in enumerate(timeseries[:hours]):
        # yr.no დროს UTC-ში აბრუნებს ("...Z") — გადავიყვანოთ თბილისის დროზე,
        # რომ Open-Meteo-ს ლოკალურ ღერძს დაემთხვეს.
        _t_raw = entry.get("time", "")
        try:
            _dt = datetime.strptime(_t_raw[:19], "%Y-%m-%dT%H:%M:%S").replace(
                tzinfo=timezone.utc).astimezone(TBILISI_TZ)
            time_str = _dt.strftime("%Y-%m-%dT%H:%M")
        except Exception:
            time_str = _t_raw[:16]
        instant  = entry.get("data", {}).get("instant", {}).get("details", {})
        next1h   = entry.get("data", {}).get("next_1_hours", {}).get("details", {})

        wind_speed = round(float(instant.get("wind_speed", 0) or 0), 2)
        wind_dir   = round(float(instant.get("wind_from_direction", 0) or 0), 1)
        precip     = _prev_precip(_i)   # იხ. კომენტარი ზემოთ

        # ნისლი → ხილვადობა: fog_area_fraction 0-100%
        # ⚠ ეს ხილვადობა НЕ არის: fog_area_fraction მხოლოდ ნისლს ზომავს.
        # ძლიერი წვიმისას ნისლი 0%-ია და შედეგი მუდმივად 10.0 კმ გამოდის,
        # რაც შეწონილ საშუალოს ხელოვნურად ზემოთ სწევს (2026-08-17).
        # ამიტომ `vis_estimated`-ით ინიშნება და კონსენსუსიდან გამოირიცხება,
        # სანამ რეალური წყარო არსებობს.
        fog = float(instant.get("fog_area_fraction", 0) or 0)
        # 0% ნისლი → 10კმ, 100% ნისლი → 0.1კმ (ლოგარითმული)
        vis_km = round(max(0.1, 10.0 * (1.0 - fog / 100.0)), 2)

        result.append({
            "time":           time_str,
            "wind_speed":     wind_speed,
            # yr.no-ს compact API დაქროლვებს არ აბრუნებს — ეს შეფასებაა.
            # `gust_estimated` აღნიშნავს, რომ მნიშვნელობა სინთეზურია და
            # კონსენსუსის veto-მაქსიმუმში არ უნდა მონაწილეობდეს, სანამ
            # ერთი რეალური წყაროც კი არსებობს.
            "wind_gusts":     round(wind_speed * 1.25, 2),  # კონსერვ. შეფასება
            "gust_estimated": True,
            "wind_direction": wind_dir,
            "precipitation":  precip,
            "weather_code":   _prev_wcode(_i),
            "visibility_km":  vis_km,
            "vis_estimated":  True,
        })

    return result[:hours]


# ═══════════════════════════════════════════════════════════════
#  4.  კონსენსუსი
# ═══════════════════════════════════════════════════════════════

def compute_consensus(atmo_best, atmo_gfs, atmo_icon, atmo_ecmwf, marine, stormglass, yr_no, owm,
                      wave_models=None, copernicus=None):
    # 1. ძირითადი სრული აუზი (ნალექისთვის, ხილვადობისთვის და ფოლბექისთვის)
    # ⚠ 2026-09-16 აუდიტი: ერთი და იგივე წყარო ორი სახელით შეიძლება
    #   მოვიდეს (მაგ. yr.no `atmo_best`-ის როლშიც). ასეთი დუბლიკატი
    #   source_count-ს ბერავდა და `confidence: high`-ს იძლეოდა ერთ
    #   რეალურ წყაროზე. იდენტობით ვფილტრავთ — დაცვა გამომძახებელზე
    #   დამოუკიდებლად მუშაობს.
    atmo_pool = []
    _seen_src = []
    for src, key in [
        (atmo_best,  "best_match"), (atmo_gfs,    "gfs"),
        (atmo_icon,  "icon_eu"),    (yr_no,        "yr_no"),
        (atmo_ecmwf, "ecmwf"),      (stormglass,   "stormglass"),
        (owm,        "owm"),
    ]:
        if not src:
            continue
        if any(src is other for other in _seen_src):
            log.warning(f"წყარო '{key}' დუბლიკატია — აუზში არ ემატება")
            continue
        _seen_src.append(src)
        atmo_pool.append((src, BASE_WEIGHTS[key]))

    total_w = sum(w for _, w in atmo_pool)

    # 2. ქარის "ელიტური სამეული" (ნამდვილი ECMWF/Open-Meteo, yr.no/MET Norway, ICON-EU)
    elite_wind_pool = []
    _seen_elite = []
    for src, key in [
        (atmo_ecmwf, "ecmwf"), (yr_no, "yr_no"), (atmo_icon, "icon_eu")
    ]:
        if not src or any(src is other for other in _seen_elite):
            continue
        _seen_elite.append(src)
        elite_wind_pool.append((src, BASE_WEIGHTS[key]))

    elite_w = sum(w for _, w in elite_wind_pool)

    # Fail-Safe: ელიტური აუზი ᲠᲐᲝᲓᲔᲜᲝᲑᲘᲗ მოწმდება და არა ცარიელობით.
    #
    # ⚠ 2026-09-06: ადრე პირობა იყო `if elite_wind_pool else atmo_pool` —
    #   ანუ ფოლბექი მხოლოდ მაშინ ირთვებოდა, როცა სამივე ელიტური იკარგებოდა.
    #   სამიდან ორი (ECMWF, ICON-EU) ერთსა და იმავე დომენზეა —
    #   api.open-meteo.com. მისი ჩავარდნისას სია ცარიელი არ ხდებოდა
    #   (yr.no რჩებოდა) და ქარის მთელი კონსენსუსი ᲔᲠᲗ წყაროზე გადადიოდა,
    #   ფოლბექის გარეშე. ამას ისიც ემატება, რომ yr.no-ს ქროლვა სინთეზურია
    #   (wind_speed × 1.25) და veto-ში არ მონაწილეობს — ანუ რეალური
    #   ქროლვა საერთოდ არ რჩებოდა.
    #
    # ᲐᲮᲚᲐ: ორზე ნაკლები ელიტური წყარო → ვაფართოებთ სრულ აუზამდე.
    # ნორმალურ რეჟიმში (სამივე ხელმისაწვდომი) ქცევა ᲣᲪᲕᲚᲔᲚᲘᲐ —
    # ეს მხოლოდ დეგრადირებულ მდგომარეობაში ირთვება, სადაც ალტერნატივა
    # ერთწყაროიანი "კონსენსუსია".
    ELITE_MIN = 2
    # გლობალური შემოწმება — მხოლოდ ლოგისთვის. ნამდვილი არჩევანი
    # ᲡᲐᲐᲗᲝᲑᲠᲘᲕᲐᲓ ხდება ქვემოთ (იხ. `_vals`).
    active_wind_pool, active_wind_w = elite_wind_pool, elite_w
    if len(elite_wind_pool) < ELITE_MIN:
        log.warning(
            f"ქარის ელიტური აუზი დეგრადირებულია "
            f"({len(elite_wind_pool)}/3) — საათობრივად სრულ აუზზე "
            f"გადავდივართ ({len(atmo_pool)} წყარო)"
        )

    # ყველა მიღებული საათი ითვლება; წინ მიმავალ 48-ს build_output ჭრის
    hours   = min(PARSE_HOURS, len(atmo_best))
    result  = []

    for i in range(hours):
        # ═══ ერთნაირი ჩანაწერების მოხსნა ᲐᲛ ᲡᲐᲐᲗᲘᲡᲗᲕᲘᲡ ═══
        # ⚠ 2026-10-08: Open-Meteo-ს `best_match` ფოთზე ხშირად ICON-EU-ს
        #   სიტყვასიტყვით აბრუნებს (195 ჩანაწერიდან 164-ში ყველა ველი
        #   ემთხვეოდა). იდენტობის შემოწმება ამას ვერ იჭერს — ორი სხვადასხვა
        #   სიაა. შედეგად ერთი მოდელი ნალექის, ხილვადობისა და ტენიანობის
        #   აუზში ორჯერ ითვლებოდა და `precip_agreement`-ს ბერავდა.
        hour_pool = _dedup_hour(atmo_pool, i)

        # ═══ აუზის არჩევა ᲐᲛ ᲡᲐᲐᲗᲘᲡᲗᲕᲘᲡ ═══
        # ⚠ 2026-09-16 აუდიტი: აუზი მხოლოდ ერთხელ ირჩეოდა, სიის
        #   არსებობის მიხედვით. თუ ელიტურ წყაროს კონკრეტულ საათზე
        #   ჩანაწერი აკლდა, ქარი ᲛᲗᲚᲘᲐᲜᲐᲓ ᲘᲙᲐᲠᲒᲔᲑᲝᲓᲐ (0.0 მ/წმ,
        #   source_count=0), მაშინაც კი, როცა სხვა წყაროს მონაცემი იყო.
        #   ᲐᲮᲚᲐ ᲗᲘᲗᲝ ᲡᲐᲐᲗᲖᲔ მოწმდება რეალურად ვალიდური მნიშვნელობები.
        def _vals(pool, _i=None):
            _i = i if _i is None else _i
            return [(src[_i]["wind_speed"], w) for src, w in pool
                    if _i < len(src) and src[_i]
                    and src[_i].get("wind_speed") is not None]

        _elite_h = _vals(elite_wind_pool)
        if len(_elite_h) >= ELITE_MIN:
            _wind_h, hour_pool_mode = _elite_h, "elite"
        else:
            _wind_h, hour_pool_mode = _vals(hour_pool), "degraded"
        active_wind_pool = elite_wind_pool if hour_pool_mode == "elite" else hour_pool
        active_wind_w    = sum(w for _, w in _wind_h)

        # ─── ქარის ლოგიკა ───

        # 1. საშუალო სიჩქარე (Weighted average მხოლოდ ელიტებიდან)
        wind_speed = _wavg(active_wind_pool, i, "wind_speed", active_wind_w)

        # 2. ქარის დაქროლვები (GUSTS) — Veto პრინციპი: ვიღებთ აბსოლუტურ მაქსიმუმს!
        #
        # ოღონდ სინთეზური მნიშვნელობები (yr.no: wind_speed × 1.25) veto-ში
        # არ მონაწილეობს. ისინი ახალ ინფორმაციას არ ატარებენ — მხოლოდ
        # დაბინძურება შეუძლიათ. გამონაკლისი: თუ ერთი რეალური წყაროც არ
        # დარჩა (მაგ. Open-Meteo მიუწვდომელია), შეფასება არაფერს სჯობს.
        _gusts_real, _gusts_est = [], []
        for src, _ in active_wind_pool:
            if i >= len(src) or not src[i]:
                continue
            g = src[i].get("wind_gusts")
            if g is None:
                continue
            (_gusts_est if src[i].get("gust_estimated") else _gusts_real).append(g)

        if _gusts_real:
            wind_gusts    = max(_gusts_real)
            gust_estimated = False
        elif _gusts_est:
            wind_gusts    = max(_gusts_est)
            gust_estimated = True
        else:
            wind_gusts    = wind_speed
            gust_estimated = True
        # დაქროლვა მდგრად ქარზე დაბალი ფიზიკურად ვერ იქნება. 2026-10-11 01:07:
        # Open-Meteo მიუწვდომელი იყო და Stormglass-ის 3.52 „რეალურმა“ დაქროლვამ
        # 3.96 მ/წმ საშუალოს ქვემოთ ჩამოიწია.
        wind_gusts = max(wind_gusts, wind_speed)
        wind_gusts_raw = wind_gusts     # კალიბრაცია მიმართულების შემდეგ (იხ. ქვემოთ)

        # 3. ქარის მიმართულება (ვექტორული საშუალო მხოლოდ ელიტებიდან)
        wind_direction = _vector_avg_direction(active_wind_pool, i, "wind_direction", active_wind_w)

        # 3b. მიმართულების სპრედის კონტროლი.
        # თუ მოდელები ძლიერ არ თანხმდებიან (R < DIR_AGREE_MIN ≈ ±45°+ გაფანტვა),
        # ვექტორული საშუალო ხელოვნურ მიმართულებას იძლევა (N + S → E).
        # ასეთ დროს ჯობია ერთი ყველაზე სანდო მოდელი — ECMWF.
        dir_R, dir_n = _direction_agreement(active_wind_pool, i, "wind_direction")
        dir_fallback = False
        if dir_n >= 2 and dir_R < DIR_AGREE_MIN:
            ref = None
            if atmo_ecmwf and i < len(atmo_ecmwf):
                ref = atmo_ecmwf[i].get("wind_direction")
            if ref is None and atmo_icon and i < len(atmo_icon):
                ref = atmo_icon[i].get("wind_direction")
            if ref is not None:
                wind_direction = round(float(ref), 1)
                dir_fallback = True

        # 3c. კალიბრაცია — მიმართულებაზე დამოკიდებული (აღმოსავლეთის ძლიერი ქარი)
        wind_gusts, east_strong = _calibrate_gust(wind_gusts_raw, wind_direction)
        crane_gust = _crane_gust(wind_gusts_raw, wind_direction)
        # ⚠ 2026-10-26: საშუალო ქარიც იმავე კოეფიციენტით მრავლდება. ადრე
        #   მხოლოდ დაქროლვა იზრდებოდა და ეკრანზე 8.6 / 18.2 ჩანდა — gust
        #   factor 2.1, რაც ფიზიკურად არარეალურია (MTA-ზე მედიანა 1.4).
        #   MTA-ს ფაქტობრივ საშუალოსთან აღმოსავლეთის ქარზე მოდელი ×1.6-ით
        #   ანაკლებს, ანუ საშუალო დაქროლვაზე მეტადაც კი ცდება. ნედლი
        #   `wind_speed_raw`-ში რჩება: ტალღის შეფასება და შკვალის დეტექტორი
        #   ნედლ მოდელურ ქარზეა მორგებული.
        wind_speed_raw = wind_speed
        _k = (wind_gusts / wind_gusts_raw) if wind_gusts_raw else 1.0
        wind_speed = wind_speed_raw * _k if wind_speed_raw is not None else None
        # ადრეული გაფრთხილება: ×1.6-ის დონეზე ამწის ზღვარი გადაილახებოდა
        crane_risk = bool(east_strong and wind_gusts_raw * CRANE_WARN_FACTOR * CRANE_HEIGHT_FACTOR
                          >= THRESHOLDS["wind_suspended"])

        # 4. Confidence — წყაროებს შორის ქარის სიჩქარის გაფანტვა (std dev).
        #    დაბალი gap = წყაროები თანხმდებიან = მაღალი ნდობა.
        wind_values = [v for v, _ in _wind_h]
        wind_spread = _stddev(wind_values)

        # ─── დანარჩენი პარამეტრები ───
        # ნალექი — Veto (max), + ვითვლით რამდენი წყარო "ხედავს" ნალექს.
        # 1 წყარო  → სიგნალი ჩანს, მაგრამ label-ში "შესაძლებელია" (ნაკლებად სანდო)
        # 2+ წყარო → სანდო სიგნალი, ჩვეულებრივი label
        # ასე ლოკალურ კონვექციას არ ვკარგავთ, მაგრამ გაურკვევლობა გამჭვირვალეა.
        precip_pool = [
            (src[i].get("precipitation"), w)
            for src, w in hour_pool
            if i < len(src) and src[i].get("precipitation") is not None
        ]
        precip_all = [v for v, _ in precip_pool]
        precip = max(precip_all) if precip_all else 0.0
        precip_sources = sum(1 for v in precip_all if v >= 0.1)
        precip_total   = len(precip_all)   # რამდენმა წყარომ მოგვცა ნალექი საერთოდ

        # თანხმობის ხარისხი: რამდენი "წონა" ხედავს ნალექს მთლიანი წონიდან.
        # ეს არ არის წვიმის ალბათობა (PoP) — ეს მოდელთა შეთანხმების ზომაა.
        # BASE_WEIGHTS-ს ეყრდნობა, ამიტომ ოქტომბრის რეკალიბრაციასთან ერთად
        # ავტომატურად დაზუსტდება.
        _w_total = sum(w for _, w in precip_pool)
        _w_wet   = sum(w for v, w in precip_pool if v >= 0.1)
        precip_agreement = int(round(100.0 * _w_wet / _w_total)) if _w_total else 0
        # ნალექის ტიპი — მხოლოდ იმ წყაროებით, რომლებიც ნალექს ხედავენ და კოდიც აქვთ
        _wet_codes = [src[i].get("weather_code") for src, _ in hour_pool
                      if i < len(src) and src[i] and (src[i].get("precipitation") or 0) >= 0.1
                      and src[i].get("weather_code") is not None]
        precip_type = _precip_type(_wet_codes) if precip >= 0.1 else None
        # ─── ხილვადობა ───
        # იგივე პრინციპი, რაც დაქროლვებზე: სინთეზური მნიშვნელობა (yr.no,
        # fog_area_fraction-იდან) კონსენსუსში არ მონაწილეობს, სანამ ერთი
        # რეალური წყაროც კი არსებობს.
        _vis_real, _vis_est = [], []
        for src, w in hour_pool:
            if i >= len(src) or not src[i]:
                continue
            v = src[i].get("visibility_km")
            if v is None:
                continue
            (_vis_est if src[i].get("vis_estimated") else _vis_real).append((v, w))

        _vis_pool = _vis_real if _vis_real else _vis_est
        if _vis_pool:
            _vw = sum(w for _, w in _vis_pool)
            visibility = sum(v * w for v, w in _vis_pool) / _vw if _vw else 10.0
            vis_estimated = not _vis_real
        else:
            visibility = 10.0
            vis_estimated = True

        # დიაგნოსტიკა: უარესი წყარო. ხილვადობა მინიმუმის ტიპის სიდიდეა
        # (≤1.0 კმ → suspended), ამიტომ საშუალო რისკს ანაკლებს.
        _vis_all = [v for v, _ in _vis_pool]
        visibility_min = min(_vis_all) if _vis_all else visibility

        # ── ტენიანობა / ნამის წერტილი / წნევა ──
        # მხოლოდ ინფორმაციულია — სტატუსს არ ცვლის.
        humidity   = _wavg(hour_pool, i, "humidity")
        dew_point  = _wavg(hour_pool, i, "dew_point")
        pressure   = _wavg(hour_pool, i, "pressure")

        # ჭექა-ქუხილი: WMO-ს კოდები 95 (ჭექა-ქუხილი),
        # 96 და 99 (სეტყვით). წესი: რომელიმე წყარომაც დააფიქსიროს,
        # ვაღიარებთ — ამწესთან დაკავშირებული რისკი ძალიან მაღალია
        # და გამოტოვება უფრო ძვირია, ვიდრე ცრუ გაფრთხილება.
        _tstorm = False
        for src, _w in hour_pool:
            if i < len(src) and src[i]:
                wc = src[i].get("weather_code")
                if wc in (95, 96, 99):
                    _tstorm = True
                    break

        # ტალღა (Marine, Stormglass — Windy აქ აღარ მონაწილეობს)
        wave_src = []
        if marine and i < len(marine) and marine[i].get("wave_height", 0) > 0:
            wave_src.append((marine[i]["wave_height"], WAVE_WEIGHTS["marine"]))
        if stormglass and i < len(stormglass) and stormglass[i].get("wave_height", 0) > 0:
            wave_src.append((stormglass[i]["wave_height"], WAVE_WEIGHTS["stormglass"]))

        # ─── დიაგნოსტიკა: ყველა წყაროს დიაპაზონი ───
        # EWAM/GWAM observation-only რჩება — კონსენსუსში არ შედის, მაგრამ
        # დიაპაზონის შეფასებაში მონაწილეობს. მიზეზი: შეწონილი საშუალო
        # არითმეტიკულად ყოველთვის ანაკლებს ყველაზე მაღალ წყაროს, ტალღა კი
        # უსაფრთხოებრივად კრიტიკული პარამეტრია (26 ივლისის ცრუ-ნეგატივი).
        _wave_all = [v for v, _ in wave_src]
        # Copernicus BLKSEA — დაკვირვების რეჟიმი: დიაპაზონში მონაწილეობს,
        # კონსენსუსის მნიშვნელობაზე გავლენას არ ახდენს (ოქტომბრამდე).
        _cop_h = None
        if copernicus and i < len(copernicus) and copernicus[i]:
            _cop_h = copernicus[i].get("wave_height")
            if _cop_h and _cop_h > 0:
                _wave_all.append(_cop_h)
        for _m in (WAVE_MODELS if wave_models else []):
            _series = wave_models.get(_m) or []
            if i < len(_series) and _series[i]:
                _v = _series[i].get("wave_height")
                if _v and _v > 0:
                    _wave_all.append(_v)

        if wave_src:
            ww = sum(w for _, w in wave_src)
            wave_h = sum(v * w for v, w in wave_src) / ww
            wave_estimated = False
        else:
            # ორივე საზღვაო წყარო მიუწვდომელია — ქარიდან უხეში შეფასება.
            # კრიტიკულია, რომ შედეგი მოინიშნოს: გაზომილი და გამოთვლილი
            # ტალღა ერთნაირი სანდოობით არ უნდა ჩანდეს (26 ივლისის გაკვეთილი).
            wave_h = _estimate_wave_from_wind(wind_speed_raw, wind_direction)
            wave_estimated = True

        # დიაპაზონი და გაფანტვა — მხოლოდ ინფორმაციული, სტატუსზე გავლენა არ აქვს
        wave_max    = max(_wave_all) if _wave_all else wave_h
        wave_min    = min(_wave_all) if _wave_all else wave_h
        wave_spread = (wave_max - wave_h) / wave_h if wave_h > 0.05 else 0.0

        wave_p = marine[i].get("wave_period", 0) if marine and i < len(marine) else 0
        wave_d = marine[i].get("wave_direction", 0) if marine and i < len(marine) else 0

        # ─── ტალღის კალიბრაცია მიმართულებით (იხ. WAVE_CAL_SEA) ───
        # მიმართულება: Marine → Stormglass → (შეფასებისას) ქარი.
        _wdir = marine[i].get("wave_direction") if marine and i < len(marine) else None
        if _wdir is None and stormglass and i < len(stormglass):
            _wdir = stormglass[i].get("wave_direction")
        if _wdir is None:
            _wdir = wind_direction
        wave_factor = _wave_factor(_wdir)
        wave_h_raw  = wave_h
        # დამრგვალება სტატუსამდე: 1.5 × 1.4 = 2.0999… ზღვარს (2.1) არ უნდა ასცდეს
        wave_h   = round(wave_h * wave_factor, 2)
        wave_max = round(wave_max * wave_factor, 2)
        wave_min = round(wave_min * wave_factor, 2)

        # ─── Swell / wind-wave დაშლა ───
        # swell = შორეული სისტემიდან მოსული, გრძელპერიოდიანი ტალღა.
        # ბერთზე ხომალდის ranging-ისთვის პერიოდი უფრო კრიტიკულია, ვიდრე სიმაღლე.
        swell     = marine[i].get("swell_wave_height", 0) if marine and i < len(marine) else 0
        swell_p   = marine[i].get("swell_wave_period", 0) if marine and i < len(marine) else 0
        swell_d   = marine[i].get("swell_wave_direction", 0) if marine and i < len(marine) else 0
        wind_wave = marine[i].get("wind_wave_height", 0) if marine and i < len(marine) else 0

        if stormglass and i < len(stormglass) and stormglass[i].get("swell_height", 0) > 0:
            swell = stormglass[i]["swell_height"]
            if stormglass[i].get("swell_period", 0) > 0:
                swell_p = stormglass[i]["swell_period"]

        water_temp = stormglass[i].get("water_temp", 0.0) if stormglass and i < len(stormglass) else 0.0
        current_speed = stormglass[i].get("current_speed", 0.0) if stormglass and i < len(stormglass) else 0.0

        air_temp = atmo_best[i].get("air_temp")
        # RealFeel (apparent temperature) — Open-Meteo-ს გათვლა:
        # ტემპერატურა + ტენიანობა + ქარი + მზის რადიაცია.
        # თუ best_match-ს არ აქვს, ვცდილობთ სხვა ატმოსფერულ წყაროებს.
        feels_like = atmo_best[i].get("feels_like")
        if feels_like is None:
            for src, _ in hour_pool:
                if i < len(src) and src[i].get("feels_like") is not None:
                    feels_like = src[i]["feels_like"]
                    break

        alerts_en = []
        status, alerts = _compute_status(wind_speed, wind_gusts, wave_h,
                                         visibility, visibility_min, crane_gust=crane_gust,
                                         en=alerts_en)
        crane_risk = crane_risk and status != "suspended"
        if crane_risk:
            alerts.append("შესაძლებელია ამწეების შეჩერება — ძლიერი აღმოსავლეთის ქარი "
                          "(მოდელები მას ხშირად ანაკლებენ)")
            alerts_en.append("Crane suspension possible — strong east wind "
                             "(models often underestimate it)")
        # ტალღის ყვითელი ზონა — მხოლოდ მაშინ, როცა გემები ჯერ არ არის შეზღუდული
        vessel_risk = bool(status == "operational"
                           and (wave_h or 0) >= THRESHOLDS["wave_vessel_warn"])
        if vessel_risk:
            alerts.append(VESSEL_RISK_KA)
            alerts_en.append(VESSEL_RISK_EN)

        result.append({
            "time": atmo_best[i]["time"],
            "wind_speed": _r(wind_speed),
            "wind_speed_raw": _r(wind_speed_raw),
            "wind_gusts": _r(wind_gusts),
            "wind_gusts_raw": _r(wind_gusts_raw),
            "crane_gust": _r(crane_gust) if crane_gust is not None else None,
            "crane_risk": crane_risk,
            "vessel_risk": vessel_risk,
            "wind_direction": _r(wind_direction, 0),
            "precipitation": _r(precip),
            "precip_sources": precip_sources,
            "precip_type":    precip_type,
            "precip_total":   precip_total,
            "precip_agreement": precip_agreement,
            "visibility_km": _r(visibility),
            "visibility_min": _r(visibility_min),
            "humidity":       _r(humidity, 0) if humidity else None,
            "dew_point":      _r(dew_point, 1) if dew_point else None,
            "pressure":       _r(pressure, 1) if pressure else None,
            "thunderstorm":   _tstorm,
            "vis_estimated": vis_estimated,
            "wave_height": _r(wave_h),
            "wave_height_raw": _r(wave_h_raw),
            "wave_factor": wave_factor,
            "wave_estimated": wave_estimated,
            "wave_max": _r(wave_max),
            "wave_copernicus": _r(_cop_h * wave_factor) if _cop_h else None,
            "wave_min": _r(wave_min),
            "wave_sources": len(_wave_all),
            "gust_estimated": gust_estimated,
            "wave_period": _r(wave_p),
            "wave_direction": _r(wave_d),
            "swell_height": _r(swell),
            "swell_period": _r(swell_p),
            "swell_direction": _r(swell_d, 0),
            "wind_wave_height": _r(wind_wave),
            "water_temp": _r(water_temp),
            "current_speed": _r(current_speed),
            "air_temp": round(air_temp, 1) if air_temp is not None else None,
            "feels_like": round(feels_like, 1) if feels_like is not None else None,
            "status": status,
            "alerts": alerts,
            "alerts_en": alerts_en,
            "wind_spread": _r(wind_spread, 2),
            "dir_agreement": round(dir_R, 2),
            "dir_fallback": dir_fallback,
            "confidence": _confidence_level(wind_spread, len(wind_values)),
            "source_count": len(wind_values),
            # "degraded" → ქარი სრული აუზიდან ითვლება, არა ელიტურიდან.
            # ოქტომბრის ანალიზში ასეთი საათები ცალკე უნდა გამოიყოს.
            "wind_pool": hour_pool_mode,
        })
    return result


# ველები, რომლებიც ორი წყაროს „ერთნაირობას“ განსაზღვრავს
_DUP_FIELDS = ("wind_speed", "wind_gusts", "wind_direction",
               "precipitation", "visibility_km", "air_temp")


def _dedup_hour(pool, i):
    """აუზი i-ურ საათზე ერთნაირი ჩანაწერების გარეშე.

    ორი ჩანაწერი დუბლიკატია, თუ `_DUP_FIELDS`-ის ყველა ველი ემთხვევა და
    ქარის სიჩქარე ცნობილია. რჩება პირველი (აუზის რიგით — best_match
    ICON-EU-ზე ადრეა), ანუ მისი წონა. სხვა საათებს ეს არ ეხება:
    თუ მოდელები განსხვავდებიან, ორივე ითვლება.
    """
    kept, seen = [], []
    for src, w in pool:
        h = src[i] if i < len(src) else None
        if h and h.get("wind_speed") is not None:
            sig = tuple(h.get(f) for f in _DUP_FIELDS)
            if sig in seen:
                continue
            seen.append(sig)
        kept.append((src, w))
    return kept


CONF_HIGH_MAX   = 1.5   # σ < 1.5 მ/წმ → მაღალი ნდობა
CONF_MEDIUM_MAX = 3.0   # σ 1.5–3.0 → საშუალო; > 3.0 → დაბალი

# მიმართულების თანხმობის ზღვარი (წრიული სტატისტიკის R, 0..1).
# R < 0.70 ≈ მოდელებს შორის ±45°-ზე მეტი გაფანტვა → საშუალო აზრს კარგავს.
DIR_AGREE_MIN = 0.70


def _stddev(values):
    """პოპულაციის სტანდარტული გადახრა (÷n). <2 მნიშვნელობაზე — 0."""
    n = len(values)
    if n < 2:
        return 0.0
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / n
    return var ** 0.5


def _confidence_level(spread, n_sources):
    """ნდობის დონე ქარის სიჩქარის გაფანტვის მიხედვით."""
    if n_sources < 2:
        return "unknown"     # ერთი წყარო — შედარება შეუძლებელია
    if spread < CONF_HIGH_MAX:
        return "high"
    if spread < CONF_MEDIUM_MAX:
        return "medium"
    return "low"


def _vector_avg_direction(pool, i, field, total_w):
    """ქარის მიმართულების ვექტორული საშუალო — კუთხეების სწორი საშუალო."""
    sin_sum = cos_sum = 0.0
    for src, w in pool:
        if i < len(src) and src[i].get(field) is not None:
            rad = math.radians(src[i][field])
            sin_sum += math.sin(rad) * w
            cos_sum += math.cos(rad) * w
    if sin_sum == 0 and cos_sum == 0:
        return 0.0
    return round((math.degrees(math.atan2(sin_sum, cos_sum)) + 360) % 360, 1)


def _direction_agreement(pool, i, field):
    """მიმართულებაზე მოდელების თანხმობა — წრიული სტატისტიკის R.

    R = შედეგიანი ვექტორის სიგრძე / წყაროების რაოდენობა.
      R ≈ 1.0  — ყველა ერთსა და იმავე მიმართულებას აჩვენებს
      R ≈ 0.0  — სრულიად გაფანტულია (საშუალო აზრს კარგავს)

    R < 0.7 დაახლოებით ±45°-ზე მეტ გაფანტვას შეესაბამება.
    ასეთ დროს ვექტორული საშუალო ხელოვნურ, არარსებულ მიმართულებას იძლევა
    (მაგ. N და S → E) — ჯობია ერთი სანდო მოდელი ავიღოთ.
    """
    sin_sum = cos_sum = 0.0
    n = 0
    for src, _w in pool:
        if i < len(src) and src[i].get(field) is not None:
            rad = math.radians(src[i][field])
            sin_sum += math.sin(rad)
            cos_sum += math.cos(rad)
            n += 1
    if n == 0:
        return 1.0, 0
    R = math.sqrt(sin_sum**2 + cos_sum**2) / n
    return R, n


COPERNICUS_FILE = "wave_copernicus.json"
COPERNICUS_MAX_AGE_H = 18       # ამაზე ძველი აღარ ითვლება სანდოდ


def load_copernicus():
    """wave_copernicus.json — ცალკე workflow-ის შედეგი (fetch_wave.py).

    Copernicus BLKSEA 2.5 კმ, არაღრმა წყლის ფიზიკით. ეს ფაილი დღეში 4-ჯერ
    ახლდება ცალკე pipeline-ით; აქ მხოლოდ იკითხება, რომ მძიმე
    დამოკიდებულებები (xarray/netCDF4) საათობრივ გაშვებაში არ მოხვდეს.

    ჩართვისას **დაკვირვების რეჟიმშია** — კონსენსუსზე გავლენას არ ახდენს,
    მხოლოდ wave_max/wave_min დიაპაზონსა და models_now-ს კვებავს.
    ეს იცავს "ოქტომბრამდე პარამეტრები არ იცვლება" წესს.

    აბრუნებს საათობრივ სიას ან None.
    """
    try:
        path = pathlib.Path(COPERNICUS_FILE)
        if not path.exists():
            log.info("Copernicus: ფაილი არ არსებობს — გამოტოვება")
            return None

        data = json.loads(path.read_text(encoding="utf-8"))
        hourly = data.get("hourly") or []
        if not hourly:
            log.info("Copernicus: ცარიელი ფაილი")
            return None

        # ყულევი — საკონტროლო წერტილი (ფოთიდან ~13.8 კმ). ჩნდება იმავე
        # ფაილში, ცალკე ბლოკში. ეს არ არის მეორე პროგნოზი — ეს შემოწმებაა,
        # განასხვავებს თუ არა 2.5 კმ ბადე ორ ტერმინალს.
        kv = (data.get("kulevi") or {}).get("hourly") or []
        if kv:
            by_t = {r.get("time"): r for r in kv}
            for r in hourly:
                k = by_t.get(r.get("time"))
                if k:
                    r["kulevi_wave_height"] = k.get("wave_height")

        # სიახლის შემოწმება — ძველი ტალღის მონაცემი მავნეა
        gen = (data.get("meta") or {}).get("generated_utc")
        if gen:
            try:
                gdt = datetime.fromisoformat(gen)
                if gdt.tzinfo is None:
                    gdt = gdt.replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - gdt).total_seconds() / 3600
                if age > COPERNICUS_MAX_AGE_H:
                    log.warning(f"Copernicus: მონაცემი {age:.1f} სთ ძველია — გამოტოვება")
                    return None
                log.info(f"Copernicus: {len(hourly)} საათი, ასაკი {age:.1f} სთ ✓")
            except Exception:
                log.info(f"Copernicus: {len(hourly)} საათი (ასაკი უცნობია)")
        return hourly
    except Exception as exc:
        log.warning(f"Copernicus: წაკითხვა ჩავარდა ({exc}) — გამოტოვება")
        return None


MTA_LOG_FILE = "mta_log.json"


# MTA-ს "_note" ველები: რომელ ძირითად მაჩვენებელს ერთვის და როგორ დაიწეროს.
# ⚠ 2026-08-29-ზე `wind_speed_note` პირველად გამოჩნდა და ბანერზე შიშველი
# "13-15 · 11-13" გამოვიდა — კონტექსტის გარეშე ის საშტორმო გაფრთხილებას ჰგავდა.
# ველის ზუსტი მნიშვნელობა MTA-სთან დაუზუსტებელია, ამიტომ ტექსტი ნეიტრალურია:
# ძირითადი დიაპაზონი წინ, მინაწერი მის გვერდით, ინტერპრეტაციის გარეშე.
_NOTE_BASE = {
    "wind_speed_note": ("wind_speed", "ქარი", "Wind", "მ/წმ", "m/s"),
}
_PERIOD_LBL = {"day": ("დღე", "Day"), "night": ("ღამე", "Night")}


_UNIT_TAIL = re.compile(r"\s*(?:მ/წმ|m\s*/\s*s(?:ec)?)\.?\s*$", re.I)
_NUM_TAIL = re.compile(r"\d[\d\-–/., ]*(?:\s*\([^)]*\))?\s*$")


def _split_bilingual(txt):
    """MTA-ს ორენოვანი შენიშვნა → (ქართული, ინგლისური).

    ⚠ 2026-10-13: შენიშვნა ერთ სტრიქონად მოდის — ჯერ ქართული, მერე
    ინგლისური, რიცხვები კი ხშირად მხოლოდ ერთ მხარესაა:
      "დღის შუალედში ცვალებადი 5-10 მ/წმ. In the middle of the day variable"
      "საღამის In the evening 8-13"
    ადრე ორივე ენაზე მთლიანი, შერეული ტექსტი ჩანდა. ახლა იყოფა პირველ
    ლათინურ სიტყვაზე; თუ ერთ მხარეს ბოლო რიცხვითი ნაწილი აკლია, მეორიდან
    გადმოდის. ერთეული (მ/წმ, m/sec) იჭრება — საჭიროებისამებრ ფორმატერი
    თავად დაამატებს სწორ ენაზე.
    """
    m = re.search(r"[A-Za-z]{2,}", txt)
    if not m:
        geo = eng = txt
    else:
        geo, eng = txt[:m.start()], txt[m.start():]
    geo = _UNIT_TAIL.sub("", geo.strip(" .,;-")).strip(" .,;-")
    eng = _UNIT_TAIL.sub("", eng.strip(" .,;")).strip(" .,;")
    if not geo:
        geo = eng
    if not eng:
        eng = geo

    def tail(x):
        t = _NUM_TAIL.search(x)
        return t.group(0).strip() if t else ""

    # თავში მდგომი რიცხვი ("8-13 დროგამოშვებით დაქროლვა Occasional gusts 15-20")
    # ორივე ენას ეკუთვნის — ქართული სიტყვების წინ დგას და გაყოფისას იკარგებოდა.
    lead = re.match(r"^\d[\d\-–/.,]*", geo)
    if m and lead and not eng.startswith(lead.group(0)):
        eng = f"{lead.group(0)} {eng}"

    gt, et = tail(geo), tail(eng)
    if et and not gt and et not in geo:
        geo = f"{geo} {et}"
    if gt and not et and gt not in eng:
        eng = f"{eng} {gt}"
    return geo, eng


def _fmt_mta_note(key, val, blk):
    """(ქართული, ინგლისური) წყვილი ერთი შენიშვნისთვის."""
    txt = " ".join(str(val).split())
    if not txt:
        return None, None
    geo, eng = _split_bilingual(txt)
    meta = _NOTE_BASE.get(key)
    if not meta:
        return geo, eng          # თავისთავად გასაგები ტექსტი (მაგ. precip_note)
    base_key, lbl_geo, lbl_eng, unit_geo, unit_eng = meta
    ug = f" {unit_geo}" if geo[-1:].isdigit() else ""
    ue = f" {unit_eng}" if eng[-1:].isdigit() else ""
    base = " ".join(str(blk.get(base_key) or "").split())
    if base:
        # ძირითადი ველიც შეიძლება ორენოვანი იყოს: "8-13 დროგამოშვებით დაქროლვა Occasional gusts 15-20"
        bg, be = _split_bilingual(base)
        return (f"{lbl_geo} {bg}, მინაწერი {geo}{ug}",
                f"{lbl_eng} {be}, note {eng}{ue}")
    return f"{lbl_geo} {geo}{ug}", f"{lbl_eng} {eng}{ue}"


_WET_WORDS = ("წვიმ", "ელჭექ", "თოვ", "სეტყვ")


def _fmt_mta_precip(raw):
    """MTA-ს ნალექის პროგნოზი → (ქართ., ინგლ.) ან None, თუ მშრალია.

    ⚠ 2026-10-15: მოკლე შხაპი არც ერთმა მოდელმა არ აჩვენა, MTA-ს
      პროგნოზში კი „ხანმოკლე წვიმა, ელჭექი“ ეწერა და ზოლზე არ ჩანდა.
    """
    txt = " ".join(str(raw or "").split())
    m = re.search(r"[A-Za-z]{2,}", txt)
    geo, eng = (txt[:m.start()], txt[m.start():]) if m else (txt, "")
    if not any(w in geo for w in _WET_WORDS):
        return None

    def tidy(x):
        x = re.sub(r"\s*([,.])\s*", r"\1 ", x).strip(" .,;")
        return re.sub(r"\s+", " ", x)

    geo, eng = tidy(geo), tidy(eng) or tidy(geo)
    return f"ნალექი: {geo}", f"precipitation: {eng.lower()}"


def _merge_period_notes(per_geo, per_eng):
    """დღე/ღამე ერთნაირია → ერთხელ. განსხვავდება → პერიოდის აღნიშვნით."""
    periods = [p for p in ("day", "night") if p in per_geo]
    if len(periods) == 2 and per_geo["day"] == per_geo["night"]:
        return per_geo["day"], per_eng["day"]
    notes, notes_eng = [], []
    for p in periods:
        g_lbl, e_lbl = _PERIOD_LBL[p]
        notes.append(f"{g_lbl} — " + "; ".join(per_geo[p]))
        notes_eng.append(f"{e_lbl} — " + "; ".join(per_eng[p]))
    return notes, notes_eng


def _forecast_until_from_name(fname):
    """პროგნოზის ვადა ფაილის სახელიდან, როცა `valid` ტექსტიდან ვერ ამოიკითხა.

    ⚠ 2026-10-13: 99 პროგნოზიდან 24-ს `valid` ცარიელი ჰქონდა — მათ შორის
    WF14/8391 (12.10, დაქროლვა 20–25 მ/წმ), რომელიც ამიტომ ზოლზე არ ჩანდა.
    სახელში დაწყება ყოველთვის წერია: "..._WF_14.8391_12.10.26_10.00_სთ..pdf".
    „საღამოს“ პროგნოზი 22:00-დან 12 სთ მოქმედებს, დღის — 10:00-დან 24 სთ.
    """
    m = re.search(r"_(\d{1,2})\.(\d{1,2})\.(\d{2,4})_(\d{1,2})[.:](\d{2})", fname or "")
    if not m:
        return None
    y = int(m.group(3)) + (2000 if len(m.group(3)) == 2 else 0)
    try:
        start = datetime(y, int(m.group(2)), int(m.group(1)), int(m.group(4)), int(m.group(5)),
                         tzinfo=TBILISI_TZ)
    except ValueError:
        return None
    hours = 12 if "საღამოს" in (fname or "") else 24
    return start + timedelta(hours=hours)


def _bi_text(raw):
    """MTA-ს ორენოვანი უჯრა ("უმნიშვნელო\nნალექი\nNo significant\nprecipitation") → (ქართ., ინგლ.)."""
    t = " ".join(str(raw or "").split())
    if not t:
        return None, None
    m = re.search(r"[A-Za-z]{2,}", t)
    geo, eng = (t[:m.start()].strip(" .,;"), t[m.start():].strip(" .,;")) if m else (t, t)
    # PDF-ის ამოკითხვის არტეფაქტი: სიტყვა შუაზე იხლიჩება ("significa nt")
    eng = re.sub(r"\b(significa) (nt)\b", r"\1\2", eng or "", flags=re.I) or None
    return (geo or eng or None), (eng or geo or None)


def _cm_to_m_text(raw):
    """"130-250/80-180" (სმ) → "1.3–2.5 / 0.8–1.8" (მ)."""
    out = []
    for part in str(raw or "").split("/"):
        nums = [int(x) for x in re.findall(r"\d+", part)]
        if nums:
            out.append("–".join(f"{n / 100:g}" for n in (nums[:2] if len(nums) > 1 else nums)))
    return " / ".join(out) or None


def _forecast_periods(poti):
    """MTA-ს პროგნოზის სრული ცხრილი ბანერის ბარათისთვის (2026-12-11)."""
    out = {}
    for period in ("day", "night"):
        blk = poti.get(period) or {}
        if not blk:
            continue
        gst = blk.get("gust")
        precip, precip_en = _bi_text(blk.get("precip"))
        cloud, cloud_en = _bi_text(blk.get("cloud"))
        _d = lambda x: re.sub(r"\s*-\s*", "–", " ".join(str(x or "").split())) or None   # 10-15 → 10–15
        out[period] = {
            "wind":      _d(blk.get("wind_speed")),
            "gust":      [float(gst[0]), float(gst[-1])] if isinstance(gst, (list, tuple)) and gst else None,
            "wave_m":    _cm_to_m_text(blk.get("wave_cm")),
            "sea_state": _d(blk.get("sea_state")),
            "vis_miles": _d(blk.get("vis_miles")),
            "precip": precip, "precip_eng": precip_en,
            "cloud": cloud, "cloud_eng": cloud_en,
        }
    return out


def _forecast_advisory():
    """MTA-ს სინოპტიკოსის შენიშვნა — მოქმედი ფანჯრით.

    არის ერთადერთი რამ, რაც მოდელს პრინციპში ვერ აწარმოებს:
    სინოპტიკოსის თვისებრივი შეფასება ("მოსალოდნელია ელჭექა",
    "ადგილობრივი გაძლიერება" და სხვ.). კონვექციურ მოვლენებზე,
    სადაც ჩვენს სისტემას სტრუქტურული ხარვეზი აქვს, ეს განსაკუთრებით
    ძვირფასიანია.

    ⚠ ეს პროგნოზია, არა გაზომვა. 2026-08-25-ის ღამის პროგნოზმა
    ჭექა-ქუხილი იწინასწარმეტყველა, რომელიც არ მოვიდა. ამიტომ
    პორტალზე ის სტატუსს არ ცვლის — მხოლოდ ინფორმაციულად აისახება.

    აბრუნებს dict-ს ან None-ს.
    """
    try:
        path = pathlib.Path(MTA_LOG_FILE)
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data.get("entries") if isinstance(data, dict) else data
        if not entries:
            return None

        now = datetime.now(TBILISI_TZ)

        # ბოლოდან დაწყებული — პირველი ვალიდური შენიშვნა გვინდა
        for e in reversed(entries):
            if e.get("type") != "forecast":
                continue

            # მოქმედის ფანჯარა valid-იდან: "...26/08/ 2026 წ. 10:00 სთ-მდე"
            valid = e.get("valid") or ""
            ends = re.findall(r"(\d{1,2})/\s*(\d{1,2})/\s*(\d{4}).{0,14}?(\d{1,2})[:.](\d{2})", valid)
            until = None
            if ends:
                d, mo, y, hh, mm = ends[-1]
                try:
                    until = datetime(int(y), int(mo), int(d), int(hh), int(mm), tzinfo=TBILISI_TZ)
                except Exception:
                    until = None
            if until is None:
                until = _forecast_until_from_name(e.get("source_file"))
            if until is None:
                continue
            if until <= now:
                continue   # ვადაგასულია

            poti = e.get("poti") or {}
            per_geo, per_eng = {}, {}
            for period in ("day", "night"):
                blk = poti.get(period) or {}
                g_list, e_list = [], []
                # ⚠ 2026-10-11: MTA-ს დაქროლვის პროგნოზი (მაგ. 22–27 მ/წმ)
                #   ზოლზე არ ჩანდა — მხოლოდ `_note` ველები. მოდელები
                #   ძლიერ ქარს 1.5–2-ჯერ ანაკლებენ, ამიტომ ≥ გემების
                #   ზღვარზე სინოპტიკოსის რიცხვი ეკრანზე უნდა იყოს.
                gst = blk.get("gust")
                if isinstance(gst, (list, tuple)) and gst:
                    try:
                        lo, hi = float(gst[0]), float(gst[-1])
                    except (TypeError, ValueError):
                        lo = hi = 0.0
                    if hi >= THRESHOLDS["wind_vessel"]:
                        ws = " ".join(str(blk.get("wind_speed") or "").split())
                        g_list.append(f"პროგნოზით დაქროლვა {lo:g}–{hi:g} მ/წმ" + (f" (ქარი {ws})" if ws else ""))
                        e_list.append(f"forecast gusts {lo:g}–{hi:g} m/s" + (f" (wind {ws})" if ws else ""))
                pr = _fmt_mta_precip(blk.get("precip"))
                if pr:
                    g_list.append(pr[0])
                    e_list.append(pr[1])
                for k, v in blk.items():
                    if not (k.endswith("_note") and v):
                        continue
                    g, en = _fmt_mta_note(k, v, blk)
                    if g and g not in g_list:
                        g_list.append(g)
                        e_list.append(en)
                if g_list:
                    per_geo[period] = g_list
                    per_eng[period] = e_list
            if not per_geo:
                continue

            notes, notes_eng = _merge_period_notes(per_geo, per_eng)

            # 2026-12-11: ბანერი მოკლდება (დაქროლვა დღე/ღამე + ვადა), სრული
            #   ცხრილი კი დაჭერისას ბარათში ჩანს — `periods`.
            return {
                "notes": notes,
                "notes_eng": notes_eng,
                "bulletin": e.get("bulletin_no"),
                "valid": e.get("valid"),
                "valid_until": until.strftime("%Y-%m-%d %H:%M"),
                "periods": _forecast_periods(poti),
                "source": "MTA",
            }
        return None
    except Exception as exc:
        log.warning(f"MTA advisory წაკითხვა ჩავარდა ({exc})")
        return None


# ─── MTA-ს საშტორმო გაფრთხილება პორტალზე ───
# დაემატა 2026-10-10. იმ დილით 05:40-ზე MTA-მ ნისლზე საშტორმო გამოსცა,
# გემების მანევრირება 05:40–06:30 შეიზღუდა, ჩვენი ყველა მოდელი კი
# 10+ კმ ხილვადობას აჩვენებდა. გაფრთხილება 06:07-ზე უკვე ჟურნალში იყო,
# მაგრამ პორტალზე არსად ჩანდა. ლოკალურ ნისლს მოდელი ვერ იჭერს —
# სინოპტიკოსის გაფრთხილება ერთადერთი სიგნალია.
#
# ⚠ სტატუსს არ ცვლის (იგივე პრინციპი, რაც `_forecast_advisory`-ზე):
#   ეს დეკლარაციაა და არა გაზომვა. ეკრანზე ჩანს, ვერდიქტი — უცვლელი.

# ⚠ 2026-10-11: 12 → 48 სთ. 14/8372 (09:55, ქარი 13 ოქტომბრამდე) 21:55-ზე
#   ზოლიდან გაქრა — 23:00-ზე კი ოპერაციები ქარის გამო შეჩერდა. ახლა
#   ბიულეტენის საკუთარი ვადა (`valid_until`) მთავარია, გაუქმება კი მას
#   ხურავს; ეს რიცხვი მხოლოდ სათადარიგოა, თუ არც ვადა წერია და
#   გაუქმებაც დაიკარგა.
STORM_ADVISORY_MAX_H = 48
STORM_VALID_GRACE_H  = 3     # ვადის შემდეგ ცოტა ხანს კიდევ ჩანს

_PHEN_LBL = {
    "fog":          ("ნისლი", "fog"),
    "mist":         ("ბურუსი", "mist"),
    "thunderstorm": ("ჭექა-ქუხილი", "thunderstorm"),
    "wind":         ("ქარი", "wind"),
    "sea":          ("ღელვა", "sea"),
}


def _mta_entry_dt(e):
    """ჩანაწერის გამოცემის დრო: date/time ("10/10/2026", "05:40")."""
    try:
        d, mo, y = [int(x) for x in (e.get("date") or "").replace(" ", "").split("/")]
        hh, mm = [int(x) for x in (e.get("time") or "").split(":")]
        return datetime(y, mo, d, hh, mm, tzinfo=TBILISI_TZ)
    except Exception:
        return None


def _fmt_vis_range(lo, hi=None):
    hi = lo if hi is None else hi
    if hi < 2.0:
        a, b = int(round(lo * 1000)), int(round(hi * 1000))
        return (f"{a} მ", f"{a} m") if a == b else (f"{a}–{b} მ", f"{a}–{b} m")
    a, b = f"{lo:.1f}".rstrip("0").rstrip("."), f"{hi:.1f}".rstrip("0").rstrip(".")
    return (f"{a} კმ", f"{a} km") if a == b else (f"{a}–{b} კმ", f"{a}–{b} km")


def _storm_advisory(entries, now=None):
    """ბოლო მოქმედი (გაუუქმებელი, ≤12 სთ) საშტორმო ფოთისთვის, ან None."""
    now = now or datetime.now(TBILISI_TZ)
    cancels = [e for e in entries if e.get("type") == "storm_cancel"
               and (e.get("area") or "poti") == "poti"]
    best = None
    for e in entries:
        if e.get("type") != "storm_warning" or (e.get("area") or "poti") != "poti":
            continue
        t = _mta_entry_dt(e)
        if not t or t > now + timedelta(minutes=30):
            continue
        vu = None
        if e.get("valid_until"):
            try:
                vu = datetime.strptime(e["valid_until"], "%Y-%m-%d %H:%M").replace(tzinfo=TBILISI_TZ)
            except ValueError:
                vu = None
        limit = (vu + timedelta(hours=STORM_VALID_GRACE_H)) if vu \
            else (t + timedelta(hours=STORM_ADVISORY_MAX_H))
        if now > limit:
            continue
        no = e.get("bulletin_no")
        cancelled = False
        for c in cancels:
            ct = _mta_entry_dt(c)
            if ct and ct > now:
                continue          # ჯერ არ გამოცემულა (ისტორიის გადათვლისას)
            # cancels_all — ყველა ნახსენები ნომერი (MTA ზოგჯერ სათაურსა და
            # ტექსტში სხვადასხვას წერს, მაგ. 14/9326 და 14/9325)
            if no and (c.get("cancels") == no or no in (c.get("cancels_all") or [])):
                cancelled = True
            # ნომერი ვერ ამოიკითხა — ნებისმიერი გვიანდელი გაუქმება ხურავს
            elif not c.get("cancels") and ct and ct >= t:
                cancelled = True
            if cancelled:
                break
        if cancelled:
            continue
        if best is None or t > best[0]:
            best = (t, e)
    if not best:
        return None

    t, e = best
    phen = [p for p in (e.get("phenomena") or []) if p in _PHEN_LBL]
    head_g = "საშტორმო გაფრთხილება" + (": " + ", ".join(_PHEN_LBL[p][0] for p in phen) if phen else "")
    head_e = "Storm warning" + (": " + ", ".join(_PHEN_LBL[p][1] for p in phen) if phen else "")
    notes, notes_eng = [head_g], [head_e]

    fc = e.get("forecast") or {}
    poti = e.get("poti") or {}
    v = fc.get("vis_km")
    if isinstance(v, (list, tuple)) and v:
        g, en = _fmt_vis_range(float(v[0]), float(v[-1]))
        notes.append(f"ხილვადობა {g}")
        notes_eng.append(f"visibility {en}")
    if poti.get("vis_km") is not None:
        g, en = _fmt_vis_range(float(poti["vis_km"]))
        notes.append(f"ფოთი ფაქტობრივად {g}")
        notes_eng.append(f"Poti actual {en}")
    wr = fc.get("wind_range")
    if isinstance(wr, (list, tuple)) and len(wr) == 2:
        g = f"ქარი {wr[0]:g}–{wr[1]:g} მ/წმ"
        en = f"wind {wr[0]:g}–{wr[1]:g} m/s"
        gr = fc.get("gust_range")
        if isinstance(gr, (list, tuple)) and len(gr) == 2 and gr[0] != gr[1]:
            g += f", დაქროლვა {gr[0]:g}–{gr[1]:g}"
            en += f", gusts {gr[0]:g}–{gr[1]:g}"
        elif fc.get("gust_max"):
            g += f", დაქროლვა {fc['gust_max']:g}"
            en += f", gusts {fc['gust_max']:g}"
        notes.append(g)
        notes_eng.append(en)
    wc = fc.get("wave_cm")
    if isinstance(wc, (list, tuple)) and len(wc) == 2:
        notes.append(f"ტალღა {wc[0]:g}–{wc[1]:g} სმ")
        notes_eng.append(f"waves {wc[0]:g}–{wc[1]:g} cm")
    if len(notes) == 1 and e.get("text_eng"):
        # დეტალები ვერ ამოიკითხა — ნედლი ინგლისური ტექსტი, რომ არაფერი დაიკარგოს
        txt = e["text_eng"][:220]
        notes.append(txt)
        notes_eng.append(txt)

    return {
        "kind": "storm",
        "notes": notes,
        "notes_eng": notes_eng,
        "bulletin": e.get("bulletin_no"),
        "issued": t.strftime("%Y-%m-%d %H:%M"),
        "valid_until": e.get("valid_until"),
        "source": "MTA",
    }


def load_mta_advisory():
    """MTA-ს ბანერი: მოქმედი საშტორმო (თუ არის) + სინოპტიკოსის შენიშვნა."""
    fc = _forecast_advisory()
    storm = None
    try:
        path = pathlib.Path(MTA_LOG_FILE)
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            entries = data.get("entries") if isinstance(data, dict) else data
            storm = _storm_advisory(entries or [])
    except Exception as exc:
        log.warning(f"MTA საშტორმოს წაკითხვა ჩავარდა ({exc})")
    if not storm:
        return fc
    if fc:
        # ბანერზე მხოლოდ საშტორმოს საკუთარი შენიშვნები ჩანს (n_storm_notes),
        # პროგნოზი — დაჭერისას ბარათში (`forecast`). notes გაერთიანებული
        # რჩება: Telegram-ის ჭექა-ქუხილის შემოწმება მათ კითხულობს.
        storm["n_storm_notes"] = len(storm["notes"])
        storm["forecast"] = fc
        storm["notes"] = storm["notes"] + list(fc.get("notes") or [])
        storm["notes_eng"] = storm["notes_eng"] + list(fc.get("notes_eng") or [])
        # ⚠ 2026-12-01: რეგულარული პროგნოზის ვადა (მაგ. 10:00) საშტორმოს ვადად
        #   აღარ იწერება — 14/10039-ის ბანერზე „ძალაშია 10:00-მდე“ ჩანდა, თუმცა
        #   გაფრთხილება ღამემდე მოქმედებდა. საკუთარი ვადა თუ არ აქვს, არც ჩანს.
    return storm


def _refresh_mta_wave(out: dict) -> bool:
    """advisory-only: MTA-ს ტალღის წესი data.json-ის პროგნოზსა და current-ზე."""
    fc = out.get("forecast") or []
    before = [bool(h.get("vessel_risk")) for h in fc]
    _apply_mta_wave_risk(fc, _mta_wave_obs())
    cur = out.get("current") or {}
    for h in fc:
        if str(h.get("time"))[:13] == str(cur.get("time"))[:13] and h.get("mta_wave") and not cur.get("vessel_risk"):
            for k in ("vessel_risk", "mta_wave", "alerts", "alerts_en"):
                cur[k] = h.get(k)
    return before != [bool(h.get("vessel_risk")) for h in fc]


def refresh_mta_advisory_only():
    """მხოლოდ data.json-ის `mta_advisory`-ს განახლება, ქსელის გარეშე.

    workflow-ში MTA-ს ingest-ის შემდეგ ეშვება. ადრე fetch.py MTA-მდე
    მუშაობდა და ახალი ბიულეტენი პორტალზე მხოლოდ მომდევნო საათში ჩნდებოდა —
    10.10-ის ნისლის გაფრთხილება (05:40) შეზღუდვის დასრულებამდე (06:30)
    ვერ გამოჩნდებოდა.
    """
    try:
        with open(OUTPUT_FILE, encoding="utf-8") as f:
            out = json.load(f)
    except Exception as exc:
        log.warning(f"advisory-only: {OUTPUT_FILE} ვერ წაიკითხა ({exc})")
        return
    adv = load_mta_advisory()
    # ⚠ 2026-12-31: ახალი ფაქტობრივი ბიულეტენის ტალღა პორტალზე მაშინვე ჩანდეს
    #   (ტელეგრამი მომდევნო საათობრივ გაშვებაზე აიღებს)
    changed = _refresh_mta_wave(out)
    if out.get("mta_advisory") == adv and not changed:
        log.info("advisory-only: MTA ბანერი უცვლელია")
        return
    out["mta_advisory"] = adv
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    log.info(f"advisory-only: MTA ბანერი განახლდა ({(adv or {}).get('kind', 'none')})")


def _align_to(reference, source):
    """source-ს reference-ის დროის ღერძზე ასწორებს — დროის შტამპით, არა ინდექსით.

    კრიტიკული: Open-Meteo-ს საათობრივი მასივები იწყება დღეს 00:00-ზე
    (timezone=Asia/Tbilisi), yr.no და OWM კი — მიმდინარე საათიდან. ინდექსით
    გასწორება (src[i]) იმას ნიშნავდა, რომ yr.no-ს მონაცემი გაშვების საათის
    ტოლი სიდიდით ინაცვლებდა წინ. 14:07-ის გაშვებაზე ეს 14 საათია.

    დაუფარავი საათები ივსება ცარიელი dict-ით — არსებული `is not None`
    შემოწმებები მათ ავტომატურად ტოვებს გამოთვლის მიღმა.
    """
    if not reference or not source:
        return source
    by_hour = {}
    for e in source:
        t = (e.get("time") or "")[:13]     # "YYYY-MM-DDTHH"
        if t and t not in by_hour:
            by_hour[t] = e
    return [by_hour.get((r.get("time") or "")[:13], {}) for r in reference]


def _wavg(pool, i, field, total_w=None):
    """შეწონილი საშუალო. ნორმალიზაცია ხდება მხოლოდ იმ წყაროების წონებზე,
    რომლებმაც ამ საათზე მართლა მოგვცეს მნიშვნელობა — წინააღმდეგ შემთხვევაში
    დაკარგული წყარო შედეგს ხელოვნურად ამცირებდა."""
    if not pool: return 0.0
    vals = [
        (src[i].get(field), w)
        for src, w in pool
        if i < len(src) and src[i] and src[i].get(field) is not None
    ]
    if not vals: return 0.0
    w_sum = sum(w for _, w in vals)
    if w_sum == 0: return 0.0
    return sum(v * w for v, w in vals) / w_sum


def _estimate_wave_from_wind(v, direction=None):
    """ტალღის სიმაღლის უხეში შეფასება ქარიდან — მხოლოდ fallback-ია,
    როცა ორივე საზღვაო წყარო (Marine + Stormglass) მიუწვდომელია.

    ბაზისური ფორმულა 0.0248·v² სრულად განვითარებული ზღვისთვისაა
    (fully developed sea) — ანუ ღია წყალზე, დიდი გადარბენით (fetch).
    ფოთისთვის ეს მხოლოდ დასავლეთის სექტორზე მართლდება.

    FETCH კორექცია: ხმელეთიდან (offshore) მონაბერ ქარს ფოთის სანაპიროსთან
    გადარბენის მანძილი პრაქტიკულად არ აქვს — 15 მ/წმ აღმოსავლეთის ქარი
    ნაპირთან თითქმის ტალღას არ ქმნის, იმავე ძალის დასავლეთის ქარისგან
    განსხვავებით. ამიტომ კოეფიციენტი მიმართულების მიხედვით მცირდება.
    """
    base = 0.0248 * v**2
    if direction is None:
        return round(base, 2)

    d = ((direction % 360) + 360) % 360
    # ფოთი: ზღვა დასავლეთით. გადარბენი (fetch) მიმართულებაზეა დამოკიდებული.
    if 247 <= d <= 337:                      # W ± 45° — ღია ზღვა, მაქს. გადარბენი
        factor = 1.00
    elif 202 <= d < 247 or 337 < d <= 360 or 0 <= d <= 22:
        factor = 0.75                        # SSW..W და W..NNE — ნაწილობრივი
    elif 22 < d <= 67 or 157 <= d < 202:     # NE / S — მცირე გადარბენი
        factor = 0.40
    else:                                    # 67°–157° (E / SE) — სუფთა offshore
        factor = 0.20
    return round(base * factor, 2)


# სიმძიმის რიგი — შედარებისთვის. ყოველთვის ყველაზე მკაცრი პირობა იმარჯვებს.
STATUS_RANK = {"operational": 0, "barge": 1, "vessel": 2, "suspended": 3}


WAVE_HOLD_KA = "ზღვა ჯერ არ დაწყნარებულა — ტალღის შეზღუდვა {exit} მ-მდე რჩება (ახლა {wave:.2f} მ)"
WAVE_HOLD_EN = "Sea not yet calm — wave restriction holds until {exit} m (now {wave:.2f} m)"


def _dir_diff(a: float, b: float) -> float:
    """ორ მიმართულებას შორის უმოკლესი კუთხე, 0–180°."""
    x = abs((a - b) % 360)
    return min(x, 360 - x)


FRONT_KA = "შესაძლებელია ამწეების შეჩერება — ფრონტის გავლა (ქარი {a:.0f}° → {b:.0f}°)"
FRONT_EN = "Crane suspension possible — front passage (wind {a:.0f}° → {b:.0f}°)"


MTA_WAVE_MAX_AGE_H = 12   # MTA ფაქტობრივი დღეში ორჯერ მოდის (04:00 / 16:00)
MTA_WAVE_KA = "შესაძლებელია გემების მანევრირების შეზღუდვა — MTA-ს გაზომვით ტალღა {lo:g}–{hi:g} სმ ({t})"
MTA_WAVE_EN = "Vessel manoeuvring may be restricted — MTA measured waves {lo:g}–{hi:g} cm ({t})"


def _mta_wave_obs():
    """MTA-ს ბოლო ფაქტობრივი ბიულეტენის ტალღა ფოთში: {time, lo, hi, mid} ან None."""
    try:
        path = pathlib.Path(MTA_LOG_FILE)
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data.get("entries") if isinstance(data, dict) else data
        best = None
        for e in entries or []:
            if e.get("type") != "actual" or not e.get("portal_time"):
                continue
            wc = (e.get("poti") or {}).get("wave_cm")
            if not (isinstance(wc, (list, tuple)) and len(wc) == 2
                    and all(isinstance(x, (int, float)) for x in wc)):
                continue
            if best is None or e["portal_time"] > best["time"]:
                best = {"time": str(e["portal_time"])[:16], "lo": float(wc[0]), "hi": float(wc[1]),
                        "mid": round((wc[0] + wc[1]) / 200.0, 2)}
        return best
    except Exception as exc:
        log.warning(f"MTA-ს ტალღის წაკითხვა ჩავარდა ({exc})")
        return None


def _apply_mta_wave_risk(hours: list, obs) -> list:
    """MTA-ს ფაქტობრივი ტალღა ≥ mta_wave_warn → ყვითელი გაფრთხილება (vessel_risk).

    მოქმედებს გაზომვიდან MTA_WAVE_MAX_AGE_H საათის განმავლობაში, მხოლოდ
    სტანდარტულ რეჟიმში. სტატუსს არ ცვლის; განმეორებით გამოძახება უსაფრთხოა.
    """
    if not obs or obs.get("mid", 0) < THRESHOLDS["mta_wave_warn"]:
        return hours
    t0 = datetime.fromisoformat(obs["time"])
    t1 = t0 + timedelta(hours=MTA_WAVE_MAX_AGE_H)
    info = {"lo": obs["lo"], "hi": obs["hi"], "time": obs["time"][11:16]}
    for h in hours:
        try:
            ht = datetime.fromisoformat(str(h.get("time"))[:16])
        except ValueError:
            continue
        if not (t0 <= ht <= t1) or h.get("status") != "operational" or h.get("vessel_risk"):
            continue
        h["vessel_risk"] = True
        h["mta_wave"] = info
        h.setdefault("alerts", []).append(MTA_WAVE_KA.format(lo=obs["lo"], hi=obs["hi"], t=info["time"]))
        h.setdefault("alerts_en", []).append(MTA_WAVE_EN.format(lo=obs["lo"], hi=obs["hi"], t=info["time"]))
    return hours


def _apply_front_risk(hours: list) -> list:
    """ფრონტის გაფრთხილება საათობრივ სიაზე (დროის მიხედვით დალაგებულზე).

    საათი i: ±FRONT_WINDOW_H ფანჯარაში ქარის მიმართულება FRONT_DIR_CHANGE-ზე
    მეტად შემობრუნდა და ამ საათის დაქროლვა ≥ FRONT_GUST_MIN. 🔴-ის დროს არ
    ირთვება. ირთვება crane_risk-იც, ამიტომ პორტალი, ტელეგრამი და ანგარიშები
    მას ამწის გაფრთხილებად აჩვენებენ; front_risk მიზეზს ინახავს.
    """
    dirs = [h.get("wind_direction") for h in hours]
    for i, h in enumerate(hours):
        h.setdefault("front_risk", False)
        if h.get("status") == "suspended" or (h.get("wind_gusts") or 0) < FRONT_GUST_MIN:
            continue
        win = [(j, dirs[j]) for j in range(max(0, i - FRONT_WINDOW_H),
                                           min(len(hours), i + FRONT_WINDOW_H + 1))
               if dirs[j] is not None]
        best = None
        for x in range(len(win)):
            for y in range(x + 1, len(win)):
                dd = _dir_diff(win[x][1], win[y][1])
                if best is None or dd > best[0]:
                    best = (dd, win[x][1], win[y][1])
        if not best or best[0] < FRONT_DIR_CHANGE:
            continue
        h["front_risk"] = True
        if not h.get("crane_risk"):
            h["crane_risk"] = True
            h.setdefault("alerts", []).append(FRONT_KA.format(a=best[1], b=best[2]))
            h.setdefault("alerts_en", []).append(FRONT_EN.format(a=best[1], b=best[2]))
    return hours


def _apply_wave_hysteresis(hours: list, seed: bool = False) -> list:
    """ტალღის ჰისტერეზისი საათობრივ სიაზე (დროის მიხედვით დალაგებულზე).

    შეზღუდვა ირთვება `wave_height`-ზე (2.1), მოიხსნება მხოლოდ მაშინ, როცა
    ტალღა `wave_vessel_exit`-ზე (1.7) დაბლა ჩამოვა. შუალედში (1.7–2.1)
    სტატუსი იმაზეა დამოკიდებული, საიდან მოვიდა ტალღა: ზრდისას — ყვითელი
    გაფრთხილება, კლებისას 🟠-ის შემდეგ — ისევ 🟠.

    `wave_restricted` ყველა საათს ეწერება: შემდეგი გაშვება მას იყენებს
    შუაღამისას, როცა სია 00:00-დან თავიდან იწყება (seed, _wave_hold_seed).
    ქარსა და ამწეებს არ ეხება.
    """
    enter, leave = THRESHOLDS["wave_height"], THRESHOLDS["wave_vessel_exit"]
    held = bool(seed)
    for h in hours:
        w = h.get("wave_height") or 0
        restricted = w >= enter or (held and w >= leave)
        h["wave_restricted"] = restricted
        if restricted and w < enter and h.get("status") == "operational":
            h["status"] = "vessel"
            h["vessel_risk"] = False
            h["alerts"] = [a for a in (h.get("alerts") or []) if a != VESSEL_RISK_KA]
            h["alerts"].append(WAVE_HOLD_KA.format(exit=leave, wave=w))
            h["alerts_en"] = [a for a in (h.get("alerts_en") or []) if a != VESSEL_RISK_EN]
            h["alerts_en"].append(WAVE_HOLD_EN.format(exit=leave, wave=w))
        held = restricted
    return hours


def _wave_hold_seed(hours: list) -> bool:
    """წინა გაშვების data.json: იყო თუ არა ტალღის შეზღუდვა სიის პირველი
    საათის წინა საათში. სია ყოველდღე 00:00-დან იწყება, ამიტომ ამის გარეშე
    ღამის 🟠 შუაღამისას „დაიკარგებოდა“. შეცდომისას — False."""
    if not hours:
        return False
    try:
        t0 = datetime.fromisoformat(str(hours[0]["time"])[:16])
        prev_t = (t0 - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        with open(OUTPUT_FILE, encoding="utf-8") as f:
            prev = json.load(f)
        for h in prev.get("forecast") or []:
            if str(h.get("time", ""))[:16] == prev_t:
                return bool(h.get("wave_restricted"))
    except Exception as e:
        log.warning(f"ჰისტერეზისის seed ✗ — {e}")
    return False


def _compute_status(wind, gusts, wave, vis, vis_min=None, crane_gust=None, en=None):
    """საოპერაციო სტატუსი — იდენტური index.html-ის computeStatus()-ისა.

    კრიტიკული: ორივე მხარემ ერთი და იგივე ვერდიქტი უნდა გამოიტანოს.
    აქამდე backend სამსაფეხურიან კიბეს იყენებდა, frontend — ოთხს, რის გამოც
    ერთსა და იმავე საათზე ორი სხვადასხვა პასუხი ჩნდებოდა.

    ქარისთვის აღებულია max(სიჩქარე, დაქროლვა) — დაქროლვა თითქმის ყოველთვის
    მაღალია და სწორედ ის განსაზღვრავს ოპერაციულ რისკს.
    """
    # ⚠ 2026-12-24: `en` — თუ სია გადმოეცა, იმავე გაფრთხილებები ინგლისურად
    #   იწერება (ინგლისურ ვერსიაში ქართული ტექსტი ჩანდა). ქართული `alerts`
    #   უცვლელია; ორივე სია ერთი და იმავე რიგითაა.
    alerts = []
    _en = en if en is not None else []
    max_wind = max(wind or 0, gusts or 0)
    st = "operational"

    def esc(new):
        nonlocal st
        if STATUS_RANK[new] > STATUS_RANK[st]:
            st = new

    # ⚠ სამივე ზღვარი max_wind-ზე ირთვება, ამიტომ ტექსტშიც max_wind იწერება.
    # ადრე ბორნის სტრიქონი `wind`-ს ბეჭდავდა: გაფრთხილება ქროლვამ ჩართო,
    # ეკრანზე კი მდგრადი ქარი ჩნდებოდა (მაგ. „1.6 მ/წმ (ბორნის ლიმიტი: 10.0)“).
    # დამრგვალებაც აქ ხდება — მნიშვნელობები შეწონილი საშუალოებია და
    # ნედლად სრული მცურავი წერტილით გამოდიოდა.
    # ამწის ზღვარი 25 მ-ზეა — 10-მეტრიანი დაქროლვა ამწის სიმაღლეზე გადაითვლება
    # ამწეს საკუთარი დაქროლვა აქვს (აღმოსავლეთის ძლიერზე ×1.4, იხ. _crane_gust)
    crane_10 = max(max_wind, crane_gust or 0)
    crane_wind = crane_10 * THRESHOLDS["crane_height_factor"]
    if crane_wind >= THRESHOLDS["wind_suspended"]:
        _en.append(f"Gust {crane_10:.1f} m/s (≈{crane_wind:.1f} at crane height; "
                   f"limit {THRESHOLDS['wind_suspended']})")
        alerts.append(f"ქარის აფეთქება: {crane_10:.1f} მ/წმ (ამწის სიმაღლეზე ≈{crane_wind:.1f}; "
                      f"ლიმიტი: {THRESHOLDS['wind_suspended']})")
        esc("suspended")
    elif max_wind >= THRESHOLDS["wind_vessel"]:
        alerts.append(f"ქარის აფეთქება: {max_wind:.1f} მ/წმ (გემების ლიმიტი: {THRESHOLDS['wind_vessel']})")
        _en.append(f"Gust {max_wind:.1f} m/s (vessel limit {THRESHOLDS['wind_vessel']})")
        esc("vessel")

    if (wave or 0) >= THRESHOLDS["wave_height"]:
        alerts.append(f"ტალღის სიმაღლე: {wave:.2f} მ (გემების ლიმიტი: {THRESHOLDS['wave_height']})")
        _en.append(f"Wave height {wave:.2f} m (vessel limit {THRESHOLDS['wave_height']})")
        esc("vessel")

    # ⚠ 2026-09-14: ნისლი ᲣᲐᲠᲔᲡ ᲬᲧᲐᲠᲝᲖᲔ მოწმდება და არა შეწონილ საშუალოზე.
    #
    # ხილვადობა ᲛᲘᲜᲘᲛᲣᲛᲘᲡ ᲢᲘᲞᲘᲡ სიდიდეა: ნისლი ან არის, ან არა.
    # თუ ერთი წყარო 0.14 კმ-ს ხედავს და ექვსი 15-ს, საშუალო 11 კმ-ს
    # იძლევა — სიგნალი ორი რიგით განზავდება.
    #
    # რეალური შემთხვევა (09-14 05:38): პორტალი 11.07 კმ, worst source
    # 0.14 კმ, სტატუსი operational. ვიზუალურად დადასტურდა, რომ 0.14
    # ᲡᲬᲝᲠᲘ ᲘᲧᲝ — 300 მ-ზე მხოლოდ ამწის შუქები ჩანდა, კონსტრუქცია არა.
    # ზღვარი (1.0 კმ) შვიდჯერ იყო გადალახული, სტატუსი არ შეცვლილა.
    #
    # იგივე veto-პრინციპი, რაც ქროლვაზე — `max(_gusts_real)`.
    # ᲔᲙᲠᲐᲜᲖᲔ ᲘᲡᲔᲕ ᲙᲝᲜᲡᲔᲜᲡᲣᲡᲘ ᲘᲬᲔᲠᲔᲑᲐ; მხოლოდ ვერდიქტი იცვლება.
    # vis_min `_vis_pool`-იდან მოდის, ანუ სინთეზური მნიშვნელობა იქ არ
    # ხვდება, სანამ ერთი რეალური წყაროც არსებობს.
    _vc = [x for x in (vis, vis_min) if x is not None]
    _vis_check = min(_vc) if _vc else None
    if _vis_check is not None and _vis_check <= THRESHOLDS["vis_vessel"]:
        _m = int(round(_vis_check * 1000))
        _worse = vis is not None and _vis_check < vis
        _src = f" უარეს წყაროზე (კონსენსუსი {vis:.1f} კმ)" if _worse else ""
        _src_en = f" at worst source (consensus {vis:.1f} km)" if _worse else ""
        if _vis_check <= THRESHOLDS["vis_cranes"]:
            alerts.append(f"ხილვადობა: {_m} მ{_src} — ამწე ჩერდება")
            _en.append(f"Visibility {_m} m{_src_en} — cranes stop")
            esc("suspended")
        else:
            alerts.append(f"ხილვადობა: {_m} მ{_src} — გემების მანევრირება შეზღუდულია")
            _en.append(f"Visibility {_m} m{_src_en} — vessel manoeuvring restricted")
            esc("vessel")

    return st, alerts


# ═══════════════════════════════════════════════════════════════
#  5.  Telegram შეტყობინება
# ═══════════════════════════════════════════════════════════════

# ⚠ 2026-10-27: ტელეგრამი ტექსტის ფერს არ უჭერს მხარს, ამიტომ სტატუსი
#   ფერადი წრით გამოირჩევა: მწვანე / ნარინჯისფერი / წითელი (პორტალის ფერები).
#   ადრე ✅ / 🟠 / 🚨 იყო და შეჩერება სხვა სტრიქონებში დაკარგული ჩანდა.
VESSEL_RISK_KA = "შესაძლებელია გემების მანევრირების შეზღუდვა"
VESSEL_RISK_EN = "Vessel manoeuvring may be restricted"
VESSEL_RISK_EMOJI = "🟡"   # საათობრივ ჩამონათვალში 🟢-ის ნაცვლად
# ⚠ 2026-12-22: ამწეების ადრეული გაფრთხილება (crane_risk, ×1.6) აქამდე
#   მხოლოდ პორტალზე ჩანდა. 22.12 05:30-ზე ამწეები გაჩერდა, სტატუსი 🟢
#   დარჩა და ჯგუფს არაფერი მისვლია, თუმცა გაფრთხილება 05:00-დან ჩართული იყო.
CRANE_RISK_KA = "შესაძლებელია ამწეების შეჩერება"
CRANE_RISK_EN = "Crane suspension possible"


def _front_sfx(c: dict, en: bool) -> str:
    """ამწის გაფრთხილების მიზეზი, თუ ის ფრონტმა ჩართო."""
    if not c.get("front_risk"):
        return ""
    return " — front passage" if en else " — ფრონტის გავლა"


def _hour_emoji(h) -> str:
    """სტატუსის წრე; სტანდარტულ რეჟიმში გაფრთხილებისას (ტალღა ან ამწე) — 🟡."""
    if h.get("status") == "operational" and (h.get("vessel_risk") or h.get("crane_risk")):
        return VESSEL_RISK_EMOJI
    return STATUS_EMOJI.get(h.get("status"), "ℹ️")


STATUS_EMOJI = {"operational": "🟢", "barge": "🟡", "vessel": "🟠", "suspended": "🔴",
                # უკუთავსებადობა: ძველი cache-ის ჩანაწერები
                "warning": "⚠️"}
STATUS_EN    = {"operational": "Standard operations",
                "barge":       "Barge manoeuvring restricted",
                "vessel":      "Vessel manoeuvring restricted",
                "suspended":   "Operations suspended",
                "warning":     "Caution — yellow zone"}
STATUS_KA    = {"operational": "სტანდარტული რეჟიმი",
                "barge":       "ბორნის მანევრირება შეზღუდულია",
                "vessel":      "გემების მანევრირება შეზღუდულია",
                "suspended":   "საოპერაციო შეჩერება",
                "warning":     "სიფრთხილე — ყვითელი ზონა"}

# რომელ გადასვლებზე ვაგზავნოთ
# ოთხსაფეხურიან კიბეზე ყველა გადასვლა მნიშვნელოვანია — როგორც გამკაცრება,
# ისე შემსუბუქება. ცალკეული წყვილების ჩამოთვლის ნაცვლად: ნებისმიერი
# ცვლილება, სადაც ორივე მდგომარეობა ცნობილია.
# ⚠ 2026-12-14: „operational_risk“ — სტანდარტული რეჟიმი ტალღის ყვითელი
#   ზონით (vessel_risk). სტატუსი არ არის, მაგრამ ცალკე მდგომარეობად
#   ინახება ქეშში: 14.12 12:07-ზე „🟠 → 🟢 სტანდარტული რეჟიმი“ წავიდა
#   გაფრთხილების გარეშე, 12:20-ზე კი Port Control-მა პორტი დაკეტა.
#   ახლა ყვითელ ზონაში შესვლაც და გასვლაც შეტყობინებას აგზავნის.
RISK_STATE = "operational_risk"
_STATES = ("operational", RISK_STATE, "vessel", "suspended")
NOTIFY_TRANSITIONS = {(a, b) for a in _STATES for b in _STATES if a != b} | {
    # ძველი cache-იდან გადმოსვლა („warning“, „barge“ — მოხსნილი საფეხურები).
    # barge → operational განზრახ არ არის: ეს ცვლილება მხოლოდ საფეხურის
    # მოხსნის შედეგია და ყალბ „სტატუსი შეიცვალა“ შეტყობინებას გამოიწვევდა.
    ("warning", "operational"), ("warning", "vessel"), ("warning", "suspended"),
    ("warning", RISK_STATE),
    ("barge", "vessel"), ("barge", "suspended"), ("barge", RISK_STATE),
}


def _notify_state(c: dict) -> str:
    """შეტყობინების მდგომარეობა: სტატუსი + ტალღის ყვითელი ზონა."""
    st = c.get("status", "operational")
    return RISK_STATE if st == "operational" and c.get("vessel_risk") else st


# ამწის გაფრთხილება ქეშში სტატუსს ემატება: „operational+crane“, „vessel+crane“
CRANE_TAG = "+crane"


def _crane_alert(output: dict, was_on: bool) -> bool:
    """ამწის გაფრთხილება ჩართულია თუ არა შეტყობინებისთვის.

    ირთვება, როცა მიმდინარე ან მომდევნო საათს crane_risk აქვს. მომდევნო საათი
    2026-12-30-დან ითვლება (როგორც SOS-ში): ფრონტი 30.12-ს 08:00-ის საათზე იყო,
    მიმდინარე საათით გაფრთხილება 08:07-ზე წავიდოდა — გაჩერების შემდეგ.
    ჩართული მოიხსნება მხოლოდ მაშინ, როცა მომდევნო 3 საათშიც არც crane_risk
    და არც შეჩერებაა: 22.12-ს crane_risk 05–06, 10–12 სთ-ზე იყო, შუაში კი
    ქრებოდა — ამის გარეშე ჯგუფს ყოველ ცვლილებაზე ახალი შეტყობინება მიდიოდა.
    შეჩერებისას (🔴) გაფრთხილება ზედმეტია — სტატუსი ისედაც ამას ამბობს.
    """
    c = output.get("current") or {}
    if c.get("status") == "suspended":
        return False
    nxt = _next_hours(output, DIGEST_INTERVAL_HOURS)
    if c.get("crane_risk") or (nxt[:1] and nxt[0].get("crane_risk")):
        return True
    if not was_on:
        return False
    return any(h.get("crane_risk") or h.get("status") == "suspended" for h in nxt)


def _next_hours(output: dict, n: int) -> list:
    """პროგნოზის მომდევნო n საათი მიმდინარე საათის შემდეგ."""
    fc = output.get("forecast") or []
    idx = _current_hour_index(fc) if fc else 0
    return fc[idx + 1: idx + 1 + n]


def _front_now(output: dict) -> bool:
    """ამწის გაფრთხილება ფრონტმა ჩართო — მიმდინარე ან მომდევნო საათში."""
    c = output.get("current") or {}
    nxt = _next_hours(output, 1)
    return bool(c.get("front_risk") or (not c.get("crane_risk") and nxt and nxt[0].get("front_risk")))


def send_failure_alert(message: str):
    """Pipeline-ის ჩავარდნისას ეგზავნება — სტატუსის cache-ზე არ არის დამოკიდებული,
    ყოველთვის იგზავნება, რომ მომხმარებელს არ დარჩეს შეუმჩნეველი 'ჩუმი' ჩავარდნა."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        log.warning("Telegram ალერტი გამოტოვებულია (TOKEN/CHAT_ID არ არის) — " + message)
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"},
            timeout=10,
        )
        if not r.ok:
            log.warning(f"Failure-alert Telegram ✗ — {r.status_code}: {r.text[:100]}")
    except Exception as e:
        log.warning(f"Failure-alert Telegram ✗ — {e}")


def send_telegram(output: dict):
    """სტატუსის ცვლილებისას Telegram შეტყობინება."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        log.info("Telegram გამოტოვებულია (TOKEN/CHAT_ID არ არის)")
        return

    # მიმდინარე საათის სტატუსი, არა 48სთ პროგნოზისა
    # (overall_status="warning" ითვლება, თუ პროგნოზში 1 warning-საათი მაინცაა —
    # ცვლისთვის უფრო რელევანტურია რა ხდება ახლა)
    new_status = output["current"].get("status", "operational")
    old_status = _load_status_cache()
    # ქეში: საბაზისო მდგომარეობა (+ „+crane“, თუ ამწის გაფრთხილება ჩართულია)
    old_base, _, old_tag = old_status.partition("+")
    old_crane = (old_tag == CRANE_TAG[1:])
    new_base  = _notify_state(output["current"])
    new_crane = _crane_alert(output, old_crane)
    new_state = new_base + (CRANE_TAG if new_crane else "")

    if old_status == new_state:
        log.info(f"Telegram: სტატუსი უცვლელია ({new_state}) — შეტყობინება არ გაიგზავნა")
        _save_status_cache(new_state)
        return

    base_changed = old_base != new_base
    if (old_crane == new_crane
            and (not base_changed or (old_base, new_base) not in NOTIFY_TRANSITIONS)):
        _save_status_cache(new_state)
        return

    c   = output["current"]
    now = output["meta"]["last_update"]
    em  = STATUS_EMOJI[new_status]
    head_em = (VESSEL_RISK_EMOJI
               if new_base == RISK_STATE or (new_crane and new_status == "operational") else em)

    # ⚠ 2026-09-19: ძველი სტატუსი და ისარი მოხსნილია; Copernicus-ის
    #   სტრიქონი და „შეჩერება 48h“ — ასევე. ჭექა-ქუხილი რჩება.
    def _body(lang):
        en = (lang == "en")
        est = ""
        if c.get("wave_estimated"):
            est = (" <i>(estimated — marine source unavailable)</i>" if en
                   else " <i>(შეფასება — საზღვაო წყარო მიუწვდომელია)</i>")
        if base_changed:
            head = "Poti Port — status change" if en else "ფოთის პორტი — სტატუსის ცვლილება"
        else:   # შეიცვალა მხოლოდ ამწის გაფრთხილება
            head = "Poti Port — warning" if en else "ფოთის პორტი — გაფრთხილება"
        st   = (STATUS_EN if en else STATUS_KA)[new_status]
        w_lbl, g_lbl, d_lbl, u = (("Wind", "gust", "dir", "m/s") if en
                                  else ("ქარი", "დაქროლვა", "მიმართ", "მ/წმ"))
        wv_lbl, p_lbl, m, sec = (("Wave", "period", "m", "s") if en
                                 else ("ტალღა", "პერიოდი", "მ", "წმ"))
        note = ""
        if new_crane:
            note += (f"⚠️ <b>{CRANE_RISK_EN if en else CRANE_RISK_KA}</b>"
                     f"{_front_sfx({'front_risk': _front_now(output)}, en)}\n")
        if new_base == RISK_STATE:
            note += f"⚠️ <b>{VESSEL_RISK_EN if en else VESSEL_RISK_KA}</b>\n"
        elif old_base == RISK_STATE and new_base == "operational":
            note += ("✅ Vessel manoeuvring warning lifted\n" if en
                     else "✅ გემების მანევრირების გაფრთხილება მოხსნილია\n")
        if old_crane and not new_crane and new_status != "suspended":
            note += ("✅ Crane warning lifted\n" if en
                     else "✅ ამწეების გაფრთხილება მოხსნილია\n")
        return (
            f"{head_em} <b>{head}</b>\n"
            f"{em} <b>{st}</b>\n"
            + note
            + f"─────────────────\n"
            f"🕐 {now}\n"
            f"💨 {w_lbl}: <b>{c['wind_speed']} {u}</b> | {g_lbl}: <b>{c['wind_gusts']} {u}</b> | "
            f"{d_lbl}: <b>{_compass_full(c['wind_direction'], lang)}</b>\n"
            f"🌊 {wv_lbl}: <b>{c['wave_height']} {m}</b>{_wave_range_str(c, lang)}{est}"
            f" | {p_lbl}: {c['wave_period']} {sec}\n"
            + _vis_line(c, lang)
            + _tstorm_str(c, output, lang)
        )

    text = _with_english(_body("ka"), _body("en"))

    # ⚠ `alerts` მოხსნილია 2026-09-19: ისინი იმავე რიცხვებს იმეორებდნენ,
    #   რაც ზემოთ უკვე წერია („ქარის სიჩქარე 10.3“ = „დაქროლვა 10.3“),
    #   ხოლო სტატუსის სათაური მიზეზს ისედაც ასახელებს.

    # ⚠ ქეში ᲛᲮᲝᲚᲝᲓ ᲓᲐᲓᲐᲡᲢᲣᲠᲔᲑᲣᲚᲘ ᲒᲐᲒᲖᲐᲕᲜᲘᲡ ᲨᲔᲛᲓᲔᲒ. ადრე
    #   უპირობოდ ინახებოდა და HTTP შეცდომის შემდეგ სისტემა იმავე
    #   სტატუსზე მეორედ აღარ ცდიდა — გაფრთხილება იკარგებოდა.
    #   ჩავარდნისას ქეში უცვლელი რჩება და შემდეგი გაშვება ისევ სცდის.
    if _send_telegram_text(text, f"სტატუსი {old_status}→{new_state}"):
        _save_status_cache(new_state)
    else:
        log.warning("სტატუსის ქეში არ განახლდა — შემდეგ გაშვებაზე ხელახლა")


DIGEST_HOURS          = {2, 5, 11, 14, 17, 23}   # 08:00/20:00 ცვლის რეპორტს ეთმობა
DIGEST_INTERVAL_HOURS  = 3                        # მომდევნო პროგნოზის ფანჯარა


# ნალექის “შესაძლებელია” პრეფიქსის ზღვარი.
# → ზუსტად უნდა ემთხვეოდებოდეს index.html-ის `rAgr < 50` შემოწმებას.
# ხილვადობა შეტყობინებაში მხოლოდ ამ ზღვრის ქვემოთ ჩნდება.
# 1 კმ — ნისლის საყურადღებო ზონის დასაწყისი.
VIS_NOTE_KM = 1.0

PRECIP_HEDGE_PCT = 50
# ⚠ 2026-09-18: „შესაძლებელია“ ახლა ᲬᲧᲐᲠᲝᲗᲐ ᲬᲘᲚᲖᲔᲪ ირთვება.
#   მოთხოვნა: ნებისმიერი პროგნოზი, რომელსაც 4/5-ზე ნაკლები წყარო
#   უჭერს მხარს, ჰეჯირებული უნდა იყოს. წილად ვინახავთ და არა
#   აბსოლუტურ რიცხვად, რადგან ხელმისაწვდომი წყაროების რაოდენობა
#   იცვლება (5–7) — 4/5 და 6/7 ერთსა და იმავე სანდოობას ნიშნავს.
PRECIP_HEDGE_RATIO = 0.8


def _tstorm_str(c: dict, output: dict = None, lang: str = "ka") -> str:
    """ჭექა-ქუხილის გაფრთხილება — ორი დამოუკიდებელი წყაროდან.

    ოპერაციული კონტექსტი: ამწე ეზოს ყველაზე მაღალი ლითონის კონსტრუქციაა.
    გადაწყვეტილება ცვლის მიმღებისაა — პორტალი მხოლოდ სიგნალს აწვდის.

    წყაროები:
      1. მოდელები — WMO weather_code 95 / 96 / 99
      2. MTA — სინოპტიკოსის შენიშვნა (mta_advisory)

    ⚠ არცერთი მათგანი არ ამბობს, რომ ჭექა-ქუხილი ᲐᲮᲚᲝᲡᲐᲐ. სიახლოვეს
    მხოლოდ რადარი ან ელჭექის დეტექტორი ადგენს. ეს გაფრთხილება
    "მოემზადეთ"-ია, არა "შეაჩერეთ ახლა".
    """
    model_hit = bool(c.get("thunderstorm"))
    mta_hit = False
    if output:
        adv = output.get("mta_advisory") or {}
        for nt in (adv.get("notes") or []):
            t = str(nt).lower()
            if "thunder" in t or "ელჭ" in t or "ჭექ" in t:
                mta_hit = True
                break
    if not (model_hit or mta_hit):
        return ""
    # ⚠ „(მოდელები)“ მოხსნილია — ნაგულისხმევი წყაროა და ტექსტს ხმაურს
    #   მატებდა. MTA რჩება: სინოპტიკოსის დადასტურება მოდელისგან
    #   განსხვავებული წონის სიგნალია.
    suffix = " (MTA)" if mta_hit else ""
    if lang == "en":
        return f"⚡ <b>Thunderstorm expected</b>{suffix}\n"
    return f"⚡ <b>მოსალოდნელია ჭექა-ქუხილი</b>{suffix}\n"


def _vis_line(c: dict, lang: str = "ka") -> str:
    """ხილვადობის სტრიქონი — ᲛᲮᲝᲚᲝᲓ ᲛᲐᲨᲘᲜ, ᲠᲝᲪᲐ ᲛᲜᲘᲨᲕᲜᲔᲚᲝᲕᲐᲜᲘᲐ.

    ⚠ 2026-09-17: ადრე ყოველ შეტყობინებაში იწერებოდა — „19.47 კმ“
      ყოველდღე, რაც ინფორმაციას არ ატარებდა და ტექსტს აგრძელებდა.
      ახლა ჩნდება მხოლოდ მაშინ, როცა უარესი წყარო ნისლის ზონას
      უახლოვდება (≤1 კმ) ან ზღვრებს კვეთს.

    ვერდიქტი `visibility_min`-ზეა, როგორც სტატუსშიც: ნისლი
    მინიმუმის ტიპის სიდიდეა და საშუალო მას ანზავებს.
    """
    v  = c.get("visibility_km")
    mn = c.get("visibility_min")
    eff = min([x for x in (v, mn) if x is not None], default=None)
    if eff is None or eff > VIS_NOTE_KM:
        return ""
    m = int(round(eff * 1000))
    en = (lang == "en")
    if eff <= THRESHOLDS["vis_cranes"]:
        tag = " — cranes stop" if en else " — ამწე ჩერდება"
    elif eff <= THRESHOLDS["vis_vessel"]:
        tag = (" — vessel manoeuvring restricted" if en
               else " — გემების მანევრირება შეზღუდულია")
    else:
        tag = " — fog developing" if en else " — ნისლი ახლოვდება"
    show_cons = v is not None and mn is not None and mn < v * 0.7
    if en:
        extra = f" <i>(consensus {v} km)</i>" if show_cons else ""
        return f"👁 Visibility: <b>{m} m</b>{tag}{extra}\n"
    extra = f" <i>(კონსენსუსი {v} კმ)</i>" if show_cons else ""
    return f"👁 ხილვადობა: <b>{m} მ</b>{tag}{extra}\n"


def _vis_range_str(c: dict) -> str:
    """ხილვადობის უარესი წყარო, როცა კონსენსუსს საგრძნობლად ჩამორჩება.

    ხილვადობა მინიმუმის ტიპის სიდიდეა (≤1.0 კმ → suspended), შეწონილი
    საშუალო კი მას ყოველთვის ზემოთ სწევს — ანუ რისკს ანაკლებს.
    """
    v  = c.get("visibility_km")
    mn = c.get("visibility_min")
    if v is None or mn is None or v <= 0:
        return ""
    if mn >= v * 0.7 or mn >= 10:      # თანხმობა კარგია
        return ""
    return f" <i>(მინ. {mn} კმ)</i>"


def _cop_str(c: dict) -> str:
    """Copernicus BLKSEA-ის მნიშვნელობა კონსენსუსის გვერდით.

    Copernicus კონსენსუსში НЕ მონაწილეობს (WAVE_WEIGHTS ოქტომბრამდე
    გაყინულია), მაგრამ მისი ბადე 2.5 კმ-ია და ფოთიდან 0.4 კმ-ში ზის —
    დანარჩენი წყაროები 9–50 კმ-ზეა და ღრმა წყლის მნიშვნელობას იძლევიან.

    ჩვენების მიზანი: ცვლის მიმღებმა ორივე ციფრი დაინახოს და გადაწყვეტილება
    თავად მიიღოს. ეს ადამიანური რგოლი ამ ეტაპზე ავტომატიკას სჯობს —
    კონსენსუსში ჩართვა ოქტომბრის შედარებას გააუქმებდა (წრიული ლოგიკა).

    ჩნდება მხოლოდ მაშინ, როცა სხვაობა ოპერაციულად საგრძნობია.
    """
    h = c.get("wave_height")
    cop = c.get("wave_copernicus")
    if not cop or not h or h <= 0:
        return ""
    # <10% სხვაობა ხმაურია; ძალიან დაბალ ზღვაზე უაზროა
    if max(cop, h) < 0.3 or abs(cop - h) / h < 0.10:
        return ""
    return f"\n   └ Copernicus (2.5 კმ): <b>{cop} მ</b>"


def _wave_range_str(c: dict, lang: str = "ka") -> str:
    """ტალღის დიაპაზონი, როცა წყაროები საგრძნობლად არ თანხმდებიან.

    კონსენსუსი შეწონილი საშუალოა, რაც არითმეტიკულად ყოველთვის ანაკლებს
    ყველაზე მაღალ წყაროს. ტალღა კი უსაფრთხოებრივად კრიტიკულია (26 ივლისის
    ცრუ-ნეგატივი), ამიტომ ცვლის მიმღებმა ზედა ზღვარიც უნდა დაინახოს.

    დიაპაზონში EWAM/GWAM-იც შედის — ისინი კონსენსუსზე გავლენას არ ახდენენ,
    მაგრამ ინფორმაციას ატარებენ.
    """
    h  = c.get("wave_height") or 0
    mx = c.get("wave_max") or 0
    if h < 0.3 or mx <= h * 1.2:      # უმნიშვნელო ან თანხმობა კარგია
        return ""
    return f" <i>(max {mx} m)</i>" if lang == "en" else f" <i>(მაქს. {mx} მ)</i>"


# ═══ ნალექის შკალა — ᲞᲝᲠᲢᲐᲚᲘᲡ (index.html → rainTxt) ᲘᲓᲔᲜᲢᲣᲠᲘ ═══
# ⚠ 2026-09-21: Telegram ძველ შკალაზე დარჩენილიყო (1/5/10/20, „ინტენსიური“),
#   პორტალი კი 09-06-ზე შეთანხმებულზეა (0.5/2.5/7/18.5, „კოკისპირული“).
#   შედეგად 3.7 მმ/სთ Telegram-ში „მსუბუქი“ იყო, პორტალზე — „ზომიერი“.
#   შკალა ახლა ერთ ადგილასაა და ორივე ენას ემსახურება.
#   ზედა ზღვრები (7 და 18.5) ფოთის რეჟიმზეა მორგებული და არა WMO-ს 10/50-ზე.
PRECIP_SCALE = [
    # (ზედა ზღვარი მმ/სთ, ქართული, ინგლისური)
    (0.5,  "უმნიშვნელო ნალექი",   "slight precipitation"),
    (2.5,  "მსუბუქი წვიმა",       "light rain"),
    (7.0,  "ზომიერი წვიმა",       "moderate rain"),
    (18.5, "ძლიერი წვიმა",        "heavy rain"),
    (None, "კოკისპირული წვიმა ⚠️", "torrential rain ⚠️"),
]


# ═══ თოვლი (2026-12-07) ═══
# WMO weather_code: 71/73/75 თოვლი, 77 თოვლის მარცვლები, 85/86 თოვლის შხაპი.
# ნალექის ტიპი სველი წყაროების უმრავლესობით ირჩევა (იხ. _precip_type).
# მმ/სთ თოვლზე წყლის ეკვივალენტია — 1 მმ/სთ უკვე ~1 სმ/სთ თოვლს ნიშნავს,
# ამიტომ შკალა წვიმისაზე დაბალია.
SNOW_CODES  = {71, 73, 75, 77, 85, 86} | set(range(600, 623))   # + OpenWeatherMap-ის 6xx
SLEET_CODES = {68, 69}          # yr.no "sleet" — წვიმა და თოვლი ერთად
SNOW_SCALE = [
    (0.5,  "უმნიშვნელო თოვლი", "slight snow"),
    (1.0,  "მსუბუქი თოვლი",    "light snow"),
    (2.5,  "ზომიერი თოვლი",    "moderate snow"),
    (None, "ძლიერი თოვლი ⚠️",  "heavy snow ⚠️"),
]
PRECIP_EMOJI = {"rain": "🌧", "mixed": "🌨", "snow": "❄️"}


def _precip_type(wet_codes):
    """სველი წყაროების ამინდის კოდები → "rain" | "mixed" | "snow".

    თოვლი — თუ სველი წყაროების ნახევარი მაინც თოვლს ხედავს; „წვიმა და
    თოვლი“ — თუ ზოგი ხედავს; სხვა შემთხვევაში წვიმა.
    """
    n = len(wet_codes)
    k = sum(1 for c in wet_codes if c in SNOW_CODES)
    sl = sum(1 for c in wet_codes if c in SLEET_CODES)
    if not n or not (k or sl):
        return "rain"
    return "snow" if k * 2 >= n else "mixed"


def _precip_emoji(ptype) -> str:
    return PRECIP_EMOJI.get(ptype or "rain", "🌧")


def _window_ptype(hours) -> str:
    """რამდენიმე საათის ნალექის ტიპი: მხოლოდ თოვლი → snow; შერეული → mixed."""
    types = {h.get("precip_type") or "rain" for h in hours if (h.get("precipitation") or 0) >= 0.1}
    if not types:
        return "rain"
    if types == {"snow"}:
        return "snow"
    return "mixed" if types & {"snow", "mixed"} else "rain"


def _precip_label(mm: float, sources: int = None, agreement: int = None,
                  total: int = None, lang: str = "ka", ptype: str = "rain") -> str:
    """მმ/სთ მნიშვნელობას ადამიანისთვის გასაგებ აღწერად გარდაქმნის.

    sources   — რამდენი მოდელი "ხედავს" ამ ნალექს (≥0.1 მმ).
    agreement — მოდელთა შეთანხმება პროცენტში (BASE_WEIGHTS-ით შეწონილი).

    total     — რამდენმა წყარომ მოგვცა ნალექის მონაცემი საერთოდ.

    ⚠ agreement ᲐᲠ ᲐᲠᲘᲡ ᲬᲕᲘᲛᲘᲡ ᲐᲚᲑᲐᲗᲝᲑᲐ. ის მოდელთა თანხმობის ზომაა:
      70% ნიშნავს, რომ წყაროების უმეტესობა ხედავს ნალექს, და არა იმას,
      რომ „70%-ით იწვიმებს“. ყველა მოდელი შეიძლება ერთად ცდებოდეს —
      ჟურნალში 16 false positive სწორედ მაღალ თანხმობაზე დაფიქსირდა.
      ნამდვილი ალბათობა (PoP) ცალკე პროდუქტია და დათვლით არ გამოდის.

    2026-09-17: ეკრანზე აბსტრაქტული „თანხმობა %“ შეიცვალა კონკრეტული
    „5/7 წყარო“-თი — იგივე ინფორმაცია, ახსნის გარეშე.
    """
    en = (lang == "en")
    if mm is None: return "—"
    if mm < 0.1:                                   # < 0.1 მმ — ოპერაციულად უმნიშვნელო
        return "none expected" if en else "მოსალოდნელი არ არის"

    desc = None
    for top, ka, eng in (SNOW_SCALE if ptype == "snow" else PRECIP_SCALE):
        if top is None or mm < top:
            desc = eng if en else ka
            break
    if ptype == "mixed":
        desc += " and snow" if en else " და თოვლი"

    # ⚠ 2026-09-18: თანაფარდობა (“2/5 წყარო”) მოხსნილია Telegram-იდან.
    #   შეტყობინება მოკლე უნდა იყოს და “შესაძლებელია” უკვე ყველაფერს
    #   ამბობს — სუსტი მხარდაჭერა სიტყვითვე ჩანს, ციფრი კი ტექსტს
    #   აგრძელებდა და ორ ხაზად ტეხდა.
    #   პორტალზე თანაფარდობა რჩება: იქ ადგილია და მკრთალად ჩანს.
    pct = ""

    # “შესაძლებელია” — შეწონილი თანხმობის მიხედვით, არა წყაროთა
    # რაოდენობით (2026-08-22).
    #
    # აქამდე კრიტერიუმი იყო `sources <= 1`, პორტალზე კი `agreement < 50`.
    # ორი სუსტი მოდელი (ICON 0.09 + OWM 0.08 = 19% თანხმობა) Telegram-ში
    # კატეგორიულად ვლინდებოდა, პორტალზე — “შესაძლებელია”-დ.
    # რაოდენობა წყაროს წონას არ ითვალისწინებს; თანხმობა — ითვალისწინებს.
    # ᲝᲠᲘ ᲙᲠᲘᲢᲔᲠᲘᲣᲛᲘ, ᲠᲝᲛᲔᲚᲘᲛᲔ ᲡᲐᲙᲛᲐᲠᲘᲡᲘᲐ:
    #   • წყაროთა წილი 4/5-ზე ნაკლები — „რამდენი ხედავს“
    #   • შეწონილი თანხმობა 50%-ზე ნაკლები — „რამდენად სანდოა ის,
    #     ვინც ხედავს“ (ორი სუსტი მოდელი 2/5-ს იძლევა, მაგრამ
    #     წონით მხოლოდ 19%-ს)
    # ორივე საჭიროა: რაოდენობა წონას არ ითვალისწინებს, წონა კი
    # იმას, რომ უმრავლესობა საერთოდ ვერ ხედავს ნალექს.
    hedge = False
    if sources is not None and total:
        hedge = (sources / total) < PRECIP_HEDGE_RATIO
    if not hedge and agreement is not None:
        hedge = agreement < PRECIP_HEDGE_PCT
    if not hedge and agreement is None and total in (None, 0):
        hedge = sources is not None and sources <= 1

    if en:
        return f"{mm} mm — possible {desc}" if hedge else f"{mm} mm — {desc}"
    if hedge:
        return f"{mm} მმ — შესაძლებელია {desc}{pct}"
    return f"{mm} მმ — {desc}{pct}"


def send_digest_telegram(output: dict):
    """ცვლის გადაბარების (08:00/20:00) გარდა, დღე-ღამეში 6-ჯერ — მიმდინარე ვითარება
    + მომდევნო 3 საათის პროგნოზი. სტატუსის ცვლილებაზე დამოკიდებული არ არის."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        log.info("Digest Telegram გამოტოვებულია (TOKEN/CHAT_ID არ არის)")
        return

    now_hour = datetime.now(TBILISI_TZ).hour
    # DIGEST_NOW — ხელით გაშვება (workflow input), მაგ. ფორმატის შესამოწმებლად
    if now_hour not in DIGEST_HOURS and os.environ.get("DIGEST_NOW", "").lower() != "true":
        return

    fc  = output.get("forecast", [])
    idx = _current_hour_index(fc)
    c   = output["current"]
    em  = STATUS_EMOJI.get(c.get("status"), "ℹ️")
    now_str = output["meta"]["last_update"]

    next_hours = fc[idx + 1 : idx + 1 + DIGEST_INTERVAL_HOURS]

    # ⚠ f-string-ის ფრჩხილებში ხაზის გადატანა მხოლოდ Python 3.12+-შია
    #   (PEP 701); runner-ზე 3.11-ია. ამიტომ გამოსახულებები ცვლადებშია.
    def _body(lang):
        en = (lang == "en")
        u, m = ("m/s", "m") if en else ("მ/წმ", "მ")
        p_lbl = _precip_label(c['precipitation'], c.get('precip_sources'),
                              c.get('precip_agreement'), c.get('precip_total'), lang,
                              ptype=c.get('precip_type'))
        p_em = _precip_emoji(c.get('precip_type'))
        st = (STATUS_EN if en else STATUS_KA).get(c.get('status'), c.get('status'))
        feels = ""
        if (c.get('feels_like') is not None and c.get('air_temp') is not None
                and abs(c['feels_like'] - c['air_temp']) >= 2):
            feels = (f" <i>(feels like {c['feels_like']}°C)</i>" if en
                     else f" <i>(იგრძნობა {c['feels_like']}°C)</i>")
        est = (" <i>(estimated)</i>" if en else " <i>(შეფასება)</i>") if c.get('wave_estimated') else ""
        t = (
            f"{em} <b>{'Poti Port — current weather' if en else 'ფოთის პორტი — მიმდინარე მეტეო-მონაცემები'}</b>\n"
            f"🕐 {now_str}\n"
            # ⚠ 2026-10-27: სტატუსი შეტყობინების მთავარი ინფორმაციაა — ზემოთ,
            #   მთლიანად bold. ტელეგრამი ტექსტის ფერს არ უჭერს მხარს
            #   (HTML-ში <font>/style არ მუშაობს), ფერს წრე აჩვენებს.
            f"{em} <b>{'Status' if en else 'სტატუსი'}: {st}</b>\n"
            + (f"⚠️ {VESSEL_RISK_EN if en else VESSEL_RISK_KA}\n" if c.get("vessel_risk") else "")
            + (f"⚠️ {CRANE_RISK_EN if en else CRANE_RISK_KA}{_front_sfx(c, en)}\n" if c.get("crane_risk") else "")
            + f"─────────────────\n"
            f"💨 {'Wind' if en else 'ქარი'}: <b>{c['wind_speed']} {u}</b> | "
            f"{'gust' if en else 'დაქროლვა'}: <b>{c['wind_gusts']} {u}</b> | "
            f"{'dir' if en else 'მიმართ'}: <b>{_compass_full(c['wind_direction'], lang)}</b>\n"
            f"🌊 {'Wave' if en else 'ტალღა'}: <b>{c['wave_height']} {m}</b>"
            f"{_wave_range_str(c, lang)}{est}\n"
            f"🌡 {'Air' if en else 'ჰაერი'}: <b>{c['air_temp']}°C</b>{feels}\n"
            f"{p_em} {'Precip' if en else 'ნალექი'}: <b>{p_lbl}</b>\n"
            + _vis_line(c, lang)
        )
        if next_hours:
            t += ("─────────────────\n<b>"
                  + ("Next 3 hours:" if en else "მოსალოდნელი მომდევნო 3 საათი:")
                  + "</b>\n")
            # დაქროლვა და არა საშუალო ქარი — სტატუსს (ამწე 21.5) ის განსაზღვრავს
            for h in next_hours:
                t_label = h["time"][11:16] if len(h.get("time", "")) >= 16 else h.get("time", "")
                hem = _hour_emoji(h)
                temp_str = f"{h['air_temp']}°C, " if h.get("air_temp") is not None else ""
                rain_str = _precip_label(h.get("precipitation", 0), h.get("precip_sources"),
                                         h.get("precip_agreement"), h.get("precip_total"), lang,
                                         ptype=h.get("precip_type"))
                t += (
                    f"{hem} {t_label} — {temp_str}{'gust' if en else 'დაქროლვა'} {h['wind_gusts']} {u}, "
                    f"{'wave' if en else 'ტალღა'} {h['wave_height']} {m}\n"
                    f"     {_precip_emoji(h.get('precip_type'))} {rain_str}\n"
                )
        t += _tstorm_str(c, output, lang)
        return t

    # ინგლისური ბლოკი ჭექა-ქუხილის შემდეგ, ბმული — ბოლოში
    text = _with_english(_body("ka"), _body("en"),
                         tail=f"─────────────────\n{PORTAL_URL}")
    _send_telegram_text(text, label="Digest")


SHIFT_HANDOVER_HOURS = {8, 20}   # სასურველი დრო: დილის 8 და საღამოს 8
SHIFT_FORECAST_HOURS = 12        # ცვლის ხანგრძლივობა
SHIFT_SEGMENT_HOURS  = 4         # დეტალური ჩაშლა 4-საათიან მონაკვეთებად (3 × 4 = 12სთ)
SHIFT_CATCHUP_HOURS  = 13        # თუ ამაზე მეტი გავიდა წინა რეპორტიდან — გავაგზავნოთ
                                  # მიუხედავად საათისა (trigger-ის უზუსტობის წინააღმდეგ)
SHIFT_CACHE = "shift_cache.json"
PORTAL_URL = "https://georgeparker-gp.github.io/poti-forecast-portal/"

# ოთხსაფეხურიანი კიბე. "warning" შენარჩუნებულია მხოლოდ ძველი cache-ის
# ჩანაწერებთან თავსებადობისთვის და barge-ის ტოლფასია.
STATUS_SEVERITY = {"operational": 0, "barge": 1, "warning": 1, "vessel": 2, "suspended": 3}


# ═══════════════════════════════════════════════════════════════
#  შკვალის გამოვლენა — 4 კრიტერიუმი (WMO-ს სტანდარტი)
# ═══════════════════════════════════════════════════════════════

def _load_squall_cache() -> str:
    try:
        with open(SQUALL_CACHE, encoding="utf-8") as f:
            return json.load(f).get("warned_for", "")
    except (FileNotFoundError, KeyError, ValueError):
        return ""


def _save_squall_cache(warned_for: str):
    try:
        with open(SQUALL_CACHE, "w", encoding="utf-8") as f:
            json.dump({"warned_for": warned_for,
                       "sent": datetime.now(TBILISI_TZ).isoformat()}, f)
    except Exception as e:
        log.warning(f"squall_cache შენახვა ✗ — {e}")


def _detect_squall(fc: list, now_idx: int) -> dict | None:
    """
    ამოწმებს მომდევნო 1 საათს 4 კრიტერიუმით:

    1. Gust Factor (WMO):    gusts − wind_speed ≥ SQUALL_GUST_FACTOR
    2. Delta T:              gusts[next] − gusts[now] ≥ SQUALL_DELTA
    3. Absolute threshold:   gusts[next] ≥ SQUALL_ABS
    4. Convective indicator: precip[next] ≥ SQUALL_PRECIP

    ალერტი იგზავნება თუ: კრიტ.1 + კრიტ.3 + (კრიტ.2 OR კრიტ.4)
    — Gust Factor და Absolute Threshold სავალდებულოა,
      Delta T ან Convective ინდიკატორიდან ერთი საკმარისია.

    დაბრუნება: dict-ი დეტალებით, ან None.
    """
    if now_idx + 1 >= len(fc):
        return None

    cur  = fc[now_idx]
    nxt  = fc[now_idx + 1]

    # შკვალის ზღვრები ნედლ მოდელურ დაქროლვაზეა მორგებული — კალიბრაციამ
    # gust factor-ი (gusts − wind) არ უნდა გაბეროს და ალერტების სიხშირე შეცვალოს.
    g_now   = cur.get("wind_gusts_raw", cur.get("wind_gusts", 0)) or 0
    w_now   = cur.get("wind_speed_raw", cur.get("wind_speed", 0)) or 0
    g_next  = nxt.get("wind_gusts_raw", nxt.get("wind_gusts", 0)) or 0
    w_next  = nxt.get("wind_speed_raw", nxt.get("wind_speed", 0)) or 0
    p_next  = nxt.get("precipitation", 0) or 0

    # კრიტ. 1 — Gust Factor (WMO): სხვაობა gusts − avg_wind
    gust_factor_now  = g_now  - w_now
    gust_factor_next = g_next - w_next
    crit1 = gust_factor_next >= SQUALL_GUST_FACTOR

    # კრიტ. 2 — Delta T: gusts-ის მოულოდნელი ნახტომი
    delta = g_next - g_now
    crit2 = delta >= SQUALL_DELTA

    # კრიტ. 3 — Absolute threshold
    crit3 = g_next >= SQUALL_ABS

    # კრიტ. 4 — Convective: წვიმის მოულოდნელი ზრდა
    p_now  = cur.get("precipitation", 0) or 0
    crit4 = p_next >= SQUALL_PRECIP

    # კრიტ. 5 — წნევის ვარდნა (დაემატა 2026-08-26).
    # არ არის სავალდებულო — crit2/crit4-ის ალტერნატივაა,
    # რადგან შკვალი ხშირად წნევის ვარდნით იწყება, სანამ
    # გასტები ან წვიმა გამოხატავდება — ეს დროში მოგებაა.
    pr_now  = cur.get("pressure")
    pr_next = nxt.get("pressure")
    pr_drop = None
    crit5 = False
    if isinstance(pr_now, (int, float)) and isinstance(pr_next, (int, float)):
        pr_drop = round(pr_now - pr_next, 2)
        crit5 = pr_drop >= SQUALL_PRESSURE_DROP

    if not (crit1 and crit3 and (crit2 or crit4 or crit5)):
        return None

    return {
        "time":         nxt.get("time", ""),
        "g_now":        round(g_now, 2),
        "g_next":       round(g_next, 2),
        "w_next":       round(w_next, 2),
        "gust_factor":  round(gust_factor_next, 2),
        "delta":        round(delta, 2),
        "p_next":       round(p_next, 2),
        "crit1": crit1, "crit2": crit2, "crit3": crit3, "crit4": crit4,
        "crit5": crit5, "pressure_drop": pr_drop,
        "direction":    _compass_full(nxt.get("wind_direction", 0)),
    }


def send_squall_alert(output: dict):
    """შკვალის ალერტი — გაიგზავნება მხოლოდ ერთხელ კონკრეტულ საათზე
    (cache-ით დუბლირების თავიდან აცილება)."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return

    fc      = output.get("forecast", [])
    now_idx = _current_hour_index(fc)
    squall  = _detect_squall(fc, now_idx)

    if squall is None:
        return

    target_time = squall["time"]
    if _load_squall_cache() == target_time:
        return   # ამ საათზე უკვე გაგზავნილია

    t_label = target_time[11:16] if len(target_time) >= 16 else target_time
    now_str = output["meta"]["last_update"]

    def _body(lang):
        en = (lang == "en")
        u = "m/s" if en else "მ/წმ"
        crits = [f"💨 Gust Factor {squall['gust_factor']} {u} (≥{SQUALL_GUST_FACTOR})"]
        if squall["crit2"]:
            crits.append(f"⬆️ Delta T +{squall['delta']} {u} "
                         f"{'jump' if en else 'ნახტომი'} (≥{SQUALL_DELTA})")
        if squall["crit4"]:
            crits.append(f"🌧 {'Convection' if en else 'კონვექცია'}: {squall['p_next']} "
                         f"{'mm/h' if en else 'მმ/სთ'} (≥{SQUALL_PRECIP})")
        crit_lines = "\n".join(f"  ✅ {x}" for x in crits)
        if en:
            return (
                f"🌪️ <b>Squall alert — in ≈1 hour!</b>\n"
                f"🕐 Now: {now_str} | ⏰ Expected: <b>{t_label}</b>\n"
                f"─────────────────\n"
                f"💨 Wind: <b>{squall['w_next']} {u}</b> | gust: <b>{squall['g_next']} {u}</b> | "
                f"dir: <b>{squall['direction']}</b>\n"
                f"─────────────────\n"
                f"<b>Triggered criteria:</b>\n{crit_lines}\n"
                f"─────────────────\n"
                f"⚠️ Squall signatures per WMO criteria. "
                f"Verify against the official MTA bulletin.\n"
            )
        return (
            f"🌪️ <b>შკვალის ალერტი — ≈1 საათში!</b>\n"
            f"🕐 ახლა: {now_str} | ⏰ მოახლოება: <b>{t_label}</b>\n"
            f"─────────────────\n"
            f"💨 ქარი: <b>{squall['w_next']} {u}</b> | დაქროლვა: <b>{squall['g_next']} {u}</b> | "
            f"მიმართ: <b>{squall['direction']}</b>\n"
            f"─────────────────\n"
            f"<b>ამოქმედებული კრიტერიუმები:</b>\n{crit_lines}\n"
            f"─────────────────\n"
            f"⚠️ WMO-ს სტანდარტით შკვალის ნიშნები. "
            f"გადაამოწმეთ MTA-ს ოფიციალური ბიულეტენი.\n"
        )

    text = _with_english(_body("ka"), _body("en"))

    # ⚠ ქეში მხოლოდ დადასტურებული გაგზავნის შემდეგ — იხ. #05.
    #   ჩავარდნისას შემდეგი გაშვება ხელახლა სცდის.
    if _send_telegram_text(text, label="Squall"):
        _save_squall_cache(target_time)
    else:
        log.warning("შკვალის ქეში არ განახლდა — ხელახლა შემდეგ გაშვებაზე")
    log.info(f"შკვალის ალერტი გაიგზავნა — {t_label}, "
             f"gusts={squall['g_next']}, factor={squall['gust_factor']}, "
             f"delta={squall['delta']}, precip={squall['p_next']}")


def _load_shift_cache():
    try:
        with open(SHIFT_CACHE, encoding="utf-8") as f:
            return json.load(f).get("last_sent")
    except (FileNotFoundError, KeyError, ValueError):
        return None


def _save_shift_cache(when_iso: str):
    try:
        with open(SHIFT_CACHE, "w", encoding="utf-8") as f:
            json.dump({"last_sent": when_iso}, f)
    except Exception as e:
        log.warning(f"shift_cache შენახვა ✗ — {e}")


def send_shift_handover_telegram(output: dict):
    """ცვლის გადაბარების რეპორტი — იდეალურად 08:00/20:00, მაგრამ trigger-ის
    (GitHub Actions/cron-job.org) დროის უზუსტობის გამო მკაცრად ამ საათებზე არ
    ვართ მიჯაჭვული: თუ ბოლო რეპორტიდან >= SHIFT_CATCHUP_HOURS გავიდა, მაინც
    გავაგზავნით — ცვლას "საერთოდ არ მოსვლა" გაცილებით უარესია, ვიდრე
    "ოდნავ არასწორ დროზე მოსვლა"."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return

    now = datetime.now(TBILISI_TZ)
    now_hour = now.hour

    last_sent_str = _load_shift_cache()
    hours_since = None
    if last_sent_str:
        try:
            hours_since = (now - datetime.fromisoformat(last_sent_str)).total_seconds() / 3600
        except Exception:
            hours_since = None

    on_schedule = now_hour in SHIFT_HANDOVER_HOURS
    catch_up    = hours_since is not None and hours_since >= SHIFT_CATCHUP_HOURS
    never_sent  = hours_since is None

    if not (on_schedule or catch_up or never_sent):
        return
    # არ გავაორმაგოთ, თუ წინა გაგზავნა 1 საათზე ნაკლები ხნის წინ მოხდა
    # (მაგ. on_schedule ისევ true-ა იმავე საათში მეორე გაშვებაზე)
    if hours_since is not None and hours_since < 1:
        return

    shift_label = "დილის ცვლა" if 2 <= now_hour < 14 else "საღამოს ცვლა"

    fc  = output.get("forecast", [])
    idx = _current_hour_index(fc)
    now_str = output["meta"]["last_update"]

    next_hours = fc[idx + 1 : idx + 1 + SHIFT_FORECAST_HOURS]
    if not next_hours:
        return

    # პერიოდი ყოველთვის "მიეჭიდება" ცვლის ოფიციალურ საათს (8 ან 20),
    # მიუხედავად trigger-ის ზუსტი დროისა (catch-up, ხელით გაშვება და ა.შ.)
    anchor_hour = 8 if shift_label == "დილის ცვლა" else 20
    period_start = f"{anchor_hour:02d}:00"
    period_end   = f"{(anchor_hour + SHIFT_FORECAST_HOURS) % 24:02d}:00"

    max_gust   = max((h["wind_gusts"]    for h in next_hours if h.get("wind_gusts")    is not None), default=0)
    max_wave   = max((h["wave_height"]   for h in next_hours if h.get("wave_height")   is not None), default=0)
    max_temp   = max((h["air_temp"]      for h in next_hours if h.get("air_temp")      is not None), default=None)
    min_vis    = min((h["visibility_km"] for h in next_hours if h.get("visibility_km") is not None), default=None)
    total_rain = round(sum(h["precipitation"] for h in next_hours), 1)
    rain_hours = sum(1 for h in next_hours if (h["precipitation"] or 0) >= 0.1)
    peak_rain  = max((h["precipitation"] or 0 for h in next_hours), default=0)
    # რამდენი წყარო ხედავს ნალექს იმ საათებში, სადაც ნალექია
    peak_src   = max((h.get("precip_sources", 0) or 0
                      for h in next_hours if (h["precipitation"] or 0) >= 0.1), default=0)
    peak_agr   = max((h.get("precip_agreement", 0) or 0
                      for h in next_hours if (h["precipitation"] or 0) >= 0.1), default=0)
    win_type   = _window_ptype(next_hours)
    win_em     = _precip_emoji(win_type)
    worst        = max(next_hours, key=lambda h: STATUS_SEVERITY.get(h.get("status"), 0))
    worst_status = worst.get("status")
    shift_vessel_risk = any(h.get("vessel_risk") for h in next_hours)
    shift_crane_risk  = any(h.get("crane_risk") for h in next_hours)
    is_morning   = (shift_label == "დილის ცვლა")

    def _body(lang):
        en = (lang == "en")
        u, m = ("m/s", "m") if en else ("მ/წმ", "მ")
        mm_u, h_u = ("mm", "h") if en else ("მმ", "სთ")

        # ყურადღება: total_rain ჯამია (მმ), peak_rain კი სიჩქარე (მმ/სთ).
        # აღწერა ყოველთვის სიჩქარეს ეყრდნობა — შკალა მმ/სთ-შია.
        if rain_hours == 0 or total_rain < 0.1:
            rain_line = "none expected" if en else "მოსალოდნელი არ არის"
        else:
            peak_desc = _precip_label(max(peak_rain, 0.1), peak_src, peak_agr,
                                      lang=lang, ptype=win_type).split(" — ", 1)[-1]
            rain_line = (f"~{total_rain} {mm_u} total ({rain_hours} {h_u}) — peak {peak_desc}" if en
                         else f"~{total_rain} {mm_u} ჯამში ({rain_hours} {h_u}) — მაქს. {peak_desc}")

        if worst_status == "operational":
            status_summary = ("Standard operations — throughout the shift" if en
                              else "სტანდარტული რეჟიმი — ცვლის განმავლობაში სრულად")
        else:
            status_summary = (STATUS_EN if en else STATUS_KA).get(worst_status, worst_status)
        # ტალღის გაფრთხილება — მხოლოდ სტანდარტული რეჟიმის ცვლაში (სხვა დროს ზედმეტია)
        risk_line = (f"⚠️ {VESSEL_RISK_EN if en else VESSEL_RISK_KA}\n"
                     if worst_status == "operational" and shift_vessel_risk else "")
        # ამწის გაფრთხილება — თუ ცვლაში შეჩერება ისედაც არ არის მოსალოდნელი
        if shift_crane_risk and worst_status != "suspended":
            risk_line += f"⚠️ {CRANE_RISK_EN if en else CRANE_RISK_KA}\n"

        shift_name = (("Morning shift" if is_morning else "Evening shift") if en else shift_label)
        temp_s = f"{max_temp}°C" if max_temp is not None else "--"
        # 10 კმ-ზე მეტი ოპერაციულად არაფერს ნიშნავს (მოდელები 25–50 კმ-ს აჩვენებენ) — „10+“
        vis_s  = (("10+" if min_vis > 10 else f"{min_vis}") + f" {'km' if en else 'კმ'}"
                  if min_vis is not None else "--")

        if en:
            t = (
                f"🔔 <b>Poti Port — shift weather forecast (12 hours)</b>\n"
                f"🕐 Updated: {now_str}\n"
                f"─────────────────\n"
                f"📊 Period: {period_start} — {period_end} ({shift_name})\n"
                f"{STATUS_EMOJI.get(worst_status,'⚠️')} Status: <b>{status_summary}</b>\n"
                + risk_line
                + f"─────────────────\n"
                f"💨 Max wind gust: <b>{max_gust} {u}</b>\n"
                f"🌊 Max wave height: <b>{max_wave} {m}</b>\n"
                f"🌡 Max air temp: <b>{temp_s}</b>\n"
                f"{win_em} Precip: <b>{rain_line}</b>\n"
                f"👁 Min visibility: <b>{vis_s}</b>\n"
                f"─────────────────\n"
                f"<b>Shift outlook:</b>\n"
            )
        else:
            t = (
                f"🔔 <b>ფოთის პორტი — ცვლის ამინდის პროგნოზი (12 საათი)</b>\n"
                f"🕐 განახლებულია: {now_str}\n"
                f"─────────────────\n"
                f"📊 პერიოდი: {period_start} — {period_end} ({shift_name})\n"
                f"{STATUS_EMOJI.get(worst_status,'⚠️')} სტატუსი: <b>{status_summary}</b>\n"
                + risk_line
                + f"─────────────────\n"
                f"💨 ქარის მაქს. დაქროლვა: <b>{max_gust} {u}</b>\n"
                f"🌊 ტალღის მაქს. სიმაღლე: <b>{max_wave} {m}</b>\n"
                f"🌡 ჰაერის მაქს. ტემპ: <b>{temp_s}</b>\n"
                f"{win_em} ნალექი: <b>{rain_line}</b>\n"
                f"👁 ხილვადობის მინიმუმი: <b>{vis_s}</b>\n"
                f"─────────────────\n"
                f"<b>ცვლის მსვლელობა:</b>\n"
            )

        for k in range(0, len(next_hours), SHIFT_SEGMENT_HOURS):
            seg = next_hours[k : k + SHIFT_SEGMENT_HOURS]
            if not seg:
                continue
            seg_start_h = int(seg[0]["time"][11:13])
            seg_end_h   = (seg_start_h + len(seg)) % 24
            seg_worst   = max(seg, key=lambda h: STATUS_SEVERITY.get(h.get("status"), 0))
            sem         = STATUS_EMOJI.get(seg_worst.get("status"), "✅")
            if seg_worst.get("status") == "operational" and any(
                    h.get("vessel_risk") or h.get("crane_risk") for h in seg):
                sem = VESSEL_RISK_EMOJI
            seg_gust    = max(h["wind_gusts"]  for h in seg)
            seg_wave    = max(h["wave_height"] for h in seg)
            seg_rain    = round(sum(h["precipitation"] for h in seg), 1)
            # აღწერა პიკურ საათობრივ სიჩქარეზეა (შკალა მმ/სთ-შია), არა ჯამზე
            seg_peak    = max((h["precipitation"] or 0 for h in seg), default=0)
            seg_src     = max((h.get("precip_sources", 0) or 0
                               for h in seg if (h["precipitation"] or 0) >= 0.1), default=0)
            seg_agr     = max((h.get("precip_agreement", 0) or 0
                               for h in seg if (h["precipitation"] or 0) >= 0.1), default=0)
            seg_type    = _window_ptype(seg)
            seg_em      = _precip_emoji(seg_type)
            if seg_rain < 0.1:
                rain_str = "🌧 Precip: none expected" if en else "🌧 ნალექი: მოსალოდნელი არ არის"
            else:
                rain_desc = _precip_label(max(seg_peak, 0.1), seg_src, seg_agr,
                                          lang=lang, ptype=seg_type).split(" — ", 1)[-1]
                rain_str = (f"{seg_em} Precip: {seg_rain} {mm_u} total — peak {rain_desc}" if en
                            else f"{seg_em} ნალექი: {seg_rain} {mm_u} ჯამში — მაქს. {rain_desc}")
            t += (
                f"{sem} {seg_start_h:02d}:00–{seg_end_h:02d}:00 — "
                f"{'gust' if en else 'დაქროლვა'} ≤{seg_gust} {u}, "
                f"{'wave' if en else 'ტალღა'} ≤{seg_wave} {m}\n"
                f"     {rain_str}\n"
            )
        return t

    text = _with_english(
        _body("ka"), _body("en"),
        tail=f"─────────────────\nდეტალური მონაცემებისთვის გადადით პორტალზე:\n{PORTAL_URL}",
    )

    # ⚠ ქეში მხოლოდ დადასტურებული გაგზავნის შემდეგ — იხ. #05.
    #   ჩავარდნისას შემდეგი გაშვება ხელახლა სცდის.
    if _send_telegram_text(text, label="Shift-handover"):
        _save_shift_cache(now.isoformat())
    else:
        log.warning("ცვლის ქეში არ განახლდა — ხელახლა შემდეგ გაშვებაზე")


# ═══ ინგლისური ვერსია — ტელეგრამის გასაშლელი ციტატა ═══
# ⚠ 2026-09-21: ყოველ შეტყობინებას ბოლოში ემატება ინგლისური ვერსია
#   `<blockquote expandable>`-ში (Bot API 7.4+). ის ნაგულისხმევად
#   დაკეცილია — ჩანს სათაური და პირველი ხაზები, დაჭერით იშლება.
#   სერვერი და callback-ები არ სჭირდება: ეს ჩვეულებრივი HTML-ია.
#   ქართული ტექსტი უცვლელად რჩება ზემოთ.
TG_MAX_CHARS = 4096          # Telegram-ის ლიმიტი (ტეგების გარეშე, UTF-16)
EN_BLOCK_TITLE = "🇬🇧 <b>English — tap to expand</b>"


def _tg_len(html: str) -> int:
    """ტექსტის სიგრძე ისე, როგორც Telegram ითვლის: ტეგების გარეშე, UTF-16."""
    plain = re.sub(r"<[^>]+>", "", html)
    return len(plain.encode("utf-16-le")) // 2


def _with_english(ka: str, en: str, tail: str = "") -> str:
    """ქართული + დაკეცილი ინგლისური + (სურვილისამებრ) ბოლო ხაზი, მაგ. ბმული.

    თუ ჯამი ლიმიტს აჭარბებს, ინგლისური ბლოკი გამოტოვდება და ქართული
    შეტყობინება მაინც გაიგზავნება — მთავარი ენა არ უნდა დაზარალდეს.
    """
    en_block = f"<blockquote expandable>{EN_BLOCK_TITLE}\n{en.rstrip()}</blockquote>\n"
    full = ka + en_block + tail
    if _tg_len(full) > TG_MAX_CHARS - 50:
        log.warning("ინგლისური ბლოკი გამოტოვდა — შეტყობინება ლიმიტს აჭარბებს")
        return ka + tail
    return full


def _send_telegram_text(text: str, label: str = "Telegram") -> bool:
    """აბრუნებს True-ს მხოლოდ დადასტურებული გაგზავნისას.

    ⚠ 2026-09-16 აუდიტი: ადრე არაფერს აბრუნებდა და ქეში მაინც
      ახლდებოდა. HTTP 500-ის შემდეგ სისტემა თვლიდა, რომ შეტყობინება
      გაიგზავნა, და იმავე მდგომარეობაზე მეორედ აღარ ცდიდა —
      ᲒᲐᲤᲠᲗᲮᲘᲚᲔᲑᲐ ᲣᲮᲛᲝᲓ ᲘᲙᲐᲠᲒᲔᲑᲝᲓᲐ.
    """
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return False
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"},
            timeout=10,
        )
        if r.ok:
            log.info(f"{label} Telegram ✓ — გაიგზავნა")
            return True
        log.warning(f"{label} Telegram ✗ — {r.status_code}: {r.text[:100]}")
        return False
    except Exception as e:
        log.warning(f"{label} Telegram ✗ — {e}")
        return False


def _load_status_cache() -> str:
    try:
        with open(STATUS_CACHE, encoding="utf-8") as f:
            return json.load(f).get("status", "operational")
    except (FileNotFoundError, KeyError, ValueError):
        return "operational"


def _save_status_cache(status: str):
    try:
        with open(STATUS_CACHE, "w", encoding="utf-8") as f:
            json.dump({"status": status, "updated": datetime.now(TBILISI_TZ).isoformat()}, f)
    except Exception as e:
        log.warning(f"status_cache შენახვა ✗ — {e}")


def _load_sos_cache() -> str:
    """ბოლო საათი, რომლისთვისაც SOS უკვე გაგზავნილია — დუბლირებული ალერტის თავიდან აცილება."""
    try:
        with open(SOS_CACHE, encoding="utf-8") as f:
            return json.load(f).get("warned_for", "")
    except (FileNotFoundError, KeyError, ValueError):
        return ""


def _save_sos_cache(warned_for: str):
    try:
        with open(SOS_CACHE, "w", encoding="utf-8") as f:
            json.dump({"warned_for": warned_for, "sent": datetime.now(TBILISI_TZ).isoformat()}, f)
    except Exception as e:
        log.warning(f"sos_cache შენახვა ✗ — {e}")


def send_sos_alert(output: dict):
    """SOS — თუ მომდევნო საათში (≈1 საათში) მოსალოდნელია წითელი ზონა (suspended),
    და ეს ჯერ არ მომხდარა — დაუყოვნებლივ ალერტი, ცვლის/3სთ-გრაფიკისგან დამოუკიდებლად.
    ერთხელ იგზავნება კონკრეტული საათისთვის (cache-ით დუბლირების თავიდან აცილებით)."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return

    fc  = output.get("forecast", [])
    idx = _current_hour_index(fc)
    if idx + 1 >= len(fc):
        return

    current_h = fc[idx]
    next_h    = fc[idx + 1]

    if next_h.get("status") != "suspended":
        return
    if current_h.get("status") == "suspended":
        return   # უკვე წითელ ზონაშია — ეს არ არის ახალი მოახლოება, ცალკე ლოგიკას ვუტოვებთ

    target_time = next_h.get("time", "")
    if _load_sos_cache() == target_time:
        return   # ამ კონკრეტულ საათზე SOS უკვე გაგზავნილია

    now_str = output["meta"]["last_update"]
    t_label = target_time[11:16] if len(target_time) >= 16 else target_time

    def _body(lang):
        en = (lang == "en")
        u, m = ("m/s", "m") if en else ("მ/წმ", "მ")
        if en:
            head = (f"🆘 <b>SOS — critical deterioration expected!</b>\n"
                    f"🕐 Now: {now_str}\n"
                    f"⏰ Expected: <b>{t_label}</b> (in ≈1 hour)\n"
                    f"─────────────────\n"
                    f"{STATUS_EMOJI['suspended']} Expected status: <b>{STATUS_EN['suspended']}</b>\n")
            foot = "─────────────────\nPrepare in advance for an operational suspension.\n"
        else:
            head = (f"🆘 <b>SOS — მოსალოდნელია კრიტიკული გაუარესება!</b>\n"
                    f"🕐 ამჟამად: {now_str}\n"
                    f"⏰ მოახლოვდება: <b>{t_label}</b> (≈1 საათში)\n"
                    f"─────────────────\n"
                    f"{STATUS_EMOJI['suspended']} მოსალოდნელი სტატუსი: <b>{STATUS_KA['suspended']}</b>\n")
            foot = "─────────────────\nსასურველია დროულად მოემზადოთ საოპერაციო შეჩერებისთვის.\n"
        return (
            head
            + f"💨 {'Wind' if en else 'ქარი'}: <b>{next_h['wind_speed']} {u}</b> | "
              f"{'gust' if en else 'დაქროლვა'}: <b>{next_h['wind_gusts']} {u}</b> | "
              f"{'dir' if en else 'მიმართ'}: <b>{_compass_full(next_h['wind_direction'], lang)}</b>\n"
            + f"🌊 {'Wave' if en else 'ტალღა'}: <b>{next_h['wave_height']} {m}</b>\n"
            + _vis_line(next_h, lang)
            + foot
        )

    text = _with_english(_body("ka"), _body("en"))

    # ⚠ ქეში მხოლოდ დადასტურებული გაგზავნის შემდეგ — იხ. #05.
    #   ჩავარდნისას შემდეგი გაშვება ხელახლა სცდის.
    if _send_telegram_text(text, label="SOS"):
        _save_sos_cache(target_time)
    else:
        log.warning("SOS-ის ქეში არ განახლდა — ხელახლა შემდეგ გაშვებაზე")


def _deg_to_compass(deg: float) -> str:
    dirs = ["N","NE","E","SE","S","SW","W","NW"]
    return dirs[int((deg + 22.5) / 45) % 8]


GEO_COMPASS = {
    "N":  "ჩრდ.",      "NE": "ჩრდ.-აღმ.",
    "E":  "აღმ.",       "SE": "სამხ.-აღმ.",
    "S":  "სამხ.",      "SW": "სამხ.-დას.",
    "W":  "დას.",       "NW": "ჩრდ.-დას.",
}


def _compass_full(deg: float, lang: str = "ka") -> str:
    """ლათინური მიმართულება + ქართული შესაბამისობა, მაგ: 'SW (სამხ.-დას.)'.
    ინგლისურად მხოლოდ აბრევიატურა — 'SW'."""
    lat = _deg_to_compass(deg)
    if lang == "en":
        return lat
    return f"{lat} ({GEO_COMPASS.get(lat, lat)})"


# ═══════════════════════════════════════════════════════════════
#  6.  JSON გამოსვლა
# ═══════════════════════════════════════════════════════════════

def _current_hour_index(consensus):
    """Open-Meteo-ს hourly მასივი იწყება today 00:00-დან (ლოკალური დროით), არა
    გაშვების მომენტიდან — ამიტომ ვპოულობთ ჩანაწერს, რომლის დროც ყველაზე ახლოსაა
    რეალურ 'ახლა'-სთან (იგივე ლოგიკა, რასაც frontend-ის findNowIndex იყენებს)."""
    if not consensus:
        return 0
    now_str = datetime.now(TBILISI_TZ).strftime("%Y-%m-%dT%H:00")
    idx = 0
    for i, h in enumerate(consensus):
        if h["time"] <= now_str:
            idx = i
        else:
            break
    return idx


def _model_snapshot(atmo_best, atmo_gfs, atmo_icon, atmo_ecmwf, yr_no, marine, stormglass, idx,
                    wave_models=None, copernicus=None):
    """მიმდინარე საათის ნედლი მნიშვნელობები თითო მოდელზე ცალკე.

    დანიშნულება: ისტორიული ვალიდაცია. data.json ყოველ საათს git-ში
    ჩაიწერება, ამიტომ ეს snapshot-ები დროთა განმავლობაში ქმნის per-model
    ბაზას. როცა რეალური დაკვირვება გვექნება (ამწის ანემომეტრი), შევძლებთ
    დავითვალოთ თითო მოდელის ცდომილება ცალკე და BASE_WEIGHTS გადავაწონოთ
    ფოთის კონკრეტული პირობებისთვის.

    wave_models — DWD EWAM/GWAM snapshot (observation-only, კონსენსუსში არ მონაწილეობს).

    კონსენსუსის ლოგიკაზე გავლენას არ ახდენს — მხოლოდ ჩანაწერია.
    """
    def grab(src, fields):
        if not src or idx >= len(src):
            return None
        h = src[idx]
        out = {}
        for short, key in fields.items():
            v = h.get(key)
            if v is not None:
                out[short] = round(float(v), 2)
        return out or None

    # "v" (ხილვადობა) დაემატა 2026-08-17: წვიმისას ხილვადობის გადაჭარბება
    # per-model მონაცემის გარეშე ისტორიულად ვერ დიაგნოსტირდებოდა.
    atmo_fields = {"w": "wind_speed", "g": "wind_gusts",
                   "d": "wind_direction", "p": "precipitation", "t": "air_temp",
                   "v": "visibility_km"}
    snap = {
        "best":       grab(atmo_best,  atmo_fields),
        "gfs":        grab(atmo_gfs,   atmo_fields),
        "icon_eu":    grab(atmo_icon,  atmo_fields),
        "ecmwf":      grab(atmo_ecmwf, atmo_fields),
        "yr_no":      grab(yr_no,      atmo_fields),
        "marine":     grab(marine,     {"wave": "wave_height", "per": "wave_period",
                                        "sw": "swell_wave_height", "sw_p": "swell_wave_period",
                                        "ww": "wind_wave_height"}),
        "stormglass": grab(stormglass, {"wave": "wave_height", "w": "wind_speed",
                                        "v": "visibility_km"}),
        # Copernicus BLKSEA 2.5 კმ — ოქტომბრის კალიბრაციისთვის.
        # ეს ის წყაროა, რომელიც არაღრმა წყლის ფიზიკას ითვალისწინებს;
        # მისი RMSE-ს შედარება დანარჩენებთან მთავარი კითხვაა.
        "copernicus": grab(copernicus, {"wave": "wave_height", "per": "wave_period",
                                        "dir": "wave_direction", "sw": "swell_height",
                                        "sw2": "swell2_height",
                                        "max": "wave_max_height",     # VCMX — სრული ტალღა
                                        "crest": "wave_crest_height",
                                        "kul": "kulevi_wave_height"}),   # საკონტროლო წერტილი
    }
    snap = {k: v for k, v in snap.items() if v is not None}

    # ─── DWD wave მოდელები (observation-only) → ცალკე ქვე-ბლოკი ───
    wave_fields = {"wave": "wave_height", "per": "wave_period",
                   "dir": "wave_direction", "sw": "swell_wave_height",
                   "sw_p": "swell_wave_period"}
    if wave_models:
        wm_snap = {}
        for model, series in wave_models.items():
            grabbed = grab(series, wave_fields)
            if grabbed is not None:
                wm_snap[model] = grabbed
        if wm_snap:
            snap["wave_models"] = wm_snap

    return snap


def build_output(consensus, sources_used, daily=None, models_now=None):
    _i = _current_hour_index(consensus) if consensus else 0
    now  = consensus[_i] if consensus else {}

    # ═══ შეჯამების ფანჯრები ═══
    # ⚠ 2026-09-16 აუდიტი: შეჯამება ერევებოდა — ნალექი `consensus[:24]`-ზე
    #   ჯამდებოდა (ანუ ᲨᲣᲐᲦᲐᲛᲘᲓᲐᲜ), დანარჩენი მაქსიმუმები კი მთელ 48-საათიან
    #   სიაზე. 20:00-ზე „24 საათის ჯამში“ მხოლოდ ᲬᲐᲠᲡᲣᲚᲘ წვიმა რჩებოდა,
    #   ხოლო დილის suspended საათი საერთო სტატუსზე მოქმედებდა.
    #   ᲐᲮᲚᲐ ᲝᲠᲘᲕᲔ ᲤᲐᲜᲯᲐᲠᲐ ᲛᲘᲛᲓᲘᲜᲐᲠᲔ ᲡᲐᲐᲗᲘᲓᲐᲜ იწყება.
    fwd   = consensus[_i:] if consensus else []
    w24   = fwd[:24]
    w48   = fwd[:48]
    susp   = sum(1 for h in w48 if h["status"] == "suspended")
    vessel = sum(1 for h in w48 if h["status"] == "vessel")
    warn   = vessel                  # ნებისმიერი შეზღუდვა, შეჩერების გარდა
    return {
        "meta": {
            "location":       LOCATION["name"],
            "lat":            LOCATION["lat"],
            "lon":            LOCATION["lon"],
            "last_update":    datetime.now(TBILISI_TZ).strftime("%Y-%m-%d %H:%M"),
            "next_update":    (datetime.now(TBILISI_TZ) + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M"),
            "sources_used":   sources_used,
            "forecast_hours": len(consensus),
            "gust_calibration": GUST_CALIBRATION,
            "gust_calibration_east_strong": GUST_CAL_EAST_STRONG,
            "gust_calibration_west": GUST_CAL_WEST,
            "wave_calibration": {"sea": WAVE_CAL_SEA, "land": WAVE_CAL_LAND,
                                 "sea_sector": [WAVE_SEA_FROM, WAVE_SEA_TO]},
            # ზღვრები ერთ ადგილას: index.html მათ აქედან კითხულობს, ამიტომ
            # backend-სა და frontend-ს შორის აცდენა აღარ შეიძლება.
            "thresholds":     dict(THRESHOLDS),
        },
        "current": {k: now.get(k, v) for k, v in {
            "time": "", "wind_speed": 0, "wind_speed_raw": None, "wind_gusts": 0, "wind_gusts_raw": None, "crane_risk": False, "vessel_risk": False, "front_risk": False, "mta_wave": None,
            "wind_direction": 0, "wave_height": 0, "precipitation": 0,
            # ⚠ 2026-12-11: ეს სამი ველი current-ში არ გადადიოდა — Telegram-ის
            #   მიმდინარე ბლოკში თოვლი არ ჩანდა, ტალღის მინიშნებაში კი კოეფიციენტი.
            "wave_height_raw": None, "wave_factor": None, "precip_type": None, "crane_gust": None,
            "visibility_km": 10, "wave_period": 0, "wave_direction": 0,
            "swell_height": 0, "swell_period": 0, "swell_direction": 0,
            "wind_wave_height": 0,
            "water_temp": 0, "current_speed": 0, "air_temp": None,
            "feels_like": None,
            "status": "operational", "alerts": [], "alerts_en": [], "wave_restricted": False,
            "wind_spread": 0, "confidence": "unknown", "source_count": 0,
            "dir_agreement": 1.0, "dir_fallback": False,
            "precip_sources": 0,
            "precip_total": 0,
            "precip_agreement": 0,
            "wave_estimated": False, "gust_estimated": False,
            "wave_max": 0, "wave_min": 0, "wave_sources": 0,
            "wave_copernicus": None,
            "visibility_min": 10, "vis_estimated": False,
            "humidity": None, "dew_point": None, "pressure": None,
            "thunderstorm": False,
        }.items()},
        "summary_24h": {
            # ფანჯრის საზღვრები ᲐᲨᲙᲐᲠᲐᲓ — რომ მომხმარებელმა იცოდეს,
            # რომელ პერიოდს ეხება რიცხვები (აუდიტის რეკომენდაცია).
            "window_start":      (w24[0].get("time") if w24 else None),
            "window_end":        (w24[-1].get("time") if w24 else None),
            "window_hours":      len(w24),
            "max_wave_height":   _r(max((h["wave_height"] for h in w24), default=0)),
            "max_wind_gusts":    _r(max((h["wind_gusts"]  for h in w24), default=0)),
            # ─── ნალექი (დაემატა 2026-08-17) ───
            # აქამდე დღიური შეჯამება ნალექს საერთოდ არ ასახავდა: 22 მმ ღამის
            # განმავლობაში სრულიად უხილავი რჩებოდა. ეზოს დატბორვისა და
            # დრენაჟისთვის ჯამი უფრო მნიშვნელოვანია, ვიდრე პიკური სიჩქარე,
            # თან მოდელები ჯამს უკეთ იჭერენ, ვიდრე მყისიერ ინტენსივობას.
            "total_precip_24h":  _r(sum((h.get("precipitation") or 0) for h in w24)),
            "max_precip_rate":   _r(max((h.get("precipitation") or 0 for h in w24), default=0)),
            "rain_hours":        sum(1 for h in w24 if (h.get("precipitation") or 0) >= 0.1),
            "min_visibility":    _r(min((h.get("visibility_km") or 99 for h in w24), default=99)),
            # შეზღუდვების საათები — 48-საათიან ფანჯარაზე, მიმდინარედან წინ
            "suspended_hours":   susp,
            "warning_hours":     warn,
            "operational_hours": max(0, len(w48) - susp - warn),
            "forward_hours":     len(w48),
            "restricted_hours":  {"vessel": vessel},
            "overall_status":    ("suspended" if susp else "vessel" if vessel
                                  else "operational"),
        },
        "mta_advisory": load_mta_advisory(),
        "forecast": consensus,
        "daily":    daily or [],
        # per-model ნედლი მნიშვნელობები მიმდინარე საათზე — ისტორიული
        # ვალიდაციისთვის (git-ის ისტორია ქმნის ბაზას). ლოგიკაზე გავლენა არ აქვს.
        "models_now": models_now or {},
    }


# ═══════════════════════════════════════════════════════════════
#  7.  მთავარი
# ═══════════════════════════════════════════════════════════════

def _run_notifiers(output: dict):
    """Telegram შეტყობინებები — თითოეული ცალკე დაცული.

    ⚠ 2026-12-01: ადრე ერთის გამონაკლისი (მაგ. ფორმატირებაში) მთელ
      გაშვებას აგდებდა: data.json და ქეშები არ აიტვირთებოდა, MTA-ს
      ბიჯები არ ეშვებოდა, ხოლო უკვე გაგზავნილი სტატუსის ცვლილება
      მომდევნო საათში მეორედ მიდიოდა (ქეში commit-ში არ მოხვდა).
    """
    for notify in (send_telegram, send_sos_alert, send_squall_alert,
                   send_digest_telegram, send_shift_handover_telegram):
        try:
            notify(output)
        except Exception as e:
            log.exception(f"{notify.__name__} ჩავარდა — დანარჩენი გრძელდება")
            send_failure_alert(
                f"⚠️ <b>ფოთის პორტი — შეტყობინება ვერ გაიგზავნა</b>\n"
                f"<code>{html.escape(notify.__name__)}: "
                f"{html.escape(f'{type(e).__name__}: {e}')}</code>\n"
                f"პორტალის მონაცემები განახლდა."
            )


THROTTLE_MINUTES = 30


def _minutes_since_last_update():
    """data.json-ის meta.last_update-დან გასული წუთები. თუ ფაილი არ არსებობს/არასწორია — None."""
    try:
        with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
            existing = json.load(f)
        last_str = existing.get("meta", {}).get("last_update")
        if not last_str:
            return None
        last_dt = datetime.strptime(last_str, "%Y-%m-%d %H:%M").replace(tzinfo=TBILISI_TZ)
        delta = datetime.now(TBILISI_TZ) - last_dt
        return delta.total_seconds() / 60
    except Exception:
        return None


def main():
    log.info(f"══ {LOCATION['name']} — კონსენსუს ბექენდი (48h) ══")

    # Throttle — ორმაგი გაშვებისგან დაცვა (cron-job.org-ის განმეორებითი
    # დარტყმა, ხელით გაშვება ავტომატურთან ერთად). ორმაგ გაშვებას ორმაგი
    # digest და ზედმეტი commit მოჰყვება.
    #
    # ⚠ 2026-10-01: workflow ახლა მხოლოდ `workflow_dispatch`-ით ეშვება, ამიტომ
    #   ძველი `FORCE_REFRESH = (event == workflow_dispatch)` ყოველთვის true
    #   იყო და დაცვა საერთოდ არ მუშაობდა. ახლა FORCE_REFRESH ცალკე input-ია.
    #   ზღვარი 55-დან 30 წუთამდეა დაწეული: საათობრივი გაშვება რიგში
    #   დაყოვნებისას 55 წუთზე ადრეც შეიძლება მოვიდეს და მთელი საათი
    #   დაიკარგებოდა; ორმაგი გაშვება კი რამდენიმე წუთის სხვაობით ხდება.
    force_refresh = os.environ.get("FORCE_REFRESH", "").lower() == "true"
    minutes_since = _minutes_since_last_update()
    if minutes_since is not None and minutes_since < THROTTLE_MINUTES:
        if not force_refresh:
            log.info(f"ბოლო განახლება {minutes_since:.0f} წუთის წინ მოხდა — ნაადრევია, ამ ციკლს გამოვტოვებ.")
            return
        log.info(f"FORCE_REFRESH — throttle-ს გამოვტოვებ ({minutes_since:.0f} წუთის წინ).")

    sources_used = []

    try:
        # ═══ FAULT-TOLERANT SOURCE GATHERING ═══
        # ყოველი წყარო დამოუკიდებლად იჭერება — ერთის ჩავარდნა სხვებს არ ჩააგდებს.
        # Open-Meteo-ს მთლიანი მიუწვდომლობა (domain down/IP block) არ ჩააგდებს
        # pipeline-ს — yr.no, Stormglass, OWM საკმარისია კონსენსუსისთვის.

        # ── Open-Meteo ატმოსფეროული (ოთხი მოდელი ერთი domain-იდან) ──
        raw_best   = fetch_open_meteo_atmosphere("best_match")
        atmo_best  = parse_open_meteo_atmosphere(raw_best)  if raw_best  else None
        if atmo_best:  sources_used.append("Open-Meteo/best_match")

        raw_gfs    = fetch_open_meteo_atmosphere("gfs_seamless")
        atmo_gfs   = parse_open_meteo_atmosphere(raw_gfs)   if raw_gfs   else None
        if atmo_gfs:   sources_used.append("Open-Meteo/GFS")

        raw_icon   = fetch_open_meteo_atmosphere("icon_eu")
        atmo_icon  = parse_open_meteo_atmosphere(raw_icon)  if raw_icon  else None
        if atmo_icon:  sources_used.append("Open-Meteo/ICON-EU")

        raw_ecmwf  = fetch_open_meteo_atmosphere("ecmwf_ifs")
        atmo_ecmwf = parse_open_meteo_atmosphere(raw_ecmwf) if raw_ecmwf else None
        if atmo_ecmwf: sources_used.append("Open-Meteo/ECMWF")

        raw_marine = fetch_open_meteo_marine()
        marine     = parse_open_meteo_marine(raw_marine) if raw_marine else None
        if marine:     sources_used.append("Open-Meteo/Marine")

        # ── DWD wave მოდელები (observation-only, კონსენსუსში არ მონაწილეობს) ──
        raw_wave_models = fetch_wave_models()
        wave_models     = parse_wave_models(raw_wave_models) if raw_wave_models else {}
        if wave_models:
            sources_used.append(f"WaveModels/{'+'.join(wave_models.keys())} (obs)")

        # ── დამოუკიდებელი წყაროები (სხვა domain-ები — ვარდება ცალ-ცალკე) ──
        raw_yr     = fetch_yr_no()
        yr_no      = parse_yr_no(raw_yr) if raw_yr else None
        if yr_no:      sources_used.append("yr.no/MET Norway")

        raw_sg     = fetch_stormglass()
        stormglass = parse_stormglass(raw_sg) if raw_sg else None
        if stormglass: sources_used.append("Stormglass.io")

        raw_owm    = fetch_openweathermap()
        owm        = parse_openweathermap(raw_owm) if raw_owm else None
        if owm:        sources_used.append("OpenWeatherMap")

        # ── კონსენსუსი — მხოლოდ გადარჩენილი წყაროებით ──
        # atmo_best ამ ეტაპზე შეიძლება None-ი იყოს (Open-Meteo down) —
        # compute_consensus მის გარეშეც ფუნქციონირებს, თუ სხვა წყარო მაინც არსებობს.
        atmo_sources = [x for x in [atmo_best, atmo_gfs, atmo_icon, atmo_ecmwf, yr_no] if x]
        if not atmo_sources:
            # ⚠ 2026-09-16 აუდიტი: აქ `sys.exit(1)` იძახებოდა, `except
            #   SystemExit: raise` კი მას გამონაკლისების დამჭერს ასცდენდა —
            #   ანუ ᲧᲕᲔᲚᲐᲖᲔ ᲙᲠᲘᲢᲘᲙᲣᲚᲘ ᲩᲐᲕᲐᲠᲓᲜᲐ ᲣᲮᲛᲝ ᲠᲩᲔᲑᲝᲓᲐ.
            #   გაფრთხილება ახლა გასვლამდე იგზავნება.
            log.error("კრიტიკული: ყველა ატმოსფეროული წყარო (Open-Meteo + yr.no) მიუწვდომელია.")
            log.error("sources_used=%s — pipeline ჩერდება.", sources_used)
            send_failure_alert(
                "🚨 <b>ფოთის პორტი — ყველა ატმოსფერული წყარო მიუწვდომელია</b>\n"
                f"მცდელობა: Open-Meteo (best/GFS/ICON/ECMWF), yr.no\n"
                f"მიღებული: <code>{html.escape(', '.join(sources_used) or '—')}</code>\n"
                "მონაცემები გაჩერებულია ბოლო წარმატებულ მნიშვნელობაზე."
            )
            sys.exit(1)

        # compute_consensus-ს atmo_best-ად ვაძლევთ პირველ ხელმისაწვდომ ატმოსფეროულ წყაროს
        # ⚠ 2026-09-16 აუდიტი: `effective_best`-ად სხვა წყაროს გადასვლისას
        #   ის ᲝᲠᲘ ᲡᲐᲮᲔᲚᲘᲗ ხვდებოდა აუზში — საკუთარითაც და best-ითაც.
        #   ერთი yr.no იძლეოდა source_count=2 და confidence=high.
        #   ახლა დროის ღერძი და წყაროთა აუზი გამიჯნულია: best-ის
        #   როლში გადასული წყარო საკუთარი სახელიდან ამოდის.
        effective_best  = atmo_best or atmo_ecmwf or atmo_gfs or atmo_icon or yr_no
        _dup = (effective_best is not atmo_best)
        effective_ecmwf = None if (_dup and effective_best is atmo_ecmwf) else atmo_ecmwf
        effective_gfs   = None if (_dup and effective_best is atmo_gfs)   else atmo_gfs
        effective_icon  = None if (_dup and effective_best is atmo_icon)  else atmo_icon
        if _dup:
            log.warning("best_match მიუწვდომელია — მის როლში გადავიდა სხვა "
                        "წყარო; დუბლირება მოხსნილია (source_count არ იბერება)")

        # ─── დროის ღერძის გასწორება (კრიტიკული) ───
        # ყველა წყარო ერთსა და იმავე დროის ღერძზე გადმოგვაქვს — ინდექსით
        # გასწორება yr.no-სა და OWM-ს გაშვების საათის ტოლი სიდიდით ანაცვლებდა.
        _ref = effective_best
        effective_best  = _align_to(_ref, effective_best)
        effective_gfs   = _align_to(_ref, effective_gfs)
        effective_icon  = _align_to(_ref, effective_icon)
        effective_ecmwf = _align_to(_ref, effective_ecmwf)
        yr_no       = _align_to(_ref, yr_no)
        marine      = _align_to(_ref, marine)
        stormglass  = _align_to(_ref, stormglass)
        owm         = _align_to(_ref, owm)
        # models_now-იც იმავე გასწორებულ სიებს იყენებს
        atmo_best   = _align_to(_ref, atmo_best)
        atmo_gfs    = _align_to(_ref, atmo_gfs)
        atmo_icon   = _align_to(_ref, atmo_icon)
        atmo_ecmwf  = _align_to(_ref, atmo_ecmwf)
        # Copernicus — ცალკე pipeline-ის შედეგი; იმავე ღერძზე გასწორება
        copernicus = _align_to(_ref, load_copernicus())
        log.info("დროის ღერძი გასწორებულია (timestamp-based alignment) ✓")

        om_down = all(x is None for x in [atmo_best, atmo_gfs, atmo_icon, atmo_ecmwf])
        if om_down:
            log.warning("⚠️  Open-Meteo მთლიანად მიუწვდომელია — კონსენსუსი yr.no + Stormglass + OWM-ით")

        log.info(f"კონსენსუსი: {len(sources_used)} წყარო — {sources_used}")
        consensus = compute_consensus(effective_best, effective_gfs, effective_icon, effective_ecmwf,
                                      marine, stormglass, yr_no, owm,
                                      wave_models=wave_models,
                                      copernicus=copernicus)
        # ⚠ data.json-ის გადაწერამდე: seed წინა გაშვების ფაილიდან იკითხება
        _apply_wave_hysteresis(consensus, seed=_wave_hold_seed(consensus))
        _apply_front_risk(consensus)
        _apply_mta_wave_risk(consensus, _mta_wave_obs())

        raw_daily        = fetch_open_meteo_daily()
        daily_atmo       = parse_open_meteo_daily(raw_daily) if raw_daily else []
        raw_marine_daily = fetch_open_meteo_marine_daily()
        daily_marine     = parse_marine_daily(raw_marine_daily) if raw_marine_daily else []
        daily            = build_daily_summary(daily_atmo, daily_marine) if daily_atmo else []
        if daily:
            log.info(f"კვირის ხედი: {len(daily)} დღე ✓")
        else:
            log.warning("კვირის ხედი ✗ — daily მონაცემები მიუწვდომელია (forecast/daily ველი ცარიელია)")

        # per-model snapshot მიმდინარე საათზე (ისტორიული ვალიდაციისთვის)
        try:
            snap_idx  = _current_hour_index(consensus)
            models_now = _model_snapshot(
                atmo_best, atmo_gfs, atmo_icon, atmo_ecmwf,
                yr_no, marine, stormglass, snap_idx,
                wave_models=wave_models, copernicus=copernicus
            )
        except Exception as e:
            log.warning(f"models_now snapshot ✗ — {e}")
            models_now = {}

        output = build_output(consensus, sources_used, daily, models_now)

        with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
            json.dump(output, f, ensure_ascii=False, indent=2)

        _run_notifiers(output)

        s = output["summary_24h"]
        log.info("══ შედეგი ══")
        log.info(f"  წყაროები:    {', '.join(sources_used)}")
        log.info(f"  ტალღა მაქს:  {s['max_wave_height']} მ")
        log.info(f"  დაქროლვა მაქს: {s['max_wind_gusts']} მ/წმ")
        log.info(f"  ნალექი 24სთ: {s['total_precip_24h']} მმ "
                 f"({s['rain_hours']}სთ, პიკი {s['max_precip_rate']} მმ/სთ)")
        log.info(f"  ხილვადობა მინ: {s['min_visibility']} კმ")
        log.info(f"  შეჩერება:    {s['suspended_hours']}h / {len(consensus)}h")
        log.info(f"  სტატუსი:     {s['overall_status'].upper()}")
        log.info(f"  ✓ {OUTPUT_FILE}")

    except SystemExit:
        raise
    except Exception as e:
        log.exception("მოულოდნელი შეცდომა fetch.py-ში")
        send_failure_alert(
            f"🚨 <b>ფოთის პორტი — განახლება ჩავარდა (გამონაკლისი)</b>\n"
            # ⚠ escape აუცილებელია: parse_mode=HTML-ში გამონაკლისის ტექსტის
            #   `<` (მაგ. "'<' not supported between...") Telegram-ს 400-ით
            #   აგდებდა და სწორედ ეს, ყველაზე მნიშვნელოვანი შეტყობინება იკარგებოდა.
            f"<code>{html.escape(f'{type(e).__name__}: {e}')}</code>\n"
            f"მონაცემები გაჩერებულია ბოლო წარმატებულ მნიშვნელობაზე."
        )
        sys.exit(1)


# ─────────────────────────────────
def _safe(lst, i, scale=1.0, default=0.0):
    try:
        v = lst[i]
        return round(v * scale, 3) if v is not None else default
    except (IndexError, TypeError):
        return default

def _r(v, n=2):
    return round(v, n)
# ─────────────────────────────────

if __name__ == "__main__":
    if "--advisory-only" in sys.argv:
        refresh_mta_advisory_only()
    else:
        main()
