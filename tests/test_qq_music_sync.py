import unittest

from qq_music_sync import QQMusicSync


class QQMusicSyncTests(unittest.TestCase):
    def setUp(self):
        self.sync = QQMusicSync()

    def observe(self, status, now, allow=True):
        return self.sync.observe(status, now, allow_follow=allow)

    def poll(self, now, allow=True):
        return self.sync.poll(now, allow_follow=allow)

    def acknowledge(self, token, ok, now, allow=True):
        return self.sync.playlist_result(token, ok, now, allow_follow=allow)

    def test_play_and_click_may_arrive_in_either_order(self):
        for already_playing in (False, True):
            with self.subTest(already_playing=already_playing):
                self.sync = QQMusicSync()
                token = self.sync.request(0)
                if already_playing:
                    self.assertIsNone(self.observe("playing", .2))
                    self.assertEqual(self.acknowledge(token, True, .3), "manual_sing")
                else:
                    self.assertIsNone(self.acknowledge(token, True, .2))
                    self.assertEqual(self.observe("playing", .3), "manual_sing")
                self.assertIsNone(self.sync.pending)
                self.assertTrue(self.sync.singing)
                self.assertIsNone(self.acknowledge(token, True, .5))
                self.assertIsNone(self.observe("playing", .6))

    def test_existing_queue_can_remain_playing_across_authorised_playlist_click(self):
        self.assertEqual(self.observe("playing", 0), "follow_sing")
        self.sync.dismiss()
        token = self.sync.request(1)
        self.assertEqual(token, self.sync.request(1.1))
        self.assertEqual(self.acknowledge(token, True, 1.2, allow=False), "manual_sing")
        self.assertIsNone(self.poll(2))

    def test_cutting_tracks_keeps_performance_running_without_return_actions(self):
        self.assertEqual(self.observe("playing", 0), "follow_sing")
        for status, now in (("playing", 1), ("changing", 2), ("paused", 2.3),
                            ("playing", 3), ("absent", 4), ("playing", 6),
                            ("stopped", 9), ("opened", 9.4), ("playing", 15)):
            self.assertIsNone(self.observe(status, now))
            self.assertTrue(self.sync.singing)
        self.assertIsNone(self.sync.pending)

    def test_stable_pause_returns_once_and_resume_follows_without_playlist(self):
        self.observe("playing", 0)
        self.assertIsNone(self.observe("paused", 1))
        self.assertIsNone(self.poll(2.1))
        self.assertEqual(self.poll(2.21), "normal")
        self.assertFalse(self.sync.singing)
        self.assertIsNone(self.observe("paused", 3))
        self.assertEqual(self.observe("playing", 4), "follow_sing")
        self.assertIsNone(self.sync.pending)

    def test_missing_session_grace_but_monitor_failure_does_not_end_a_performance(self):
        self.observe("playing", 0)
        self.observe("unknown", 1)
        self.assertIsNone(self.poll(40))
        self.observe("opened", 41)
        self.assertIsNone(self.poll(60))
        self.observe("absent", 61)
        self.assertIsNone(self.poll(63))
        self.assertEqual(self.poll(65), "normal")

    def test_scheduled_sleep_and_manual_dismissal_ignore_the_same_queue(self):
        self.observe("playing", 0)
        self.sync.dismiss()
        self.assertIsNone(self.observe("changing", 1, allow=False))
        self.assertIsNone(self.observe("playing", 2, allow=False))
        self.assertIsNone(self.poll(4, allow=True))
        self.assertIsNone(self.observe("paused", 6))
        self.assertIsNone(self.observe("playing", 6.5))
        self.assertIsNone(self.observe("stopped", 8))
        # No intervening timer tick: a known sustained stop still releases the mute.
        self.assertEqual(self.observe("playing", 10), "follow_sing")

    def test_new_playback_while_sleeping_only_follows_after_next_real_pause(self):
        self.assertIsNone(self.observe("playing", 1, allow=False))
        self.assertIsNone(self.poll(60, allow=True))
        self.assertIsNone(self.observe("paused", 100))
        self.assertIsNone(self.poll(103))
        self.assertEqual(self.observe("playing", 105), "follow_sing")

    def test_failed_navigation_does_not_follow_the_unrelated_previous_queue(self):
        token = self.sync.request(0)
        self.observe("playing", 1)
        self.assertEqual(self.acknowledge(token, False, 2), "failed")
        self.assertFalse(self.sync.singing)
        self.assertIsNone(self.poll(100))
        self.assertIsNone(self.acknowledge(token, True, 101))
        self.assertIsNone(self.observe("paused", 102))
        self.assertEqual(self.observe("playing", 104), "follow_sing")

    def test_cancelled_and_replaced_request_rejects_late_callbacks(self):
        self.observe("paused", 0)
        first = self.sync.request(1)
        self.sync.dismiss(1.2)
        self.assertIsNone(self.observe("playing", 1.3))
        second = self.sync.request(2)
        self.assertNotEqual(first, second)
        self.assertIsNone(self.acknowledge(first, True, 2.2))
        self.assertEqual(self.sync.pending, second)
        self.assertEqual(self.acknowledge(second, True, 2.4), "manual_sing")

    def test_timeout_for_worker_and_for_play_confirmation_with_no_retries(self):
        token = self.sync.request(0)
        self.assertEqual(self.poll(QQMusicSync.REQUEST_SECONDS), "timeout")
        self.assertIsNone(self.acknowledge(token, True, 38))
        next_token = self.sync.request(40)
        self.assertIsNone(self.acknowledge(next_token, True, 45, allow=False))
        self.assertIsNone(self.acknowledge(next_token, True, 50, allow=False))
        self.assertEqual(self.poll(45 + QQMusicSync.CONFIRM_SECONDS, allow=False), "timeout")
        self.assertIsNone(self.poll(100))
        self.assertFalse(self.sync.singing)

    def test_deadline_only_arms_a_timer_for_pending_work(self):
        self.assertIsNone(self.sync.next_deadline)
        self.observe("playing", 0)
        self.assertIsNone(self.sync.next_deadline)
        self.observe("paused", 4)
        self.assertAlmostEqual(self.sync.next_deadline, 4 + self.sync.PAUSE_SECONDS)
        self.observe("playing", 4.4)
        self.assertIsNone(self.sync.next_deadline)
        self.sync.dismiss(4.7)
        self.observe("absent", 5)
        release = 5 + self.sync.SESSION_GONE_SECONDS
        self.assertEqual(self.sync.next_deadline, release)
        self.poll(release)
        self.assertIsNone(self.sync.next_deadline)
        token = self.sync.request(10)
        self.assertEqual(self.sync.next_deadline, 10 + self.sync.REQUEST_SECONDS)
        self.acknowledge(token, True, 13)
        self.assertEqual(self.sync.next_deadline, 13 + self.sync.CONFIRM_SECONDS)
        self.observe("playing", 15)
        self.assertIsNone(self.sync.next_deadline)


if __name__ == "__main__":
    unittest.main()
