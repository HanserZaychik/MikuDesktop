"""The occasional daytime cuddle uses the same direct-interaction clock as idle gestures."""
from idle_events import IdleGestureSchedule


class FufuEventSchedule(IdleGestureSchedule):
    FIRST_AFTER = 8 * 60
    RETRY_RANGE = (4 * 60, 6 * 60)
    CHANCE = .35
    COOLDOWN = 30 * 60

    def due(self, now, local_hour, *, available, ready=True):
        return super().due(now, available=available and 8 <= local_hour < 24, ready=ready)
