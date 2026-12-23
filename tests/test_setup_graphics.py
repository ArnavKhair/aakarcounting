import subprocess
import unittest
from unittest import mock

from tools import setup_graphics as setup


class BuildTest(unittest.TestCase):
    def test_which_build(self):
        for system, capability, build in (
                ("Windows", 8.9, "cu132"),   # RTX 40
                ("Windows", 12.0, "cu132"),  # RTX 50
                ("Windows", 7.5, "cu132"),   # RTX 20, GTX 16
                ("Windows", 6.1, "cu126"),   # GTX 10
                ("Windows", None, None), ("Linux", 8.9, None), ("Darwin", None, None)):
            with self.subTest(system=system, capability=capability):
                self.assertEqual(setup.build_for(system, capability), build)


class CardTest(unittest.TestCase):
    def ask(self, **answer):
        with mock.patch("subprocess.run", **answer):
            return setup.compute_capability()

    def test_the_newest_card_counts(self):
        done = subprocess.CompletedProcess([], 0, stdout="6.1\n8.6\n")
        self.assertEqual(self.ask(return_value=done), 8.6)

    def test_no_card(self):
        self.assertIsNone(self.ask(side_effect=FileNotFoundError))
        self.assertIsNone(self.ask(return_value=subprocess.CompletedProcess([], 9, stdout="")))
        self.assertIsNone(self.ask(return_value=subprocess.CompletedProcess([], 0, stdout="[N/A]")))
        self.assertIsNone(self.ask(return_value=subprocess.CompletedProcess([], 0, stdout="")))


class InstallTest(unittest.TestCase):
    def run_main(self, works, installs=True):
        with mock.patch.object(setup, "build_for", return_value="cu132"), \
                mock.patch.object(setup, "compute_capability", return_value=8.9), \
                mock.patch.object(setup, "card_works", side_effect=works), \
                mock.patch.object(setup, "pip", return_value=installs) as pip, \
                mock.patch("builtins.print") as said:
            setup.main()
        return [call.args[0] for call in pip.call_args_list], said.call_args.args[0]

    def test_a_card_that_works_is_left_alone(self):
        self.assertEqual(self.run_main([True])[0], [])

    def test_the_processor_only_build_is_replaced(self):
        steps, said = self.run_main([False, True])
        self.assertEqual(steps, ["uninstall", "install"])
        self.assertIn("ready", said)

    def test_what_to_do_when_it_does_not_work(self):
        self.assertIn("driver", self.run_main([False, False])[1])
        self.assertIn("download failed", self.run_main([False], installs=False)[1])


if __name__ == "__main__":
    unittest.main()
