import unittest

from request_counter import RequestWindow


class RequestWindowTests(unittest.TestCase):
    def test_excludes_status_scrape_and_keeps_external_requests_for_60_seconds(self):
        window = RequestWindow()
        window.observe(100, now=0)
        window.observe(104, now=2)

        self.assertEqual(window.snapshot(now=2)[0], 3)
        self.assertEqual(window.snapshot(now=61)[0], 3)
        self.assertEqual(window.snapshot(now=62)[0], 0)

    def test_counter_reset_discards_old_samples(self):
        window = RequestWindow()
        window.observe(100, now=0)
        window.observe(103, now=2)
        window.observe(1, now=4)

        self.assertEqual(window.snapshot(now=4)[0], 0)


if __name__ == "__main__":
    unittest.main()
