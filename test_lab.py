import hashlib
import unittest
from unittest.mock import patch
import lab
from worker.worker import process


class LabTests(unittest.TestCase):
    def test_output(self):
        events = []
        process(events.append, lambda _: None)
        expected = hashlib.sha256()
        for value in range(96):
            expected.update(bytes([value]) * (1 << 20))
        self.assertEqual(events[-1], dict(kind="complete", records=96,
                                          checksum=expected.hexdigest()))
        self.assertEqual(events[0]["kind"], "warning")

    def test_no_swap(self):
        with self.assertRaises(SystemExit), patch("lab.docker", return_value=
                '{"OSType":"linux","MemoryLimit":true,"SwapLimit":false}') as cli:
            lab.main()
        cli.assert_called_once()

    def test_limit_mismatch_cleans_up_before_start(self):
        with patch("lab.docker", side_effect=["owned", "{}", "removed"]) as cli:
            with self.assertRaises(RuntimeError):
                lab.capture("image", 48, 15)
            self.assertEqual(cli.call_args.args, ("rm", "-f", "owned"))
            self.assertFalse(any(c.args[0] == "start" for c in cli.call_args_list))

    def test_missing_oom_is_unknown(self):
        state = {"StartedAt": "a", "FinishedAt": "b", "ExitCode": 137}
        with patch("lab.inspect", side_effect=[dict(Memory=48 << 20, MemorySwap=48 << 20),
                                               False, state]), patch("lab.docker", return_value=""):
            self.assertIsNone(lab.capture("image", 48, 15)["runtime"]["OOMKilled"])

    def test_worker_silent_exit_and_sigterm_modes(self):
        from worker.worker import main
        import os
        import signal
        events = []
        self.assertEqual(main("silent137", events.append, lambda _: None), 137)
        self.assertEqual([e["kind"] for e in events], ["warning", "progress"])
        events = []
        with patch("worker.worker.os.kill") as kill:
            self.assertEqual(main("sigterm", events.append, lambda _: None), 143)
            kill.assert_called_once_with(os.getpid(), signal.SIGTERM)

    def test_signal_order_matters_even_with_ack(self):
        from verify import ordered_stop
        def stamp(second):
            return f"1970-01-01T00:00:0{second}Z"
        bundle = dict(runtime=dict(StartedAt=stamp(1), FinishedAt=stamp(4)),
                      supervisor=[dict(kind="deadline_expired", at=stamp(2)),
                                  dict(kind="stop_acknowledged", at=stamp(5))],
                      signals=[dict(signal="9", time_ns=3000000000)])
        self.assertTrue(ordered_stop(bundle))
        bundle["signals"][0]["time_ns"] = 4500000000
        self.assertFalse(ordered_stop(bundle))
        bundle["signals"] = []
        self.assertFalse(ordered_stop(bundle))
