from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import call, patch

from django.db import OperationalError
from django.test import SimpleTestCase

from ..views import scoresheets


class RankingWorkerTests(SimpleTestCase):
    def test_concurrent_arrivals_share_one_worker_and_get_a_followup_pass(self):
        started, release = Event(), Event()
        calls = []

        def recompute(contest):
            calls.append(contest)
            if len(calls) == 1:
                started.set()
                release.wait(10)

        with (
            patch.object(scoresheets, "_pending_contests", set()),
            patch.object(scoresheets, "_tabulation_worker", None),
            patch("emdcbackend.views.tabulation.recompute_totals_and_ranks", side_effect=recompute),
        ):
            scoresheets._enqueue_tabulation([1])
            worker = scoresheets._tabulation_worker
            try:
                self.assertTrue(started.wait(5))
                with ThreadPoolExecutor(max_workers=24) as pool:
                    list(pool.map(scoresheets._enqueue_tabulation, [[1, 2]] * 60))
                self.assertIs(scoresheets._tabulation_worker, worker)
                self.assertEqual(scoresheets._pending_contests, {1, 2})
            finally:
                release.set()
                worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(calls, [1, 1, 2])
            self.assertIsNone(scoresheets._tabulation_worker)

    def test_transient_failure_releases_connection_before_retry(self):
        with (
            patch("emdcbackend.views.tabulation.recompute_totals_and_ranks",
                  side_effect=[OperationalError(), None]) as refresh,
            patch.object(scoresheets.connections, "close_all") as close,
            patch.object(scoresheets, "sleep", side_effect=lambda _: close.assert_called_once()),
        ):
            scoresheets._refresh_rankings(5)
            self.assertEqual(refresh.call_count, 2)

    def test_outage_is_bounded_and_does_not_drop_other_contests(self):
        with (
            patch.object(scoresheets, "_pending_contests", {1, 2}),
            patch.object(scoresheets, "_tabulation_worker", object()),
            patch.object(scoresheets, "sleep") as pause,
            patch.object(scoresheets.connections, "close_all"),
            patch("emdcbackend.views.tabulation.recompute_totals_and_ranks",
                  side_effect=[OperationalError()] * 3 + [None]) as refresh,
            self.assertLogs(scoresheets.logger, level="ERROR"),
        ):
            scoresheets._drain_tabulation_queue()
            self.assertEqual([c.args[0] for c in refresh.call_args_list], [1, 1, 1, 2])
            self.assertEqual(pause.call_args_list, [call(0.75), call(0.25), call(0.5)])

    def test_arrivals_during_fixed_batch_window_are_included_once(self):
        with (
            patch.object(scoresheets, "_pending_contests", {1}),
            patch.object(scoresheets, "_tabulation_worker", object()),
            patch.object(scoresheets, "sleep", side_effect=lambda _: scoresheets._enqueue_tabulation([1, 2])) as wait,
            patch.object(scoresheets.connections, "close_all"),
            patch("emdcbackend.views.tabulation.recompute_totals_and_ranks") as recalculate,
        ):
            scoresheets._drain_tabulation_queue()
            wait.assert_called_once_with(0.75)
            self.assertEqual(recalculate.call_args_list, [call(1), call(2)])
            self.assertIsNone(scoresheets._tabulation_worker)
