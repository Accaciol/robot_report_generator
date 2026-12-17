import unittest
from datetime import datetime

from core.history_manager import HistoryManager
from models import ExecutionStats, HistoryEntry


class TestHistoryManager(unittest.TestCase):
    def test_timestamp_handling(self):
        now = datetime(2026, 9, 11, 14, 30, 0)
        self.assertEqual(HistoryManager._timestamp(now), "2026-09-11T14:30:00")
        self.assertEqual(
            HistoryManager._timestamp("20260911 14:30:00"), "2026-09-11T14:30:00"
        )
        self.assertEqual(
            HistoryManager._timestamp("2026-09-11T14:30:00"), "2026-09-11T14:30:00"
        )

    def test_detect_flaky_tests(self):
        history = [
            HistoryEntry(
                timestamp="2026-09-10T10:00:00", total=2, passed=2,
                failed=0, skipped=0, elapsed_s=10, pass_rate=100,
                tests=[
                    {"stable_id": "Suite::T1", "test_name": "T1", "suite_name": "Suite", "status": "PASS"},
                    {"stable_id": "Suite::T2", "test_name": "T2", "suite_name": "Suite", "status": "PASS"},
                ],
            ),
            HistoryEntry(
                timestamp="2026-09-10T11:00:00", total=2, passed=1,
                failed=1, skipped=0, elapsed_s=10, pass_rate=50,
                tests=[
                    {"stable_id": "Suite::T1", "test_name": "T1", "suite_name": "Suite", "status": "FAIL"},
                    {"stable_id": "Suite::T2", "test_name": "T2", "suite_name": "Suite", "status": "PASS"},
                ],
            ),
            HistoryEntry(
                timestamp="2026-09-10T12:00:00", total=2, passed=2,
                failed=0, skipped=0, elapsed_s=10, pass_rate=100,
                tests=[
                    {"stable_id": "Suite::T1", "test_name": "T1", "suite_name": "Suite", "status": "PASS"},
                    {"stable_id": "Suite::T2", "test_name": "T2", "suite_name": "Suite", "status": "PASS"},
                ],
            ),
        ]

        flaky = HistoryManager.detect_flaky_tests(history)
        self.assertEqual(len(flaky), 1)
        self.assertEqual(flaky[0]["test_name"], "T1")
        self.assertEqual(flaky[0]["flips"], 2)
        # PASS -> FAIL -> PASS: 2 flips em 2 transições válidas => 0.0%
        self.assertEqual(flaky[0]["stability"], 0.0)

    def test_stability_ignores_skip_transitions_and_scales_by_max_transitions(self):
        history = [
            HistoryEntry(
                timestamp="2026-09-10T10:00:00", total=2, passed=2, failed=0, skipped=0, elapsed_s=5, pass_rate=100,
                tests=[
                    {"stable_id": "Suite::WithSkip", "test_name": "WithSkip", "suite_name": "Suite", "status": "PASS"},
                    {"stable_id": "Suite::Partial", "test_name": "Partial", "suite_name": "Suite", "status": "PASS"},
                ],
            ),
            HistoryEntry(
                timestamp="2026-09-10T11:00:00", total=2, passed=1, failed=0, skipped=1, elapsed_s=5, pass_rate=50,
                tests=[
                    {"stable_id": "Suite::WithSkip", "test_name": "WithSkip", "suite_name": "Suite", "status": "SKIP"},
                    {"stable_id": "Suite::Partial", "test_name": "Partial", "suite_name": "Suite", "status": "PASS"},
                ],
            ),
            HistoryEntry(
                timestamp="2026-09-10T12:00:00", total=2, passed=0, failed=2, skipped=0, elapsed_s=5, pass_rate=0,
                tests=[
                    {"stable_id": "Suite::WithSkip", "test_name": "WithSkip", "suite_name": "Suite", "status": "FAIL"},
                    {"stable_id": "Suite::Partial", "test_name": "Partial", "suite_name": "Suite", "status": "FAIL"},
                ],
            ),
            HistoryEntry(
                timestamp="2026-09-10T13:00:00", total=2, passed=1, failed=0, skipped=1, elapsed_s=5, pass_rate=50,
                tests=[
                    {"stable_id": "Suite::WithSkip", "test_name": "WithSkip", "suite_name": "Suite", "status": "SKIP"},
                    {"stable_id": "Suite::Partial", "test_name": "Partial", "suite_name": "Suite", "status": "PASS"},
                ],
            ),
            HistoryEntry(
                timestamp="2026-09-10T14:00:00", total=2, passed=1, failed=0, skipped=1, elapsed_s=5, pass_rate=50,
                tests=[
                    {"stable_id": "Suite::WithSkip", "test_name": "WithSkip", "suite_name": "Suite", "status": "SKIP"},
                    {"stable_id": "Suite::Partial", "test_name": "Partial", "suite_name": "Suite", "status": "PASS"},
                ],
            ),
        ]
        by_id = {item["stable_id"]: item for item in HistoryManager.detect_flaky_tests(history)}
        # PASS -> SKIP -> FAIL -> SKIP -> SKIP: 2 execuções válidas (1 transição), 1 flip => 0.0%
        self.assertEqual(by_id["Suite::WithSkip"]["stability"], 0.0)
        # PASS -> PASS -> FAIL -> PASS -> PASS: 5 execuções válidas (4 transições), 2 flips => 50.0%
        self.assertEqual(by_id["Suite::Partial"]["stability"], 50.0)

    def test_classify_failures_distinguishes_regression_recurrent_and_new(self):
        history = [
            HistoryEntry(
                timestamp="2026-09-10T10:00:00", total=3, passed=2, failed=1, skipped=0, elapsed_s=5, pass_rate=66.7,
                tests=[
                    {"stable_id": "S::Reg", "test_name": "Reg", "suite_name": "S", "status": "PASS"},
                    {"stable_id": "S::Rec", "test_name": "Rec", "suite_name": "S", "status": "FAIL"},
                    {"stable_id": "S::Ok", "test_name": "Ok", "suite_name": "S", "status": "PASS"},
                ],
            ),
            HistoryEntry(
                timestamp="2026-09-11T10:00:00", total=4, passed=1, failed=3, skipped=0, elapsed_s=5, pass_rate=25.0,
                tests=[
                    {"stable_id": "S::Reg", "test_name": "Reg", "suite_name": "S", "status": "FAIL"},
                    {"stable_id": "S::Rec", "test_name": "Rec", "suite_name": "S", "status": "FAIL"},
                    {"stable_id": "S::New", "test_name": "New", "suite_name": "S", "status": "FAIL"},
                    {"stable_id": "S::Ok", "test_name": "Ok", "suite_name": "S", "status": "PASS"},
                ],
            ),
        ]
        classified = HistoryManager.classify_failures(history)
        self.assertEqual(set(classified.keys()), {"S::Reg", "S::Rec", "S::New"})
        self.assertEqual(classified["S::Reg"]["kind"], "regression")
        self.assertEqual(classified["S::Reg"]["consecutive_failures"], 1)
        self.assertEqual(classified["S::Rec"]["kind"], "recurrent")
        self.assertEqual(classified["S::Rec"]["consecutive_failures"], 2)
        self.assertIn("2x seguidas", str(classified["S::Rec"]["label"]))
        self.assertEqual(classified["S::New"]["kind"], "new_failure")

    def test_build_test_histories_applies_date_version_and_query_filters(self):
        history = [
            HistoryEntry(
                timestamp="2026-09-01T10:00:00", total=2, passed=2, failed=0, skipped=0, elapsed_s=4,
                pass_rate=100, execution_id="e1", system_version="1.0.0",
                tests=[
                    {"stable_id": "Auth::Login", "test_name": "Login", "suite_name": "Auth", "status": "PASS", "elapsed_s": 1.2},
                    {"stable_id": "Cart::Add", "test_name": "Add", "suite_name": "Cart", "status": "PASS", "elapsed_s": 2.0},
                ],
            ),
            HistoryEntry(
                timestamp="2026-09-15T10:00:00", total=2, passed=1, failed=1, skipped=0, elapsed_s=5,
                pass_rate=50, execution_id="e2", system_version="2.0.0",
                tests=[
                    {"stable_id": "Auth::Login", "test_name": "Login", "suite_name": "Auth", "status": "FAIL", "elapsed_s": 1.8},
                    {"stable_id": "Cart::Add", "test_name": "Add", "suite_name": "Cart", "status": "PASS", "elapsed_s": 2.2},
                ],
            ),
        ]
        filtered = HistoryManager.build_test_histories(
            history, query="login", start_date="2026-09-10", end_date="2026-09-20", system_version="2.0"
        )
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["stable_id"], "Auth::Login")
        self.assertEqual(filtered[0]["total_runs"], 1)
        self.assertEqual(filtered[0]["last_status"], "FAIL")

    def test_compute_delta_stats(self):
        history = [
            HistoryEntry(
                timestamp="2026-09-10T10:00:00", version="v1", total=2,
                passed=1, failed=1, skipped=0, elapsed_s=10.0, pass_rate=50.0,
            ),
            HistoryEntry(
                timestamp="2026-09-10T11:00:00", version="v2", total=2,
                passed=2, failed=0, skipped=0, elapsed_s=8.0, pass_rate=100.0,
            ),
        ]
        current = ExecutionStats(total=2, passed=2, failed=0, skipped=0, elapsed_s=8.0)
        delta = HistoryManager.compute_delta_stats(current, history)
        self.assertTrue(delta.get("has_delta"))
        self.assertEqual(delta.get("pass_rate_delta"), 50.0)
        self.assertEqual(delta.get("failed_delta"), -1)


if __name__ == "__main__":
    unittest.main()
