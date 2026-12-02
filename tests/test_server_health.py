from types import SimpleNamespace
import unittest
from unittest.mock import patch

import requests

from services import server_health as health


class ApplicationHealthTests(unittest.TestCase):
    @patch.object(health.requests.Session, "get")
    def test_checks_internal_http_without_following_https_redirects(self, get):
        get.return_value.status_code = 200
        result, alert = health.check_application()

        self.assertEqual(result["status"], "OK")
        self.assertIsNone(alert)
        get.assert_called_once_with(
            "http://web:5000/health",
            headers={"X-Forwarded-Proto": "https"},
            timeout=(2, 5),
            allow_redirects=False,
        )

    @patch.object(health.requests.Session, "get")
    def test_http_errors_and_redirects_remain_critical(self, get):
        for status_code in (302, 503):
            with self.subTest(status_code=status_code):
                get.return_value.status_code = status_code
                result, alert = health.check_application()
                self.assertEqual(result["status"], "CRITICAL")
                self.assertEqual(result["http_status"], status_code)
                self.assertIn(str(status_code), alert)

    @patch.object(health.requests.Session, "get", side_effect=requests.ConnectTimeout("timed out"))
    def test_unreachable_app_remains_critical(self, _get):
        result, alert = health.check_application()
        self.assertEqual(result["status"], "CRITICAL")
        self.assertIn("timed out", alert)


class MemoryHealthTests(unittest.TestCase):
    def check(self, *, available_gib, swap_free_gib, stalls=None, swap_rate_mib=0, swap_total_gib=12):
        total = 12 * health.GIB
        available = int(available_gib * health.GIB)
        free = int(swap_free_gib * health.GIB)
        swap_total = int(swap_total_gib * health.GIB)
        swap_used = swap_total - free
        memory = SimpleNamespace(total=total, available=available, percent=round(100 * (total - available) / total, 1))
        swap = SimpleNamespace(total=swap_total, free=free, used=swap_used,
                               percent=100 * swap_used / swap_total if swap_total else 0,
                               sout=swap_rate_mib * health.MIB)
        with (
            patch.object(health.psutil, "virtual_memory", return_value=memory),
            patch.object(health.psutil, "swap_memory", return_value=swap),
            patch.object(health, "memory_stall_percent", return_value=stalls),
            patch.object(health, "monotonic", return_value=101),
            patch.object(health.Path, "is_file", return_value=True),
            patch.object(health.platform, "release", return_value="7.2.12-orbstack"),
        ):
            return health.check_memory((100, 0))

    def test_ninety_three_percent_with_swap_headroom_warns(self):
        result, alert = self.check(available_gib=0.828, swap_free_gib=4)
        self.assertEqual(result["status"], "WARNING")
        self.assertIn("Docker VM memory at 93.1%", alert)
        self.assertEqual(result["swap_free_gb"], "4.0")

    def test_low_ram_and_exhausted_swap_are_critical(self):
        result, alert = self.check(available_gib=0.3, swap_free_gib=0.2)
        self.assertEqual(result["status"], "CRITICAL")
        self.assertIn("low swap headroom", alert)

    def test_low_ram_without_swap_is_critical(self):
        result, _ = self.check(available_gib=0.3, swap_free_gib=0, swap_total_gib=0)
        self.assertEqual(result["status"], "CRITICAL")

    def test_sustained_stalls_are_critical_even_with_swap_capacity(self):
        result, _ = self.check(available_gib=0.7, swap_free_gib=4, stalls=2.5)
        self.assertEqual(result["status"], "CRITICAL")

    def test_nontrivial_swapout_with_little_headroom_is_critical(self):
        result, _ = self.check(available_gib=0.7, swap_free_gib=0.6, swap_rate_mib=38)
        self.assertEqual(result["status"], "CRITICAL")

    def test_headroom_is_healthy(self):
        result, alert = self.check(available_gib=4, swap_free_gib=6)
        self.assertEqual(result["status"], "OK")
        self.assertIsNone(alert)


if __name__ == "__main__":
    unittest.main()
