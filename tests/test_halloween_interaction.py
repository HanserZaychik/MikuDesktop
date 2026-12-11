"""Halloween choices, desktop visibility and the flight of Miku's little bats."""
from datetime import date
import os
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from halloween_interaction import (ANSWER_SECONDS, FIRST_WAIT, PRANK_SECONDS, REPLAY_WAIT,
                                   HalloweenRound, HalloweenVisit, paint_prank)


DAY = "2026-10-31"


class HalloweenClockTests(unittest.TestCase):
    def test_automatic_once_after_available_time_and_day_boundaries(self):
        round_ = HalloweenRound()

        def poll(day, t, available=True, auto=True, completed=False):
            return round_.poll(day,t,available=available,automatic=auto,completed=completed)

        poll("2026-10-30", 5)
        poll("2026-10-30", 100)
        self.assertEqual(round_.phase, "idle")
        poll(DAY, 100, available=False)
        poll(DAY, 230)
        poll(DAY, 250, auto=False)
        poll(DAY, 290)
        poll(DAY, 290+FIRST_WAIT-.1)
        self.assertEqual(round_.phase, "idle")
        poll(DAY, 290+FIRST_WAIT)
        self.assertEqual(round_.phase, "asking")
        self.assertEqual(poll(DAY, 290+FIRST_WAIT+ANSWER_SECONDS), "timeout")
        self.assertEqual(round_.phase, "prank")
        poll(DAY, 370)
        self.assertEqual(round_.phase, "idle")
        poll(DAY, 420)
        self.assertEqual(round_.phase, "idle")
        self.assertTrue(round_.ask(421))
        poll("2026-11-01", 422)
        self.assertEqual(round_.phase, "idle")
        self.assertFalse(round_.ask(423))
        poll("2027-10-31", 600, completed=True)
        poll("2027-10-31", 645, completed=True)
        self.assertEqual(round_.phase, "idle")
        self.assertTrue(round_.ask(645))

    def test_interruption_or_standby_do_not_count_as_refusal(self):
        r = HalloweenRound()
        r.set_day(DAY)
        r.ask(0)
        self.assertEqual(r.poll(DAY,5,available=False,automatic=True,completed=False),"")
        self.assertEqual(r.phase, "idle")
        self.assertFalse(r.played)
        self.assertTrue(r.ask(6))
        self.assertEqual(r.poll(DAY,1000,available=True,automatic=True,completed=False),"")
        self.assertEqual(r.phase, "idle")
        self.assertFalse(r.played)


class TestPet(QWidget):
    def area(self):
        return QRect(-200,0,900,600)


class HalloweenUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.now, self.allowed = 100., True
        self.pet = TestPet()
        self.pet.setGeometry(420,315,265,280)
        self.pet.show()
        self.treat = Mock(return_value=True)
        self.visit = HalloweenVisit(self.pet, eligible=lambda: self.allowed, give_candy=self.treat,
                                    clock=lambda: self.now)
        self.results = []
        self.visit.resolved.connect(lambda day, result: self.results.append((day,result)))

    def tearDown(self):
        self.visit.cancel()
        self.pet.hide()
        self.pet.deleteLater()
        self.app.processEvents()

    def test_click_give_accepts_once_and_quick_repeat_does_not_extend_deadline(self):
        v = self.visit
        self.assertTrue(v.invite(date.fromisoformat(DAY)))
        deadline = v.round.deadline
        self.now += 5.
        self.assertTrue(v.invite(DAY))
        self.assertEqual(v.round.deadline,deadline)
        self.assertTrue(self.pet.area().contains(v.prompt.frameGeometry()))
        self.assertTrue(v.prompt.windowFlags() & Qt.WindowDoesNotAcceptFocus)
        self.treat.return_value = False
        v.prompt.give.click()
        self.assertEqual(v.phase, "asking")
        self.assertFalse(self.results)
        self.treat.return_value = True
        v.prompt.give.click()
        self.assertEqual(v.windows(),())
        self.assertEqual(self.results,[(DAY,"treat")])
        self.assertFalse(v.answer(True))
        self.assertEqual(self.treat.call_count,2)
        self.assertFalse(v.invite(DAY))
        self.now += REPLAY_WAIT
        self.assertTrue(v.invite(DAY))

    def test_timeout_and_decline_both_release_mouse_transparent_animation(self):
        v = self.visit
        self.assertTrue(v.invite(DAY))
        v.prompt.decline.click()
        self.assertEqual(v.phase, "prank")
        self.assertEqual(v.windows(),(v.prank,))
        self.assertTrue(v.prank.windowFlags() & Qt.WindowTransparentForInput)
        self.assertTrue(v.prank.testAttribute(Qt.WA_TransparentForMouseEvents))
        self.assertEqual(v.prank.direction,-1)
        self.assertTrue(self.pet.area().contains(v.prank.geometry()))
        self.now += max(PRANK_SECONDS, REPLAY_WAIT)+.01
        v.tick(DAY,available=True,automatic=True,completed=True)
        self.assertEqual(v.windows(),())
        self.pet.move(-190,8)
        self.assertTrue(v.invite(DAY))
        self.now += ANSWER_SECONDS
        v.prompt.give.click()
        self.assertEqual(v.prank.direction,1)
        self.assertTrue(self.pet.area().contains(v.prank.geometry()))
        self.assertEqual(self.results,[(DAY,"declined"),(DAY,"timeout")])
        self.treat.assert_not_called()
        self.pet.hide()
        self.assertEqual(v.windows(),())
        self.assertFalse(v.prank.timer.isActive())

    def test_button_checks_real_date_and_mode_before_periodic_rollover(self):
        self.visit.invite(DAY)
        self.allowed = False
        self.visit.prompt.give.click()
        self.assertEqual(self.visit.phase, "idle")
        self.assertFalse(self.results)
        self.treat.assert_not_called()
        self.allowed = True
        self.assertFalse(self.visit.invite("2026-11-01"))
        self.assertEqual(self.visit.windows(),())

    def test_bats_and_lanterns_travel_out_into_the_desktop_and_vanish(self):
        def ink_at(t):
            image = QImage(530,238,QImage.Format_RGBA8888)
            image.fill(Qt.transparent)
            with QPainter(image) as painter:
                paint_prank(painter,image.rect(),QPointF(30,115),1,t)
            return [(i%530,i//530) for i,alpha in enumerate(bytes(image.constBits())[3::4]) if alpha>28]
        early = ink_at(.5)
        late = ink_at(2.8)
        trail = ink_at(5.2)
        self.assertGreater(len(early),120)
        self.assertGreater(max(x for x,y in late)-max(x for x,y in early),220)
        self.assertGreater(max(x for x,y in trail)-min(x for x,y in trail),290)
        self.assertFalse(ink_at(PRANK_SECONDS))
