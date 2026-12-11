import json
import importlib.util
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HAS_QT = importlib.util.find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt, QUrlQuery
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtNetwork import QNetworkReply
    from PySide6.QtWidgets import QApplication
    import main
    from motion import MotionEngine
    from rig import PuppetRenderer
    from seasonal import SeasonalAmbience, location_input, seasonal_effect, weather_effect
    from seasonal_art import _umbrella, grip_point, paint_ambience, paint_weather_frame, shelter_pose, shelter_transform
    from shelter_arm import local_grip, render_sheltered


@unittest.skipUnless(HAS_QT, "Run with the desktop Qt environment")
class SeasonalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = main.Store(Path(tmp.name))
        self.ambience = SeasonalAmbience(self.store)
        self.addCleanup(self.ambience.close)

    def test_observatory_instants_are_converted_to_local_dates(self):
        east = timezone(timedelta(hours=8))
        west = timezone(timedelta(hours=-7))
        for dt, result in ((datetime(2026,3,20,tzinfo=east),"petals"),
                           (datetime(2027,3,20,tzinfo=east),""),
                           (datetime(2027,3,21,tzinfo=east),"petals"),
                           (datetime(2024,6,20,tzinfo=timezone.utc),"summer"),
                           (datetime(2024,6,20,tzinfo=east),""),
                           (datetime(2024,6,21,tzinfo=east),"summer"),
                           (datetime(2026,9,22,23,59,tzinfo=west),"autumn"),
                           (datetime(2026,9,23,tzinfo=west),""),
                           (datetime(2026,9,23,tzinfo=east),"autumn"),
                           (datetime(2026,12,21,tzinfo=east),""),
                           (datetime(2026,12,22,tzinfo=east),"winter"),
                           (datetime(2026,12,21,tzinfo=timezone.utc),"winter")):
            with self.subTest(day=dt):
                self.assertEqual(seasonal_effect(dt), result)

    def test_snow_on_the_solstice_uses_the_calendar_only_when_enabled(self):
        a = self.ambience
        a.place, a.observed, a.code = "sample", time.time(), 71
        for enabled, date, expected in ((True,21,"snow"),(True,22,"winter"),(False,22,"snow")):
            self.store.settings["seasonal"] = enabled
            a.update_calendar(datetime(2026,12,date,12,tzinfo=timezone(timedelta(hours=8))))
            self.assertEqual(a.effect(), expected)
        self.store.settings["seasonal"] = True
        a.code = 63
        self.assertEqual(a.effect(), "rain")

    def test_local_term_windows_only_look_backward_within_seven_days(self):
        east = timezone(timedelta(hours=8))
        # 仅向前查找过去 7 天内已交节的节气，绝不往后预告尚未到来的未来节气。
        for month, day, expected in (
            (4, 28, ""),          # 立夏在 5/5（未来），谷雨在 4/20（已过 8 天）→ 空
            (5, 5, "lixia"),      # 立夏当天
            (5, 12, "lixia"),     # 立夏后第 7 天
            (5, 13, ""),          # 立夏后第 8 天，小满在 5/21（未来）→ 空
            (5, 14, ""),          # 小满尚未到来，不提前预告
            (2, 10, "lichun"),    # 立春 2/4 后第 6 天
            (2, 11, "lichun"),    # 立春 2/4 后第 7 天（不预告未来 2/18 雨水）
            (1, 1, ""),           # 小寒 1/5 尚未到来，冬至已过 >7 天 → 空
            (11, 29, "xiaoxue"),  # 小雪 11/22 后第 7 天
            (11, 30, ""),         # 小雪已过 8 天，大雪 12/7 未到 → 绝不提前飘雪
        ):
            with self.subTest(month=month, day=day):
                self.assertEqual(seasonal_effect(datetime(2026, month, day, tzinfo=east), within_days=7), expected)

    def test_passing_visit_waits_at_least_30_minutes_and_syncs_display_term(self):
        a = self.ambience
        start = datetime(2026, 5, 11, 12, tzinfo=timezone(timedelta(hours=8)))
        self.assertGreaterEqual(a.TERM_VISIT_INTERVAL[0], 1800.)
        self.assertGreaterEqual(a.BREEZE_VISIT_INTERVAL[0], 1800.)
        for wall, roll, expected, delay, duration in (
            (start, .95, "breeze_spring", 1800., 12.),
            (start.replace(month=8, day=10), .95, "breeze_summer", 1800., 12.),
            (start.replace(month=10, day=12), .95, "breeze_autumn", 1800., 12.),
            (start.replace(month=1, day=10), .95, "breeze_winter", 1800., 12.),
            (start.replace(day=13), .05, "breeze_spring", 2100., 12.),
            (start.replace(month=11, day=26), .05, "xiaoxue", 1800., 24.),
        ):
            with self.subTest(wall=wall), patch("seasonal.time.monotonic") as clock, \
                    patch("seasonal.random.random", return_value=roll), \
                    patch("seasonal.random.uniform", side_effect=lambda lo, hi: lo):
                a.place = ""
                a.update_calendar(wall)
                clock.return_value = 1400.
                self.assertEqual(a.effect(), "")
                self.assertEqual(a.display_term(), "")
                clock.return_value += delay - 1.
                self.assertEqual(a.effect(), "")
                clock.return_value += 1.
                self.assertEqual(a.effect(), expected)
                self.assertEqual(a.display_term(), "" if expected.startswith("breeze_") else expected)
                if expected.startswith("breeze_"):
                    clock.return_value += 3.5
                    self.assertEqual(a.scene_phase(expected, 12345.), 3.5)
                clock.return_value = 1400. + delay + duration
                self.assertEqual(a.effect(), "")
                self.assertEqual(a.display_term(), "")
                clock.return_value += delay
                self.assertEqual(a.effect(), expected)
                a.place, a.observed, a.code = "sample", time.time(), 61
                self.assertEqual(a.effect(), "rain")
                self.assertEqual(a.display_term(), "")
                a.code = 0
                self.assertEqual(a.effect(), "")
                self.store.settings["seasonal"] = False
                clock.return_value += delay + 100.
                self.assertEqual(a.effect(), "")
                self.assertEqual(a.display_term(), "")
                self.store.settings["seasonal"] = True

    def test_title_tracks_only_today_even_under_real_weather(self):
        a = self.ambience
        a.place, a.observed, a.code = "sample", time.time(), 63
        for day, title in ((21,""), (22,"xiaoxue"), (23,"")):
            a.update_calendar(datetime(2026,11,day,14,tzinfo=timezone(timedelta(hours=8))))
            self.assertEqual(a.today_term, title)
            self.assertEqual(a.effect(), "rain")
            self.store.settings["seasonal"] = False
            self.assertEqual(a.today_term, "")
            self.store.settings["seasonal"] = True

    def test_reported_weather_is_only_the_current_observation(self):
        a = self.ambience
        a.update_calendar(datetime(2026,3,20,12))
        self.assertEqual(a.current_weather(), "")
        a.place, a.observed = "sample", time.time()
        for code, effect in ((0, "clear"), (1, "mostly_clear"), (2, "cloudy"), (71, "snow"), (-1, "")):
            a.code = code
            self.assertEqual(a.current_weather(), effect)
        a.code = 1
        a.temperature, a.is_day = 37., 1
        self.assertEqual(a.current_weather(), "heat")
        with patch("seasonal.time.time", return_value=a.observed + a.MAX_AGE + 1):
            self.assertEqual(a.current_weather(), "")

    def test_location_boundaries_and_weather_codes(self):
        self.assertIsNone(location_input("京都,日本"))
        self.assertEqual(location_input("35.011， 135.7654"), (35.01,135.77))
        for value in ("","91,0","0,-181","1,2,3"):
            with self.assertRaises(ValueError):
                location_input(value)
        for code, result in ((71,"snow"),(86,"snow"),(97,"thunder"),(61,"rain"),(0,""),(45,"fog")):
            self.assertEqual(weather_effect(code), result)

    def test_daytime_heat_cloud_wind_and_precipitation_are_mutually_exclusive(self):
        for code in (0, 1):
            for temp, daylight, expected in ((34.9,1,""), (35.,1,"heat"), (40.,0,""),
                                             (40.,None,""), (None,1,""), (float("nan"),1,"")):
                with self.subTest(code=code, temp=temp, daylight=daylight):
                    self.assertEqual(weather_effect(code,temp,daylight,15.), expected)
        for code in (2, 3):
            for speed, expected in ((None,"cloudy"), (9.9,"cloudy"), (10.,"wind"), (float("nan"),"cloudy")):
                with self.subTest(code=code, speed=speed):
                    self.assertEqual(weather_effect(code,40.,1,speed), expected)
        for expected, codes in (("fog",(45,48)), ("drizzle",(51,53,55,56,57)),
                                ("rain",(61,63,66,80,81)), ("downpour",(65,67,82)),
                                ("snow",(71,73,75,77,85,86)), ("thunder",(95,97)),
                                ("hail",(96,99)), ("",(-1,100))):
            for code in codes:
                self.assertEqual(weather_effect(code,40.,1,15.),expected,code)

    def test_weather_priority_and_shared_umbrella_eligibility(self):
        ambience = self.ambience
        ambience.place, ambience.observed, ambience.season = "sample", time.time(), "petals"
        ambience.is_day = 1
        for code, temp, wind, expected, sheltered in (
            (1,29.,15.,"petals",False), (3,39.,2.,"petals",False), (1,35.,14.,"heat",False),
            (2,39.,14.,"wind",False), (45,None,11.,"fog",False), (51,13.,11.,"drizzle",True),
            (63,12.,18.,"rain",True), (82,20.,21.,"downpour",True), (71,1.,11.,"snow",True),
            (97,28.,15.,"thunder",True), (99,12.,18.,"hail",True),
        ):
            with self.subTest(code=code):
                ambience.code, ambience.temperature, ambience.wind_speed = code, temp, wind
                self.assertEqual(ambience.effect(),expected)
                self.assertEqual(ambience.umbrella_pose(expected,2.,True),float(sheltered))
                self.assertEqual(ambience.umbrella_pose(expected,0.,False),0.)
        with patch("seasonal.time.time",return_value=ambience.observed+ambience.MAX_AGE+1):
            self.assertEqual(ambience.effect(),"petals")
        self.store.settings["seasonal"] = False
        ambience.code, ambience.wind_speed = 3, 1.
        self.assertEqual(ambience.effect(),"cloudy")

    def test_old_clear_cache_refetches_measurements_and_new_cache_restores_them(self):
        a = self.ambience
        stamp = int(time.time())
        place = "35,135"
        self.store.settings.update(local_weather=True,weather_place=place)
        self.store.write("weather-cache.json", {"place":place,"point":[35.,135.],
                         "resolved":"测试城市","code":1,"observed":stamp})
        manager = a.manager = Mock()
        a.configure()
        self.assertEqual(a.effect(),"")
        query = dict(QUrlQuery(manager.get.call_args.args[0].url()).queryItems())
        self.assertEqual(set(query["current"].split(",")),{"weather_code","temperature_2m","is_day","wind_speed_10m"})
        self.assertEqual((query["temperature_unit"],query["wind_speed_unit"]),("celsius","ms"))
        reply = a.reply
        reply.error.return_value = QNetworkReply.NoError
        reply.bytesAvailable.return_value = 150
        sample = {"time":stamp,"weather_code":1,"temperature_2m":36.5,"is_day":1,"wind_speed_10m":10.5}
        reply.readAll.return_value = json.dumps({"current":sample,
            "current_units":{"temperature_2m":"°C","wind_speed_10m":"m/s"}}).encode()
        a._received(reply,False)
        self.assertEqual(a.effect(),"heat")
        self.assertIn("36.5 °C",a.status)
        restored = SeasonalAmbience(self.store)
        self.addCleanup(restored.close)
        restored.configure()
        self.assertIsNone(restored.manager)
        self.assertEqual(restored.effect(),"heat")
        self.assertEqual(restored.wind_speed,10.5)
        # Missing or incorrectly dimensioned measurements never reuse the
        # previous observation to generate a sunny heat or wind animation.
        for code, units, expected in ((1,{"temperature_2m":"°F"},""),
                                      (3,{"wind_speed_10m":"km/h"},"cloudy")):
            a.refresh()
            reply = a.reply
            reply.readAll.return_value = json.dumps({"current":{**sample,"weather_code":code},
                                                     "current_units":units}).encode()
            a._received(reply,False)
            self.assertEqual(a.effect(),expected)

    def test_precipitation_and_petal_coverage_at_desktop_scale(self):
        # Alpha coverage, independent of the desktop colour behind the pet.
        # Each envelope rejects the earlier sparse stream at the same phase.
        for kind, minimum in (("rain",1450),("snow",1750),("petals",650)):
            image = QImage(512,526,QImage.Format_RGBA8888)
            image.fill(Qt.transparent)
            painter = QPainter(image)
            for front in (False,True):
                paint_ambience(painter,512,kind,2.28,MotionEngine().pose,0.,front)
            painter.end()
            alphas = bytes(image.constBits())[3::4]
            self.assertGreater(sum(a>35 for a in alphas),minimum,kind)

    def test_weather_request_lifecycle_place_change_timeout_and_disk_cache(self):
        a = self.ambience
        a.configure()
        self.assertIsNone(a.manager)
        manager = a.manager = Mock()
        replies = []
        def request(_):
            reply = Mock()
            reply.error.return_value = QNetworkReply.NoError
            reply.bytesAvailable.return_value = 128
            replies.append(reply)
            return reply
        manager.get.side_effect = request
        self.store.settings.update(local_weather=True,weather_place="Kyoto")
        a.configure()
        self.assertEqual(manager.get.call_args.args[0].url().host(), "geocoding-api.open-meteo.com")
        abandoned = replies[0]
        self.store.settings["weather_place"] = "35.01,135.77"
        a.configure()
        abandoned.abort.assert_called_once()
        a._received(abandoned, True)
        self.assertIs(a.reply, replies[-1])
        self.assertEqual(manager.get.call_args.args[0].url().host(),"api.open-meteo.com")
        replies[-1].readAll.return_value = json.dumps({"current":{"time":int(time.time()),"weather_code":65}}).encode()
        a._received(replies[-1], False)
        self.assertEqual(a.effect(),"downpour")
        cached = SeasonalAmbience(self.store)
        self.addCleanup(cached.close)
        cached.configure()
        self.assertIsNone(cached.manager)
        self.assertEqual(cached.effect(),"downpour")
        a.refresh()
        a._abort_timed_out()
        replies[-1].abort.assert_called_once()
        replies[-1].error.return_value = QNetworkReply.TimeoutError
        a._received(replies[-1], False)
        self.assertIn("重试",a.status)
        self.assertEqual(a.effect(),"downpour")
        with patch("seasonal.time.time",return_value=a.observed + a.MAX_AGE + 1):
            self.assertEqual(a.effect(),"")
        self.store.settings["local_weather"] = False
        a.configure()
        self.assertFalse(a.timer.isActive())
        self.assertFalse(a.request_limit.isActive())
        self.assertEqual(a.effect(),"")

    def test_real_controller_stands_in_rain_and_snow_and_still_accepts_touch(self):
        args = SimpleNamespace(data_dir=self.store.root, offline=True, smoke_test=True, show_panel=False)
        wall = datetime(2026,3,20,12)
        with patch.object(main.native, "IS_WINDOWS", False):
            c = main.Controller(self.app,args,local_now=lambda:wall)
            try:
                c.tick_timer.stop()
                p, pet, a = c.panel, c.pet, c.ambience
                pet.timer.stop()
                self.assertEqual(a.effect(),"petals")
                p.local_weather.setChecked(True)
                p.weather_place.setText("120,45")
                p.save()
                self.assertFalse(c.store.settings["local_weather"])
                self.assertIn("范围",p.weather_info.text())
                p.local_weather.setChecked(False)
                p.weather_choice.setCurrentIndex(p.weather_choice.findData("rain"))
                p.weather_preview.click()
                demo = p.season_demo
                self.assertTrue(demo.isVisible())
                demo.start -= 1.2
                demo.advance()
                self.assertGreater(demo.opening,.9)
                self.assertEqual(demo.pose.walk_mix,0.)
                self.assertLess(abs(grip_point(demo.pose,demo.opening).x()-256),57)
                self.assertTrue(demo.grab().width() >= 300)
                demo.start = time.monotonic()-11.25
                demo.advance()
                self.assertGreater(demo.opening,.2)
                self.assertLess(demo.opening,.9)
                demo.start = time.monotonic()-11.9
                demo.advance()
                self.assertEqual(demo.opening,0.)
                demo.close()
                self.assertFalse(demo.timer.isActive())
                self.assertEqual(a.effect(),"petals")
                # An in-progress walk and an overdue new walk both give way to weather.
                a.place, a.observed, a.code = "sample", time.time(), 61
                pet.target_x = pet.x() - 70
                pet.velocity = -22
                pet.next_pose = pet.next_move = -1
                pet.until = 0.
                position = QPoint(pet.pos())
                for _ in range(36):
                    pet.last_frame = time.monotonic()-.04
                    pet.animate()
                self.assertEqual(pet.atmosphere,"rain")
                self.assertGreater(a.umbrella,.9)
                self.assertIsNone(pet.target_x)
                self.assertEqual(pet.pos(),position)
                self.assertEqual(pet.velocity,0.)
                self.assertLess(pet.pose.walk_mix,.001)
                self.assertLess(abs(grip_point(pet.pose,a.umbrella).x()-256),57)
                samples = []
                draw = main.paint_weather_frame
                def record_paint(painter, size, kind, phase, pose, opening, image):
                    # A QWidget painter belongs to this paint event. Recording
                    # the QPainter itself keeps the backing store active after
                    # QWidget.grab() returns and can crash its later teardown.
                    samples.append((kind, opening))
                    draw(painter, size, kind, phase, pose, opening, image)
                with patch.object(main, "paint_weather_frame", new=record_paint):
                    pet.grab()
                self.assertTrue(any(kind=="rain" and opening > .9 for kind,opening in samples))
                # The smaller sheltered head is clickable at its rendered coordinates.
                rest_head = QPointF(pet.width()*.5,pet.width()*.24)
                shown = shelter_transform(pet.width(),a.umbrella).map(rest_head)
                mapped = pet.edge_contact(shown)
                self.assertLess((mapped-rest_head).manhattanLength(),.01)
                from PySide6.QtTest import QTest
                QTest.mousePress(pet,Qt.LeftButton,pos=shown.toPoint())
                self.assertTrue(pet.pressed_head)
                QTest.mouseRelease(pet,Qt.LeftButton,pos=shown.toPoint())
                pet.cancel_head_taps()
                a.code = 85
                pet.animate()
                self.assertEqual(pet.atmosphere, "snow")
                self.assertGreater(a.umbrella,.9)
                a.place = ""
                a.update_calendar(datetime(2026,12,22,12,tzinfo=timezone(timedelta(hours=8))))
                pet.animate()
                self.assertEqual(pet.atmosphere,"winter")
                self.assertGreater(a.umbrella,.9)
                self.assertTrue(pet.perform_action("greet",manual=True,interrupt=True))
                pet.dragging = True
                pet.animate()
                self.assertEqual(a.umbrella,0.)
            finally:
                c.shutdown()
                self.app.removeNativeEventFilter(c.hotkey)
                for widget in (c.pet.bubble,c.pet,c.panel,c.menu):
                    if widget is not None:
                        widget.hide()
                        widget.deleteLater()
                c.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_sheltered_fingers_cover_the_handle_as_the_arm_bends(self):
        renderer = PuppetRenderer(main.ROOT / "assets")
        engine = MotionEngine()
        for _ in range(76):
            idle = engine.update(.03)
        # Once the grasp closes, the curled fingers interrupt the visible
        # bamboo. During the initial reach the handle is still free.
        for opening in (.72,.86,1.):
            pose = shelter_pose(idle,opening)
            base = render_sheltered(renderer,512,pose,opening)
            frame = QImage(base.size(),QImage.Format_ARGB32_Premultiplied)
            frame.fill(Qt.transparent)
            with QPainter(frame) as p:
                paint_weather_frame(p,512,"",pose.time,pose,opening,base)
            palm = grip_point(pose,opening).toPoint() + QPoint(0,5)
            # The shaft shares this column. Visible warm skin should interrupt it.
            def is_skin(color):
                r,g,b,a = color.getRgb()
                return (a > 244 and r > 221 and r-g >= 9 and
                        0 <= g-b < 30 and r-g > 1.45*(g-b))
            covered = sum(is_skin(frame.pixelColor(palm.x(),palm.y()+dy)) for dy in range(-4,5))
            self.assertGreaterEqual(covered,5 if opening == 1. else 1,opening)
            if opening == 1.:
                local = local_grip(pose,opening)
                # The hand is just beyond the outer iris and still in front of her chest.
                self.assertGreater(local.x(),306)
                self.assertLess(local.x(),325)
                self.assertLess(local.y(),270)
                standing = renderer.render(512,pose)
                # Sample the standing fingers beyond the folded sleeve's
                # ecru hem. Its embroidery also contains skin-like colours.
                original_hand = [(x,y) for x in range(363,387) for y in range(281,309)
                                 if is_skin(standing.pixelColor(x,y))]
                self.assertGreater(len(original_hand),150)
                self.assertLess(sum(is_skin(base.pixelColor(x,y)) for x,y in original_hand),8)

    def test_visible_shaft_is_continuous_in_front_of_the_character(self):
        renderer = PuppetRenderer(main.ROOT / "assets")
        engine = MotionEngine()
        for _ in range(76):
            idle = engine.update(.03)
        # The weather transition uses this same range in reverse on closing.
        for size,dpr,opening in ((512,1.,.3),(512,1.,.65),(512,1.,1.),(300,1.5,1.)):
            with self.subTest(size=size,dpr=dpr,opening=opening):
                pose = shelter_pose(idle,opening)
                base = render_sheltered(renderer,size,pose,opening,dpr)
                subject = QImage(base.size(),base.format())
                subject.setDevicePixelRatio(dpr)
                subject.fill(Qt.transparent)
                actual = subject.copy()
                pole = subject.copy()
                with QPainter(actual) as p:
                    paint_weather_frame(p,size,"",pose.time,pose,opening,base)
                with QPainter(subject) as p:
                    p.setWorldTransform(shelter_transform(size,opening))
                    p.setRenderHint(QPainter.SmoothPixmapTransform)
                    p.drawImage(QPointF(),base)
                with QPainter(pole) as p:
                    p.setRenderHint(QPainter.Antialiasing)
                    p.translate(0,5)
                    p.scale(size/512,size/512)
                    _umbrella(p,pose,opening)
                expected = subject.copy()
                with QPainter(expected) as p:
                    p.drawImage(QPointF(),pole)
                palm = grip_point(pose,opening)
                unit = dpr*size/512
                x = int(palm.x()*unit)
                # Follow the actual shaft from below the paper to just above
                # the lacquered grip. Check every physical row, including opaque hair.
                first = round(5*dpr+192*unit)
                end = round(5*dpr+(palm.y()-23)*unit)
                opaque_rows = 0
                for y in range(first,end):
                    self.assertGreater(pole.pixelColor(x,y).alpha(),0,y)
                    opaque_rows += subject.pixelColor(x,y).alpha() > 240
                    ref = expected.pixelColor(x,y).getRgb()
                    seen = actual.pixelColor(x,y).getRgb()
                    self.assertLessEqual(max(abs(a-b) for a,b in zip(ref,seen)),4,y)
                self.assertGreater(opaque_rows,25*unit)

    def test_chinese_district_falls_back_to_nominatim_with_four_decimal_precision(self):
        a = self.ambience
        manager = a.manager = Mock()
        replies = []
        def request(_):
            reply = Mock()
            reply.error.return_value = QNetworkReply.NoError
            reply.bytesAvailable.return_value = 256
            replies.append(reply)
            return reply
        manager.get.side_effect = request
        self.store.settings.update(local_weather=True, weather_place="南京市溧水区")
        a.configure()
        self.assertEqual(manager.get.call_args.args[0].url().host(), "geocoding-api.open-meteo.com")
        # Open-Meteo 缺少“溧水区”条目，自动切换到 Nominatim 精细定位
        replies[-1].readAll.return_value = json.dumps({"results": []}).encode()
        a._received(replies[-1], True)
        self.assertEqual(manager.get.call_args.args[0].url().host(), "nominatim.openstreetmap.org")
        replies[-1].readAll.return_value = json.dumps([{
            "name": "溧水区",
            "lat": "31.65124",
            "lon": "119.02871",
            "address": {"county": "溧水区", "city": "南京市", "state": "江苏省", "country": "中国"},
        }]).encode()
        a._received(replies[-1], True, True)
        self.assertEqual(a.point, (31.6512, 119.0287))
        self.assertEqual(a.resolved, "溧水区 · 南京市 · 江苏省")
        # 中国区县优先请求中国气象局国家地面观测站实况（溧水站 58340）
        self.assertEqual(manager.get.call_args.args[0].url().host(), "weather.cma.cn")
        cma_query = dict(QUrlQuery(manager.get.call_args.args[0].url()).queryItems())
        self.assertEqual(cma_query.get("stationid"), "58340")
        now_dt = datetime.now(timezone(timedelta(hours=8)))
        replies[-1].readAll.return_value = json.dumps({
            "code": 0,
            "data": {
                "location": {"id": "58340", "name": "溧水", "timezone": 8},
                "lastUpdate": now_dt.strftime("%Y/%m/%d %H:%M"),
                "now": {"precipitation": 0.0, "temperature": 16.2, "windSpeed": 3.1, "humidity": 62.0},
                "daily": [{"date": now_dt.strftime("%Y/%m/%d"), "dayCode": 1, "dayText": "多云", "nightCode": 1, "nightText": "多云"}],
            },
        }).encode()
        a._received(replies[-1], False)
        self.assertIn("溧水区 · 南京市 · 江苏省", a.status)
        self.assertIn("16.2 °C", a.status)
        self.assertIn("中国气象局实况", a.status)
        self.assertEqual(a.effect(), "cloudy")
        # 重启后应保持 4 位坐标精度，不再降精度
        restored = SeasonalAmbience(self.store)
        self.addCleanup(restored.close)
        restored.configure()
        self.assertEqual(restored.point, (31.6512, 119.0287))
        self.assertEqual(restored.source, "cma")

    def test_cma_real_time_prevents_false_drizzle_and_falls_back_to_open_meteo(self):
        from miku_core.cma_weather import find_nearest_cma_station, map_cma_to_wmo_code, parse_cma_weather_view

        # 1) 中国坐标精准命中国家站，海外坐标直返 None
        self.assertEqual(find_nearest_cma_station(31.6512, 119.0287)[0], "58340")
        self.assertEqual(find_nearest_cma_station(39.92, 116.44)[0], "54433")
        self.assertIsNone(find_nearest_cma_station(35.01, 135.77))

        # 2) 防误报毛毛雨：当日预报写“小雨”但雨量筒实测 0.0mm -> 严格降级为阴天 (3)，绝不报毛毛雨
        self.assertEqual(map_cma_to_wmo_code(cma_code=7, cma_text="小雨", precipitation=0.0, temperature=8.5), 3)
        self.assertEqual(map_cma_to_wmo_code(cma_code=3, cma_text="阵雨", precipitation=0.0, temperature=12.0), 3)
        # 实测降水量 > 0 才按强度分级
        self.assertEqual(map_cma_to_wmo_code(cma_code=7, cma_text="小雨", precipitation=0.1, temperature=8.5), 51)
        self.assertEqual(map_cma_to_wmo_code(cma_code=8, cma_text="中雨", precipitation=1.5, temperature=8.5), 61)
        self.assertEqual(map_cma_to_wmo_code(cma_code=9, cma_text="大雨", precipitation=5.0, temperature=8.5), 65)
        self.assertEqual(map_cma_to_wmo_code(cma_code=14, cma_text="小雪", precipitation=0.3, temperature=-1.0), 71)
        self.assertEqual(map_cma_to_wmo_code(cma_code=4, cma_text="雷阵雨", precipitation=2.0, temperature=22.0), 95)

        # 3) 旧版 Open-Meteo 中国缓存自动升级刷新至 CMA，且 CMA 异常时无感回退 Open-Meteo
        a = self.ambience
        stamp = int(time.time())
        self.store.settings.update(local_weather=True, weather_place="南京市溧水区")
        self.store.write(
            "weather-cache.json",
            {
                "place": "南京市溧水区",
                "point": [31.6512, 119.0287],
                "resolved": "溧水区 · 江苏省",
                "code": 51,
                "observed": stamp,
                "temperature_2m": 7.8,
                "is_day": 0,
                "wind_speed_10m": 2.2,
            },
        )
        manager = a.manager = Mock()
        replies = []

        def fake_get(_req):
            rep = Mock()
            rep.error.return_value = QNetworkReply.NoError
            rep.bytesAvailable.return_value = 256
            replies.append(rep)
            return rep

        manager.get.side_effect = fake_get
        a.configure()
        # 旧 Open-Meteo 缓存触发立即切换 CMA
        self.assertEqual(manager.get.call_args.args[0].url().host(), "weather.cma.cn")
        # 模拟 CMA 偶发超时 -> 自动无感回退 Open-Meteo
        replies[-1].error.return_value = QNetworkReply.TimeoutError
        a._received(replies[-1], False)
        self.assertEqual(manager.get.call_args.args[0].url().host(), "api.open-meteo.com")
        replies[-1].readAll.return_value = json.dumps({
            "current": {"time": stamp, "weather_code": 2, "temperature_2m": 9.0, "is_day": 0, "wind_speed_10m": 1.5},
            "current_units": {"temperature_2m": "°C", "wind_speed_10m": "m/s"},
        }).encode()
        a._received(replies[-1], False)
        self.assertEqual(a.source, "open_meteo")
        self.assertEqual(a.effect(), "cloudy")

        # parse_cma_weather_view 过期数据拒绝
        stale = {
            "code": 0,
            "data": {
                "location": {"id": "58340", "name": "溧水", "timezone": 8},
                "lastUpdate": "2020/01/01 00:00",
                "now": {"precipitation": 0.0, "temperature": 8.0, "windSpeed": 1.0},
                "daily": [{"date": "2020/01/01", "dayCode": 0, "dayText": "晴"}],
            },
        }
        self.assertIsNone(parse_cma_weather_view(stale, now_ts=stamp))
