"""რეგრესიული ტესტები — კონსენსუსი, სტატუსი, MTA-ს მიღება.

გაშვება:  python -m unittest discover -s tests
"""

import email
from datetime import datetime, timedelta
import os
import pathlib
import re
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import fetch          # noqa: E402
import fetch_mta      # noqa: E402
import mta_ingest     # noqa: E402
import mta_parser     # noqa: E402


def _hours(n, start=0, **fields):
    return [{"time": f"2026-10-01T{start + i:02d}:00", **fields} for i in range(n)]


class ComputeStatusTest(unittest.TestCase):
    def test_ladder(self):
        T = fetch.THRESHOLDS
        self.assertEqual(fetch._compute_status(1, 2, 0.2, 10)[0], "operational")
        # ბორნის საფეხური მოხსნილია (2026-10-13): 10–17 მ/წმ — სტანდარტული რეჟიმი
        self.assertNotIn("wind_barge", T)
        self.assertEqual(fetch._compute_status(5, 12.0, 0.2, 10)[0], "operational")
        self.assertEqual(fetch._compute_status(5, 16.9, 0.2, 10)[0], "operational")
        self.assertEqual(fetch._compute_status(5, T["wind_vessel"], 0.2, 10)[0], "vessel")
        self.assertEqual(fetch._compute_status(5, T["wind_suspended"], 0.2, 10)[0], "suspended")
        # ტალღა მხოლოდ გემების მანევრირებას ზღუდავს, ამწეებს არ აჩერებს (2026-12-07)
        self.assertEqual(fetch._compute_status(1, 2, T["wave_height"], 10)[0], "vessel")
        # 2026-12-11: ზღვარი რეალურ (კალიბრირებულ) ტალღაზეა: 2.1 მ (ნედლი 1.5 × 1.4)
        self.assertEqual(fetch._compute_status(1, 2, 1.95, 10)[0], "operational")
        self.assertEqual(fetch._compute_status(1, 2, 2.2, 10)[0], "vessel")
        self.assertEqual(fetch._compute_status(1, 2, 4.0, 10)[0], "vessel")
        self.assertEqual(fetch._compute_status(1, 25.0, 4.0, 10)[0], "suspended")   # ქარი — კი

    def test_vessel_fog_limit_2026_10_08(self):
        # 08.10: 140 მ, მანევრირება შეჩერდა; 20.09: ~350 მ, გრძელდებოდა
        self.assertEqual(fetch._compute_status(3, 5, 0.2, 11.68, vis_min=0.14)[0], "vessel")
        self.assertEqual(fetch._compute_status(3, 5, 0.2, 11.0, vis_min=0.35)[0], "operational")
        self.assertEqual(fetch._compute_status(3, 5, 0.2, 11.0, vis_min=0.997)[0], "operational")

    def test_fog_uses_worst_source(self):
        st, _ = fetch._compute_status(1, 2, 0.2, 11.0, vis_min=0.10)
        self.assertEqual(st, "vessel")
        st, _ = fetch._compute_status(1, 2, 0.2, 11.0, vis_min=0.05)
        self.assertEqual(st, "suspended")


class HelpersTest(unittest.TestCase):
    def test_align_to_by_timestamp(self):
        ref = _hours(4)
        src = [{"time": "2026-10-01T02:00", "v": 2}, {"time": "2026-10-01T03:00", "v": 3}]
        out = fetch._align_to(ref, src)
        self.assertEqual([h.get("v") for h in out], [None, None, 2, 3])

    def test_wavg_skips_missing(self):
        a = [{"x": 10.0}]
        b = [{"x": None}]
        self.assertEqual(fetch._wavg([(a, 0.5), (b, 0.5)], 0, "x"), 10.0)


class StormglassTest(unittest.TestCase):
    def test_missing_wind_is_none_not_zero(self):
        raw = {"hours": [{"time": "2026-10-01T00:00:00+00:00",
                          "waveHeight": {"sg": 0.8}}]}
        h = fetch.parse_stormglass(raw)[0]
        self.assertIsNone(h["wind_speed"])
        self.assertIsNone(h["wind_gusts"])
        self.assertIsNone(h["wind_direction"])
        self.assertEqual(h["wave_height"], 0.8)
        self.assertEqual(h["time"], "2026-10-01T04:00")   # UTC → თბილისი

    def test_missing_wind_does_not_drag_average_down(self):
        best = _hours(2, wind_speed=10.0, wind_gusts=12.0, wind_direction=270.0,
                      precipitation=0.0, visibility_km=10.0)
        sg = _hours(2, wind_speed=None, wind_gusts=None, wind_direction=None,
                    wave_height=0.5)
        # ელიტური აუზი ცარიელია → დეგრადირებული რეჟიმი, სადაც SG მონაწილეობს
        out = fetch.compute_consensus(best, None, None, None, None, sg, None, None)
        self.assertEqual(out[0]["wind_pool"], "degraded")
        self.assertEqual(out[0]["wind_speed_raw"], 10.0)
        self.assertEqual(out[0]["source_count"], 1)


class ConsensusTest(unittest.TestCase):
    def test_duplicate_source_counted_once(self):
        src = _hours(2, wind_speed=5.0, wind_gusts=7.0, wind_direction=90.0,
                     precipitation=0.0, visibility_km=10.0)
        out = fetch.compute_consensus(src, None, None, src, None, None, None, None)
        self.assertEqual(out[0]["source_count"], 1)

    def test_identical_values_from_two_models_counted_once(self):
        # best_match ხშირად ICON-EU-ს ზუსტ ასლს აბრუნებს (სხვადასხვა სია)
        rec = dict(wind_speed=3.0, wind_gusts=4.5, wind_direction=69.0,
                   precipitation=1.0, visibility_km=11.66, air_temp=13.7)
        best, icon = _hours(1, **rec), _hours(1, **rec)
        gfs = _hours(1, **{**rec, "wind_speed": 4.5, "precipitation": 0.0})
        out = fetch.compute_consensus(best, gfs, icon, None, None, None, None, None)
        self.assertEqual(out[0]["precip_total"], 2)       # best + gfs, icon არა
        self.assertEqual(out[0]["precip_agreement"], 63)  # 0.22 / (0.22 + 0.13)

    def test_different_values_both_counted(self):
        base = dict(wind_speed=3.0, wind_gusts=4.5, wind_direction=69.0,
                    precipitation=1.0, visibility_km=11.66, air_temp=13.7)
        best = _hours(1, **base)
        icon = _hours(1, **{**base, "air_temp": 13.6})
        out = fetch.compute_consensus(best, None, icon, None, None, None, None, None)
        self.assertEqual(out[0]["precip_total"], 2)

    def test_output_carries_thresholds(self):
        src = _hours(2, wind_speed=5.0, wind_gusts=7.0, wind_direction=90.0,
                     precipitation=0.0, visibility_km=10.0)
        cons = fetch.compute_consensus(src, None, None, None, None, None, None, None)
        with mock.patch.object(fetch, "load_mta_advisory", return_value=None):
            out = fetch.build_output(cons, ["x"])
        self.assertEqual(out["meta"]["thresholds"], fetch.THRESHOLDS)


class MainTest(unittest.TestCase):
    def test_throttle_skips_recent_run(self):
        with mock.patch.dict(os.environ, {"FORCE_REFRESH": "false"}), \
             mock.patch.object(fetch, "_minutes_since_last_update", return_value=10), \
             mock.patch.object(fetch, "fetch_open_meteo_atmosphere") as fo:
            fetch.main()
        fo.assert_not_called()

    def test_regular_hour_not_throttled(self):
        # საათობრივი გაშვება რიგში დაყოვნებისას 55 წუთზე ადრეც მოდის
        with mock.patch.dict(os.environ, {"FORCE_REFRESH": "false"}), \
             mock.patch.object(fetch, "_minutes_since_last_update", return_value=52), \
             mock.patch.object(fetch, "fetch_open_meteo_atmosphere",
                               side_effect=RuntimeError("stop")) as fo, \
             mock.patch.object(fetch, "send_failure_alert"):
            with self.assertRaises(SystemExit):
                fetch.main()
        fo.assert_called()

    def test_failure_alert_is_html_escaped(self):
        sent = []
        with mock.patch.object(fetch, "_minutes_since_last_update", return_value=None), \
             mock.patch.object(fetch, "fetch_open_meteo_atmosphere",
                               side_effect=TypeError("'<' not supported between <a> & b")), \
             mock.patch.object(fetch, "send_failure_alert", side_effect=sent.append):
            with self.assertRaises(SystemExit):
                fetch.main()
        self.assertEqual(len(sent), 1)
        self.assertIn("&#x27;&lt;&#x27; not supported between &lt;a&gt; &amp; b", sent[0])
        self.assertNotIn("<a>", sent[0])


def _hdr(subject, msg_id, sender="flow@example.com"):
    return email.message_from_string(
        f"Subject: {subject}\nMessage-ID: {msg_id}\nFrom: Flow <{sender}>\nDate: x\n\n")


class MtaSelectionTest(unittest.TestCase):
    def test_cap_applies_only_to_unseen(self):
        # 70 უკვე დამუშავებული ძველი + 5 ახალი: ძველი ლოგიკა ახლებამდე ვერ აღწევდა
        headers = [(str(i).encode(), _hdr("MTA — ბიულეტენი", f"<m{i}>")) for i in range(75)]
        seen = {f"<m{i}>" for i in range(70)}
        cands, skipped, rejected = fetch_mta.select_candidates(headers, seen, set())
        self.assertEqual([c[1] for c in cands], [f"<m{i}>" for i in range(70, 75)])
        self.assertEqual(skipped, 70)
        self.assertEqual(rejected, [])

    def test_sender_allowlist(self):
        headers = [(b"1", _hdr("MTA — a", "<a>", "flow@example.com")),
                   (b"2", _hdr("MTA — b", "<b>", "evil@example.org")),
                   (b"3", _hdr("სხვა", "<c>", "flow@example.com"))]
        cands, _, rejected = fetch_mta.select_candidates(
            headers, set(), {"flow@example.com"})
        self.assertEqual([c[1] for c in cands], ["<a>"])
        self.assertEqual(rejected, [("MTA — b", "evil@example.org")])

    def test_fetch_headers_parses_imap_response(self):
        mail = mock.Mock()
        mail.fetch.return_value = ("OK", [
            (b"2 (BODY[HEADER.FIELDS (SUBJECT DATE MESSAGE-ID FROM)] {30}",
             b"Subject: MTA b\r\nMessage-ID: <b>\r\n\r\n"), b")",
            (b"1 (BODY[HEADER.FIELDS (SUBJECT DATE MESSAGE-ID FROM)] {30}",
             b"Subject: MTA a\r\nMessage-ID: <a>\r\n\r\n"), b")",
        ])
        out = fetch_mta.fetch_headers(mail, [b"1", b"2"])
        self.assertEqual([(n, h["Message-ID"]) for n, h in out], [(b"1", "<a>"), (b"2", "<b>")])
        self.assertIn("PEEK", mail.fetch.call_args[0][1])

    def test_message_key_without_id_is_stable(self):
        m = email.message_from_string("Subject: MTA\nDate: Mon\n\n")
        self.assertEqual(fetch_mta.message_key(m, "MTA"), fetch_mta.message_key(m, "MTA"))
        self.assertTrue(fetch_mta.message_key(m, "MTA").startswith("noid-"))


class MtaParserTest(unittest.TestCase):
    def test_num_accepts_comma_decimals(self):
        self.assertEqual(mta_parser._num("20,2"), 20.2)
        self.assertEqual(mta_parser._num("1015,5"), 1015.5)
        self.assertEqual(mta_parser._num("1,5-2,0"), (1.5, 2.0))
        self.assertEqual(mta_parser._num("155-225"), (155.0, 225.0))
        self.assertEqual(mta_parser._num("ცვალებადი"), "ცვალებადი")
        self.assertIsNone(mta_parser._num("  "))


# ─── MTA-ს საშტორმო: რეალური ტექსტები (14/7539, 14/7543, 14/7588) ───
FOG_TXT = """№ 14/7539
საშტორმო გაფრთხილება
ფოთი-ყულევის აკვატორიაში მომდევნო 2-3 საათში შენარჩუნდება ნისლი,
STORM WARNING
In the area of Poti-Kulevi In the next 2-3 hours will be remained fog. time to time heavi fog. visibility 0.1-0.5 miles.
A.W. Poti - visibility 200 meter.
kulevi- 10 miles.
14.09.26წ. 07სთ20წთ.
სინოპტიკოსი"""

FOG_CANCEL_TXT = """№ 14/7543
საშტორმო გაფრთხილება №14/7539 ის გაუქმება.
STORM WARNING №14/7539 Cancelation
In the area of Poti-Kulevi the storm warning № 14/7539 is canceled.
a.w. Poti-Kulevi visibility -10 miles.
14.09.26წ. 10:00სთ.
სინოპტიკოსი"""

WIND_TXT = """№ 14/7588
STORM WARNING
In the area of Poti-Kulevi will be maintained sea 3-4/ 4 state (W.H 80-180/ 125-250cm). Wind NW/W
6-11 m/sec, with ocasionally gusts 12-15 m/sec.
A.W. (Poti)- SW 4-5 m/sec.
(Kulevi) - S 3-4 m/sec.
Sea 3-4 (w.h. 106-139 cm.).
15.09.26 წ. 18:35 სთ.
სინოპტიკოსი"""


def _fake_pdf(text):
    page = mock.Mock()
    page.extract_text.return_value = text
    page.extract_tables.return_value = []
    pdf = mock.MagicMock()
    pdf.__enter__.return_value.pages = [page]
    return pdf


class MtaStormParserTest(unittest.TestCase):
    def _parse(self, text, subject):
        with mock.patch.object(mta_parser.pdfplumber, "open", return_value=_fake_pdf(text)):
            return mta_parser.parse_mta_pdf("x.pdf", subject)

    def test_fog_warning_is_not_empty(self):
        # 10.10: ნისლის საშტორმო `poti: {}`-ად იწერებოდა
        r = self._parse(FOG_TXT, "საშტორმო გაფრთხილება")
        self.assertEqual(r["type"], "storm_warning")
        self.assertEqual(r["phenomena"], ["fog"])
        self.assertEqual(r["forecast"]["vis_km"], (0.185, 0.926))
        self.assertEqual(r["poti"]["vis_km"], 0.2)
        self.assertEqual((r["date"], r["time"]), ("14/09/2026", "07:20"))
        self.assertIn("visibility 200 meter", r["text_eng"])

    def test_cancel_with_number_sign(self):
        r = self._parse(FOG_CANCEL_TXT, "საშტორმო გაფრთხილების გაუქმება")
        self.assertEqual(r["type"], "storm_cancel")
        self.assertEqual(r["cancels"], "14/7539")
        self.assertEqual(r["bulletin_no"], "14/7543")
        self.assertEqual((r["date"], r["time"]), ("14/09/2026", "10:00"))

    def test_wind_warning_alternate_format(self):
        r = self._parse(WIND_TXT, "საშტორმო გაფრთხილება")
        self.assertEqual(r["forecast"]["wind_range"], (6.0, 11.0))
        self.assertEqual(r["forecast"]["gust_max"], 15.0)
        self.assertEqual(r["forecast"]["wave_cm"], (80.0, 250.0))
        self.assertEqual(r["poti"]["wind_range"], (4.0, 5.0))
        self.assertEqual(r["phenomena"], ["wind", "sea"])


class MtaIngestStormTest(unittest.TestCase):
    CANCEL = "საშტორმო_გაფრთხილება_ფოთი_№_14.7539_გაუქმება_14.09.2026წ._10.00_სთ..pdf"
    WARN = "საშტორმო_გაფრთხილება_ფოთი_№_14.8347_10.10.2026წ._05.40_სთ..pdf"

    def test_cancel_routed_by_filename(self):
        self.assertEqual(mta_ingest._subject_from_name(self.CANCEL),
                         "საშტორმო გაფრთხილების გაუქმება")
        self.assertEqual(mta_ingest._subject_from_name(self.WARN), "საშტორმო გაფრთხილება")

    def test_dt_from_name(self):
        self.assertEqual(mta_ingest._dt_from_name(self.WARN), ("10/10/2026", "05:40"))
        self.assertEqual(mta_ingest._dt_from_name(
            "საშტორმო_გაფრთხილება_ფოთი_№_14.7829_23.09.2026წ._შეცვლა_14.05სთ..pdf"),
            ("23/09/2026", "14:05"))

    def test_repair_legacy_entries_idempotent(self):
        log = {"entries": [
            {"type": "storm_warning", "source_file": self.WARN, "bulletin_no": "14/8347"},
            {"type": "storm_warning", "source_file": self.CANCEL, "bulletin_no": "14/7539"},
        ]}
        self.assertGreater(mta_ingest._repair_storm_entries(log), 0)
        w, c = log["entries"]
        self.assertEqual((w["type"], w["date"], w["time"]), ("storm_warning", "10/10/2026", "05:40"))
        self.assertEqual((c["type"], c["cancels"], c["bulletin_no"]), ("storm_cancel", "14/7539", None))
        self.assertEqual(mta_ingest._repair_storm_entries(log), 0)


class StormAdvisoryTest(unittest.TestCase):
    WARN = {"type": "storm_warning", "bulletin_no": "14/7539", "date": "14/09/2026",
            "time": "07:20", "phenomena": ["fog"],
            "forecast": {"vis_km": [0.185, 0.926]}, "poti": {"vis_km": 0.2}}
    CANCEL = {"type": "storm_cancel", "cancels": "14/7539", "date": "14/09/2026", "time": "10:00"}

    @staticmethod
    def _at(s):
        from datetime import datetime
        return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=fetch.TBILISI_TZ)

    def test_active_until_cancelled(self):
        E = [self.WARN, self.CANCEL]
        a = fetch._storm_advisory(E, self._at("2026-09-14 08:00"))
        self.assertEqual(a["kind"], "storm")
        self.assertEqual(a["issued"], "2026-09-14 07:20")
        self.assertEqual(a["notes"], ["საშტორმო გაფრთხილება: ნისლი",
                                      "ხილვადობა 185–926 მ", "ფოთი ფაქტობრივად 200 მ"])
        self.assertIsNone(fetch._storm_advisory(E, self._at("2026-09-14 10:05")))

    def test_expires_without_cancel(self):
        # ვადა არ წერია და გაუქმება არ მოსულა — 48 სთ სათადარიგო ლიმიტი
        self.assertIsNotNone(fetch._storm_advisory([self.WARN], self._at("2026-09-15 20:00")))
        self.assertIsNone(fetch._storm_advisory([self.WARN], self._at("2026-09-16 08:00")))

    def test_explicit_validity_keeps_banner(self):
        # 14/8372: 09:55-ზე, "until the second half of October 13" — 12 სთ-ში არ უნდა გაქრეს
        w = {"type": "storm_warning", "bulletin_no": "14/8372", "date": "11/10/2026",
             "time": "09:55", "phenomena": ["wind"], "valid_until": "2026-10-13 23:59",
             "forecast": {"wind_range": [10, 15], "gust_max": 28}, "poti": {"wind_range": [12, 16]}}
        a = fetch._storm_advisory([w], self._at("2026-10-11 23:00"))
        self.assertEqual(a["valid_until"], "2026-10-13 23:59")
        self.assertIn("ქარი 10–15 მ/წმ, დაქროლვა 28", a["notes"])
        self.assertIsNone(fetch._storm_advisory([w], self._at("2026-10-14 03:00")))

    def test_other_area_ignored(self):
        w = {**self.WARN, "area": "batumi"}
        self.assertIsNone(fetch._storm_advisory([w], self._at("2026-09-14 08:00")))

    def test_advisory_only_updates_banner(self):
        import json, tempfile
        with tempfile.TemporaryDirectory() as d:
            out, lg = os.path.join(d, "data.json"), os.path.join(d, "mta_log.json")
            json.dump({"meta": {}, "mta_advisory": None}, open(out, "w"))
            json.dump({"entries": [self.WARN]}, open(lg, "w"))
            with mock.patch.object(fetch, "OUTPUT_FILE", out), \
                 mock.patch.object(fetch, "MTA_LOG_FILE", lg), \
                 mock.patch.object(fetch, "datetime", wraps=fetch.datetime) as dt:
                dt.now.return_value = self._at("2026-09-14 08:00")
                fetch.refresh_mta_advisory_only()
            adv = json.load(open(out))["mta_advisory"]
            self.assertEqual(adv["bulletin"], "14/7539")


class StormWindParserTest(unittest.TestCase):
    TXT = ("In the area of Poti-Kulevi, easterly winds of 10-15 m/s will persist until the "
           "second half of October 13, 2026, with occasional gusts of 23-28 m/s. "
           "A.W (Poti) Wind- Easterly 12-16 m/s. (Kulevi) wind- Easterly 4-6 m/s.")

    def test_ms_units_and_validity(self):
        r = mta_parser.storm_fields_from_eng(self.TXT)
        self.assertEqual(r["forecast"], {"wind_range": (10.0, 15.0), "gust_max": 28.0,
                                         "gust_range": (23.0, 28.0)})
        self.assertEqual(r["poti"], {"wind_range": (12.0, 16.0), "wind_dir_txt": "E"})
        self.assertEqual(r["valid_until"], "2026-10-13 23:59")

    def test_repair_backfills_from_text(self):
        log = {"entries": [{"type": "storm_warning", "bulletin_no": "14/8372",
                            "date": "11/10/2026", "time": "09:55",
                            "source_file": "x.pdf", "forecast": {}, "poti": {},
                            "phenomena": ["wind"], "text_eng": self.TXT}]}
        self.assertGreater(mta_ingest._repair_storm_entries(log), 0)
        e = log["entries"][0]
        self.assertEqual(e["valid_until"], "2026-10-13 23:59")
        self.assertEqual(e["forecast"]["gust_max"], 28.0)
        self.assertEqual(mta_ingest._repair_storm_entries(log), 0)


class ForecastGustNoteTest(unittest.TestCase):
    def test_mta_gust_forecast_shown(self):
        import json, tempfile
        e = {"type": "forecast", "bulletin_no": "14/8381",
             "valid": "11/10/ 2026 წ. 22:00 სთ-დან 12/10/ 2026 წ. 10:00 სთ-მდე",
             "poti": {"day": {"wind_speed": "12-17", "gust": [22.0, 27.0]},
                      "night": {"wind_speed": "12-17", "gust": [22.0, 27.0]}}}
        with tempfile.TemporaryDirectory() as d:
            lg = os.path.join(d, "mta_log.json")
            json.dump({"entries": [e]}, open(lg, "w"))
            with mock.patch.object(fetch, "MTA_LOG_FILE", lg), \
                 mock.patch.object(fetch, "datetime", wraps=fetch.datetime) as dt:
                dt.now.return_value = StormAdvisoryTest._at("2026-10-11 23:00")
                a = fetch.load_mta_advisory()
        self.assertEqual(a["notes"], ["პროგნოზით დაქროლვა 22–27 მ/წმ (ქარი 12-17)"])

    def test_weak_gusts_not_shown(self):
        blk = {"day": {"wind_speed": "6-11", "gust": [13.0, 15.0]}}
        e = {"type": "forecast", "valid": "11/10/ 2026 წ. 22:00 სთ-დან 12/10/ 2026 წ. 10:00 სთ-მდე",
             "poti": blk}
        import json, tempfile
        with tempfile.TemporaryDirectory() as d:
            lg = os.path.join(d, "mta_log.json")
            json.dump({"entries": [e]}, open(lg, "w"))
            with mock.patch.object(fetch, "MTA_LOG_FILE", lg), \
                 mock.patch.object(fetch, "datetime", wraps=fetch.datetime) as dt:
                dt.now.return_value = StormAdvisoryTest._at("2026-10-11 23:00")
                self.assertIsNone(fetch.load_mta_advisory())


class GustClampTest(unittest.TestCase):
    def test_gust_not_below_wind(self):
        yr = _hours(1, wind_speed=3.96, wind_gusts=4.95, gust_estimated=True,
                    wind_direction=63.0, precipitation=None, visibility_km=10.0)
        sg = _hours(1, wind_speed=2.2, wind_gusts=3.52, wind_direction=60.0,
                    precipitation=None, visibility_km=24.0)
        out = fetch.compute_consensus(yr, None, None, None, None, sg, None, None)
        self.assertGreaterEqual(out[0]["wind_gusts"], out[0]["wind_speed"])


class GustCalibrationTest(unittest.TestCase):
    def test_consensus_gust_calibrated_raw_kept(self):
        # 180° — ზოგადი ×1.3 (დასავლეთს 2026-12-04-დან ×1.47 აქვს)
        src = _hours(1, wind_speed=8.0, wind_gusts=14.0, wind_direction=180.0,
                     precipitation=0.0, visibility_km=10.0)
        sea = _hours(1, wave_height=0.4, wave_period=4.0, wave_direction=180.0)
        h = fetch.compute_consensus(src, None, None, None, sea, None, None, None)[0]
        self.assertEqual(h["wind_gusts_raw"], 14.0)
        self.assertEqual(h["wind_gusts"], round(14.0 * fetch.GUST_CALIBRATION, 2))
        # საშუალო ქარიც იმავე კოეფიციენტით — gust factor (14/8) უცვლელია
        self.assertEqual(h["wind_speed_raw"], 8.0)
        self.assertEqual(h["wind_speed"], round(8.0 * fetch.GUST_CALIBRATION, 2))
        if fetch.GUST_CALIBRATION >= 1.25:
            self.assertEqual(h["status"], "vessel")         # 14 × 1.3 = 18.2 ≥ 17

    def test_squall_uses_raw_gusts(self):
        cur = {"wind_speed": 4.0, "wind_gusts": 6.5, "wind_gusts_raw": 5.0, "precipitation": 0}
        nxt = {"wind_speed": 8.0, "wind_gusts": 13.0, "wind_gusts_raw": 10.0, "precipitation": 0}
        self.assertIsNone(fetch._detect_squall([cur, nxt], 0))

    def test_daily_summary_calibrated(self):
        day = [{"date": "2026-10-12", "wind_max": 8.0, "gust_max": 14.0}]
        r = fetch.build_daily_summary(day, [])[0]
        self.assertEqual(r["gust_max_raw"], 14.0)
        self.assertEqual(r["gust_max"], round(14.0 * fetch.GUST_CALIBRATION, 2))
        self.assertEqual(r["wind_max_raw"], 8.0)
        self.assertEqual(r["wind_max"], round(8.0 * fetch.GUST_CALIBRATION, 2))

    def test_wave_estimate_uses_raw_wind(self):
        src = _hours(1, wind_speed=12.0, wind_gusts=16.0, wind_direction=270.0,
                     precipitation=0.0, visibility_km=10.0)
        h = fetch.compute_consensus(src, None, None, None, None, None, None, None)[0]
        # შეფასება ნედლ ქარზე, შემდეგ ტალღის კალიბრაცია (დასავლეთი — ზღვიდან ×1.4)
        self.assertEqual(h["wave_height_raw"], round(fetch._estimate_wave_from_wind(12.0, 270.0), 2))
        self.assertEqual(h["wave_height"], round(fetch._estimate_wave_from_wind(12.0, 270.0) * 1.4, 2))


class ForecastValidityFallbackTest(unittest.TestCase):
    def test_until_from_filename(self):
        f = fetch._forecast_until_from_name
        self.assertEqual(f("ამინდის_პროგნოზი_ფოთი_WF_14.8391_12.10.26_10.00_სთ..pdf").strftime("%Y-%m-%d %H:%M"),
                         "2026-10-13 10:00")
        self.assertEqual(f("საღამოს_ამინდის_პროგნოზი_ფოთი_WF_14.7225_2.09.26_22.00_სთ..pdf").strftime("%Y-%m-%d %H:%M"),
                         "2026-09-03 10:00")
        self.assertIsNone(f("3_დღიანი_ამინდის_პროგნოზი_ფოთი-_ყულევი_09.09.26-_11.09.26_წ."))

    def test_forecast_without_valid_still_shown(self):
        import json, tempfile
        e = {"type": "forecast", "bulletin_no": "WF14/8391", "valid": None,
             "source_file": "ამინდის_პროგნოზი_ფოთი_WF_14.8391_12.10.26_10.00_სთ..pdf",
             "poti": {"day": {"wind_speed": "12-17", "gust": [20.0, 25.0]},
                      "night": {"wind_speed": "10-15", "gust": [20.0, 25.0]}}}
        with tempfile.TemporaryDirectory() as d:
            lg = os.path.join(d, "mta_log.json")
            json.dump({"entries": [e]}, open(lg, "w"))
            with mock.patch.object(fetch, "MTA_LOG_FILE", lg), \
                 mock.patch.object(fetch, "datetime", wraps=fetch.datetime) as dt:
                dt.now.return_value = StormAdvisoryTest._at("2026-10-12 18:00")
                a = fetch.load_mta_advisory()
        self.assertEqual(a["valid_until"], "2026-10-13 10:00")
        self.assertTrue(any("20–25" in n for n in sum([n if isinstance(n, list) else [n] for n in a["notes"]], [])))


class NoBargeLevelTest(unittest.TestCase):
    def test_summary_has_no_barge(self):
        src = _hours(3, wind_speed=8.0, wind_gusts=9.0, wind_direction=80.0,
                     precipitation=0.0, visibility_km=10.0)
        cons = fetch.compute_consensus(src, None, None, None, None, None, None, None)
        with mock.patch.object(fetch, "load_mta_advisory", return_value=None):
            out = fetch.build_output(cons, ["x"])
        s = out["summary_24h"]
        self.assertNotIn("barge", s["restricted_hours"])
        self.assertEqual(s["overall_status"], "operational")   # 9 × 1.3 = 11.7 — ადრე „ბორანი“

    def test_old_barge_cache_no_false_notification(self):
        self.assertNotIn(("barge", "operational"), fetch.NOTIFY_TRANSITIONS)
        self.assertIn(("barge", "vessel"), fetch.NOTIFY_TRANSITIONS)


class BilingualNoteTest(unittest.TestCase):
    def test_numbers_borrowed_across_languages(self):
        f = fetch._fmt_mta_note
        self.assertEqual(
            f("wind_speed_note", "დღის შუალედში ცვალებადი 5-10 მ/წმ. In the middle of the day variable",
              {"wind_speed": "7-12"}),
            ("ქარი 7-12, მინაწერი დღის შუალედში ცვალებადი 5-10 მ/წმ",
             "Wind 7-12, note In the middle of the day variable 5-10 m/s"))
        self.assertEqual(fetch._split_bilingual("საღამის In the evening 8-13"),
                         ("საღამის 8-13", "In the evening 8-13"))

    def test_bilingual_base_and_units(self):
        g, e = fetch._fmt_mta_note(
            "wind_speed_note", "ღამის 2 ნახ.-დან აღმოსავლეთი From the second half of the night Easterly 10-15/17",
            {"wind_speed": "8-13 დროგამოშვებით დაქროლვა Occasional gusts 15-20"})
        self.assertNotIn("Occasional", g)
        self.assertNotIn("დროგამოშვებით", e)
        self.assertTrue(e.startswith("Wind 8-13 Occasional gusts 15-20"))
        self.assertEqual(fetch._split_bilingual("დაქროლვა 12-15 მ/წმ. Gust 12-15 m/sec."),
                         ("დაქროლვა 12-15", "Gust 12-15"))

    def test_plain_notes(self):
        self.assertEqual(fetch._fmt_mta_note("precip_note", "ელჭექი Thunderstorm", {}),
                         ("ელჭექი", "Thunderstorm"))
        self.assertEqual(fetch._split_bilingual("8-13"), ("8-13", "8-13"))


class EastStormTest(unittest.TestCase):
    """2026-10-15: აღმოსავლეთის ძლიერი ქარი ×1.4, ამწის სიმაღლე 1.09, ×1.6 — გაფრთხილება."""
    def _h(self, raw, direction, wind=9.0):
        src = _hours(1, wind_speed=wind, wind_gusts=raw, wind_direction=direction,
                     precipitation=0.0, visibility_km=10.0)
        sea = _hours(1, wave_height=0.4, wave_period=4.0, wave_direction=direction)
        return fetch.compute_consensus(src, None, None, None, sea, None, None, None)[0]

    def test_east_strong_factor(self):
        # 2026-12-11: ეკრანზე/გემებზე აღმოსავლეთიც ×1.3; ×1.4 — მხოლოდ ამწის შემოწმებაში
        self.assertEqual(self._h(14.7, 85)["wind_gusts"], round(14.7 * 1.3, 2))
        self.assertEqual(self._h(14.7, 85)["crane_gust"], round(14.7 * 1.4, 2))
        self.assertEqual(self._h(14.7, 270)["crane_gust"], round(14.7 * 1.47, 2))
        self.assertEqual(self._h(14.7, 180)["wind_gusts"], round(14.7 * 1.3, 2))
        self.assertEqual(self._h(14.7, 270)["wind_gusts"], round(14.7 * 1.47, 2))
        self.assertEqual(self._h(9.0, 85)["wind_gusts"], round(9.0 * 1.3, 2))   # სუსტი — ×1.3

    def test_crane_height_threshold(self):
        # 15.10 09:07: ნედლი 14.7, E → 20.6 მ/წმ × 1.09 = 22.4 ≥ 21.5 → შეჩერება (რეალობა: შეჩერება)
        self.assertEqual(self._h(14.7, 85)["status"], "suspended")
        # 19.0 მ/წმ × 1.09 = 20.7 < 21.5 → გემები
        self.assertEqual(fetch._compute_status(9, 19.0, 0.2, 10)[0], "vessel")
        self.assertEqual(fetch._compute_status(9, 19.8, 0.2, 10)[0], "suspended")

    def test_crane_risk_warning_only(self):
        # 15.10 07:07: ნედლი 13.8, E → ×1.4 = 19.3 (გემები); ×1.6 = 22.1 → გაფრთხილება
        h = self._h(13.8, 86)
        self.assertEqual(h["status"], "vessel")
        self.assertTrue(h["crane_risk"])
        self.assertTrue(any("შესაძლებელია ამწეების შეჩერება" in a for a in h["alerts"]))
        self.assertFalse(self._h(13.8, 270)["crane_risk"])        # დასავლეთი — არა
        self.assertFalse(self._h(14.7, 85)["crane_risk"])         # უკვე შეჩერებაა — ზედმეტია

    def test_thresholds_exported(self):
        self.assertEqual(fetch.THRESHOLDS["crane_height_factor"], 1.09)



# ⚠ 2026-12-01: ეს ტესტები ადრე მოდულის დონის ფუნქციები იყო — `unittest discover`
#   მათ ვერ ხედავს და CI-ში არ ეშვებოდა. ახლა TestCase-შია.
class MtaFormatsTest(unittest.TestCase):
    def test_forecast_wind_cell_with_gust(self):
        from mta_parser import _split_wind_gust
        assert _split_wind_gust("10-15\nდაქროლვა\nWith gusts 18-23") == ("10-15", (18.0, 23.0))
        assert _split_wind_gust("8-13\nდროგამოშვებით\nდაქროლვა\nOccasional gusts\n15-18") == ("8-13", (15.0, 18.0))
        assert _split_wind_gust("6-11") == ("6-11", None)


    def test_forecast_valid_ignores_footer(self):
        from mta_parser import forecast_valid
        txt = ("10/15/2026 სსიპ ... ტელ: +995 422 27 49 25/26 ... 15/10/ 2026 წ. 10:00 სთ-დან "
               "Poti Kulevi დღე ღამე 16/10/ 2026 წ. 10:00 სთ-მდე")
        assert forecast_valid(txt) == "15/10/2026 წ. 10:00 სთ-დან 16/10/2026 წ. 10:00 სთ-მდე"
        txt2 = "30/09/ 2026 წ. ფოთი ყულევი 10:00 სთ-დან Poti დღე 01/10/ 2026 წ. Day Night 10:00 სთ-მდე"
        assert forecast_valid(txt2) == "30/09/2026 წ. 10:00 სთ-დან 01/10/2026 წ. 10:00 სთ-მდე"


    def test_mta_precip_note(self):
        from fetch import _fmt_mta_precip
        assert _fmt_mta_precip("ხანმოკლე\nწვიმა,ელჭექი\nBriefly\nrain,Thunderstorm") == (
            "ნალექი: ხანმოკლე წვიმა, ელჭექი", "precipitation: briefly rain, thunderstorm")
        assert _fmt_mta_precip("უნალექოდ\nNo precipitation") is None
        assert _fmt_mta_precip("უმეტესად უნალექოდ\nMainly dry") is None
        assert _fmt_mta_precip(None) is None


    def test_storm_relative_valid_until(self):
        from mta_parser import storm_fields_from_eng
        eng = ("14/9818 CHANGE In the Poti–Kulevi sea area, from the end of the day 24/11/26 - until the "
               "morning of 26/11/26, Northwesterly/Westerly winds of 10–15 m/s is expected , with gusts of "
               "17–20 m/s. From the morning of 25/11/26, 13–18 m/s, with occasional gusts of 22–27 m/s.")
        ex = storm_fields_from_eng(eng, ("24/11/2026", "15:30"))
        assert ex["valid_until"] == "2026-11-26 12:00"
        assert ex["forecast"]["gust_range"] == (22.0, 27.0)
        assert storm_fields_from_eng("wind 15-20 m/s until the end of the day 15.",
                                     ("14/10/2026", "22:00"))["valid_until"] == "2026-10-15 23:59"
        assert storm_fields_from_eng("until end of the night, gusts 15-20 m/s",
                                     ("20/11/2026", "12:15"))["valid_until"] == "2026-11-21 06:00"
        assert storm_fields_from_eng("until the first half of the night of 05, gusts 18-23 m/s",
                                     ("04/11/2026", "23:00"))["valid_until"] == "2026-11-05 06:00"
        assert storm_fields_from_eng("until the evening", None)["valid_until"] is None


    def test_storm_until_beginning_of_night(self):
        from mta_parser import storm_fields_from_eng
        eng = ("In the area of poti-Kulevi westerly/south-westely Wind will be remained of 8-13 m/s, "
               "with occasional gusts 15-20 m/s until the beginning of the night.")
        assert storm_fields_from_eng(eng, ("30/11/2026", "08:40"))["valid_until"] == "2026-11-30 23:59"


    def test_storm_banner_keeps_own_validity(self):
        import fetch
        from unittest import mock
        storm = {"kind": "storm", "notes": ["a"], "notes_eng": ["a"], "valid_until": None}
        fc = {"notes": ["b"], "notes_eng": ["b"], "valid_until": "2026-11-30 10:00"}
        with mock.patch.object(fetch, "_forecast_advisory", return_value=fc), \
             mock.patch.object(fetch, "_storm_advisory", return_value=dict(storm)), \
             mock.patch.object(fetch.pathlib.Path, "exists", return_value=True), \
             mock.patch.object(fetch.pathlib.Path, "read_text", return_value='{"entries": []}'):
            adv = fetch.load_mta_advisory()
        assert adv["valid_until"] is None and adv["notes"] == ["a", "b"]


    def test_cancel_fields_new_formats(self):
        from mta_parser import cancel_fields_from_eng
        cx = cancel_fields_from_eng(
            "№14.10039 CANCELLATION The storm warning №14.10039 in the area of Poti-Kulevi is canceled. "
            "A.W. (Poti)- Wind Easterly 3-4 m/s. sea state 3 (w.h 67-104 cm ) (Kulevi)- Wind Easterly "
            "4-5 m/sec. 1.12.2026წ. 15:30 სთ")
        assert cx["cancels"] == "14/10039"
        assert (cx["date"], cx["time"]) == ("01/12/2026", "15:30")
        assert cx["poti"]["wind_max"] == 4.0 and cx["poti"]["wind_dir"] == 90.0
        assert cx["poti"]["wave_cm"] == (67.0, 104.0) and cx["kulevi"]["wind_max"] == 5.0
        cx = cancel_fields_from_eng("N14/9326 CANCELLATION The storm warning 14/9325 in the area of "
                                    "Poti-Kulevi is canceled.")
        assert cx["cancels"] == "14/9326" and set(cx["cancels_all"]) == {"14/9325", "14/9326"}
        assert cancel_fields_from_eng("N8529 CANCELLATION In the area of Poti-Kulevi storm warning "
                                      "is canceled.")["cancels"] == "14/8529"


    def test_storm_advisory_cancel_by_alt_number(self):
        import fetch
        from datetime import datetime
        w = {"type": "storm_warning", "bulletin_no": "14/9326", "date": "07/11/2026", "time": "11:20"}
        c = {"type": "storm_cancel", "cancels": "14/9325", "cancels_all": ["14/9325", "14/9326"],
             "date": "08/11/2026", "time": "09:20"}
        now = datetime(2026, 11, 8, 10, 0, tzinfo=fetch.TBILISI_TZ)
        assert fetch._storm_advisory([w], now) is not None
        assert fetch._storm_advisory([w, c], now) is None


    def test_repair_retypes_misnamed_warning(self):
        import mta_ingest
        log = {"entries": [{"type": "storm_cancel", "bulletin_no": "14/9427",
                            "source_file": "საშტორმო_გაფრთხილება_ფოთი_№_14.9427_გაუქმება_11.11.2026წ._02.10_სთ..pdf",
                            "text_eng": "In the area of Poti-Kulevi Easterly wind will be remained in 8-13 m/sec. "
                                        "with occasionall gust 15-20 m/sec.",
                            "poti": {}, "kulevi": {}}]}
        mta_ingest._repair_storm_entries(log)
        assert mta_ingest._repair_storm_entries(log) == 0
        e = log["entries"][0]
        assert e["type"] == "storm_warning" and e["bulletin_no"] == "14/9427"
        assert e["forecast"]["gust_range"] == (15.0, 20.0)

    def test_notifier_failure_does_not_stop_others(self):
        calls = []
        boom = mock.Mock(side_effect=KeyError("wave_period"), __name__="send_telegram")
        ok = lambda name: mock.Mock(side_effect=lambda o: calls.append(name), __name__=name)
        with mock.patch.object(fetch, "send_telegram", boom), \
             mock.patch.object(fetch, "send_sos_alert", ok("sos")), \
             mock.patch.object(fetch, "send_squall_alert", ok("squall")), \
             mock.patch.object(fetch, "send_digest_telegram", ok("digest")), \
             mock.patch.object(fetch, "send_shift_handover_telegram", ok("shift")), \
             mock.patch.object(fetch, "send_failure_alert") as fail:
            fetch._run_notifiers({})
        assert calls == ["sos", "squall", "digest", "shift"]
        assert fail.call_count == 1 and "send_telegram" in fail.call_args[0][0]

    def test_west_calibration(self):
        g, east = fetch._calibrate_gust(12.4, 280.0)
        assert round(g, 2) == round(12.4 * 1.47, 2) and not east
        assert round(fetch._calibrate_gust(10.0, 200.0)[0], 2) == 13.0      # სამხრეთი — ×1.3
        assert round(fetch._calibrate_gust(12.0, 90.0)[0], 2) == 15.6       # აღმოსავლეთი — ეკრანზე ×1.3
        assert round(fetch._crane_gust(12.0, 90.0), 2) == 16.8              # … ამწეზე ×1.4
        # 04.12 15:00: 13.5 × 1.47 = 19.85 → ამწის ზღვარი (19.7 10 მ-ზე) გადალახულია
        assert fetch._compute_status(9.0, 13.5 * 1.47, 0.5, 10)[0] == "suspended"

    def test_storm_wave_from_forecast_part(self):
        from mta_parser import storm_fields_from_eng
        ex = storm_fields_from_eng(
            "In the Poti-Kulevi sea area , Westerly winds of 10-15 m/s will persist,with occasional "
            "gusts of 18-23 m/s will persist. Sea state of 3-4/4 (wave height: 100-250 cm) , "
            "subsequently increasing from the end of the day on 04/12/26 until the evening of 05/12/26 "
            "to sea state 4–5 (wave height 180–350 cm). Actual Weather : Poti : SW 10-15 m/s. "
            "Sea 3 (w.h.65-115cm).", ("04/12/2026", "11:00"))
        assert ex["forecast"]["wave_cm"] == (180.0, 350.0) and ex["forecast"]["sea_state"] == 5.0
        assert ex["poti"]["wave_cm"] == (65.0, 115.0) and ex["poti"]["wind_range"] == (10.0, 15.0)
        assert ex["valid_until"] == "2026-12-05 23:59"

    def test_snow_precip_type_and_label(self):
        assert fetch._precip_type([73, 75, 61]) == "snow"
        assert fetch._precip_type([61, 63, 73]) == "mixed"
        assert fetch._precip_type([61, 68]) == "mixed"          # yr.no sleet
        assert fetch._precip_type([61, 63]) == "rain" and fetch._precip_type([]) == "rain"
        assert fetch._precip_label(0.8, ptype="snow") == "0.8 მმ — მსუბუქი თოვლი"
        assert fetch._precip_label(3.0, ptype="snow", lang="en") == "3.0 mm — heavy snow ⚠️"
        assert fetch._precip_label(1.0, ptype="mixed") == "1.0 მმ — მსუბუქი წვიმა და თოვლი"
        assert fetch._precip_label(1.0) == "1.0 მმ — მსუბუქი წვიმა"
        assert fetch._precip_emoji("snow") == "❄️" and fetch._precip_emoji(None) == "🌧"
        hrs = [{"precipitation": 0.5, "precip_type": "snow"}, {"precipitation": 0.0}]
        assert fetch._window_ptype(hrs) == "snow"
        hrs.append({"precipitation": 1.0, "precip_type": "rain"})
        assert fetch._window_ptype(hrs) == "mixed"

    def test_consensus_precip_type(self):
        a = _hours(1, wind_speed=3.0, wind_gusts=5.0, wind_direction=90.0, precipitation=1.2,
                   weather_code=73, visibility_km=5.0)
        b = _hours(1, wind_speed=3.2, wind_gusts=5.5, wind_direction=95.0, precipitation=0.8,
                   weather_code=71, visibility_km=5.0)
        sea = _hours(1, wave_height=0.4, wave_period=4.0, wave_direction=90.0)
        h = fetch.compute_consensus(a, b, None, None, sea, None, None, None)[0]
        assert h["precip_type"] == "snow"
        dry = _hours(1, wind_speed=3.0, wind_gusts=5.0, wind_direction=90.0, precipitation=0.0,
                     weather_code=3, visibility_km=10.0)
        assert fetch.compute_consensus(dry, None, None, None, sea, None, None, None)[0]["precip_type"] is None

    def test_vessel_risk_yellow_wave_zone(self):
        def hour(wave, gust=8.0):
            src = _hours(1, wind_speed=4.0, wind_gusts=gust, wind_direction=180.0,
                         precipitation=0.0, visibility_km=10.0)
            sea = _hours(1, wave_height=wave, wave_period=5.0, wave_direction=270.0)
            return fetch.compute_consensus(src, None, None, None, sea, None, None, None)[0]
        h = hour(1.3)
        assert h["status"] == "operational" and h["vessel_risk"]
        assert fetch.VESSEL_RISK_KA in h["alerts"]
        assert not hour(1.1)["vessel_risk"]
        assert hour(1.6)["status"] == "vessel" and not hour(1.6)["vessel_risk"]   # უკვე შეზღუდულია
        assert fetch._hour_emoji({"status": "operational", "vessel_risk": True}) == "🟡"
        assert fetch._hour_emoji({"status": "vessel", "vessel_risk": True}) == "🟠"

    def test_digest_vessel_risk_line_without_wave_value(self):
        c = {"time": "2026-12-08T08:00", "status": "operational", "vessel_risk": True,
             "wind_speed": 5.0, "wind_gusts": 9.0, "wind_direction": 270.0, "wave_height": 1.35,
             "air_temp": 8.0, "precipitation": 0.0, "visibility_km": 10.0}
        out = {"current": c, "forecast": [dict(c)], "meta": {"last_update": "2026-12-08 08:07"}}
        sent = []
        with mock.patch.object(fetch, "TELEGRAM_BOT_TOKEN", "x"), \
             mock.patch.object(fetch, "TELEGRAM_CHAT_ID", "x"), \
             mock.patch.dict(os.environ, {"DIGEST_NOW": "true"}), \
             mock.patch.object(fetch, "_send_telegram_text", lambda t, label=None: sent.append(t) or True):
            fetch.send_digest_telegram(out)
        assert sent and "⚠️ შესაძლებელია გემების მანევრირების შეზღუდვა\n" in sent[0]
        assert "ამწეების შეჩერება" not in sent[0]
        c.update(vessel_risk=False, crane_risk=True)
        sent.clear()
        with mock.patch.object(fetch, "TELEGRAM_BOT_TOKEN", "x"), \
             mock.patch.object(fetch, "TELEGRAM_CHAT_ID", "x"), \
             mock.patch.dict(os.environ, {"DIGEST_NOW": "true"}), \
             mock.patch.object(fetch, "_send_telegram_text", lambda t, label=None: sent.append(t) or True):
            fetch.send_digest_telegram(out)
        assert sent and "⚠️ შესაძლებელია ამწეების შეჩერება\n" in sent[0]

    def _status_alert(self, cached, status, risk):
        """send_telegram ერთი გაშვება: (გაგზავნილი ტექსტები, ქეშში ჩაწერილი)."""
        c = {"time": "2026-12-14T12:00", "status": status, "vessel_risk": risk,
             "wind_speed": 4.3, "wind_gusts": 10.1, "wind_direction": 280.0,
             "wave_height": 1.91, "wave_period": 4.9, "visibility_km": 10.0}
        out = {"current": c, "forecast": [dict(c)], "meta": {"last_update": "2026-12-14 12:07"}}
        sent, saved = [], []
        with mock.patch.object(fetch, "TELEGRAM_BOT_TOKEN", "x"), \
             mock.patch.object(fetch, "TELEGRAM_CHAT_ID", "x"), \
             mock.patch.object(fetch, "_load_status_cache", lambda: cached), \
             mock.patch.object(fetch, "_save_status_cache", saved.append), \
             mock.patch.object(fetch, "_send_telegram_text", lambda t, label=None: sent.append(t) or True):
            fetch.send_telegram(out)
        return sent, saved

    def test_status_alert_vessel_to_yellow_zone(self):
        # 14.12 12:07: 🟠 → 🟢, ტალღა 2.05 — გაფრთხილება უნდა ჩანდეს
        sent, saved = self._status_alert("vessel", "operational", True)
        assert saved == ["operational_risk"] and len(sent) == 1
        assert sent[0].startswith("🟡 <b>ფოთის პორტი — სტატუსის ცვლილება</b>\n🟢 <b>სტანდარტული რეჟიმი</b>\n"
                                  "⚠️ <b>შესაძლებელია გემების მანევრირების შეზღუდვა</b>\n")
        assert "Vessel manoeuvring may be restricted" in sent[0]

    def test_status_alert_yellow_zone_enter_stay_leave(self):
        sent, saved = self._status_alert("operational", "operational", True)     # შესვლა
        assert len(sent) == 1 and saved == ["operational_risk"]
        sent, saved = self._status_alert("operational_risk", "operational", True)  # უცვლელი
        assert not sent and saved == ["operational_risk"]
        sent, saved = self._status_alert("operational_risk", "operational", False)  # გასვლა
        assert len(sent) == 1 and saved == ["operational"]
        assert "✅ გემების მანევრირების გაფრთხილება მოხსნილია" in sent[0]
        assert "შესაძლებელია გემების" not in sent[0]
        sent, saved = self._status_alert("operational_risk", "vessel", False)      # გამკაცრება
        assert len(sent) == 1 and sent[0].startswith("🟠") and saved == ["vessel"]
        sent, saved = self._status_alert("operational", "operational", False)     # ჩვეულებრივი
        assert not sent

    def _crane_alert_run(self, cached, status, crane, nxt=()):
        """send_telegram ამწის გაფრთხილებით; nxt — მომდევნო საათების crane_risk/status."""
        c = {"time": "2026-12-22T05:00", "status": status, "crane_risk": crane, "vessel_risk": False,
             "wind_speed": 11.5, "wind_gusts": 16.3, "wind_direction": 84.0,
             "wave_height": 0.23, "wave_period": 3.1, "visibility_km": 10.0}
        fc = [dict(c)] + [dict(c, crane_risk=r, status=st) for r, st in nxt]
        out = {"current": c, "forecast": fc, "meta": {"last_update": "2026-12-22 05:07"}}
        sent, saved = [], []
        with mock.patch.object(fetch, "TELEGRAM_BOT_TOKEN", "x"), \
             mock.patch.object(fetch, "TELEGRAM_CHAT_ID", "x"), \
             mock.patch.object(fetch, "_current_hour_index", lambda fc: 0), \
             mock.patch.object(fetch, "_load_status_cache", lambda: cached), \
             mock.patch.object(fetch, "_save_status_cache", saved.append), \
             mock.patch.object(fetch, "_send_telegram_text", lambda t, label=None: sent.append(t) or True):
            fetch.send_telegram(out)
        return sent, saved

    def test_crane_alert_start(self):
        # 22.12 05:07: სტატუსი 🟢, crane_risk ჩაირთო — ჯგუფმა უნდა მიიღოს
        sent, saved = self._crane_alert_run("operational", "operational", True)
        assert saved == ["operational+crane"] and len(sent) == 1
        assert sent[0].startswith("🟡 <b>ფოთის პორტი — გაფრთხილება</b>\n🟢 <b>სტანდარტული რეჟიმი</b>\n"
                                  "⚠️ <b>შესაძლებელია ამწეების შეჩერება</b>\n")
        assert "Crane suspension possible" in sent[0]

    def test_crane_alert_sticky_then_lifted(self):
        off3 = [(False, "operational")] * 3
        # მიმდინარე საათში ქრება, მაგრამ 3 საათში ბრუნდება — ახალი შეტყობინება არ მიდის
        sent, saved = self._crane_alert_run("operational+crane", "operational", False,
                                            [(False, "operational"), (False, "operational"), (True, "operational")])
        assert not sent and saved == ["operational+crane"]
        # 3 საათში აღარ არის — მოხსნა
        sent, saved = self._crane_alert_run("operational+crane", "operational", False, off3)
        assert len(sent) == 1 and saved == ["operational"]
        assert "✅ ამწეების გაფრთხილება მოხსნილია" in sent[0] and "შესაძლებელია ამწეების" not in sent[0]
        # შეჩერებაზე გადასვლა: 🔴, „მოხსნილია“ არ იწერება
        sent, saved = self._crane_alert_run("operational+crane", "suspended", False, off3)
        assert len(sent) == 1 and saved == ["suspended"] and sent[0].startswith("🔴")
        assert "მოხსნილია" not in sent[0]
        # გაფრთხილება არ ჩართულა — ჩვეულებრივი 🟢 უცვლელია
        sent, saved = self._crane_alert_run("operational", "operational", False, off3)
        assert not sent and saved == ["operational"]

    def test_crane_alert_next_hour_front(self):
        # 30.12 07:07: ფრონტი 08:00-ის საათზე — გაფრთხილება ერთი საათით ადრე
        c = {"time": "2026-12-30T07:00", "status": "operational", "crane_risk": False, "vessel_risk": False,
             "wind_speed": 8.8, "wind_gusts": 11.4, "wind_direction": 134.0,
             "wave_height": 0.4, "wave_period": 3.0, "visibility_km": 10.0}
        nxt = dict(c, time="2026-12-30T08:00", crane_risk=True, front_risk=True, wind_gusts=17.4)
        out = {"current": c, "forecast": [c, nxt], "meta": {"last_update": "2026-12-30 07:07"}}
        sent, saved = [], []
        with mock.patch.object(fetch, "TELEGRAM_BOT_TOKEN", "x"), \
             mock.patch.object(fetch, "TELEGRAM_CHAT_ID", "x"), \
             mock.patch.object(fetch, "_current_hour_index", lambda fc: 0), \
             mock.patch.object(fetch, "_load_status_cache", lambda: "operational"), \
             mock.patch.object(fetch, "_save_status_cache", saved.append), \
             mock.patch.object(fetch, "_send_telegram_text", lambda t, label=None: sent.append(t) or True):
            fetch.send_telegram(out)
        assert saved == ["operational+crane"] and len(sent) == 1
        assert "⚠️ <b>შესაძლებელია ამწეების შეჩერება</b> — ფრონტის გავლა\n" in sent[0]
        assert "Crane suspension possible</b> — front passage" in sent[0]

    def test_crane_alert_with_vessel_status(self):
        sent, saved = self._crane_alert_run("vessel", "vessel", True)
        assert saved == ["vessel+crane"] and sent[0].startswith("🟠 <b>ფოთის პორტი — გაფრთხილება</b>")
        assert "⚠️ <b>შესაძლებელია ამწეების შეჩერება</b>" in sent[0]
        assert fetch._hour_emoji({"status": "operational", "crane_risk": True}) == "🟡"

    def test_wave_calibration_by_direction(self):
        assert fetch._wave_factor(270) == 1.4 and fetch._wave_factor(5) == 1.4 and fetch._wave_factor(180) == 1.4
        assert fetch._wave_factor(80) == 0.4 and fetch._wave_factor(11) == 0.4 and fetch._wave_factor(None) == 1.4
        def hour(wave, wdir, wind_dir=180.0):
            src = _hours(1, wind_speed=4.0, wind_gusts=8.0, wind_direction=wind_dir,
                         precipitation=0.0, visibility_km=10.0)
            sea = _hours(1, wave_height=wave, wave_period=5.0, wave_direction=wdir)
            return fetch.compute_consensus(src, None, None, None, sea, None, None, None)[0]
        h = hour(1.5, 275.0)                     # ზღვიდან: 1.5 → 2.1 → გემები (როგორც ადრე)
        assert h["wave_height"] == 2.1 and h["wave_height_raw"] == 1.5 and h["status"] == "vessel"
        h = hour(1.25, 275.0)                    # ზღვიდან: 1.25 → 1.75 — ყვითელი ზონა
        assert h["wave_height"] == 1.75 and h["status"] == "operational" and h["vessel_risk"]
        h = hour(0.7, 80.0, wind_dir=80.0)       # ხმელეთის მხრიდან: 0.7 → 0.28
        assert h["wave_height"] == 0.28 and h["wave_factor"] == 0.4 and not h["vessel_risk"]

    def test_daily_wave_calibrated(self):
        day = [{"date": "2026-12-10", "wind_max": 8.0, "gust_max": 12.0, "wind_dir": 260.0}]
        r = fetch.build_daily_summary(day, [{"date": "2026-12-10", "wave_max": 2.0, "wave_dir": 270.0}])[0]
        assert r["wave_max"] == 2.8 and r["wave_max_raw"] == 2.0 and r["status"] == "vessel"
        r = fetch.build_daily_summary(day, [{"date": "2026-12-10", "wave_max": 1.0, "wave_dir": 90.0}])[0]
        assert r["wave_max"] == 0.4

    def test_mta_banner_periods(self):
        P = fetch._forecast_periods({"day": {"wind_speed": "10-15", "gust": [17.0, 22.0],
                                             "wave_cm": "130-250/80-180", "sea_state": "4/3-4",
                                             "vis_miles": "5-10",
                                             "precip": "უმნიშვნელო\nნალექი\nNo significa nt\nprecipitation"}})
        d = P["day"]
        assert d["wind"] == "10–15" and d["gust"] == [17.0, 22.0] and d["wave_m"] == "1.3–2.5 / 0.8–1.8"
        assert d["sea_state"] == "4/3–4" and d["precip"] == "უმნიშვნელო ნალექი"
        assert d["precip_eng"] == "No significant precipitation"

    def test_current_carries_new_fields(self):
        h = {"time": "2026-12-11T12:00", "wind_speed": 5.0, "wind_gusts": 9.0, "wave_height": 2.0,
             "wave_height_raw": 1.43, "wave_factor": 1.4, "precip_type": "snow", "precipitation": 0.5,
             "status": "operational"}
        with mock.patch.object(fetch, "_current_hour_index", return_value=0):
            out = fetch.build_output([h], ["x"], [], {})
        c = out["current"]
        assert c["wave_height_raw"] == 1.43 and c["wave_factor"] == 1.4 and c["precip_type"] == "snow"

    def test_east_vessel_vs_crane_split(self):
        # 11.12 14:00: ნედლი 12.2, E — პორტი გაიხსნა. ×1.3 = 15.9 → 🟢 (ადრე ×1.4 = 17.08 → 🟠)
        st, _ = fetch._compute_status(9.0, 12.2 * 1.3, 0.5, 10, crane_gust=12.2 * 1.4)
        assert st == "operational"
        # ძლიერი აღმოსავლეთის ქარი ამწეს ისევ აჩერებს: 14.3 × 1.4 × 1.09 = 21.8 ≥ 21.5
        st, _ = fetch._compute_status(10.0, 14.3 * 1.3, 0.5, 10, crane_gust=14.3 * 1.4)
        assert st == "suspended"



class WaveHysteresisTest(unittest.TestCase):
    """ტალღის 🟠 2.1 მ-ზე ირთვება და მხოლოდ 1.7 მ-ზე დაბლა იხსნება."""

    @staticmethod
    def _hours(waves, start="2026-12-17T04:00", statuses=None):
        t0 = datetime.fromisoformat(start)
        out = []
        for i, w in enumerate(waves):
            st = (statuses or {}).get(i) or ("vessel" if w >= 2.1 else "operational")
            risk = st == "operational" and w >= 1.7
            out.append({"time": (t0 + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M"),
                        "wave_height": w, "status": st, "vessel_risk": risk,
                        "alerts": [fetch.VESSEL_RISK_KA] if risk else []})
        return out

    def test_falling_wave_holds_vessel_until_exit(self):
        # 17.12: პორტი 08:35-ზე გაიხსნა; ძველი ლოგიკა 05:00-ზე ხსნიდა
        h = fetch._apply_wave_hysteresis(self._hours([2.14, 2.05, 1.94, 1.85, 1.77, 1.69]))
        assert [x["status"] for x in h] == ["vessel"] * 5 + ["operational"]
        assert not any(x["vessel_risk"] for x in h[:5])
        assert fetch.VESSEL_RISK_KA not in h[1]["alerts"]
        assert "ზღვა ჯერ არ დაწყნარებულა" in h[1]["alerts"][-1]
        assert [x["wave_restricted"] for x in h] == [True] * 5 + [False]

    def test_rising_wave_unchanged(self):
        # 16.12: ⚠️ 16–17 სთ, 🟠 18-დან — ჰისტერეზისი ზრდისას არაფერს ცვლის
        h = fetch._apply_wave_hysteresis(self._hours([1.53, 1.77, 1.94, 2.11]))
        assert [x["status"] for x in h] == ["operational", "operational", "operational", "vessel"]
        assert [x["vessel_risk"] for x in h] == [False, True, True, False]

    def test_wind_suspension_keeps_wave_hold(self):
        h = fetch._apply_wave_hysteresis(self._hours([2.2, 1.9, 1.8], statuses={1: "suspended"}))
        assert [x["status"] for x in h] == ["vessel", "suspended", "vessel"]

    def test_seed_carries_hold_over_midnight(self):
        assert fetch._apply_wave_hysteresis(self._hours([1.9], "2026-12-17T00:00"), seed=True)[0]["status"] == "vessel"
        assert fetch._apply_wave_hysteresis(self._hours([1.9], "2026-12-17T00:00"))[0]["status"] == "operational"

    def test_seed_read_from_previous_output(self):
        import json, tempfile
        prev = {"forecast": [{"time": "2026-12-16T22:00", "wave_restricted": False},
                             {"time": "2026-12-16T23:00", "wave_restricted": True}]}
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "data.json")
            with open(f, "w", encoding="utf-8") as fh:
                json.dump(prev, fh)
            with mock.patch.object(fetch, "OUTPUT_FILE", f):
                assert fetch._wave_hold_seed(self._hours([1.9], "2026-12-17T00:00")) is True
                assert fetch._wave_hold_seed(self._hours([1.9], "2026-12-16T23:00")) is False
            with mock.patch.object(fetch, "OUTPUT_FILE", os.path.join(d, "missing.json")):
                assert fetch._wave_hold_seed(self._hours([1.9])) is False


class AlertsEnglishTest(unittest.TestCase):
    """ინგლისურ ვერსიაში გაფრთხილებები ინგლისურად — ქართული ასოს გარეშე."""

    GEO = re.compile(r"[\u10A0-\u10FF]")

    def _check(self, ka, en):
        assert len(ka) == len(en) and ka, (ka, en)
        assert not any(self.GEO.search(x) for x in en), en

    def test_compute_status_all_alert_kinds(self):
        for args, kw in [((10, 24.2, 0.4, 10.0), {"crane_gust": 24.2}),   # ამწე
                         ((10, 17.5, 0.4, 10.0), {}),                     # გემები, ქარი
                         ((5, 8.0, 2.3, 10.0), {}),                       # ტალღა
                         ((5, 8.0, 0.4, 0.06), {}),                       # ნისლი, ამწე
                         ((5, 8.0, 0.4, 5.0), {"vis_min": 0.12})]:        # ნისლი, უარესი წყარო
            en = []
            _, ka = fetch._compute_status(*args, en=en, **kw)
            self._check(ka, en)
        en = []
        fetch._compute_status(10, 24.2, 0.4, 10.0, crane_gust=24.2, en=en)
        assert en[0] == "Gust 24.2 m/s (≈26.4 at crane height; limit 21.5)"

    def test_consensus_and_hysteresis_alerts_en(self):
        src = _hours(1, wind_speed=4.0, wind_gusts=8.0, wind_direction=180.0,
                     precipitation=0.0, visibility_km=10.0)
        sea = _hours(1, wave_height=1.3, wave_period=5.0, wave_direction=270.0)
        h = fetch.compute_consensus(src, None, None, None, sea, None, None, None)[0]
        assert h["vessel_risk"] and h["alerts_en"] == [fetch.VESSEL_RISK_EN]
        fetch._apply_wave_hysteresis([h], seed=True)
        assert h["status"] == "vessel"
        self._check(h["alerts"], h["alerts_en"])
        assert h["alerts_en"][-1].startswith("Sea not yet calm")


class FrontRiskTest(unittest.TestCase):
    """ფრონტის გაფრთხილება: მიმართულების ≥90° შემობრუნება ±2 სთ-ში + დაქროლვა ≥15."""

    @staticmethod
    def _hours(dirs, gusts, statuses):
        return [{"time": f"2026-12-30T{5 + i:02d}:00", "wind_direction": d, "wind_gusts": g,
                 "status": st, "crane_risk": False, "alerts": [], "alerts_en": []}
                for i, (d, g, st) in enumerate(zip(dirs, gusts, statuses))]

    def test_30_12_front(self):
        # 30.12: 05–11 სთ, ქარი E → S → W; ამწეები 08:00-ზე გაჩერდა
        h = fetch._apply_front_risk(self._hours(
            [85, 97, 134, 173, 191, 221, 259],
            [4.0, 5.5, 11.4, 17.4, 16.5, 17.9, 24.0],
            ["operational", "operational", "operational", "vessel", "operational", "vessel", "suspended"]))
        assert [x["front_risk"] for x in h] == [False, False, False, True, True, False, False]
        assert h[3]["crane_risk"] and "ფრონტის გავლა" in h[3]["alerts"][-1]
        assert h[3]["alerts_en"][-1].startswith("Crane suspension possible — front passage")
        assert not h[6]["crane_risk"]   # 🔴-ზე გაფრთხილება ზედმეტია

    def test_steady_wind_no_front(self):
        h = fetch._apply_front_risk(self._hours([80, 85, 90, 88, 84], [18.0] * 5, ["vessel"] * 5))
        assert not any(x["front_risk"] or x["crane_risk"] for x in h)

    def test_existing_crane_risk_not_duplicated(self):
        h = self._hours([90, 150, 200, 250, 260], [16.0] * 5, ["operational"] * 5)
        h[2].update(crane_risk=True, alerts=["east"], alerts_en=["east"])
        fetch._apply_front_risk(h)
        assert h[2]["front_risk"] and h[2]["alerts"] == ["east"]

    def test_telegram_front_suffix(self):
        assert fetch._front_sfx({"front_risk": True}, False) == " — ფრონტის გავლა"
        assert fetch._front_sfx({"front_risk": True}, True) == " — front passage"
        assert fetch._front_sfx({}, False) == ""


class MtaWaveRiskTest(unittest.TestCase):
    """MTA-ს ფაქტობრივი ტალღა (შუა) ≥1.5 მ → ყვითელი გაფრთხილება 12 საათით."""

    OBS = {"time": "2026-12-31T04:00", "lo": 156.0, "hi": 246.0, "mid": 2.01}

    @staticmethod
    def _hours(start="2026-12-31T02:00", n=18, status="operational"):
        t0 = datetime.fromisoformat(start)
        return [{"time": (t0 + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M"), "status": status,
                 "vessel_risk": False, "alerts": [], "alerts_en": [], "wave_height": 1.46}
                for i in range(n)]

    def test_31_12_swell(self):
        h = fetch._apply_mta_wave_risk(self._hours(), self.OBS)
        flagged = [x["time"][11:16] for x in h if x["vessel_risk"]]
        assert flagged[0] == "04:00" and flagged[-1] == "16:00" and len(flagged) == 13
        assert "MTA-ს გაზომვით ტალღა 156–246 სმ (04:00)" in h[2]["alerts"][-1]
        assert h[2]["alerts_en"][-1].startswith("Vessel manoeuvring may be restricted — MTA measured")
        assert h[2]["mta_wave"] == {"lo": 156.0, "hi": 246.0, "time": "04:00"}
        assert fetch._hour_emoji(h[2]) == "🟡"
        fetch._apply_mta_wave_risk(h, self.OBS)              # განმეორებით — დუბლის გარეშე
        assert len(h[2]["alerts"]) == 1

    def test_low_wave_and_restricted_hours_untouched(self):
        h = fetch._apply_mta_wave_risk(self._hours(), dict(self.OBS, mid=1.45))
        assert not any(x["vessel_risk"] for x in h)
        h = fetch._apply_mta_wave_risk(self._hours(status="vessel"), self.OBS)
        assert not any(x["vessel_risk"] for x in h)

    def test_obs_read_from_log(self):
        import json, tempfile
        log = {"entries": [
            {"type": "actual", "portal_time": "2026-12-30T16:00", "poti": {"wave_cm": [166.0, 260.0]}},
            {"type": "actual", "portal_time": "2026-12-31T04:00", "poti": {"wave_cm": [156.0, 246.0]}},
            {"type": "forecast", "poti": {"day": {"wave_cm": "125-250"}}}]}
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "mta_log.json")
            with open(f, "w", encoding="utf-8") as fh:
                json.dump(log, fh)
            with mock.patch.object(fetch, "MTA_LOG_FILE", f):
                assert fetch._mta_wave_obs() == self.OBS
            with mock.patch.object(fetch, "MTA_LOG_FILE", os.path.join(d, "missing.json")):
                assert fetch._mta_wave_obs() is None


class EpisodesLogTest(unittest.TestCase):
    """episodes.txt — იანვრის კალიბრაციის საბაზისო მონაცემი: ფორმატი არ უნდა დაირღვეს."""

    EVENTS  = {"crane_stop", "crane_ok", "nav_closed", "no_stop"}
    CAUSES  = {"wind", "wave", "wind+wave", "squall", "fog", "?"}
    SECTORS = {"E", "W", "NW", "E→W", "S→W", "?"}

    def _time(self, v):
        v = v.strip()
        if v == "?":
            return None
        from datetime import datetime
        return datetime.strptime(v.lstrip("~"), "%Y-%m-%d %H:%M")

    def test_episodes_format(self):
        rows = [l for l in (ROOT / "episodes.txt").read_text(encoding="utf-8").splitlines()
                if l.strip() and not l.lstrip().startswith("#")]
        assert len(rows) >= 19
        for line in rows:
            f = [x.strip() for x in line.split("|")]
            assert len(f) == 7, line
            start, end = self._time(f[0]), self._time(f[1])
            assert f[2] in self.EVENTS and f[3] in self.CAUSES and f[4] in self.SECTORS, line
            assert f[5], line
            if start and end:
                assert start <= end, line


if __name__ == "__main__":
    unittest.main()
