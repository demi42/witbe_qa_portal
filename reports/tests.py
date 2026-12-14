"""The real queries against throwaway tables, and the rules in report.py.

The rows below exist only inside the test run. They are not portal data.
SQLite stands in for MySQL, so this proves the logic, not the MySQL dialect.
"""

import io
import json
import re
from datetime import datetime, timedelta
from unittest import mock

from django.apps import apps
from django.contrib.auth.models import Group as AuthGroup
from django.contrib.auth.models import User
from django.core import mail as outbox
from django.core.cache import cache
from django.core.management import call_command
from django.db import DatabaseError, connections
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from planner.models import Change
from portal import exports
from portal.models import ReportSubscription
from reports import compare, results, source, triage
from reports.home import Tabs
from reports.models import Group, ScheduleLabel, ScriptLabel, ScriptMove
from reports.report import DAY_STARTS, Outcome, Report, Tally, tone, version_key
from witbesource import models as src
from witbesource.router import WitbeRouter

LOGIN = "Scripts/mobile/smoke/skygo/mobile_login.py"
VOD = "Scripts/mobile/smoke/skygo/playback_vod_asset.py"
SHED = "Scripts/mobile/watershed/skygo/watershed_live.py"
LAUNCH = "Scripts/mobile/NFR/skygo/app_launch_time.py"
JENKINS = "http://jenkins/job/witbe_run_test/"
SHEDS = Group("watershed")
TV = "Scripts/smarttv/smoke/tv_menu_navigation.py"


class Base(TestCase):
    databases = {"default", "witbe"}

    @classmethod
    def setUpClass(cls):
        connection = connections["witbe"]
        with connection.schema_editor() as editor:
            for model in apps.get_app_config("witbesource").get_models():
                editor.create_model(model)
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        with connections["witbe"].schema_editor() as editor:
            for model in apps.get_app_config("witbesource").get_models():
                editor.delete_model(model)

    def setUp(self):
        cache.clear()  # the report data and the Results pages' copies
        self.number = 100
        # noon of the running reporting day, so the tests also pass between midnight and 06:00
        self.now = (timezone.localtime() - DAY_STARTS).replace(hour=12, minute=0, second=0, microsecond=0)
        self.add(src.Device, uuid="u1", witbe_name="Mobile-1", witbe_model="pixel", mac_address="m1",
                 device_type="mobile")
        self.add(src.SuiteInfo, id=7, suite_name="Watershed", witbe_model="pixel", test_group="watershed")
        call_command("portal_roles", stdout=io.StringIO())

    def add(self, model, **kw):
        # .using() on purpose: the router refuses writes to this connection.
        return model.objects.using("witbe").create(**kw)

    def result(self, script=LOGIN, status="Passed", days=0, build="26.3.0", hours=0, model="pixel", **kw):
        self.number += 1
        start = self.now - timedelta(days=days) + timedelta(hours=hours)
        url = kw.pop("url", f"{JENKINS}{self.number}/")
        r = self.add(src.Result, id=self.number, device_name="Mobile-1", model_name=model, script=script,
                     start_time=start, end_time=start + timedelta(seconds=90), status=status, jenkins_url=url,
                     log_path=kw.pop("log_path", ""), device_uuid="u1", region_source="", **kw)
        self.add(src.DeviceResult, result_id=r.id, uuid="u1", witbe_name="Mobile-1", witbe_model=model,
                 device_type="mobile", mac_address="m1", software_version=build)
        return r

    def schedule(self, pk=1, script=LOGIN, group=Group.DAILY):
        devices = '[\n    "Mobile-1"\n]'  # the format the real table uses
        self.add(src.Schedule, id=pk, script=script, devices=devices, cron="0 8 * * *", active=1, once_off=0,
                 start_time=self.now - timedelta(days=90), end_time=self.now + timedelta(days=90), read_date=self.now)
        if group:
            ScheduleLabel.objects.create(schedule_id=pk, group=group)

    def log(self, result, schedule_id=1, linked=True):
        self.add(src.ScheduleLog, schedule_id=schedule_id, device="Mobile-1", run_time=result.start_time,
                 jenkins_url=result.jenkins_url, test_id=result.id if linked else None, read_date=self.now)

    def daily(self, *args, schedule_id=1, **kw):
        r = self.result(*args, **kw)
        self.log(r, schedule_id)
        return r

    def cycle(self, pk, build, suite=7, **kw):
        self.add(src.CycleInfo, id=pk, cycle_name=f"Watershed_{build}", suite_info_id=suite, software_version=build,
                 cycle_status=kw.pop("status", "Running"), read_date=self.now, **kw)

    def shed(self, cycle_id, status=None, age=16, days=0, **kw):
        row = {"cycle_info_id": cycle_id, "script_name": SHED, "pin_state": "Standard", "test_content_age": age,
               "test_time_window": "06-20", "test_pin_expected": 1, "read_date": self.now}
        if status:
            r = self.result(SHED, status, days=days, build="old")
            row |= {"jenkins_url": r.jenkins_url.rstrip("/"), "jenkins_status": "SUCCESS", "result_id": r.id,
                    "result_status": status, "start_time": r.start_time}
            self.add(src.CycleDetail, **row | kw)
            return r
        return self.add(src.CycleDetail, **row | kw)

    def report(self, **filters):
        source.forget()
        return Report(source.load(), **filters)

    def today(self, report, group=Group.DAILY):
        batch = report.latest(group)
        return {o.case.name: o for o in report.select(group, batch)}


class Rules(Base):
    def test_one_result_per_test_and_day(self):
        self.schedule()
        self.daily(status="Failed", hours=-2)
        self.daily(status="Passed", hours=-1)
        self.daily(status="Incomplete", hours=0)
        o = self.today(self.report())["mobile_login"]
        self.assertEqual((o.status, o.flaky, len(o.attempts)), ("P", True, 3))

    def test_incomplete_counts_only_alone(self):
        self.schedule()
        self.daily(status="Incomplete")
        o = self.today(self.report())["mobile_login"]
        self.assertEqual((o.status, o.flaky), ("I", False))

    def test_a_jenkins_status_is_not_a_pass(self):
        # Execution writes the build status into hung rows.
        for raw in ("SUCCESS", "FAILURE", "undefined_result", "Error", "", None):
            self.assertEqual(source.status_of(raw), "I")
        self.assertEqual(source.status_of("Running"), "W")

    def test_day_runs_from_six_to_six(self):
        self.schedule()
        self.daily(hours=-5)   # 07:00
        self.daily(hours=-7)   # 05:00 belongs to the day before
        days = [b for b in self.report().batches(Group.DAILY) if b.runs]
        self.assertEqual([len(b.runs) for b in days], [1, 1])
        self.assertEqual(days[1].key, self.now.date().isoformat())

    def test_build_comes_from_the_run_not_from_the_device_today(self):
        self.schedule()
        self.daily(build="26.2.1", hours=-2)
        self.schedule(2, VOD)
        self.daily(VOD, build="26.3.0", schedule_id=2)
        self.assertEqual(self.report().latest(Group.DAILY).builds, ["26.2.1", "26.3.0"])

    def test_planned_test_that_did_not_run_is_not_run(self):
        self.schedule()
        self.schedule(2, VOD)
        self.daily()
        today = self.today(self.report())
        self.assertEqual(today["playback_vod_asset"].status, "W")

    def test_a_run_without_a_result_is_incomplete(self):
        self.schedule()
        self.add(src.ScheduleLog, schedule_id=1, device="Mobile-1", run_time=self.now, jenkins_url=JENKINS + "9/",
                 test_id=-1, read_date=self.now)
        self.assertEqual(self.today(self.report())["mobile_login"].status, "I")

    def test_result_is_found_before_execution_links_it(self):
        self.schedule()
        self.log(self.result(status="Failed"), linked=False)
        self.assertEqual(self.today(self.report())["mobile_login"].status, "F")

    def test_local_runs_and_utilities_are_left_out(self):
        self.result(url="undef")
        self.result("Scripts/stb/utilities/check_job.py")
        self.result("sandbox/Joe/test.py")
        self.assertEqual(self.report().all_runs, [])

    def test_unlabelled_runs_are_other(self):
        self.schedule(group=None)
        self.daily()
        report = self.report()
        self.assertEqual([r.group for r in report.runs], [Group.OTHER])
        self.assertEqual(report.groups, [])

    def test_hidden_script(self):
        self.schedule()
        self.daily()
        ScriptLabel.objects.create(script=LOGIN, hidden=True)
        self.assertEqual(self.report().all_runs, [])

    def test_health_is_the_mean_of_the_features(self):
        # 1 of 1 and 0 of 3 is 50%, not 25%.
        ScriptLabel.objects.create(script=LOGIN, feature="Login")
        self.schedule()
        self.daily()
        for n, name in enumerate(("a", "b", "c"), start=2):
            script = f"Scripts/mobile/smoke/skygo/{name}.py"
            ScriptLabel.objects.create(script=script, feature="Playback", is_p1=name == "a")
            self.schedule(n, script)
            self.daily(script, "Failed", schedule_id=n)
        report = self.report()
        summary = report.summary(Group.DAILY, report.latest(Group.DAILY))
        self.assertEqual((summary.rate, summary.p1_failed, summary.tone), (50, ["Playback"], "F"))

    def test_feature_from_the_test_folder(self):
        ScriptLabel.objects.create(script="Scripts/mobile/smoke/skygo/daily/settings_info.py", feature="App")
        report = self.report()
        paths = ("parental/parental_play", "daily/mobile_login", "daily/settings_info", "mobile_login")
        self.assertEqual([report.case(f"Scripts/mobile/smoke/skygo/{p}.py", "pixel").feature for p in paths],
                         ["Parental", "Unassigned", "App", "Unassigned"])

    def test_incomplete_is_not_a_pass(self):
        self.assertEqual((Tally(P=9, I=4).rate, Tally(W=3).rate), (9 / 13 * 100, None))

    def test_nothing_is_never_green(self):
        self.schedule()
        report = self.report()
        summary = report.summary(Group.DAILY, report.latest(Group.DAILY))
        self.assertIsNone(summary.rate)
        self.assertEqual((summary.tone, summary.verdict), ("W", "No data"))

    def test_not_complete_is_never_green(self):
        self.cycle(1, "26.3.1")
        self.shed(1, "Passed")
        self.shed(1, age=18)
        report = self.report()
        summary = report.summary(SHEDS, report.latest(SHEDS))
        self.assertEqual((summary.rate, summary.verdict, summary.ring_tone), (100, "Not complete", "base"))

    def test_compare_uses_only_verdicts_in_both(self):
        self.schedule()
        self.daily(status="Passed", days=1)
        self.daily(status="Failed")
        self.schedule(2, VOD)
        self.daily(VOD, "Passed", schedule_id=2)
        report = self.report()
        batch = report.latest(Group.DAILY)
        c = report.compare(Group.DAILY, batch, report.compare_with(Group.DAILY, batch))
        self.assertEqual([len(c[k]) for k in ("broken", "fixed", "still", "passing", "unknown")], [1, 0, 0, 0, 1])
        self.assertEqual(c["delta"], -100)

    def test_a_run_group_compares_runs_not_builds(self):
        # builds change rarely: each cycle is one run, compared with the run before, labelled by its day
        for pk, build, days in ((1, "26.3.0", 14), (2, "26.3.1", 7), (3, "26.3.1", 0)):
            self.cycle(pk, build)
            self.shed(pk, "Passed", days=days)
        report = self.report()
        batch = report.latest(SHEDS)
        self.assertEqual((batch.key, report.compare_with(SHEDS, batch).key), ("c3", "c2"))
        self.assertEqual([(b.label, b.builds) for b in report.batches(SHEDS)],
                         [((self.now - timedelta(days=d)).strftime("%d %b"), [v])
                          for d, v in ((14, "26.3.0"), (7, "26.3.1"), (0, "26.3.1"))])

    def test_filters(self):
        self.schedule()
        self.daily()
        self.schedule(2, "Scripts/smarttv/smoke/tv_menu_navigation.py")
        self.daily("Scripts/smarttv/smoke/tv_menu_navigation.py", schedule_id=2)
        self.assertEqual(len(self.report().runs), 2)
        self.assertEqual([r.script for r in self.report(family="Mobile").runs], [LOGIN])
        self.assertEqual([r.script for r in self.report(app="skygo").runs], [LOGIN])

    def test_the_phone_decides_android_or_ios(self):
        # both phones run the same scripts; the old device name counts as Android, a TV stays a TV
        src.Device.objects.using("witbe").update(witbe_model="Android Phone")
        self.schedule()
        self.daily(model="Android Phone", hours=-1)
        self.daily(model="iOS", status="Failed")
        self.schedule(2, TV)
        self.daily(TV, model="Android", schedule_id=2)
        report = self.report()
        self.assertEqual(report.families[:2], ["Android", "iOS"])
        self.assertEqual(len(report.families), 3)
        self.assertEqual([r.model for r in self.report(family="iOS").runs], ["iOS"])
        self.assertEqual([(r.model, r.script) for r in self.report(family="Android").runs], [("Android", LOGIN)])
        self.assertEqual(len(self.report(family="Mobile").runs), 2)  # older links
        self.assertEqual({o.case.family: o.status for o in self.today_all(report) if o.case.script == LOGIN},
                         {"Android": "P", "iOS": "F"})

    def test_a_cycle_is_compared_with_the_one_before_on_the_same_phone(self):
        self.phones()
        report = self.report()
        c3, c4 = report.batch(SHEDS, "c3"), report.batch(SHEDS, "c4")
        self.assertEqual((report.compare_with(SHEDS, c4).key, report.compare_with(SHEDS, c3).key), ("c2", "c1"))
        self.assertIsNone(report.compare_with(SHEDS, report.batch(SHEDS, "c2")))  # the first iOS cycle
        self.assertEqual([b.label[6:] for b in report.batches(SHEDS)], [" · Android", " · iOS"] * 2)
        self.assertEqual([b.key for b in self.report(family="iOS").batches(SHEDS)], ["c2", "c4"])
        self.assertNotIn("·", self.report(family="iOS").latest(SHEDS).label)

    def phones(self):
        """Watershed cycles in turn: Android, iOS, Android, iOS."""
        for pk, model in ((8, "Android"), (9, "iOS")):
            self.add(src.SuiteInfo, id=pk, suite_name=f"Watershed {model}", witbe_model=model, test_group="watershed")
        for pk, suite, status, days in ((1, 8, "Passed", 6), (2, 9, "Failed", 4), (3, 8, "Failed", 2),
                                        (4, 9, "Passed", 0)):
            self.cycle(pk, "26.3.0", suite=suite)
            self.shed(pk, status, days=days)

    def today_all(self, report, group=Group.DAILY):
        return report.select(group, report.latest(group))

    def test_home_compares_a_phone_only_with_itself(self):
        self.schedule()
        self.daily(model="Android", status="Passed", days=2)
        self.daily(model="iOS", status="Failed", days=1)
        self.daily(model="Android", status="Passed")
        self.phones()
        tabs = {t["id"]: t for row in Tabs(self.report(), {}, "", "").all() for t in row}
        self.assertEqual([d["value"] for d in tabs["type-smoke"]["diff"]], [0])
        self.assertEqual(tabs["type-smoke"]["vs"], (self.now - timedelta(days=2)).strftime("%d %b"))
        self.assertEqual([d["value"] for d in tabs["watershed"]["diff"]], [100])  # iOS failed, then passed
        page = self.client.get("/").content.decode()
        self.assertRegex(page, r"<span>Platform</span>.*>All</a>.*>Android</a>.*>iOS</a>")
        self.assertEqual(self.client.get("/?family=iOS").status_code, 200)

    def test_one_phone_alone_gives_no_platform_choice(self):
        self.schedule()
        self.daily(model="Android")
        source.forget()
        self.assertNotContains(self.client.get("/"), "<span>Platform</span>")

    def test_truncation_is_reported(self):
        self.result()
        self.result()
        with mock.patch.object(source, "MAX_RESULTS", 1):
            source.forget()
            self.assertTrue(source.load().truncated)


class WatershedRules(Base):
    def test_retry_copies_are_attempts_of_one_case(self):
        self.cycle(1, "26.3.1")
        self.shed(1, "Incomplete", days=1)
        self.shed(1, "Passed")
        report = self.report()
        outcomes = report.select(SHEDS, report.latest(SHEDS))
        self.assertEqual([(o.status, len(o.attempts)) for o in outcomes], [("P", 2)])

    def test_waiting_copy_does_not_hide_the_incomplete_run(self):
        self.cycle(1, "26.3.1")
        self.shed(1, "Incomplete")
        self.shed(1, start_time=self.now + timedelta(hours=6))
        report = self.report()
        self.assertEqual([o.status for o in report.select(SHEDS, report.latest(SHEDS))], ["I"])

    def test_failed_run_in_a_green_build_is_failed(self):
        self.cycle(1, "26.3.1")
        self.shed(1, "Failed")
        report = self.report()
        o = report.select(SHEDS, report.latest(SHEDS))[0]
        self.assertEqual((o.status, o.run.build, o.case.feature, o.case.type), ("F", "26.3.1", "Live", "Watershed"))

    def test_step_text_says_why(self):
        self.cycle(1, "26.3.1")
        r = self.shed(1, "Failed")
        for i, (name, status, text) in enumerate([("Open", "Passed", ""), (source.PIN_STEP, "Failed", "no A/V"),
                                                  ("Result", "Failed", "")]):
            self.add(src.Step, result_id=r.id, step_idx=i, step_level="INFO", step_type="step", step_name=name,
                     step_status=status, step_time=self.now, step_comment=text)
        self.assertEqual(source.last_failed_step({r.id}), {r.id: "no A/V"})

    def test_group_comes_from_the_suite(self):
        self.add(src.SuiteInfo, id=8, suite_name="Stress", witbe_model="pixel", test_group=" Stress ")
        self.add(src.SuiteInfo, id=9, suite_name="Nothing", witbe_model="pixel")
        self.cycle(1, "26.3.1", suite=8)
        self.cycle(2, "26.3.1", suite=9)
        self.shed(1, "Passed")
        self.shed(2, "Passed")
        report = self.report()
        self.assertEqual(sorted(r.group for r in report.runs), ["other", "stress"])
        self.assertEqual(report.groups, ["stress"])
        self.assertEqual((Group("stress").unit, Group("daily").unit, Group("Weekly").unit), ("run", "day", "week"))

    def test_queued_rows_of_a_daily_cycle_are_in_their_day(self):
        self.add(src.SuiteInfo, id=1, suite_name="Daily_Tests", witbe_model="pixel", test_group="daily")
        self.cycle(1, "26.3.0", suite=1, scheduled_start=self.now - timedelta(hours=1), status="Closed", plan_id=1)
        self.add(src.CycleDetail, cycle_info_id=1, script_name=LOGIN, read_date=self.now)
        report = self.report()
        o = self.today(report)["mobile_login"]
        self.assertEqual((o.status, o.status_name), ("W", "Not run"))

    def test_build_view_takes_every_run_of_the_build(self):
        self.schedule()
        self.daily(build="26.3.0", days=0)
        self.daily(build="26.3.0", days=1, status="Failed")
        self.daily(build="26.2.1", days=2)
        report = self.report()
        batch = report.build_batch(Group.DAILY, "26.3.0")
        self.assertEqual((len(batch.runs), [o.status for o in report.select(Group.DAILY, batch)]), (2, ["P"]))
        before = report.compare_with(Group.DAILY, batch)
        self.assertEqual(before.label, "26.2.1")

    def test_old_release_cycle_is_read_whole(self):
        self.cycle(1, "26.1.0")
        self.shed(1, "Passed", days=200)
        self.assertEqual([r.build for r in self.report().runs], ["26.1.0"])


class Measured(Base):
    def test_times_and_loops_from_steps(self):
        rows = [("App launch time", '{"avg": 9.1, "min": 8.0, "max": 10.2, "max_sec": 20.0}'),
                ("VOD start time", '{"avg_s": 4.0, "min_s": 3.5, "max_s": 5}'),
                ("Stress loop finished", "122/300 cycles completed"), ("App launch time", "not json"),
                ("Live start time summary", "avg=2.1s min=1.8s max=2.6s (valid 5/5)"),
                ("Success rate", "48/50 loops ok")]
        for i, (name, text) in enumerate(rows, start=1):
            self.add(src.Step, result_id=i, step_idx=1, step_level="INFO", step_type="step", step_name=name,
                     step_status="Passed", step_time=self.now, step_comment=text)
        self.assertEqual(source.measurements({1, 2, 3, 4, 5, 6}), {
            1: {"avg": 9.1, "min": 8.0, "max": 10.2, "limit": 20.0},
            2: {"avg": 4.0, "min": 3.5, "max": 5, "limit": None},
            3: {"done": 122, "target": 300},
            5: {"avg": 2.1, "min": 1.8, "max": 2.6, "limit": None},
            6: {"done": 48, "target": 50},
        })


class Pages(Base):
    def setUp(self):
        super().setUp()
        for n, script in enumerate((LOGIN, VOD, LAUNCH), start=1):
            self.schedule(n, script)
            for days in range(3):
                self.daily(script, "Failed" if script == VOD and days == 0 else "Passed", days=days, schedule_id=n)
        ScriptLabel.objects.create(script=VOD, feature="Playback", is_p1=True)
        for pk, build in ((1, "26.3.0"), (2, "26.3.1")):
            self.cycle(pk, build)
            self.shed(pk, "Passed")
            self.shed(pk, age=18)
        self.sign_in("admin")
        source.forget()

    def sign_in(self, role, client=None):
        user = User.objects.create_user(f"{role}@example.com", email=f"{role}@example.com", password="portal-test-pass",
                                        is_superuser=role == "admin")
        user.groups.add(AuthGroup.objects.get(name=role))
        (client or self.client).force_login(user)
        return user

    def test_every_page_renders(self):
        key = self.now.date().isoformat()
        run = src.Result.objects.first().id
        for url in [
            "/", "/?x=Smoke,Watershed", "/?family=Mobile&app=skygo&model=pixel", "/features/", "/features/?x=Smoke",
            "/g/daily/", "/g/daily/?x=Smoke", "/g/daily/?view=table", "/g/watershed/",
            "/g/watershed/?b=c1", "/builds/", "/builds/?v=26.3.0&w=26.3.1", "/g/watershed/tests/?b=build:26.3.1",
            "/g/daily/tests/?b=build:26.3.0",
            f"/g/daily/tests/?type=Smoke&feature=Playback&b={key}", "/g/daily/tests/?type=Smoke&s=F",
            "/g/daily/tests/?type=Performance", "/g/watershed/tests/?type=Watershed", "/g/daily/tests/",
            "/feature/?type=Smoke&feature=Playback", "/feature/?type=Watershed&feature=Live&group=watershed",
            f"/run/{run}/", "/labels/",
        ]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, "None")

    def test_results_filter_and_show_the_steps(self):
        folder = "/mnt/mycloud/root/witbe_automation/20261204/vod_1"
        env = {"WITBE_LOG_DIR": folder, "video_starttime": f"{timezone.localtime(self.now):%Y-%m-%d %H:%M:%S}"}
        r = self.result(VOD, "Failed", log_path=f"{folder}/vod.log", run_uuid="u-1", environment=json.dumps(env))
        # the order the framework writes them: a step's row comes when it ends, after its own lines
        def done(variant, **more):
            return json.dumps({"platform_variant": variant, "success": True, **more})

        rows = (
            ("INFO", "init", "BaseTest ready", "Passed", "{}"),
            ("INFO", "step", "Setup mobile device", "Passed", done("SetupMobileDevice")),
            ("INFO", "step", "Tapped 'anpassen'", "Passed", ""),
            ("DEBUG", "keypress", "OK", "Passed", ""),
            ("INFO", "screenshot", "Opened Jugendschutz", "Passed", ""),
            ("INFO", "step", "Set youth protection", "Passed", done("MobileSetYouthProtection")),
            ("INFO", "step", "Search content", "Failed", json.dumps({"platform_variant": "MobileSearchContent",
                                                                    "success": False, "reason": "no asset"})),
            ("INFO", "step", "Close app", "Passed", done("CloseApp")),
            ("INFO", "step", "Default cleanup", "Passed", done("DefaultCleanup", steps={"CloseApp": {}})),
            ("INFO", "step", "Result", "Failed", ""),
        )
        for idx, (level, type_, name, status, comment) in enumerate(rows, start=1):
            self.add(src.Step, result_id=r.id, step_idx=idx, step_level=level, step_type=type_, step_name=name,
                     step_status=status, step_time=self.now + timedelta(seconds=30 * idx),
                     thumb_path=f"{folder}/thumbs/{idx}.png", step_comment=comment)
        page = self.client.get("/results/?days=1")
        self.assertEqual(page.status_code, 200)
        self.assertIn(r.id, [x.id for x in page.context["rows"]])
        only = self.client.get(f"/results/?days=1&script={VOD}&status=Failed").context["rows"]
        self.assertEqual({(x.script, x.status) for x in only}, {(VOD, "Failed")})
        devices = dict((n, o) for n, _l, o, _v in self.client.get(f"/results/?script={VOD}").context["filters_"])
        self.assertEqual(devices["script"], sorted({x.script for x in page.context["rows"]}, key=str.casefold))
        self.assertIn(b"result_id", self.client.get("/results/?format=csv").content)
        # a minute's copy: a new result shows after Refresh
        new = self.result(LOGIN)
        self.assertNotIn(new.id, [x.id for x in self.client.get("/results/").context["rows"]])
        self.assertIn(new.id, [x.id for x in self.client.get("/results/?refresh=1").context["rows"]])

        logs = self.client.get(f"/results/{r.id}/")
        self.assertEqual(logs.status_code, 200)
        phases = logs.context["phases"]
        self.assertEqual([(p.name, [b.title for b in p.blocks]) for p in phases], [
            ("Setup", ["BaseTest ready", "Setup mobile device"]),
            ("Test", ["Set youth protection", "Search content"]),
            ("Cleanup", ["Default cleanup"]),
            ("Outcome", ["Result"]),
        ])
        test = phases[1].blocks
        self.assertEqual([x.name for x in test[0].rows], ["Tapped 'anpassen'", "OK", "Opened Jugendschutz",
                                                         "Set youth protection"])
        self.assertEqual((test[1].failed, test[1].note, phases[1].failed, phases[0].failed),
                         (True, "no asset", True, False))
        self.assertEqual([c.title for c in phases[2].blocks[0].children], ["Close app"])  # cleanup ran it
        self.assertContains(logs, "Not looked at yet")
        self.assertEqual(test[0].step.offset, 30 * 6 - 20)
        self.assertContains(logs, "http://172.20.117.10:9000/mycloud/root/witbe_automation/20261204/vod_1/thumbs/6.png")
        self.assertContains(logs, "/mycloud/root/witbe_automation/20261204/vod_1/u-1.mp4#t=160")
        self.assertContains(logs, "History in the report")
        self.assertEqual(self.client.get("/results/999999/").status_code, 404)

    def test_results_say_why_a_run_failed(self):
        def failed(**triage):
            r = self.result(status="Failed")
            if triage:
                self.add(src.Triage, result_id=r.id, created_at=self.now, **triage)
            return r.id

        expected = {
            failed(state="agreed", category="script", subtype="timing", cause="Too early."): ("Script", "Timing"),
            failed(state="proven", category="environment", subtype="network"): ("Env", "Network"),
            failed(state="agreed", category="environment", subtype="witbe_platform"): ("Witbe", ""),
            failed(state="not_proven", votes='{"script/timing": 3, "app/crash": 2}', missing="Look at it.",
                   candidates='[{"label": "app/crash", "for": "It closed.", "against": "No log."}]'): ("To verify", ""),
            failed(state="not_proven", user_category="app"): ("App", ""),  # a person's check wins
            failed(state="agreed", category="environment", subtype="witbe_platform",
                   user_category="script"): ("Script", ""),
            failed(): None,  # nobody looked yet
        }
        first = next(iter(expected))
        # a further failure of the same run says nothing of its own
        self.add(src.Triage, result_id=first, state="also_failed", created_at=self.now, failed_step="Channel 2")
        page = self.client.get("/results/?days=1")
        shown = {r.id: r for r in page.context["rows"]}
        self.assertEqual({i: (w["group"], w["reason"]) if (w := shown[i].triage) else None for i in expected}, expected)
        self.assertEqual(shown[first].triage["note"], "AI answer, not checked: Too early.")
        self.assertContains(page, ">To verify</a>")
        self.assertIn(b"To verify", self.client.get("/results/?format=csv").content)

        # the run's own page says it too
        run = self.client.get(f"/results/{first}/")
        self.assertContains(run, "AI answer, not checked: Too early.")
        self.assertContains(run, f'href="/triage/?result={first}"')

        # the details page: admins only, linked from Results for them only
        details = self.client.get("/triage/")
        unclear = list(expected)[3]
        self.assertEqual({r["id"] for r in details.context["runs"]}, {i for i, w in expected.items() if w})
        for text in ("Channel 2", "Too early.", "3 × Script · Timing", "It closed.", "Look at it."):
            self.assertContains(details, text)
        self.assertEqual([r["id"] for r in self.client.get(f"/triage/?result={unclear}").context["runs"]], [unclear])
        self.assertEqual([r["id"] for r in self.client.get("/triage/?group=To+verify").context["runs"]], [unclear])
        self.assertContains(page, f'href="/triage/?result={unclear}"')
        anonymous = Client()
        self.assertNotContains(anonymous.get("/results/?days=1"), "/triage/")
        self.assertRedirects(anonymous.get("/triage/"), "/login/?next=/triage/")
        with mock.patch.object(src.Triage.objects, "filter", side_effect=DatabaseError("denied")):
            self.assertEqual(self.client.get("/results/?refresh=1").status_code, 200)

    def triaged(self, **kw):
        run = self.result(status="Failed")
        return run.id, self.add(src.Triage, result_id=run.id, created_at=self.now, **kw).id

    def check(self, run, pk, client=None, **kw):
        t = src.Triage.objects.get(id=pk)
        post = {"id": pk, "seen": triage.seen(t), "next": f"/results/{run}/"} | kw
        response = (client or self.client).post("/triage/check/", post, follow=True)
        t = src.Triage.objects.get(id=pk)
        return response, (t.user_category, t.user_subtype, t.user_comment)

    def test_a_person_checks_a_triage_answer(self):
        run, pk = self.triaged(state="agreed", category="script", subtype="timing", cause="Too early.")
        page = self.client.get(f"/results/{run}/")
        self.assertContains(page, "Triage is right")
        self.client.get("/results/?days=1")  # now cached

        response, saved = self.check(run, pk, group="right")
        self.assertRedirects(response, f"/results/{run}/")
        self.assertEqual(saved, ("script", "timing", None))
        t = src.Triage.objects.get(id=pk)
        self.assertEqual((t.checked_by, t.category, t.cause), ("admin@example.com", "script", "Too early."))
        self.assertIsNotNone(t.checked_at)
        self.assertContains(response, "Change the check")
        self.assertNotContains(response, "Triage is right")
        row = next(r for r in self.client.get("/results/?days=1").context["rows"] if r.id == run)
        self.assertTrue(row.triage["checked"])  # the list doesn't wait for its cache

        # and again: the new check replaces the old one, the change log keeps it
        response, saved = self.check(run, pk, group="witbe", comment=" Lost session ")
        self.assertEqual(saved, ("environment", "witbe_platform", "Lost session"))
        self.assertContains(response, "Lost session</textarea>")
        self.assertIn("was script/timing", Change.objects.filter(table="witbe_triage").first().details)
        self.assertContains(self.client.get(f"/triage/?result={run}"), "Change the check")

    def test_a_check_is_one_triage_knows(self):
        run, pk = self.triaged(state="agreed", category="script", subtype="timing")
        unclear_run, unclear = self.triaged(state="not_proven", missing="Look at the log.",
                                            candidates='[{"label": "app/crash", "for": "It closed."}]')
        also_run, also = self.triaged(state="also_failed")
        for text in ("Look at the log.", "It closed.", "needed: triage was not clear"):
            self.assertContains(self.client.get(f"/results/{unclear_run}/"), text)
        refused = [
            (run, pk, {"group": "Script"}), (run, pk, {"group": ""}), (run, pk, {"group": "witbe_platform"}),
            (run, pk, {"group": "script", "cause_script": "timming"}),
            (run, pk, {"group": "script", "cause_script": "crash"}),  # an app cause
            (run, pk, {"group": "environment", "cause_environment": "witbe_platform", "comment": "x"}),
            (run, pk, {"group": "app", "comment": "  "}),  # another group needs the reason
            (run, pk, {"group": "right", "seen": "app/crash"}),  # triage changed its answer meanwhile
            (unclear_run, unclear, {"group": "right"}), (unclear_run, unclear, {"group": "app"}),
            (also_run, also, {"group": "app", "comment": "x"}),
        ]
        for run_, pk_, post in refused:
            with self.subTest(post=post):
                response, saved = self.check(run_, pk_, **post)
                self.assertContains(response, "Not saved.")
                self.assertEqual(saved, (None, None, None))
        self.assertFalse(src.Triage.objects.filter(checked_at__isnull=False).exists())
        self.assertEqual(self.check(run, pk, group="script")[1], ("script", None, None))  # only the group is known
        self.assertEqual(self.check(unclear_run, unclear, group="data", cause_data="no_event", comment="Not on")[1],
                         ("data", "no_event", "Not on"))

    def test_only_admins_check_triage_answers(self):
        run, pk = self.triaged(state="agreed", category="script", subtype="timing")
        anonymous, viewer = Client(), Client()
        self.sign_in("viewer", viewer)
        self.assertContains(anonymous.get(f"/results/{run}/"), f"/login/?next=/results/{run}/")
        self.assertNotContains(viewer.get(f"/results/{run}/"), "/triage/check/")
        for client, status in ((anonymous, 302), (viewer, 403)):
            post = {"id": pk, "seen": "script/timing", "group": "right"}
            self.assertEqual(client.post("/triage/check/", post).status_code, status)
        self.assertIsNone(src.Triage.objects.get(id=pk).checked_at)
        self.assertEqual(self.client.get("/triage/check/").status_code, 405)
        response, _ = self.check(run, pk, group="right", next="https://evil.example/")
        self.assertRedirects(response, "/triage/")

    def test_home_has_a_tab_per_group_release_and_type(self):
        response = self.client.get("/")
        rows = response.context["rows"]
        # a fixed order, shown before a tab has results
        self.assertEqual([[t["name"] for t in row] for row in rows],
                         [["Daily", "Weekly", "Release"], ["Smoke", "Watershed", "Stability", "Stress", "NFR"]])
        self.assertEqual(response.context["build"], "26.3.1")
        today, yesterday = ((self.now - timedelta(days=d)).strftime("%d %b") for d in (0, 1))
        daily, weekly, smoke = rows[0][0], rows[0][1], rows[1][0]
        self.assertEqual((sum(weekly["counts"].values()), weekly["rate"], weekly["details"]), (0, None, ""))
        self.assertEqual((smoke["when"].split(" · ")[0], smoke["vs"]), (today, yesterday))
        for tab in [t for row in rows for t in row]:
            with self.subTest(tab=tab["id"]):
                # the last 10 days, today last; a day without a result is a gap
                self.assertEqual((len(tab["trend"]), tab["trend"][-1]["label"]), (10, today))
                k = tab["counts"]
                if k["P"] + k["F"] + k["I"]:
                    self.assertAlmostEqual(tab["rate"], round(k["P"] / (k["P"] + k["F"] + k["I"]) * 100, 1))
                for point in tab["trend"]:
                    self.assertEqual(self.client.get(point["url"]).status_code, 200)
                for row in tab["diff"]:
                    self.assertEqual(self.client.get(row["url"]).status_code, 200)
                for url in [*tab["urls"].values(), tab["details"]]:
                    if url:
                        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(daily["trend"][-1]["build"], "26.3.0")
        self.assertIsNone(daily["trend"][0]["rate"])  # nothing ran 9 days ago
        self.assertContains(response, 'id="tab-data"')

    def test_a_day_from_the_trend_shows_that_day(self):
        day = (self.now - timedelta(days=1)).date()
        rows = self.client.get(f"/?d={day}").context["rows"]
        daily = rows[0][0]
        self.assertEqual((daily["when"].split(" · ")[0], daily["counts"]["F"]), (day.strftime("%d %b"), 0))
        self.assertEqual([p["label"] for p in daily["trend"] if p["selected"]], [day.strftime("%d %b")])
        self.assertEqual(daily["trend"][-1]["label"], day.strftime("%d %b"))
        self.assertContains(self.client.get(f"/?d={day}"), "Latest ›")

    def test_watershed_shows_its_matrix_with_each_cell_opening_its_run(self):
        rows = self.client.get("/").context["rows"]
        shed = next(t for t in rows[1] if t["id"] == "watershed")
        self.assertIn('class="grid"', shed["matrix"])
        links = re.findall(r'href="(/run/\d+/[^"]*)"', shed["matrix"])
        self.assertTrue(links)
        for url in links:
            self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual([t["id"] for row in rows for t in row if t["matrix"]], ["watershed"])

    def test_compare_shows_both_builds_their_history_and_every_test(self):
        response = self.client.get("/builds/?v=26.3.1&w=26.3.0")
        c = response.context
        self.assertEqual([s["build"] for s in c["sides"]], ["26.3.1", "26.3.0"])
        self.assertTrue(any(p["a"] is not None for p in c["history"]))
        changes = {(t["case"].name, t["change"]) for f in c["features"] for t in f["tests"]}
        self.assertEqual(changes, {
            ("watershed_live: Standard, content 16+, 06-20", "passing"),
            ("watershed_live: Standard, content 18+, 06-20", ""),  # no pass or fail on one side
            ("mobile_login", "gone"), ("playback_vod_asset", "gone"), ("app_launch_time", "gone"),
        })
        passed, failed = Outcome(None, "P"), Outcome(None, "F")
        self.assertEqual((compare._change(failed, passed), compare._change(passed, failed)), ("broken", "fixed"))
        self.assertContains(response, 'id="cmp-list"')
        self.assertContains(response, "By feature")

    def test_compare_days_puts_both_result_tables_side_by_side(self):
        home = self.client.get("/")
        days = home.context["days"]
        self.assertGreaterEqual(len(days), 2)
        self.assertContains(home, 'class="hm-cmp"')
        self.assertEqual((home.context["cmp_right"], home.context["cmp_left"]), (days[0], days[1]))
        response = self.client.get(f"/compare/?d1={days[1]}&d2={days[0]}")
        c = response.context
        left, right = c["sides"]
        self.assertEqual((left["day"], right["day"]), (days[1], days[0]))
        # one row per feature of either day, in the same order, so the tables line up
        self.assertEqual([r["name"] for r in left["rows"]], [r["name"] for r in right["rows"]])
        self.assertEqual(len(left["rows"]), len(c["features"]))
        self.assertEqual(right["total"]["tally"].total, sum(right["counts"].values()))
        self.assertContains(response, 'id="cmp-list"')
        one = self.client.get(f"/compare/?d1={days[1]}&d2={days[0]}&g=daily").context
        self.assertTrue(all(t["group"] == "daily" for f in one["features"] for t in f["tests"]))
        self.assertEqual(self.client.get("/compare/?g=nope").status_code, 404)

    def test_home_compares_the_chosen_builds(self):
        response = self.client.get("/?v=26.3.0&w=26.3.1")
        release = next(t for t in response.context["rows"][0] if t["id"] == "release")
        self.assertEqual((release["when"], release["vs"]), ("26.3.0", "26.3.1"))

    def test_a_percentage_leads_to_its_tests(self):
        response = self.client.get("/g/daily/tests/?type=Smoke&feature=Playback")
        self.assertEqual([o.case.name for o in response.context["outcomes"]], ["playback_vod_asset"])
        self.assertContains(response, "playback_vod_asset")

    def test_the_list_of_tests_looks_like_results(self):
        run = next(r for r in source.load().runs if r.script == VOD and r.status == "F").result_id
        self.add(src.Triage, result_id=run, created_at=self.now, state="agreed", category="app", subtype="crash",
                 cause="It closed.")
        self.add(src.Step, result_id=run, step_idx=1, step_level="INFO", step_type="step", step_name="Open player",
                 step_status="Failed", step_time=self.now, step_comment="")
        page = self.client.get("/g/daily/tests/?s=F")
        self.assertEqual([(o.row.id, o.row.triage["group"]) for o in page.context["outcomes"]], [(run, "App")])
        for text in ("Playback · P1", "at: Open player", "AI answer, not checked: It closed.",
                     f'href="/triage/?result={run}"', f'href="/results/{run}/"', f'href="/run/{run}/"'):
            self.assertContains(page, text)
        self.assertNotContains(Client().get("/g/daily/tests/?s=F"), "/triage/")
        # queued rows have no result: listed all the same, with nothing to open
        waiting = self.client.get("/g/watershed/tests/?s=W")
        self.assertEqual([o.row for o in waiting.context["outcomes"]], [None])
        self.assertContains(waiting, "content 18+")
        self.assertNotContains(waiting, "<details class=\"rr")

    def test_unknown_things_are_404(self):
        for url in ("/g/other/", "/g/nope/", "/g/daily/?b=2001-01-01", "/run/999999/", "/g/daily/export/txt/"):
            self.assertEqual(self.client.get(url).status_code, 404, url)

    def test_unreachable_source_shows_setup(self):
        with mock.patch.object(source, "available", return_value=(False, "refused")):
            response = self.client.get("/")
        self.assertContains(response, "witbe_check", status_code=503)

    def test_query_error_shows_setup(self):
        with mock.patch.object(source, "load", side_effect=connections["witbe"].Database.OperationalError("denied")):
            with mock.patch("reports.views.DatabaseError", connections["witbe"].Database.OperationalError):
                self.assertEqual(self.client.get("/").status_code, 503)

    def test_reading_and_downloading_need_no_login(self):
        self.client.logout()
        for url in ("/", "/g/daily/", "/results/", f"/results/{src.Result.objects.first().id}/",
                    "/g/daily/export/csv/", "/g/daily/export/pdf/"):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
        self.assertNotContains(self.client.get("/g/daily/"), "Email to me")
        self.assertRedirects(self.client.get("/labels/"), "/login/?next=/labels/")
        self.assertRedirects(self.client.post("/g/daily/email/"), "/login/?next=/g/daily/email/",
                             fetch_redirect_response=False)

    def test_labels_are_saved_and_applied(self):
        self.client.post("/labels/", {"schedule_id:1": "weekly", f"feature:{LOGIN}": "Login",
                                      f"p1:{LOGIN}": "on"})
        self.assertEqual(ScheduleLabel.objects.get(schedule_id=1).group, "weekly")
        self.assertTrue(ScriptLabel.objects.get(script=LOGIN).is_p1)
        self.assertContains(self.client.get("/features/?x=Smoke"), "Login")

    def test_bad_label_is_ignored(self):
        self.client.post("/labels/", {"schedule_id:1": "nonsense"})
        self.assertEqual(ScheduleLabel.objects.get(schedule_id=1).group, "daily")

    def test_only_admins_change_things(self):
        for role in ("viewer", "qa"):
            with self.subTest(role=role):
                self.sign_in(role)
                self.assertEqual(self.client.get("/labels/").status_code, 403)
                self.assertEqual(self.client.post("/g/daily/email/").status_code, 403)
                self.assertEqual(self.client.get("/g/daily/export/csv/").status_code, 200)

    def test_post_needs_a_csrf_token(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(User.objects.get(username="admin@example.com"))
        self.assertEqual(strict.post("/g/daily/email/").status_code, 403)
        self.assertEqual(strict.post("/labels/").status_code, 403)

    def test_downloads(self):
        signatures = {"csv": b"\xef\xbb\xbfTest,", "xlsx": b"PK", "pdf": b"%PDF", "docx": b"PK"}
        for fmt, start in signatures.items():
            response = self.client.get(reverse("reports:export", args=["daily", fmt]))
            self.assertTrue(response.content.startswith(start), fmt)
            self.assertIn("attachment", response["Content-Disposition"])

    def test_csv_has_the_tests_of_the_page(self):
        text = self.client.get("/g/daily/export/csv/").content.decode("utf-8-sig")
        self.assertEqual(len(text.strip().splitlines()), 1 + 3)
        self.assertIn("playback_vod_asset", text)

    def test_spreadsheet_formulas_are_neutralised(self):
        self.assertEqual(exports._safe("=1+1"), "'=1+1")
        self.assertEqual(exports._safe("Login"), "Login")

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_email_goes_only_to_the_signed_in_person(self):
        response = self.client.post("/g/daily/email/", {"to": "other@example.com"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual([m.to for m in outbox.outbox], [["admin@example.com"]])
        self.assertEqual(len(outbox.outbox[0].attachments), 1)
        self.assertIn("playback_vod_asset", outbox.outbox[0].body)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_send_report(self):
        ReportSubscription.objects.create(email="boss@example.com", group="watershed")
        call_command("send_report", "--dry-run", stdout=io.StringIO())
        self.assertEqual(outbox.outbox, [])
        call_command("send_report", stdout=io.StringIO())
        self.assertEqual([m.to for m in outbox.outbox], [["boss@example.com"]])

    def test_jenkins_link_must_be_http(self):
        self.assertEqual(source.Run(LOGIN, "", "P", jenkins_url="javascript:alert(1)").link, "")


class WeeklyCycles(Base):
    def test_a_weekly_cycle_stays_in_the_week_it_started(self):
        self.add(src.SuiteInfo, id=9, suite_name="Weekly", witbe_model="pixel", test_group="weekly")
        week_start = self.now - timedelta(days=self.now.weekday())  # Monday noon of this week
        friday = week_start - timedelta(days=3)  # last Friday: the cycle started last week
        self.cycle(20, "26.3.1", suite=9, scheduled_start=friday)
        for n, script in enumerate((LOGIN, VOD)):
            r = self.result(script, "Passed", build="26.3.1")
            r.start_time = week_start + timedelta(hours=n)  # ran this week
            r.save(using="witbe")
            self.add(src.CycleDetail, cycle_info_id=20, script_name=script, jenkins_url=r.jenkins_url.rstrip("/"),
                     jenkins_status="SUCCESS", result_id=r.id, result_status="Passed", start_time=r.start_time,
                     read_date=self.now)
        report = self.report()
        weeks = {b.key: len(report.select("weekly", b)) for b in report.batches("weekly")}
        self.assertEqual(weeks["{}-W{:02d}".format(*(friday - DAY_STARTS).date().isocalendar()[:2])], 2)


class Moves(Base):
    NEW = "Scripts/mobile/smoke/skygo/daily/mobile_login.py"

    def test_a_moved_script_keeps_its_history(self):
        self.schedule()
        self.daily(LOGIN, "Failed", days=1)
        self.daily(self.NEW, "Passed")
        ScriptMove.objects.create(old=LOGIN, new=self.NEW)
        report = self.report()
        self.assertEqual({o.case.script for b in report.batches(Group.DAILY) for o in report.select(Group.DAILY, b)},
                         {self.NEW})
        self.assertEqual(sum(1 for b in report.batches(Group.DAILY) if report.select(Group.DAILY, b)), 2)

    def test_moves_are_followed_to_the_last_path(self):
        ScriptMove.objects.create(old="Scripts/a.py", new="Scripts/b.py")
        ScriptMove.objects.create(old="Scripts/b.py", new="Scripts/c.py")
        self.assertEqual(source.script_moves(), {"Scripts/a.py": "Scripts/c.py", "Scripts/b.py": "Scripts/c.py"})

    def test_a_renamed_model_keeps_its_history(self):
        self.schedule()
        self.daily(LOGIN, "Failed", days=1)
        r = self.daily(LOGIN, "Passed")
        src.DeviceResult.objects.using("witbe").filter(result_id=r.id).update(witbe_model="phone")
        with mock.patch.dict(source.MODEL_ALIASES, {"pixel": "phone"}):
            report = self.report()
            self.assertEqual({o.case.model for b in report.batches(Group.DAILY) for o in report.select(Group.DAILY, b)},
                             {"phone"})

    @override_settings(PYTHON_SCRIPTS_DIR="", PLANNER_DB="witbe")
    def test_command_moves_label_schedule_and_suite_rows(self):
        self.schedule()
        ScriptLabel.objects.create(script=LOGIN, feature="Login")
        self.add(src.SuiteDetail, id=3, witbe_suites_info_id=7, script_name=LOGIN, read_date=self.now)
        call_command("move_script", LOGIN, self.NEW, "--plans", stdout=io.StringIO())
        self.assertEqual(src.Schedule.objects.get(id=1).script, self.NEW)
        self.assertEqual(src.SuiteDetail.objects.get(id=3).script_name, self.NEW)
        self.assertEqual(ScriptLabel.objects.get().script, self.NEW)
        self.assertEqual(ScriptMove.objects.get().new, self.NEW)


class Small(SimpleTestCase):
    def test_versions_sort_as_numbers(self):
        self.assertEqual(sorted(["5.10.0", "5.9.0"], key=version_key), ["5.9.0", "5.10.0"])

    def test_group_names_work_as_plain_text(self):
        self.assertEqual((Group("Watershed"), Group("watershed").unit, Group(None)), ("watershed", "run", "other"))

    def test_tone(self):
        self.assertEqual([tone(v) for v in (None, 89.9, 90, 94.9, 95)], ["W", "F", "I", "I", "P"])
        self.assertEqual(tone(100, p1_failed=True), "F")

    def test_schedule_devices(self):
        self.assertEqual(source.devices_of('[\n    "STB-1",\n    "STB-2"\n]'), ["STB-1", "STB-2"])
        self.assertEqual(source.devices_of("STB-1, STB-2"), ["STB-1", "STB-2"])
        self.assertEqual(source.devices_of(None), [])

    def test_script_paths(self):
        info = source.script_info(source.clean_script(r"Scripts\mobile\NFR\skygo\app_launch_time.py"))
        self.assertEqual((info.family, info.type, info.app, info.name),
                         ("Mobile", "Performance", "skygo", "app_launch_time"))
        self.assertIsNone(source.script_info("app_launch_time.py"))

    def test_secrets_are_not_mapped(self):
        names = {f.name for m in apps.get_app_config("witbesource").get_models() for f in m._meta.get_fields()}
        self.assertEqual(names & {"password", "pin", "pc_pin", "smartcard", "email_address", "customer_number"}, set())

    def test_source_is_read_only(self):
        with self.assertRaises(RuntimeError):
            WitbeRouter().db_for_write(src.Result)
        self.assertFalse(WitbeRouter().allow_migrate("witbe", "reports"))

    def test_aware_times(self):
        run = source.Run(LOGIN, "", "P", started=datetime(2026, 1, 1, tzinfo=timezone.get_current_timezone()))
        self.assertIsNone(run.seconds)

    def test_steps_run_by_a_step_sit_inside_it(self):
        t0 = datetime(2026, 12, 4, 2, 30, tzinfo=timezone.get_current_timezone())

        def row(idx, name, data=None, second=None):
            data = {"platform_variant": data[0], "success": True, **data[1]} if data else {}
            return results.Step(idx=idx, time=t0 + timedelta(seconds=second if second is not None else idx * 10),
                                level="INFO", type="step", name=name, status="Passed", comment="", image="",
                                thumb="", variant=data.get("platform_variant", ""),
                                inner=tuple(data.get("steps", {})), data=data)

        av = {"source": "usb", "audio_available": True, "video_available": True}
        rows = [row(1, "Play"), row(2, "Check A/V", ("MobileCheckAV", av)),
                row(3, "Search content", ("MobileSearchContent", {"asset": "X", "av": {"success": True, **av}}),
                    second=40),
                row(4, "PIN and A/V check", second=40),  # the test's own check, right after
                row(5, "Recover 1/8"), row(6, "Close app", ("CloseApp", {})),
                row(7, "Default cleanup", ("DefaultCleanup", {"steps": {"CloseApp": {}}}))]
        with mock.patch.object(results, "_rows", return_value=rows):
            found = results.phases(results.Row(1, "", "", "", "Passed", t0, t0))
        self.assertEqual([(p.name, [b.title for b in p.blocks]) for p in found],
                         [("Test", ["Search content", "PIN and A/V check"]), ("Cleanup", ["Default cleanup"])])
        search = found[0].blocks[0]
        self.assertEqual(([c.title for c in search.children], [r.name for r in search.children[0].rows]),
                         (["Check A/V"], ["Play", "Check A/V"]))
        self.assertEqual([r.name for r in found[1].blocks[0].children[0].rows], ["Recover 1/8", "Close app"])

    def test_a_step_is_split_into_its_pieces(self):
        t0 = datetime(2026, 12, 12, 5, 30, tzinfo=timezone.get_current_timezone())

        def row(idx, name, status="Passed", type_="step", level="INFO", comment="", **data):
            if data:
                data = {"platform_variant": name, **data}
            return results.Step(idx=idx, time=t0 + timedelta(seconds=idx), level=level, type=type_, name=name,
                                status=status, comment=comment, image="", thumb="",
                                variant=data.get("platform_variant", ""), data=data)

        rows = [row(1, "SetupMobileDevice", block="1"),
                row(2, "Guide: channel 1", type_="screenshot"),
                row(3, "Channel 1", comment="One HD | now: News | audio=True video=False (source: usb)"),
                row(4, "ocr", "Failed", "ocr", "DEBUG"), row(5, "Retry: video check", "Failed"),
                row(6, "Channel 2", "Failed"), row(7, "Channel 2", "Failed", "screenshot"),
                row(8, "ocr", "Failed", "ocr", "DEBUG"),
                row(9, "CheckChannels", "Failed", block="2", total=2),
                row(10, "Screen at failure: Test body", "Failed", "screenshot"),
                row(11, "CloseApp", block="11.11"), row(12, "DefaultCleanup", block="11")]
        with mock.patch.object(results, "_rows", return_value=rows):
            found = results.phases(results.Row(1, "", "", "", "Failed", t0, t0))
        # the screen at the failure belongs to the test; the block id says cleanup closed the app
        self.assertEqual([(p.name, [b.title for b in p.blocks]) for p in found], [
            ("Setup", ["SetupMobileDevice"]), ("Test", ["CheckChannels", "Screen at failure: Test body"]),
            ("Cleanup", ["DefaultCleanup"])])
        self.assertEqual([c.title for c in found[2].blocks[0].children], ["CloseApp"])
        sweep = found[1].blocks[0]
        self.assertEqual([(p.head and p.head.name, [r.idx for r in p.lines], p.failed) for p in sweep.pieces],
                         [("Channel 1", [2], False), ("Channel 2", [4, 5, 7], True), (None, [8], False)])
        self.assertEqual(sweep.failed_lines, 3)  # the text checks that found nothing are no failures
        self.assertEqual((rows[2].said, rows[2].facts),
                         ("One HD · now: News", [("audio", True), ("video", False)]))
        self.assertEqual(rows[8].facts, [("total", "2")])
