import json
import os
import shutil
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import projects  # noqa: E402
from common.config import load_config, save_config  # noqa: E402
from gh_engine import generate  # noqa: E402
from tests.fakes import FIXTURE, FakeBridge  # noqa: E402


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def int_slider(guid):
    return {"guid": guid, "min": 1.0, "max": 100.0, "value": 10.0, "decimals": 0, "type": "Integer"}


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.sp = [{"name": "A", "guid": "a"}, {"name": "B", "guid": "b"}, {"name": "C", "guid": "c"}]
        self.sliders = {g: int_slider(g) for g in "abc"}

    def test_random_in_range_and_reproducible(self):
        a = generate.plan_seeds(self.sp, self.sliders, "random", 50, rng_seed=7)
        b = generate.plan_seeds(self.sp, self.sliders, "random", 50, rng_seed=7)
        self.assertEqual(a, b)
        for plan in a:
            for v in plan.values():
                self.assertTrue(1 <= v <= 100)
                self.assertIsInstance(v, int)

    def test_sequential_wraps(self):
        plans = generate.plan_seeds(self.sp, self.sliders, "sequential", 3, start=99)
        self.assertEqual([p["A"] for p in plans], [99, 100, 1])

    def test_user_range_override_is_clipped_to_slider(self):
        sp = [{"name": "A", "guid": "a", "min": 20, "max": 500}]
        plans = generate.plan_seeds(sp, self.sliders, "random", 200, rng_seed=3)
        vals = [p["A"] for p in plans]
        self.assertGreaterEqual(min(vals), 20)
        self.assertLessEqual(max(vals), 100)
        with self.assertRaises(ValueError):
            generate.plan_seeds([{"name": "A", "guid": "a", "min": 80, "max": 30}], self.sliders, "random", 1)

    def test_float_slider(self):
        sliders = {"f": {"guid": "f", "min": 0.0, "max": 10.0, "value": 1.0, "decimals": 2, "type": "Float"}}
        sp = [{"name": "F", "guid": "f"}]
        for v in (p["F"] for p in generate.plan_seeds(sp, sliders, "random", 50, rng_seed=1)):
            self.assertTrue(0 <= v <= 10)
            self.assertEqual(v, round(v, 2))
        seq = [p["F"] for p in generate.plan_seeds(sp, sliders, "sequential", 5)]
        self.assertEqual(seq, [0.0, 2.5, 5.0, 7.5, 10.0])

    def test_vary_subset_keeps_base(self):
        base = {"A": 42, "B": 42, "C": 42}
        for p in generate.plan_seeds(self.sp, self.sliders, "random", 5, vary=["C"], rng_seed=1, base=base):
            self.assertEqual((p["A"], p["B"]), (42, 42))

    def test_explicit(self):
        plans = generate.plan_seeds(self.sp, self.sliders, "random", 0, explicit=["1,2,3", "4,5,6"])
        self.assertEqual(plans[1], {"A": 4, "B": 5, "C": 6})
        with self.assertRaises(ValueError):
            generate.plan_seeds(self.sp, self.sliders, "random", 0, explicit=["1,2"])

    def test_lhs_uses_every_stratum_once(self):
        sp = [{"name": "F", "guid": "f", "min": 0, "max": 10}, {"name": "N", "guid": "n", "min": 1, "max": 20}]
        sliders = {"f": {"min": 0.0, "max": 100.0, "decimals": 3, "type": "Float"},
                   "n": {"min": 0.0, "max": 100.0, "decimals": 0, "type": "Integer"}}
        plans = generate.plan_seeds(sp, sliders, "lhs", 20, rng_seed=5)
        self.assertEqual(sorted(int(p["F"] // 0.5) for p in plans), list(range(20)))  # one per 0.5-wide slice
        self.assertEqual(sorted(p["N"] for p in plans), list(range(1, 21)))  # 20 ints over 20 models: each once
        self.assertEqual(plans, generate.plan_seeds(sp, sliders, "lhs", 20, rng_seed=5))  # reproducible
        few = generate.plan_seeds(sp, sliders, "lhs", 4, rng_seed=1)
        self.assertEqual(sorted(int((p["N"] - 1) // 5) for p in few), [0, 1, 2, 3])  # 4 strata of 5 ints


    def test_parse_values(self):
        self.assertEqual(generate.parse_values("25, 50,75"), [25.0, 50.0, 75.0])
        self.assertEqual(generate.parse_values("1-3,10"), [1, 2, 3, 10.0])
        self.assertEqual(generate.parse_values(" "), [])
        with self.assertRaises(ValueError):
            generate.parse_values("1,x")

    def test_grid_crosses_groups_and_pairs_within_a_group(self):
        sp = [dict(self.sp[0], values="25,50,500"), dict(self.sp[1], values="1-2", group="s"),
              dict(self.sp[2], values="7,8", group="s")]
        sliders = dict(self.sliders, a=dict(int_slider("a"), max=500.0))
        plans = generate.plan_seeds(sp, sliders, "grid", 0)
        self.assertEqual([(p["A"], p["B"], p["C"]) for p in plans],  # first param changes fastest
                         [(25, 1, 7), (50, 1, 7), (500, 1, 7), (25, 2, 8), (50, 2, 8), (500, 2, 8)])
        self.assertEqual(generate.grid_count(sp), 6)

    def test_grid_keeps_params_without_a_list(self):
        sp = [dict(self.sp[0], values="5,6"), self.sp[1], self.sp[2]]
        plans = generate.plan_seeds(sp, self.sliders, "grid", 0, base={"B": 42, "C": 43})
        self.assertEqual(plans, [{"A": 5, "B": 42, "C": 43}, {"A": 6, "B": 42, "C": 43}])
        with self.assertRaises(ValueError):  # nothing to vary
            generate.plan_seeds(self.sp, self.sliders, "grid", 0)
        with self.assertRaises(ValueError):  # paired lists of different lengths
            generate.grid_groups([dict(self.sp[0], values="1,2", group="g"), dict(self.sp[1], values="1", group="g")])

    def test_values_outside_the_slider_are_refused(self):
        with self.assertRaises(ValueError) as cm:
            generate.plan_seeds([dict(self.sp[0], values="50,500")], self.sliders, "grid", 0)
        self.assertIn("500", str(cm.exception))
        with self.assertRaises(ValueError):
            generate.plan_seeds(self.sp, self.sliders, "random", 0, explicit=["1,2,300"])

class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = load_config(FIXTURE)  # fixed test settings, independent of the user's config.json
        self.cfg["data_dir"] = os.path.join(self.tmp, "out")
        self.cfg["log_dir"] = os.path.join(self.tmp, "logs")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, fake, *argv, **kw):
        """Run like the CLI does; remembers the project folder in self.proj."""
        cfg, opts = generate.apply_cli(self.cfg, generate.build_parser().parse_args(list(argv)))
        self.proj = projects.create_project(cfg)
        return generate.run(cfg, opts, client=fake, project_dir=self.proj, **kw)

    def model_dir(self, i):
        return os.path.join(self.proj, "images", "M%06d" % i)

    def test_generates_images_and_params(self):
        fake = FakeBridge(self.cfg)
        ok, fail = self._run(fake, "--values", "1,2,3", "4,5,6", "7,8,9")
        self.assertEqual((ok, fail), (3, 0))
        for i, seeds in enumerate([(1, 2, 3), (4, 5, 6), (7, 8, 9)], start=1):
            d = self.model_dir(i)
            for v in self.cfg["view_order"]:
                self.assertTrue(os.path.isfile(os.path.join(d, v + ".png")))
            rec = read_json(os.path.join(d, "params.json"))
            self.assertEqual(tuple(rec["seeds"].values()), seeds)
            snap = {s["guid"]: s["value"] for s in rec["sliders"]}
            for p, v in zip(self.cfg["seed_params"], seeds):
                self.assertEqual(snap[p["guid"]], v)
            self.assertIn("other", snap)  # non-varied sliders are snapshotted too
            self.assertEqual(set(rec["views"]), set(self.cfg["view_order"]))  # view defs stored
        last = fake.calls[-1]  # params restored to their pre-run value afterwards
        self.assertEqual((last[0], set(last[1].values())), ("apply", {10}))

    def test_output_settings_from_cli(self):
        fake = FakeBridge(self.cfg)
        out = os.path.join(self.tmp, "custom")
        self._run(fake, "--values", "1,2,3", "--out", out, "--views", "top,iso", "--format", "jpg",
                  "--width", "320", "--height", "200")
        self.assertEqual(os.path.dirname(self.proj), out)
        d = os.path.join(self.proj, "images", "M000001")
        self.assertEqual(sorted(os.listdir(d)), ["iso.jpg", "model.glb", "params.json", "top.jpg"])  # mesh on by default
        self.assertEqual((fake.capture_opts["width"], fake.capture_opts["height"]), (320, 200))
        self.assertEqual(set(fake.capture_opts["view_defs"]), {"top", "iso"})

    def test_count_and_views_from_config(self):
        self.cfg["generation"].update({"count": 4, "rng_seed": 5})
        self.cfg["view_order"] = ["front"]
        ok, fail = self._run(FakeBridge(self.cfg))
        self.assertEqual(ok + fail, 4)  # random may produce duplicates -> skipped, never more than count
        rec = read_json(os.path.join(self.model_dir(1), "params.json"))
        self.assertEqual(list(rec["images"]), ["front"])

    def test_undefined_view_rejected(self):
        with self.assertRaises(ValueError):
            self._run(FakeBridge(self.cfg), "--values", "1,2,3", "--views", "nope")

    def test_duplicates_skipped_within_a_run(self):
        self.assertEqual(self._run(FakeBridge(self.cfg), "--values", "1,2,3", "1,2,3"), (1, 0))

    def test_failure_is_logged_and_run_continues(self):
        fake = FakeBridge(self.cfg, fail_on_apply={(4, 5, 6)})
        self.assertEqual(self._run(fake, "--values", "1,2,3", "4,5,6", "7,8,9"), (2, 1))
        with open(os.path.join(self.proj, "logs", "failed.jsonl"), encoding="utf-8") as f:
            self.assertEqual(len(f.read().splitlines()), 1)

    def test_retry_regenerates_only_failed_models_into_the_same_project(self):
        fake = FakeBridge(self.cfg, fail_on_apply={(4, 5, 6), (7, 8, 9)})
        self.assertEqual(self._run(fake, "--values", "1,2,3", "4,5,6", "7,8,9"), (1, 2))
        info = projects.read_project_json(self.proj)
        rows = generate.failed_values(self.proj, self.cfg["seed_params"])
        self.assertEqual(rows, ["4,5,6", "7,8,9"])
        fake.fail_on_apply = {(7, 8, 9)}  # one of them works now
        opts = generate.options_from_config(self.cfg, values=rows)
        self.assertEqual(generate.run(self.cfg, opts, client=fake, project_dir=self.proj), (1, 1))
        self.assertEqual(sorted(os.listdir(os.path.join(self.proj, "images"))), ["M000001", "M000002"])  # added, numbered on
        after = projects.read_project_json(self.proj)
        self.assertEqual((after["created"], after["ok"], after["failed"], after["planned"]), (info["created"], 2, 1, 3))
        self.assertEqual(generate.failed_values(self.proj, self.cfg["seed_params"]), ["7,8,9"])  # 4,5,6 succeeded
        renamed = [dict(p, name=p["name"] + "x") for p in self.cfg["seed_params"]]
        with self.assertRaises(ValueError):  # the parameters were changed since: no silent mismatch
            generate.failed_values(self.proj, renamed)

    def test_clamped_value_fails_the_model(self):
        fake = FakeBridge(self.cfg)
        apply = fake.apply

        def clamping(values, metrics=None):
            res = apply(values, metrics)
            res["clamped"] = [{"guid": "g-a", "requested": 500.0}]
            return res
        fake.apply = clamping
        self.assertEqual(self._run(fake, "--values", "1,2,3"), (0, 1))

    def test_append_adds_models_to_an_existing_project(self):
        fake = FakeBridge(self.cfg)
        self.assertEqual(self._run(fake, "--values", "1,2,3", "4,5,6"), (2, 0))
        first = projects.read_project_json(self.proj)
        cfg, opts = generate.apply_cli(self.cfg, generate.build_parser().parse_args(
            ["--values", "4,5,6", "7,8,9", "--into", self.proj]))
        self.assertTrue(opts["append"])
        self.assertEqual(generate.run(cfg, opts, client=fake, project_dir=self.proj), (1, 0))  # 4,5,6 is a duplicate
        self.assertEqual(sorted(os.listdir(os.path.join(self.proj, "images"))), ["M000001", "M000002", "M000003"])
        after = projects.read_project_json(self.proj)
        self.assertEqual((after["created"], after["generation"], after["ok"], after["planned"]),
                         (first["created"], first["generation"], 3, 4))
        self.assertEqual([a["values"] for a in after["added"]], [["4,5,6", "7,8,9"]])
        renamed = [dict(p, name=p["name"] + "x") for p in self.cfg["seed_params"]]
        with self.assertRaises(ValueError):
            generate.check_append(self.proj, renamed)
        with self.assertRaises(ValueError):
            generate.check_append(self.tmp, self.cfg["seed_params"])  # not a project

    def test_cli_grid_into_project(self):
        fake = FakeBridge(self.cfg)
        self._run(fake, "--values", "1,2,3")
        for p, v in zip(self.cfg["seed_params"], ("10,20", "1-2", None)):
            p["values"] = v
        cfg, opts = generate.apply_cli(self.cfg, generate.build_parser().parse_args(["--mode", "grid", "--into", self.proj]))
        self.assertEqual(generate.plan_count(cfg, opts), 4)
        self.assertEqual(generate.run(cfg, opts, client=fake, project_dir=self.proj), (4, 0))
        self.assertEqual(projects.read_project_json(self.proj)["ok"], 5)

    def test_partial_capture_failure_recorded(self):
        fake = FakeBridge(self.cfg, fail_capture_views={"front"})
        self.assertEqual(self._run(fake, "--values", "1,2,3")[0], 1)
        rec = read_json(os.path.join(self.model_dir(1), "params.json"))
        self.assertNotIn("front", rec["images"])
        self.assertIn("front", rec["capture_errors"])

    def test_stop_and_progress(self):
        fake = FakeBridge(self.cfg)
        seen = []
        ok, fail = self._run(fake, "--values", "1,2,3", "4,5,6", "7,8,9",
                             progress=lambda d, n, m: seen.append(d), should_stop=lambda: len(seen) >= 1)
        self.assertEqual((ok, fail), (1, 0))
        self.assertEqual(seen, [1])
        self.assertEqual(fake.calls[-1][0], "apply")  # still restored after stopping


    def test_project_folder_layout(self):
        self.cfg["project_name"] = "屋根A"
        self.assertEqual(self._run(FakeBridge(self.cfg), "--values", "1,2,3"), (1, 0))
        name = os.path.basename(self.proj)
        self.assertTrue(name.startswith("屋根A_"))
        self.assertEqual(os.path.dirname(self.proj), self.cfg["data_dir"])
        for f in ("images", "logs", "index.jsonl", "project.json", projects.URL_FILE, projects.BAT_FILE):
            self.assertTrue(os.path.exists(os.path.join(self.proj, f)), f)
        self.assertTrue(os.path.isfile(os.path.join(self.proj, "logs", "generate.log")))
        info = read_json(os.path.join(self.proj, "project.json"))
        self.assertEqual((info["status"], info["ok"], info["project_name"]), ("done", 1, "屋根A"))
        with open(os.path.join(self.proj, projects.URL_FILE), encoding="utf-8") as f:
            url_text = f.read()
        self.assertIn("URL=" + projects.project_url(self.cfg, self.proj), url_text)
        self.assertIn("/p/%E5%B1%8B%E6%A0%B9A_", url_text)  # quoted Japanese name
        with open(os.path.join(self.proj, projects.BAT_FILE), encoding="utf-8") as f:
            bat = f.read()
        self.assertIn('--data-dir "%~dp0.."', bat)
        self.assertIn("/p/%%E5%%B1%%8B%%E6%%A0%%B9A_", bat)  # % doubled for cmd
        self.assertIn("chcp 65001", bat)  # UTF-8 file: non-ASCII install / user folders

    def test_each_run_gets_a_new_folder(self):
        fake = FakeBridge(self.cfg)
        self._run(fake, "--values", "1,2,3")
        first = self.proj
        self._run(fake, "--values", "1,2,3")
        self.assertNotEqual(first, self.proj)
        self.assertEqual(len(projects.list_projects(self.cfg["data_dir"])), 2)

    def test_run_creates_project_when_not_given(self):
        cfg, opts = generate.apply_cli(self.cfg, generate.build_parser().parse_args(["--values", "1,2,3"]))
        generate.run(cfg, opts, client=FakeBridge(self.cfg))
        self.assertEqual(len(projects.list_projects(self.cfg["data_dir"])), 1)

    def test_trial_makes_one_model_with_the_current_sliders_and_is_replaced(self):
        fake = FakeBridge(self.cfg)
        opts = generate.options_from_config(self.cfg, trial=True, count=50)
        self.assertEqual(generate.plan_count(self.cfg, opts), 1)
        now = {p["name"]: fake.sliders[p["guid"]]["value"] for p in self.cfg["seed_params"]}
        for _ in range(2):  # the second trial throws the first away
            proj = projects.create_trial(self.cfg)
            self.assertEqual(generate.run(self.cfg, opts, client=fake, project_dir=proj), (1, 0))
        self.assertEqual(os.path.basename(proj), projects.TRIAL_ID)
        self.assertEqual(os.listdir(os.path.join(proj, "images")), ["M000001"])
        self.assertEqual(read_json(os.path.join(proj, "images", "M000001", "params.json"))["seeds"], now)
        self.assertEqual(projects.list_projects(self.cfg["data_dir"]), [])  # not a project of the list

    def test_trial_replaces_a_read_only_previous_trial(self):  # OneDrive marks its folders read-only
        proj = projects.create_trial(self.cfg)
        f = os.path.join(proj, "images", "old.png")
        open(f, "w").close()
        os.chmod(f, stat.S_IREAD)
        os.chmod(os.path.join(proj, "images"), stat.S_IREAD)
        proj = projects.create_trial(self.cfg)
        self.assertEqual(os.listdir(os.path.join(proj, "images")), [])

    def test_bridge_down_marks_project_error(self):
        fake = FakeBridge(self.cfg)
        fake.status = lambda timeout=5: (_ for _ in ()).throw(generate.BridgeError("down"))
        with self.assertRaises(generate.BridgeError):
            self._run(fake, "--values", "1,2,3")
        self.assertEqual(read_json(os.path.join(self.proj, "project.json"))["status"], "error")


class ProjectTests(unittest.TestCase):
    def test_safe_name(self):
        self.assertEqual(projects.safe_name('a/b:c*?"<>|'), "a_b_c______")
        self.assertEqual(projects.safe_name("  .. "), "project")
        self.assertEqual(projects.safe_name("屋根 案1"), "屋根 案1")

    def test_models_dir_rejects_traversal(self):
        tmp = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(tmp, "p1", "images"))
            self.assertIsNotNone(projects.models_dir(tmp, "p1"))
            for bad in ("..", "../p1", "p1/../p1", "", "nope"):
                self.assertIsNone(projects.models_dir(tmp, bad), bad)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ConfigTests(unittest.TestCase):
    def test_log_folder_is_not_locked(self):
        from common.config import get_file_logger
        tmp = tempfile.mkdtemp()
        logs = os.path.join(tmp, "logs")
        log = get_file_logger("ghde.test.lock", os.path.join(logs, "x.log"))
        log.info("first")
        shutil.rmtree(logs)  # would raise PermissionError on Windows if the file were held open
        self.assertFalse(os.path.exists(logs))
        log.info("second")  # folder is recreated on the next write
        with open(os.path.join(logs, "x.log"), encoding="utf-8") as f:
            self.assertIn("second", f.read())
        shutil.rmtree(tmp)

    def test_no_console_handler_inside_rhino(self):
        import logging
        import sys
        from unittest import mock
        from common.config import get_file_logger
        tmp = tempfile.mkdtemp()
        try:
            with mock.patch.dict(sys.modules, {"Rhino": object()}):
                log = get_file_logger("ghde.test.rhino", os.path.join(tmp, "x.log"))
            self.assertFalse([h for h in log.handlers if type(h) is logging.StreamHandler])
            log = get_file_logger("ghde.test.cli", os.path.join(tmp, "y.log"))
            self.assertTrue([h for h in log.handlers if type(h) is logging.StreamHandler])
        finally:
            for name in ("ghde.test.rhino", "ghde.test.cli"):
                for h in list(logging.getLogger(name).handlers):
                    h.close()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_save_backs_up_previous_file(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "config.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"data_dir": "old", "views": {}, "view_order": []}')
            import common.config as cc
            old_backup = cc.BACKUP_DIR
            cc.BACKUP_DIR = os.path.join(tmp, "backup")
            try:
                cfg = load_config(path)
                cfg["data_dir"] = "new"
                save_config(cfg, path)
            finally:
                cc.BACKUP_DIR = old_backup
            self.assertEqual(read_json(path)["data_dir"], "new")
            backups = os.listdir(os.path.join(tmp, "backup"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(read_json(os.path.join(tmp, "backup", backups[0]))["data_dir"], "old")
            self.assertNotIn("_root", read_json(path))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_restore_backup(self):
        tmp = tempfile.mkdtemp()
        import common.config as cc
        old_backup, cc.BACKUP_DIR = cc.BACKUP_DIR, os.path.join(tmp, "backup")
        try:
            path = os.path.join(tmp, "config.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"data_dir": "first"}')
            cfg = load_config(path)
            cfg["data_dir"] = "second"
            save_config(cfg, path)  # backup: first
            (old, label), = cc.list_backups()
            self.assertRegex(label, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
            cc.restore_backup(old, path)
            self.assertEqual(read_json(path)["data_dir"], "first")
            self.assertEqual(len(cc.list_backups()), 2)  # "second" was kept too: the restore can be undone
        finally:
            cc.BACKUP_DIR = old_backup
            shutil.rmtree(tmp, ignore_errors=True)

    def test_save_with_base_keeps_edits_made_elsewhere(self):
        tmp = tempfile.mkdtemp()
        import common.config as cc
        old_backup, cc.BACKUP_DIR = cc.BACKUP_DIR, os.path.join(tmp, "backup")
        try:
            path = os.path.join(tmp, "config.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"gh_document": "v1.gh", "data_dir": "out", "web": {"port": 5000, "host": "127.0.0.1"}}')
            base = load_config(path)  # panel opened
            with open(path, "w", encoding="utf-8") as f:  # edited elsewhere meanwhile
                f.write('{"gh_document": "v2.gh", "data_dir": "out", "web": {"port": 5000, "host": "0.0.0.0"}}')
            cfg = load_config(path)
            cfg.update({"gh_document": "v1.gh", "data_dir": "new"})  # panel: stale doc, edited folder
            cfg["web"].update({"port": 6000, "host": "127.0.0.1"})
            save_config(cfg, path, base=base)
            saved = read_json(path)
            self.assertEqual(saved["gh_document"], "v2.gh")
            self.assertEqual(saved["data_dir"], "new")
            self.assertEqual(saved["web"]["port"], 6000)
            self.assertEqual(saved["web"]["host"], "0.0.0.0")
        finally:
            cc.BACKUP_DIR = old_backup
            shutil.rmtree(tmp, ignore_errors=True)

    def test_python_exe_prefers_setting_then_rhino_python(self):
        import common.config as cc
        old = cc.RHINO_PYTHON
        try:
            self.assertEqual(cc.python_exe({"web": {"python": "C:/py/python.exe"}}), "C:/py/python.exe")
            cc.RHINO_PYTHON = __file__  # an existing file stands in for Rhino's python.exe
            self.assertEqual(cc.python_exe({"web": {"python": " "}}), __file__)
            cc.RHINO_PYTHON = os.path.join(tempfile.gettempdir(), "no_such_python.exe")
            self.assertEqual(cc.python_exe({"web": {}}), "py")
        finally:
            cc.RHINO_PYTHON = old

    def test_missing_config_is_created_from_example(self):
        tmp = tempfile.mkdtemp()
        import common.config as cc
        old = cc.CONFIG_PATH, cc.EXAMPLE_PATH
        cc.CONFIG_PATH, cc.EXAMPLE_PATH = os.path.join(tmp, "config.json"), os.path.join(cc.ROOT, "config.example.json")
        try:
            cfg = load_config()
            self.assertTrue(os.path.isfile(cc.CONFIG_PATH))
            self.assertEqual(cfg["view_order"], ["iso", "top", "front", "right"])
            self.assertFalse(cfg["publish"]["enabled"])
        finally:
            cc.CONFIG_PATH, cc.EXAMPLE_PATH = old
            shutil.rmtree(tmp, ignore_errors=True)

    def test_broken_config_falls_back_to_backup(self):
        tmp = tempfile.mkdtemp()
        import common.config as cc
        old_backup, cc.BACKUP_DIR = cc.BACKUP_DIR, os.path.join(tmp, "backup")
        try:
            os.makedirs(cc.BACKUP_DIR)
            with open(os.path.join(cc.BACKUP_DIR, "config_20260101_000000_000000.json"), "w", encoding="utf-8") as f:
                f.write('{"data_dir": "from_backup"}')
            path = os.path.join(tmp, "config.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"data_dir": "x",')
            with self.assertRaises(ValueError):
                load_config(path)
            cfg = load_config(path, fallback=True)
            self.assertEqual(cfg["data_dir"], "from_backup")
            self.assertIn("config.json", cfg["_config_error"])
            save_config(cfg, path, base=cfg)  # saving repairs the file
            self.assertEqual(read_json(path)["data_dir"], "from_backup")
            self.assertNotIn("_config_error", read_json(path))
        finally:
            cc.BACKUP_DIR = old_backup
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
