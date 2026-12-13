from pathlib import Path
import sys
from threading import Event
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dnsrefresh import DNSChange, domain_keys, scan, shared_addresses


class DNSRefreshTests(unittest.TestCase):
    def test_select_only_supported_saved_domains(self):
        mapping = {key: "" for key in (
            "a.example", "b.example", "192.0.2.4", "192.0.2.0/24", "  ", "UPPER.example",
            "malformed", "https://example.org/path", "fe80::1",
        )}
        self.assertEqual(domain_keys(mapping), ["a.example", "b.example"])

    def test_check_compares_legacy_string_and_ignores_order(self):
        saved = {"a.example": "192.0.2.4", "b.example": ["192.0.2.20", "192.0.2.10"]}
        replies = {"a.example": ["192.0.2.30", "192.0.2.5", "192.0.2.5"],
                   "b.example": ["192.0.2.10", "192.0.2.20"]}
        changes, failures, checked = scan(
            lambda key: (key, replies[key]), saved, domain_keys(saved), float("inf"), Event()
        )
        self.assertEqual(changes, {"a.example": DNSChange(("192.0.2.4",), ("192.0.2.5", "192.0.2.30"))})
        self.assertEqual((failures, checked), ([], 2))
        self.assertEqual(saved["a.example"], "192.0.2.4")

    def test_unavailable_empty_and_wrong_name_do_not_propose_removals(self):
        saved = {key: "192.0.2.4" for key in ("a.example", "b.example", "c.example", "d.example")}

        def resolve(key):
            if key == "a.example":
                raise OSError("offline")
            if key == "b.example":
                return key, []
            if key == "c.example":
                return "alias.example", ["192.0.2.5"]
            return key, ["fe80::1"]

        self.assertEqual(scan(resolve, saved, domain_keys(saved), float("inf"), Event()),
                         ({}, domain_keys(saved), 4))

    def test_scan_respects_batch_selection_deadline_and_cancellation(self):
        saved = {"a.example": "", "b.example": ""}
        calls = []
        stop = Event()

        def resolve(key):
            calls.append(key)
            stop.set()
            return key, ["192.0.2.5"]

        self.assertEqual(scan(resolve, saved, domain_keys(saved), 0, stop), ({}, [], 0))
        self.assertEqual(calls, [])
        self.assertEqual(scan(resolve, saved, domain_keys(saved), float("inf"), stop)[2], 1)
        self.assertEqual(calls, ["a.example"])

    def test_shared_warnings_include_other_domains_literals_and_prefixes(self):
        change = DNSChange(("192.0.2.4",), ("198.51.100.55",))
        saved = {"a.example": "192.0.2.4", "b.example": ["192.0.2.4"], "192.0.2.4": "",
                 "192.0.2.0/24": "", "c.example": "", "bad/prefix": ""}
        proposed = {"a.example": change, "c.example": DNSChange((), ("198.51.100.55",))}
        self.assertEqual(shared_addresses("a.example", change, saved, proposed),
                         {"192.0.2.4": ["192.0.2.0/24", "192.0.2.4", "b.example"],
                          "198.51.100.55": ["c.example"]})


if __name__ == "__main__":
    unittest.main()
