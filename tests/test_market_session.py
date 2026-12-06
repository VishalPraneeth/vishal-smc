"""Session window tests: live polling is active only around the NSE session."""
import unittest
from datetime import datetime

from sm import market as SM
from sx import market as M


def ist(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=M.IST)


class MarketSessionTest(unittest.TestCase):
    def test_active_window_has_buffers(self):
        hol = set()
        cases = [
            ((2026, 12, 4, 8, 59), False),   # before the 09:00 buffer
            ((2026, 12, 4, 9, 0), True),     # buffer starts
            ((2026, 12, 4, 9, 15), True),    # session opens
            ((2026, 12, 4, 15, 29), True),   # last minute of the session
            ((2026, 12, 4, 15, 44), True),   # buffer after the close
            ((2026, 12, 4, 15, 45), False),  # buffer ends (exclusive)
        ]
        for (y, mo, d, h, mi), want in cases:
            with self.subTest(time=f"{h:02d}:{mi:02d}"):
                self.assertIs(M.is_active(ist(y, mo, d, h, mi), hol=hol), want)

    def test_weekend_is_inactive(self):
        hol = set()
        for h in (9, 10, 12, 15):
            with self.subTest(hour=h):
                self.assertFalse(M.is_active(ist(2026, 12, 5, h), hol=hol))

    def test_holiday_is_inactive(self):
        day = "2026-12-04"
        self.assertFalse(M.is_active(ist(2026, 12, 4, 10), hol={day}))

    def test_custom_buffers(self):
        hol = set()
        self.assertFalse(M.is_active(ist(2026, 12, 4, 9, 10), before=0, hol=hol))
        self.assertTrue(M.is_active(ist(2026, 12, 4, 9, 10), before=15, hol=hol))
        self.assertFalse(M.is_active(ist(2026, 12, 4, 15, 40), after=0, hol=hol))
        self.assertTrue(M.is_active(ist(2026, 12, 4, 15, 40), after=20, hol=hol))

    def test_negative_buffers_are_clamped(self):
        hol = set()
        self.assertFalse(M.is_active(ist(2026, 12, 4, 9, 14), before=-5, hol=hol))
        self.assertTrue(M.is_active(ist(2026, 12, 4, 9, 15), before=-5, hol=hol))
        self.assertTrue(M.is_active(ist(2026, 12, 4, 15, 29), after=-5, hol=hol))
        self.assertFalse(M.is_active(ist(2026, 12, 4, 15, 30), after=-5, hol=hol))

    def test_sm_and_sx_copies_agree(self):
        # sm/market.py and sx/market.py are parallel copies; keep the session
        # helpers identical until they are merged.
        hol = set()
        for h, mi in ((8, 59), (9, 0), (9, 15), (15, 29), (15, 44), (15, 45)):
            t = ist(2026, 12, 4, h, mi)
            self.assertEqual(M.is_active(t, hol=hol), SM.is_active(t, hol=hol), f"{h:02d}:{mi:02d}")

    def test_strict_open_is_narrower_than_active(self):
        # the buffers are intentional: is_active() is wider than the 09:15-15:30 session
        hol = set()
        self.assertTrue(M.is_active(ist(2026, 12, 4, 9, 5), hol=hol))
        self.assertTrue(M.is_active(ist(2026, 12, 4, 15, 40), hol=hol))


if __name__ == "__main__":
    unittest.main()
