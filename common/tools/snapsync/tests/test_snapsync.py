"""Tests for snapsync.py.

Run from common/tools/snapsync:  python3 -m unittest discover -s tests -v

Unit tests cover the pure logic. Integration tests run snapsync's main() against fakezfs.py
(a simulated `zfs` with its pools in a JSON file) and fakessh.py, with real pipes between the
send and receive processes.
"""

import contextlib
import datetime
import io
import json
import os
import stat
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import snapsync  # noqa: E402

FAKEZFS = os.path.join(HERE, "fakezfs.py")
FAKESSH = os.path.join(HERE, "fakessh.py")
NOW = datetime.datetime(2026, 12, 10, 9, 30, 15)


def snap(name, guid, txg, nbytes=2000, holds=None):
    return {"name": name, "guid": guid, "createtxg": txg, "creation": 1765000000 + txg,
            "bytes": nbytes, "props": {}, "holds": holds or []}


# --------------------------------------------------------------------------------------------
# Unit tests


class TestNaming(unittest.TestCase):
    def test_first_of_day(self):
        self.assertEqual(snapsync.next_snapshot_name(set(), NOW), "20261210")

    def test_later_same_day(self):
        self.assertEqual(snapsync.next_snapshot_name({"20261210"}, NOW), "20261210-093015")

    def test_collision_suffix(self):
        taken = {"20261210", "20261210-093015", "20261210-093015-2"}
        self.assertEqual(snapsync.next_snapshot_name(taken, NOW), "20261210-093015-3")


def S(name, guid, txg):
    return snapsync.Snapshot("ds", name, guid, txg, 0, 0)


class TestCommonBase(unittest.TestCase):
    def test_newest_by_txg(self):
        src = [S("a", "g1", 1), S("b", "g2", 2), S("c", "g3", 3)]
        dst = [S("a", "g1", 10), S("b", "g2", 11)]
        self.assertEqual(snapsync.common_base(src, dst).name, "b")

    def test_same_name_different_guid_is_not_common(self):
        # A classic trap: @b exists on both sides, but it's not the same snapshot.
        src = [S("a", "g1", 1), S("b", "g2", 2)]
        dst = [S("a", "g1", 10), S("b", "g99", 11)]
        self.assertEqual(snapsync.common_base(src, dst).name, "a")

    def test_names_do_not_matter(self):
        # A manual snapshot whose name sorts after the dates must not win.
        src = [S("pre-upgrade", "g1", 1), S("20261208", "g2", 2)]
        dst = [S("pre-upgrade", "g1", 10), S("20261208", "g2", 11)]
        self.assertEqual(snapsync.common_base(src, dst).name, "20261208")

    def test_nothing_common(self):
        self.assertIsNone(snapsync.common_base([S("a", "g1", 1)], [S("a", "g2", 1)]))


class TestSendOutput(unittest.TestCase):
    def test_lines(self):
        p = snapsync.parse_send_line
        self.assertEqual(p("12:01:02\t123456\tfoo/test@20261210\n"), ("progress", 123456))
        self.assertEqual(p("size\t999"), ("size", 999))
        self.assertEqual(p("incremental\t20261208\tfoo/test@20261210\t555"),
                         ("estimate", 555))
        self.assertEqual(p("full\tfoo/test@20261210\t777"), ("estimate", 777))
        self.assertEqual(p("cannot send 'x': Broken pipe")[0], "other")
        self.assertEqual(p("resume token contents:")[0], "other")

    def test_progress_line_with_extra_columns(self):
        # Some versions may add columns; the bytes are still the second field.
        self.assertEqual(snapsync.parse_send_line("01:02:03\t42\t7\tpool/ds@s"),
                         ("progress", 42))

    def test_estimate(self):
        text = "incremental\ta\tds@b\t100\nsize\t100\n"
        self.assertEqual(snapsync.parse_estimate(text), 100)
        self.assertEqual(snapsync.parse_estimate("full\tds@b\t40\n"), 40)
        self.assertIsNone(snapsync.parse_estimate("nothing useful\n"))


class TestProgressFormat(unittest.TestCase):
    GiB = 1024 ** 3

    def test_full_line(self):
        line = snapsync.format_progress("foo/test", int(1.2 * self.GiB), int(3.4 * self.GiB),
                                        110 * 1024 ** 2, 20, 100)
        self.assertIn("[", line)
        self.assertIn(" 35%", line)
        self.assertIn("1.2 GiB / 3.4 GiB", line)
        self.assertIn("110.0 MiB/s", line)
        self.assertIn("ETA 0:00:20", line)
        self.assertLessEqual(len(line), 100)

    def test_holds_at_99_until_done(self):
        line = snapsync.format_progress("x", 120, 100, 10, 0, 100)
        self.assertIn(" 99%", line)
        self.assertIn("120 B / 120 B", line)  # past the estimate: shows the real count
        self.assertIn("100%", snapsync.format_progress("x", 120, 100, 10, 0, 100, done=True))

    def test_no_estimate(self):
        line = snapsync.format_progress("x", 2048, None, 1024, None, 100)
        self.assertEqual(line, "x  2.0 KiB  1.0 KiB/s")

    def test_narrow_terminal_drops_bar(self):
        line = snapsync.format_progress("foo/test", 50, 100, 10, 5, 50)
        self.assertNotIn("[", line)
        self.assertIn(" 50%", line)

    def test_ascii_fallback(self):
        line = snapsync.format_progress("x", 50, 100, 10, 5, 100, utf8=False)
        self.assertIn("#", line)
        self.assertNotIn("█", line)

    def test_unknown_eta(self):
        self.assertIn("ETA --:--:--", snapsync.format_progress("x", 1, 100, None, None, 100))

    def test_rate_and_eta_from_samples(self):
        t = [0.0]
        p = snapsync.Progress(snapsync.Console(), "x", 1000, show=False, clock=lambda: t[0])
        for i in range(1, 5):
            t[0] = float(i)
            p.update(i * 100)
        self.assertAlmostEqual(p.rate(), 100.0)
        self.assertAlmostEqual(p.eta(), 6.0)
        self.assertIn("sent 400 B in 0:00:04", p.summary())

    def test_units(self):
        self.assertEqual(snapsync.human_bytes(512), "512 B")
        self.assertEqual(snapsync.human_bytes(1536), "1.5 KiB")
        self.assertEqual(snapsync.human_bytes(5 * 1024 ** 4), "5.0 TiB")
        self.assertEqual(snapsync.human_duration(3725), "1:02:05")
        self.assertEqual(snapsync.parse_size("50G"), 50 * 1024 ** 3)
        self.assertEqual(snapsync.parse_size("1.5T"), int(1.5 * 1024 ** 4))
        with self.assertRaises(snapsync.ConfigError):
            snapsync.parse_size("lots")


class TestConfig(unittest.TestCase):
    def load(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
            f.write(textwrap.dedent(text))
        self.addCleanup(os.unlink, f.name)
        return snapsync.load_config(f.name)

    def test_minimal(self):
        cfg = self.load("""
            jobs:
              - source: foo/test
                target: bar/foo/test
            """)
        job = cfg.jobs[0]
        self.assertEqual(job.send_flags, ["-c", "-L", "-e"])
        self.assertEqual(job.retries, 3)
        self.assertFalse(job.ssh_compression)
        self.assertFalse(job.allow_full)
        self.assertEqual(job.hold_tag, "snapsync_bar_foo_test")

    def test_defaults_and_overrides(self):
        cfg = self.load("""
            defaults:
              retries: 5
              warn_size: 10G
            jobs:
              - source: foo/a
                target: bar/a
              - source: foo/b
                target: baz/b
                host: backup@remotehost
                retries: 2
                send_flags: [-w]
            """)
        self.assertEqual(cfg.jobs[0].retries, 5)
        self.assertEqual(cfg.jobs[0].warn_size, 10 * 1024 ** 3)
        self.assertEqual(cfg.jobs[1].retries, 2)
        self.assertEqual(cfg.jobs[1].send_flags, ["-w"])
        self.assertEqual(cfg.jobs[1].hold_tag, "snapsync_backup_remotehost_baz_b")

    def assertBad(self, text, fragment):
        with self.assertRaises(snapsync.ConfigError) as cm:
            self.load(text)
        self.assertIn(fragment, str(cm.exception))

    def test_unknown_key(self):
        self.assertBad("""
            jobs:
              - source: foo/a
                target: bar/a
                recursive: true
            """, "unknown key")

    def test_bad_dataset_name(self):
        self.assertBad("""
            jobs:
              - source: "-F foo/a"
                target: bar/a
            """, "dataset name")
        self.assertBad("""
            jobs:
              - source: "foo/a; rm -rf /"
                target: bar/a
            """, "dataset name")

    def test_dangerous_send_flags(self):
        self.assertBad("""
            defaults:
              send_flags: [-R]
            jobs:
              - source: foo/a
                target: bar/a
            """, "not allowed")

    def test_overlap(self):
        self.assertBad("""
            jobs:
              - source: foo
                target: foo/backup
            """, "overlap")

    def test_duplicate_target(self):
        self.assertBad("""
            jobs:
              - source: foo/a
                target: bar/a
              - source: foo/b
                target: bar/a
            """, "more than one job")

    def test_port(self):
        cfg = self.load("""
            defaults:
              port: 2200
            jobs:
              - source: foo/a
                target: baz/a
                host: backup@remotehost
              - source: foo/b
                target: baz/b
                host: backup@remotehost
                port: 2222
            """)
        self.assertEqual([j.port for j in cfg.jobs], [2200, 2222])
        self.assertEqual(cfg.jobs[1].hold_tag, "snapsync_backup_remotehost_baz_b")

    def test_bad_port(self):
        for port in ('"2222"', "0", "70000", "true"):
            self.assertBad("""
                jobs:
                  - source: foo/a
                    target: baz/a
                    host: backup@remotehost
                    port: %s
                """ % port, "port number")

    def test_port_twice(self):
        self.assertBad("""
            jobs:
              - source: foo/a
                target: baz/a
                host: backup@remotehost
                port: 2222
                ssh_options: ["-p", "2223"]
            """, "not both")

    def test_json_config_without_pyyaml(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write('{"jobs": [{"source": "foo/a", "target": "bar/a", "port": 2222}]}')
        self.addCleanup(os.unlink, f.name)
        with mock.patch.object(snapsync, "yaml", None):
            cfg = snapsync.load_config(f.name)
        self.assertEqual(cfg.jobs[0].target, "bar/a")

    def test_yaml_config_without_pyyaml_says_why(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
            f.write("jobs:\n  - source: foo/a\n    target: bar/a\n")
        self.addCleanup(os.unlink, f.name)
        with mock.patch.object(snapsync, "yaml", None):
            with self.assertRaises(snapsync.ConfigError) as cm:
                snapsync.load_config(f.name)
        self.assertIn("PyYAML is not installed", str(cm.exception))

    def test_default_lock_path(self):
        self.assertEqual(snapsync.Config().lock, "/var/run/snapsync.lock")

    def test_no_jobs(self):
        self.assertBad("zfs: /sbin/zfs\n", "jobs")


# --------------------------------------------------------------------------------------------
# Integration tests against fakezfs


class FakeZfsTest(unittest.TestCase):
    def setUp(self):
        for path in (FAKEZFS, FAKESSH):
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state_path = os.path.join(self.tmp.name, "state.json")
        self.config_path = os.path.join(self.tmp.name, "snapsync.yaml")
        self.creds_path = os.path.join(self.tmp.name, "pushover.env")
        with open(self.creds_path, "w") as f:
            f.write("PUSHOVER_TOKEN=apptoken\nPUSHOVER_USER=userkey\n")
        patcher = mock.patch.dict(os.environ, {"FAKEZFS_STATE": self.state_path})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pushes = []
        self.write_state({
            "txg": 1000, "guid": 5000,
            "datasets": {
                "foo": {}, "bar": {}, "bar/foo": {}, "baz": {},
                "foo/test": {"written": 3000, "snaps": [snap("20261208", "g1", 10)]},
                "bar/foo/test": {"written": 0, "props": {"readonly": "on"},
                                      "snaps": [snap("20261208", "g1", 500)]},
            },
            "inject": {},
        })

    # helpers

    def write_state(self, st):
        with open(self.state_path, "w") as f:
            json.dump(st, f, indent=1)

    def state(self):
        with open(self.state_path) as f:
            return json.load(f)

    def edit_state(self, fn):
        st = self.state()
        fn(st)
        self.write_state(st)

    def inject(self, key, *items):
        self.edit_state(lambda st: st["inject"].setdefault(key, []).extend(items))

    def write_config(self, jobs=None, defaults=None):
        jobs = jobs or [{"source": "foo/test", "target": "bar/foo/test"}]
        cfg = {
            "zfs": FAKEZFS, "ssh": FAKESSH,
            "lock": os.path.join(self.tmp.name, "snapsync.lock"),
            "pushover": {"credentials": self.creds_path},
            "defaults": dict({"retry_waits": [0]}, **(defaults or {})),
            "jobs": jobs,
        }
        with open(self.config_path, "w") as f:
            json.dump(cfg, f)  # JSON is valid YAML

    def run_snapsync(self, *args, now=NOW):
        if not os.path.exists(self.config_path):
            self.write_config()
        out, err = io.StringIO(), io.StringIO()

        class Resp:
            def __init__(self):
                self.body = b'{"status":1,"request":"abc"}'

            def read(self):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=None):
            self.pushes.append(dict(
                (k, v[0]) for k, v in
                __import__("urllib.parse").parse.parse_qs(req.data.decode()).items()))
            return Resp()

        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("urllib.request.urlopen", fake_urlopen):
            rc = snapsync.main(["-c", self.config_path, "--no-progress"] + list(args),
                               now=lambda: now, sleep=lambda s: None)
        self.out, self.err = out.getvalue(), err.getvalue()
        return rc

    def snaps(self, ds):
        return {s["name"]: s for s in self.state()["datasets"][ds]["snaps"]}

    def calls(self, sub=None):
        return [c for c in self.state().get("calls", []) if sub is None or c[0] == sub]

    def assertNoDangerousCalls(self):
        for c in self.state().get("calls", []):
            self.assertNotIn("-F", c, c)
            self.assertNotIn(c[0], ("destroy", "rollback"), c)


class TestIncremental(FakeZfsTest):
    def test_happy_path(self):
        rc = self.run_snapsync()
        self.assertEqual(rc, 0, self.out)
        src, dst = self.snaps("foo/test"), self.snaps("bar/foo/test")
        self.assertIn("20261210", src)
        self.assertEqual(src["20261210"]["props"], {"snapsync:created": "1"})
        self.assertEqual(dst["20261210"]["guid"], src["20261210"]["guid"])
        self.assertEqual(dst["20261210"]["props"], {"snapsync:created": "1"})
        # Holds moved to the new base on both sides.
        tag = "snapsync_bar_foo_test"
        self.assertEqual(src["20261210"]["holds"], [tag])
        self.assertEqual(dst["20261210"]["holds"], [tag])
        self.assertEqual(src["20261208"]["holds"], [])
        # Send used the default flags, -i from the base, and progress output.
        sends = [c for c in self.calls("send") if "-n" not in c]
        self.assertEqual(sends, [["send", "-v", "-P", "-c", "-L", "-e", "-i",
                                  "foo/test@20261208", "foo/test@20261210"]])
        recv = self.calls("receive")
        self.assertEqual(recv, [["receive", "-u", "-s", "-o", "readonly=on",
                                 "bar/foo/test"]])
        self.assertIn("verified: target is at @20261210", self.out)
        self.assertIn("sent ", self.out)
        self.assertEqual(self.err, "")  # no progress bar with --no-progress
        self.assertEqual(self.pushes, [])  # success sends nothing
        self.assertNoDangerousCalls()

    def test_up_to_date_makes_no_snapshot(self):
        self.assertEqual(self.run_snapsync(), 0)
        n_snaps = len(self.snaps("foo/test"))
        self.assertEqual(self.run_snapsync(), 0)
        self.assertIn("up to date", self.out)
        self.assertEqual(len(self.snaps("foo/test")), n_snaps)

    def test_second_change_same_day_gets_time_suffix(self):
        self.assertEqual(self.run_snapsync(), 0)
        self.edit_state(lambda st: st["datasets"]["foo/test"].update(written=777))
        self.assertEqual(self.run_snapsync(), 0, self.out)
        self.assertIn("20261210-093015", self.snaps("bar/foo/test"))
        # The hold moved on again; the earlier base was released on both sides.
        for ds in ("foo/test", "bar/foo/test"):
            s = self.snaps(ds)
            self.assertEqual(s["20261210"]["holds"], [])
            self.assertEqual(s["20261210-093015"]["holds"], ["snapsync_bar_foo_test"])

    def test_unchanged_source_with_unsent_snapshot_reuses_it(self):
        # A manual snapshot taken since the last sync, and nothing written after it.
        def add(st):
            ds = st["datasets"]["foo/test"]
            ds["snaps"].append(snap("manual", "g2", 20, 1500))
            ds["written"] = 0
        self.edit_state(add)
        self.assertEqual(self.run_snapsync(), 0, self.out)
        self.assertIn("manual", self.snaps("bar/foo/test"))
        self.assertNotIn("20261210", self.snaps("foo/test"))

    def test_first_run_holds_existing_base(self):
        self.edit_state(lambda st: st["datasets"]["foo/test"].update(written=0))
        self.assertEqual(self.run_snapsync(), 0)
        self.assertIn("up to date", self.out)
        for ds in ("foo/test", "bar/foo/test"):
            self.assertEqual(self.snaps(ds)["20261208"]["holds"], ["snapsync_bar_foo_test"])

    def test_old_names_and_name_clash(self):
        # Target has an @20261209 that the source never had (same name, different snapshot).
        def add(st):
            st["datasets"]["foo/test"]["snaps"].append(snap("20261209", "g7", 20))
            st["datasets"]["bar/foo/test"]["snaps"].append(snap("20261209", "g8", 600))
        self.edit_state(add)
        self.assertEqual(self.run_snapsync(), 1)
        self.assertIn("diverged", self.out)
        self.assertIn("20261209", self.out)
        self.assertEqual(len(self.pushes), 1)
        self.assertEqual(self.pushes[0]["priority"], "1")
        self.assertIn("diverged", self.pushes[0]["message"])
        self.assertNoDangerousCalls()

    def test_existing_snapshots_with_other_names(self):
        # Snapshots that snapsync didn't make, in all kinds of naming styles, including one whose
        # name sorts last. The newest snapshot both sides share wins: @20261208.
        old = [("weekly-1", "o1"), ("manual", "o2"), ("pre-upgrade", "o3"), ("20250101", "o4"),
               ("20261207", "o5")]

        def setup(st):
            for side, txg in (("foo/test", 1), ("bar/foo/test", 400)):
                ds = st["datasets"][side]
                ds["snaps"] = [snap(n, g, txg + i) for i, (n, g) in enumerate(old)] + ds["snaps"]
        self.edit_state(setup)
        self.assertEqual(self.run_snapsync(), 0, self.out)
        self.assertIn("common base: @20261208", self.out)
        sends = [c for c in self.calls("send") if "-n" not in c]
        self.assertEqual(sends[0][-3:], ["-i", "foo/test@20261208", "foo/test@20261210"])

    def test_intermediates(self):
        def add(st):
            st["datasets"]["foo/test"]["snaps"].append(snap("20261209", "g2", 20))
        self.edit_state(add)
        self.write_config(defaults={"intermediates": True})
        self.assertEqual(self.run_snapsync(), 0, self.out)
        dst = self.snaps("bar/foo/test")
        self.assertIn("20261209", dst)
        self.assertIn("20261210", dst)

    def test_dry_run_changes_nothing(self):
        before = self.state()["datasets"]
        rc = self.run_snapsync("--dry-run")
        self.assertEqual(rc, 0, self.out)
        self.assertEqual(self.state()["datasets"], before)
        for c in self.calls():
            self.assertIn(c[0], ("list", "get", "send", "holds"), c)
            if c[0] == "send":
                self.assertIn("-n", c)
        self.assertIn("would run: zfs snapshot", self.out)
        self.assertIn("would run: zfs send", self.out)
        self.assertIn("estimated size: about", self.out)

    def test_large_send_warns(self):
        self.write_config(defaults={"warn_size": 100})
        self.assertEqual(self.run_snapsync(), 0)
        self.assertIn("large send", self.out)
        self.assertEqual(len(self.pushes), 1)
        self.assertEqual(self.pushes[0]["priority"], "0")

    def test_not_enough_space(self):
        self.edit_state(lambda st: st["datasets"]["bar/foo/test"].update(available=10))
        self.assertEqual(self.run_snapsync(), 1)
        self.assertIn("not enough space", self.out)
        self.assertEqual(self.calls("receive"), [])

    def test_modified_target_is_rejected_not_retried(self):
        self.edit_state(lambda st: st["datasets"]["bar/foo/test"].update(dirty=True))
        self.assertEqual(self.run_snapsync(), 1)
        self.assertIn("rejected, not retrying", self.out)
        self.assertIn("modified since most recent snapshot", self.out)
        self.assertEqual(len(self.calls("receive")), 1)
        self.assertNoDangerousCalls()

    def test_release_failure_is_a_warning(self):
        self.assertEqual(self.run_snapsync(), 0)
        self.edit_state(lambda st: st["datasets"]["foo/test"].update(written=5))
        self.inject("release_fail", True)
        self.assertEqual(self.run_snapsync(), 0, self.out)
        self.assertIn("could not release hold", self.out)
        # Next run tidies up the leftover hold.
        self.assertEqual(self.run_snapsync(), 0)
        held = [n for n, s in self.snaps("foo/test").items() if s["holds"]]
        self.assertEqual(held, ["20261210-093015"])

    def test_held_base_cannot_be_destroyed(self):
        self.assertEqual(self.run_snapsync(), 0)
        import subprocess
        p = subprocess.run([FAKEZFS, "destroy", "foo/test@20261210"],
                           capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("dataset is busy", p.stderr)


class TestTargetProblems(FakeZfsTest):
    def test_missing_target_needs_initial(self):
        self.edit_state(lambda st: st["datasets"].pop("bar/foo/test"))
        self.assertEqual(self.run_snapsync(), 1)
        self.assertIn("--initial", self.out)
        self.assertEqual(len(self.snaps("foo/test")), 1)  # no snapshot taken
        self.assertEqual(self.calls("receive"), [])

    def test_initial_full_send(self):
        self.edit_state(lambda st: st["datasets"].pop("bar/foo/test"))
        self.assertEqual(self.run_snapsync("--initial"), 0, self.out)
        dst = self.snaps("bar/foo/test")
        self.assertIn("20261210", dst)
        self.assertEqual(self.state()["datasets"]["bar/foo/test"]["props"]["readonly"], "on")
        sends = [c for c in self.calls("send") if "-n" not in c]
        self.assertEqual(sends[0][-1], "foo/test@20261210")
        self.assertNotIn("-i", sends[0])
        # And the next run is a normal incremental.
        self.edit_state(lambda st: st["datasets"]["foo/test"].update(written=10))
        self.assertEqual(self.run_snapsync(), 0, self.out)

    def test_initial_dry_run_changes_nothing(self):
        self.edit_state(lambda st: st["datasets"].pop("bar/foo/test"))
        before = self.state()["datasets"]
        self.assertEqual(self.run_snapsync("--initial", "--dry-run"), 0, self.out)
        self.assertEqual(self.state()["datasets"], before)
        self.assertIn("would run: zfs snapshot", self.out)
        self.assertIn("would run: zfs hold", self.out)

    def test_allow_full_in_config(self):
        self.edit_state(lambda st: st["datasets"].pop("bar/foo/test"))
        self.write_config(defaults={"allow_full": True})
        self.assertEqual(self.run_snapsync(), 0, self.out)

    def test_missing_parent(self):
        self.edit_state(lambda st: [st["datasets"].pop(k) for k in
                                    ("bar/foo/test", "bar/foo")])
        self.assertEqual(self.run_snapsync("--initial"), 1)
        self.assertIn("parent bar/foo does not exist", self.out)

    def test_no_common_snapshot(self):
        self.edit_state(lambda st: st["datasets"]["bar/foo/test"].update(
            snaps=[snap("20261208", "g42", 500)]))
        self.assertEqual(self.run_snapsync(), 1)
        self.assertIn("shares no snapshot", self.out)
        self.assertNoDangerousCalls()

    def test_missing_source(self):
        self.write_config(jobs=[{"source": "foo/nope", "target": "bar/foo/nope"},
                                {"source": "foo/test", "target": "bar/foo/test"}])
        self.assertEqual(self.run_snapsync(), 1)
        self.assertIn("source dataset foo/nope does not exist", self.out)
        # The other job still ran.
        self.assertIn("20261210", self.snaps("bar/foo/test"))


class TestInterrupted(FakeZfsTest):
    def test_retry_resumes_and_warns(self):
        self.inject("recv_interrupt", {"after": 1500, "rc": 1})
        rc = self.run_snapsync()
        self.assertEqual(rc, 0, self.out)
        self.assertIn("20261210", self.snaps("bar/foo/test"))
        sends = [c for c in self.calls("send") if "-n" not in c]
        self.assertEqual(len(sends), 2)
        self.assertEqual(sends[1][:4], ["send", "-v", "-P", "-t"])
        self.assertIn("needed 2 tries", self.out)
        self.assertEqual(len(self.pushes), 1)
        self.assertIn("warning", self.pushes[0]["title"])

    def test_gives_up_then_later_run_refuses(self):
        self.inject("recv_interrupt", *[{"after": 1000, "rc": 1}] * 3)
        self.assertEqual(self.run_snapsync(), 1)
        self.assertIn("failed after 3 tries", self.out)
        self.assertIn("--partial-resume", self.out)
        self.assertTrue(self.state()["datasets"]["bar/foo/test"]["token"])
        self.assertIn("partial receive", self.pushes[-1]["message"])

        # A later run won't guess.
        self.assertEqual(self.run_snapsync(), 1)
        self.assertIn("partial receive left by an earlier run", self.out)

        # --partial-resume finishes it, then syncs as normal.
        self.assertEqual(self.run_snapsync("--job", "foo/test", "--partial-resume"), 0,
                         self.out)
        st = self.state()["datasets"]["bar/foo/test"]
        self.assertFalse(st["token"])
        self.assertIn("20261210", self.snaps("bar/foo/test"))
        self.assertEqual(st["props"]["readonly"], "on")
        self.assertNoDangerousCalls()

    def test_partial_abort(self):
        self.inject("recv_interrupt", *[{"after": 1000, "rc": 1}] * 3)
        self.assertEqual(self.run_snapsync(), 1)
        self.assertEqual(self.run_snapsync("--job", "bar/foo/test", "--partial-abort"), 0,
                         self.out)
        self.assertIn(["receive", "-A", "bar/foo/test"], self.calls("receive"))
        self.assertFalse(self.state()["datasets"]["bar/foo/test"]["token"])
        self.assertIn("20261210", self.snaps("bar/foo/test"))
        self.assertIn("20261208", self.snaps("bar/foo/test"))  # untouched

    def test_partial_flags_need_job(self):
        self.assertEqual(self.run_snapsync("--partial-resume"), 2)

    def test_rejected_send_is_not_retried(self):
        self.inject("send_fail", "cannot send: injected I/O error")
        self.assertEqual(self.run_snapsync(), 1)
        self.assertIn("rejected, not retrying", self.out)
        self.assertIn("injected I/O error", self.out)
        self.assertEqual(len([c for c in self.calls("send") if "-n" not in c]), 1)

    def test_interrupted_full_send(self):
        self.edit_state(lambda st: st["datasets"].pop("bar/foo/test"))
        self.inject("recv_interrupt", {"after": 2000, "rc": 1})
        self.assertEqual(self.run_snapsync("--initial"), 0, self.out)
        self.assertIn("20261210", self.snaps("bar/foo/test"))


class RemoteTest(FakeZfsTest):
    def setUp(self):
        super().setUp()
        self.edit_state(lambda st: st["datasets"].update({
            "baz/foo": {},
            "baz/foo/test": {"written": 0, "props": {"readonly": "on"},
                                  "snaps": [snap("20261208", "g1", 700)]}}))
        self.write_config(jobs=[{"source": "foo/test", "target": "baz/foo/test",
                                 "host": "backup@remotehost"}])


class TestRemote(RemoteTest):
    def test_happy_path(self):
        self.assertEqual(self.run_snapsync(), 0, self.out)
        self.assertIn("20261210", self.snaps("baz/foo/test"))
        ssh = self.state()["ssh_calls"]
        self.assertTrue(ssh)
        for argv in ssh:
            self.assertIn("Compression=no", argv)  # off unless the job turns it on
            self.assertIn("BatchMode=yes", argv)
            self.assertEqual(argv[argv.index("--") + 1], "backup@remotehost")
        self.assertEqual(self.snaps("baz/foo/test")["20261210"]["holds"],
                         ["snapsync_backup_remotehost_baz_foo_test"])

    def test_ssh_compression_per_dataset(self):
        self.edit_state(lambda st: st["datasets"].update({
            "foo/b": {"written": 10, "snaps": [snap("20261208", "g50", 30)]},
            "baz/b": {"written": 0, "snaps": [snap("20261208", "g50", 900)]}}))
        self.write_config(jobs=[
            {"source": "foo/test", "target": "baz/foo/test", "host": "backup@remotehost",
             "ssh_compression": True},
            {"source": "foo/b", "target": "baz/b", "host": "backup@remotehost"}])
        self.assertEqual(self.run_snapsync(), 0, self.out)
        by_job = {"foo/test": set(), "foo/b": set()}
        for argv in self.state()["ssh_calls"]:
            opt = [a for a in argv if a.startswith("Compression=")][0]
            ds = "foo/test" if "baz/foo/test" in argv[-1] else "foo/b"
            by_job[ds].add(opt)
        self.assertEqual(by_job, {"foo/test": {"Compression=yes"},
                                  "foo/b": {"Compression=no"}})

    def test_custom_port(self):
        self.write_config(jobs=[{"source": "foo/test", "target": "baz/foo/test",
                                 "host": "backup@remotehost", "port": 2222}])
        self.assertEqual(self.run_snapsync(), 0, self.out)
        self.assertIn("20261210", self.snaps("baz/foo/test"))
        for argv in self.state()["ssh_calls"]:
            dash = argv.index("--")
            self.assertEqual(argv[argv.index("-p") + 1], "2222")
            self.assertLess(argv.index("-p"), dash)  # an ssh option, not part of the command
            self.assertEqual(argv[dash + 1], "backup@remotehost")

    def test_no_port_by_default(self):
        self.assertEqual(self.run_snapsync(), 0, self.out)
        for argv in self.state()["ssh_calls"]:
            self.assertNotIn("-p", argv[:argv.index("--")])

    def test_ssh_compression_default_can_be_changed(self):
        self.write_config(defaults={"ssh_compression": True},
                          jobs=[{"source": "foo/test", "target": "baz/foo/test",
                                 "host": "backup@remotehost"}])
        self.assertEqual(self.run_snapsync(), 0, self.out)
        self.assertIn("Compression=yes", self.state()["ssh_calls"][0])

    def test_unreachable(self):
        self.inject("ssh_down", True)
        self.assertEqual(self.run_snapsync(), 1)
        self.assertIn("cannot reach backup@remotehost", self.out)
        self.assertEqual(len(self.snaps("foo/test")), 1)  # nothing snapshotted

    def test_connection_drop_mid_transfer_resumes(self):
        self.inject("recv_interrupt", {"after": 1200, "rc": 255})
        self.assertEqual(self.run_snapsync(), 0, self.out)
        self.assertIn("20261210", self.snaps("baz/foo/test"))
        self.assertIn("needed 2 tries", self.out)

    def test_connection_refused_before_data_retries_original(self):
        # ssh drops with no partial state on the target: retry the original send.
        self.inject("recv_interrupt", {"after": 0, "rc": 255})
        self.edit_state(lambda st: None)
        self.assertEqual(self.run_snapsync(), 0, self.out)
        sends = [c for c in self.calls("send") if "-n" not in c]
        self.assertEqual(len(sends), 2)
        self.assertNotIn("-t", sends[1])


class TestRemoteDrops(RemoteTest):
    """Connections cut mid-stream by fakessh, the way a real dropped ssh connection behaves."""

    def sends(self):
        return [c for c in self.calls("send") if "-n" not in c]

    def assertSynced(self):
        dst = self.snaps("baz/foo/test")
        self.assertIn("20261210", dst)
        self.assertEqual(dst["20261210"]["guid"], self.snaps("foo/test")["20261210"]["guid"])
        st = self.state()["datasets"]["baz/foo/test"]
        self.assertFalse(st.get("token"))
        self.assertEqual(st["props"]["readonly"], "on")
        self.assertEqual(dst["20261210"]["holds"], ["snapsync_backup_remotehost_baz_foo_test"])
        self.assertNoDangerousCalls()

    def test_drop_mid_stream_resumes(self):
        self.inject("ssh_drop_after", 1500)
        self.assertEqual(self.run_snapsync(), 0, self.out)
        sends = self.sends()
        self.assertEqual(len(sends), 2)
        self.assertNotIn("-t", sends[0])
        self.assertEqual(sends[1][:4], ["send", "-v", "-P", "-t"])
        self.assertIn("receive exit 255", self.out)
        self.assertIn("needed 2 tries", self.out)
        self.assertSynced()

    def test_two_drops_resume_from_where_each_stopped(self):
        self.inject("ssh_drop_after", 1000, 600)
        self.assertEqual(self.run_snapsync(), 0, self.out)
        sends = self.sends()
        self.assertEqual(len(sends), 3)
        self.assertIn("-t", sends[1])
        self.assertIn("-t", sends[2])
        self.assertNotEqual(sends[1][-1], sends[2][-1])  # a newer token for the second resume
        self.assertIn("needed 3 tries", self.out)
        self.assertSynced()

    def test_drop_before_any_data_retries_original_send(self):
        # Cut inside the stream header: the target keeps nothing, so there's no token.
        self.inject("ssh_drop_after", 20)
        self.assertEqual(self.run_snapsync(), 0, self.out)
        sends = self.sends()
        self.assertEqual(len(sends), 2)
        self.assertEqual(sends[0], sends[1])
        self.assertSynced()

    def test_drops_use_up_retries_then_partial_resume(self):
        self.inject("ssh_drop_after", 800, 800, 800)
        self.assertEqual(self.run_snapsync(), 1)
        self.assertIn("failed after 3 tries", self.out)
        self.assertTrue(self.state()["datasets"]["baz/foo/test"]["token"])
        self.assertIn("partial receive is waiting", self.pushes[-1]["message"])

        self.assertEqual(self.run_snapsync(), 1)
        self.assertIn("partial receive left by an earlier run", self.out)

        # Resuming by hand, with one more drop along the way.
        self.inject("ssh_drop_after", 300)
        self.assertEqual(self.run_snapsync("--job", "foo/test", "--partial-resume"), 0,
                         self.out)
        self.assertSynced()

    def test_drops_then_partial_abort(self):
        self.inject("ssh_drop_after", 800, 800, 800)
        self.assertEqual(self.run_snapsync(), 1)
        self.assertEqual(self.run_snapsync("--job", "foo/test", "--partial-abort"), 0,
                         self.out)
        self.assertSynced()
        self.assertIn("20261208", self.snaps("baz/foo/test"))

    def test_drop_during_initial_full_send(self):
        self.edit_state(lambda st: st["datasets"].pop("baz/foo/test"))
        self.inject("ssh_drop_after", 2000)
        self.assertEqual(self.run_snapsync("--initial"), 0, self.out)
        self.assertSynced()


class TestNotifyAlways(FakeZfsTest):
    def test_success_is_sent_quietly(self):
        self.assertEqual(self.run_snapsync("--notify-always"), 0, self.out)
        self.assertEqual(len(self.pushes), 1)
        push = self.pushes[0]
        self.assertEqual(push["priority"], "-1")
        self.assertTrue(push["title"].endswith(": ok"), push["title"])
        self.assertIn("ok foo/test -> bar/foo/test: sent @20261210", push["message"])

    def test_up_to_date_is_sent_too(self):
        self.edit_state(lambda st: st["datasets"]["foo/test"].update(written=0))
        self.assertEqual(self.run_snapsync("--notify-always"), 0)
        self.assertIn("uptodate foo/test", self.pushes[0]["message"])

    def test_failure_is_one_message(self):
        self.edit_state(lambda st: st["datasets"]["bar/foo/test"].update(dirty=True))
        self.assertEqual(self.run_snapsync("--notify-always"), 1)
        self.assertEqual(len(self.pushes), 1)
        self.assertEqual(self.pushes[0]["priority"], "1")
        self.assertIn("1 failed", self.pushes[0]["title"])

    def test_mixed_jobs(self):
        self.edit_state(lambda st: st["datasets"].update({
            "foo/b": {"written": 10, "snaps": [snap("20261208", "g50", 30)]},
            "bar/b": {"written": 0, "snaps": [snap("20261208", "g51", 900)]}}))
        self.write_config(jobs=[{"source": "foo/test", "target": "bar/foo/test"},
                                {"source": "foo/b", "target": "bar/b"}])
        self.assertEqual(self.run_snapsync("--notify-always"), 1)
        msg = self.pushes[0]["message"]
        self.assertIn("FAILED foo/b -> bar/b", msg)
        self.assertIn("ok foo/test -> bar/foo/test", msg)

    def test_dry_run_only_with_flag(self):
        self.assertEqual(self.run_snapsync("--dry-run"), 0)
        self.assertEqual(self.pushes, [])
        self.assertEqual(self.run_snapsync("--dry-run", "--notify-always"), 0)
        self.assertEqual(len(self.pushes), 1)
        self.assertIn("(dry run)", self.pushes[0]["title"])


class TestRunControl(FakeZfsTest):
    def test_lock_held(self):
        import fcntl
        self.write_config()
        with open(os.path.join(self.tmp.name, "snapsync.lock"), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.assertEqual(self.run_snapsync(), 2)
        self.assertIn("another run", self.out)

    def test_job_filter(self):
        self.write_config(jobs=[{"source": "foo/test", "target": "bar/foo/test"},
                                {"source": "foo/nope", "target": "bar/foo/nope"}])
        self.assertEqual(self.run_snapsync("--job", "foo/test"), 0, self.out)
        self.assertEqual(self.run_snapsync("--job", "nothing"), 2)

    def test_config_error_exit_code(self):
        with open(self.config_path, "w") as f:
            f.write("jobs: [}\n")
        self.assertEqual(self.run_snapsync(), 2)
        self.assertIn("config error", self.out)

    def test_progress_bar_on_terminal(self):
        self.write_config()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = snapsync.main(["-c", self.config_path, "--progress"], now=lambda: NOW)
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn("foo/test", err.getvalue())
        self.assertIn("%", err.getvalue())
        self.assertTrue(err.getvalue().endswith("\r\x1b[K"))  # bar cleared at the end


if __name__ == "__main__":
    unittest.main()
