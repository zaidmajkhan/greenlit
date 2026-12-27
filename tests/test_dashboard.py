"""Opening the dashboard twice goes back to the one already running."""

from __future__ import annotations

import threading
import unittest
from unittest.mock import patch

from outreach import dashboard


class ShowRunningTest(unittest.TestCase):
    def setUp(self) -> None:
        server = dashboard.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_address[1]}/"

    def test_open_window_is_reused_and_told_to_refresh(self) -> None:
        before = dashboard.SHOWN[0]
        with (
            patch.object(dashboard, "focus_window", return_value=True),
            patch.object(dashboard, "open_window") as opened,
        ):
            dashboard.show_running(self.url)
        opened.assert_not_called()
        self.assertEqual(dashboard.SHOWN[0], before + 1)

    def test_a_window_opens_if_the_last_one_was_closed(self) -> None:
        with (
            patch.object(dashboard, "STARTED", dashboard.time.monotonic() - 60),
            patch.object(dashboard, "focus_window", return_value=False),
            patch.object(dashboard, "open_window") as opened,
        ):
            dashboard.show_running(self.url)
        opened.assert_called_once_with(self.url)


if __name__ == "__main__":
    unittest.main()
