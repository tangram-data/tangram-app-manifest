import unittest
from types import SimpleNamespace

from tangram_app import os_compat


class _Findings:
    def __init__(self):
        self.items = []

    def error(self, code, path, message):
        self.items.append(("error", code, message))

    def warn(self, code, path, message):
        self.items.append(("warning", code, message))

    def ok(self, code, path, message):
        self.items.append(("ok", code, message))


def _lock(version):
    uri = f"projectpackage://pkg.pkl-lang.org/github.com/tangram-data/tangram-app-manifest/tangram-app-manifest@{version}"
    return {"resolvedDependencies": {"package://x/tangram-app-manifest@1": {"type": "remote", "uri": uri}}}


class OsCompatTest(unittest.TestCase):
    def test_versions_order_by_semver(self):
        order = ["1.0.0", "1.1.0-alpha", "1.1.0-alpha.1", "1.1.0-alpha.beta", "1.1.0-beta.2", "1.1.0-beta.11",
                 "1.1.0-rc.1", "1.1.0", "1.1.1", "1.10.0", "2.0.0"]
        self.assertEqual(sorted(order, key=os_compat.parse), order)
        self.assertEqual(os_compat.parse("1.1.0+build.7"), os_compat.parse("1.1.0"))
        self.assertLess(os_compat.parse("1.1.0-99999999999999999999"), os_compat.parse("1.1.0-100000000000000000000"))
        huge = "9" * 5000
        self.assertLess(os_compat.parse(f"{huge}.0.0"), os_compat.parse(f"1{huge}.0.0"))  # no int conversion limit
        self.assertLess(os_compat.parse(f"1.0.0-{huge}"), os_compat.parse("1.0.0-a"))
        for bad in ("1.1", "v1.1.0", "01.1.0", "1.1.0-", "1.1.0-01", "1.1.0-alpha..1", "1.1.0+", "latest", "",
                    "1.1\u0662.0", "1.1.0-\u0662"):
            self.assertIsNone(os_compat.parse(bad), bad)

    def test_pinned_schema_and_derived_floor(self):
        self.assertEqual(os_compat.pinned_schema(_lock("1.1.0")), "1.1.0")
        self.assertEqual(os_compat.derived_minimum("1.1.0"), ("1.1.0", None))
        self.assertEqual(os_compat.derived_minimum("1.0.3"), ("1.0.0", None))
        self.assertEqual(os_compat.derived_minimum("1.2.0"), ("1.1.0", None))
        floor, problem = os_compat.derived_minimum("1.9.0")
        self.assertIsNone(floor)
        self.assertIn("newer than this SDK knows", problem)
        self.assertIsNone(os_compat.pinned_schema({"resolvedDependencies": {}}))
        self.assertIsNone(os_compat.pinned_schema({}))
        both = {"resolvedDependencies": {**_lock("1.0.0")["resolvedDependencies"],
                                         "other": _lock("1.1.0")["resolvedDependencies"]["package://x/tangram-app-manifest@1"]}}
        self.assertEqual(os_compat.pinned_schema(both), "1.1.0")  # every pin counts, the highest wins
        lookalike = {"resolvedDependencies": {"a": {"uri": "projectpackage://example.com/my-tangram-app-manifest@9.0.0"}}}
        self.assertIsNone(os_compat.pinned_schema(lookalike))
        self.assertEqual(os_compat.pinned_schema(_lock("1.9.0-01")), None)  # invalid pins are ignored

    def test_effective_minimum_is_the_higher(self):
        self.assertEqual(os_compat.effective_minimum("1.2.0", "1.1.0"), "1.2.0")
        self.assertEqual(os_compat.effective_minimum("1.0.5", "1.1.0"), "1.1.0")
        self.assertEqual(os_compat.effective_minimum(None, "1.1.0"), "1.1.0")
        self.assertIsNone(os_compat.effective_minimum(None, None))

    def _validate(self, declared, schema):
        findings = _Findings()
        os_compat.validate(SimpleNamespace(minimum_tangram_os_version=declared), schema, findings)
        return findings.items

    def test_findings(self):
        self.assertIn(("ok", "application.min_os", "needs Tangram OS 1.2.0 or newer"), self._validate("1.2.0", "1.1.0"))
        low = self._validate("1.0.0", "1.1.0")
        self.assertEqual([c for s, c, _ in low if s == "warning"], ["application.min_os_derived"])
        self.assertIn(("ok", "application.min_os", "needs Tangram OS 1.1.0 or newer"), low)
        self.assertEqual([c for s, c, _ in self._validate("1.1", None) if s == "error"], ["application.min_os_version"])
        self.assertEqual(self._validate(None, None), [])


if __name__ == "__main__":
    unittest.main()
