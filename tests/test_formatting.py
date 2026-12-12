from __future__ import annotations

import unittest

from app.core.formatting import format_duration_hms


class DurationFormattingTests(unittest.TestCase):
    def test_193_duration_is_hh_mm_ss(self):
        self.assertEqual(format_duration_hms(0), "00:00:00")
        self.assertEqual(format_duration_hms(37.9), "00:00:37")
        self.assertEqual(format_duration_hms(4 * 60 + 27), "00:04:27")
        self.assertEqual(format_duration_hms(3600 + 12 * 60 + 5), "01:12:05")
        self.assertEqual(format_duration_hms(27 * 3600 + 3 * 60 + 44), "27:03:44")
        self.assertEqual(format_duration_hms(None, empty="-"), "-")
