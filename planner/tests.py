"""Every Planner write, against throwaway SQLite copies of the Witbe tables."""

from datetime import date, datetime, timedelta

from django.contrib.auth.models import Group as AuthGroup
from django.contrib.auth.models import User
from django.db import connections

from planner import store
from planner.models import Change
from planner.views import _not_passed
from reports.tests import LAUNCH, Base
from witbesource import models as src

LOGIN = "Scripts/mobile/smoke/skygo/mobile_login.py"
SHED = "Scripts/mobile/watershed/skygo/watershed_live.py"


class Store(Base):
    databases = {"default", "witbe"}

    def rows(self, table, where="1=1"):
        with connections["witbe"].cursor() as c:
            c.execute(f"SELECT * FROM {table} WHERE {where} ORDER BY id")
            names = [d[0] for d in c.description]
            return [dict(zip(names, r, strict=True)) for r in c.fetchall()]

    def test_write_connection_reaches_the_same_tables(self):
        pk = store.create_suite("qa", "Smoke", "pixel", "Sky Go", "Daily", 6)
        suite = src.SuiteInfo.objects.get(id=pk)
        self.assertEqual((suite.test_group, suite.provider, suite.priority), ("daily", "Sky Go", 6))
        self.assertEqual(Change.objects.get().table, "witbe_suites_info")

    def test_suite_rules(self):
        pk = store.create_suite("qa", "Smoke", "pixel")
        with self.assertRaises(store.Refused):
            store.create_suite("qa", "Smoke", "pixel")
        with self.assertRaises(store.Refused):
            store.add_suite_script("qa", pk, "../etc/passwd.py")
        with self.assertRaises(store.Refused):
            store.add_suite_script("qa", pk, LOGIN, "no such dataset")
        with self.assertRaises(store.Refused):
            store.create_suite("qa", "x", "pixel", priority=11)
        store.add_suite_script("qa", pk, LOGIN)
        with self.assertRaises(store.Refused):
            store.add_suite_script("qa", pk, LOGIN)

    def test_suite_with_cycles_cannot_be_deleted(self):
        pk = store.create_suite("qa", "Smoke", "pixel")
        store.add_suite_script("qa", pk, LOGIN)
        store.create_cycle("qa", pk, "Smoke", "26.3.1")
        with self.assertRaises(store.Refused):
            store.delete_suite("qa", pk)

    def dataset(self):
        ds = store.create_dataset("qa", "pins")
        store.add_dataset_row("qa", ds, "Standard", None, None, "06:00-20:00", 12, True, 9)
        store.add_dataset_row("qa", ds, "Never", None, None, "06:00-22:00", 16, False)
        return ds

    def test_cycle_rows_follow_the_suite_and_the_dataset(self):
        self.dataset()
        pk = store.create_suite("qa", "Shed", "pixel", group="watershed")
        store.add_suite_script("qa", pk, LOGIN)
        store.add_suite_script("qa", pk, SHED, "pins")
        with self.assertRaises(store.Refused):  # dataset rows need a deadline
            store.create_cycle("qa", pk, "Shed", "26.3.1")
        cycle, count = store.create_cycle("qa", pk, "Shed", "26.3.1", deadline=datetime.now() + timedelta(days=9))
        rows = self.rows("witbe_cycles_details", f"cycle_info_id = {cycle}")
        self.assertEqual(count, 3)
        self.assertEqual([(r["script_name"], r["pin_state"], r["test_pin_expected"], r["priority"]) for r in rows],
                         [(LOGIN, None, None, None), (SHED, "Standard", 1, 9), (SHED, "Never", 0, None)])
        self.assertEqual(self.rows("witbe_cycles_info", f"id = {cycle}")[0]["cycle_status"], "New")

    def test_chosen_scripts_run_several_times_in_rounds(self):
        pk = store.create_suite("qa", "NFR", "pixel", group="nfr")
        for script in (LOGIN, SHED, LAUNCH):
            store.add_suite_script("qa", pk, script)
        first, _second, third = [r["id"] for r in self.rows("witbe_suites_details")]
        cycle, count = store.create_cycle("qa", pk, "NFR", "26.3.1", scripts={first, third}, runs=2)
        self.assertEqual(count, 4)
        self.assertEqual([r["script_name"] for r in self.rows("witbe_cycles_details", f"cycle_info_id = {cycle}")],
                         [LOGIN, LAUNCH, LOGIN, LAUNCH])
        for wrong in ({"scripts": set()}, {"runs": 0}, {"runs": 51}):
            with self.subTest(wrong=wrong), self.assertRaises(store.Refused):
                store.create_cycle("qa", pk, "NFR", "26.3.1", **wrong)

    def test_dataset_scripts_run_once_per_dataset_row(self):
        self.dataset()
        pk = store.create_suite("qa", "Shed", "pixel")
        store.add_suite_script("qa", pk, SHED, "pins")
        with self.assertRaises(store.Refused):
            store.create_cycle("qa", pk, "Shed", "1", deadline=datetime.now() + timedelta(days=1), runs=2)

    def test_rerun_cycle_copies_the_rows_into_a_cycle_without_a_plan(self):
        self.dataset()
        pk = store.create_suite("qa", "Shed", "pixel", group="watershed")
        store.add_suite_script("qa", pk, LOGIN)
        store.add_suite_script("qa", pk, SHED, "pins")
        later = datetime.now() + timedelta(days=1)
        old, _ = store.create_cycle("qa", pk, "Shed", "26.3.1", deadline=later)
        with connections["witbe"].cursor() as c:
            c.execute("UPDATE witbe_cycles_info SET plan_id = 4, cycle_status = 'Closed' WHERE id = %s", [old])
        before = self.rows("witbe_cycles_details", f"cycle_info_id = {old}")
        ids = {before[1]["id"], before[2]["id"]}
        with self.assertRaises(store.Refused):  # dataset rows need a deadline
            store.rerun_cycle("qa", old, ids, "Again", "26.3.1")
        with self.assertRaises(store.Refused):
            store.rerun_cycle("qa", old, set(), "Again", "26.3.1", deadline=later)
        new, count = store.rerun_cycle("qa", old, ids, "Again", "26.3.2", deadline=later)
        rows = self.rows("witbe_cycles_details", f"cycle_info_id = {new}")
        self.assertEqual(count, 2)
        self.assertEqual([(r["script_name"], r["pin_state"], r["priority"], r["jenkins_url"]) for r in rows],
                         [(SHED, "Standard", 9, None), (SHED, "Never", None, None)])
        info = self.rows("witbe_cycles_info", f"id = {new}")[0]
        self.assertEqual((info["plan_id"], info["cycle_status"], info["suite_info_id"]), (None, "New", pk))
        self.assertEqual(self.rows("witbe_cycles_details", f"cycle_info_id = {old}"), before)  # untouched
        self.assertEqual(self.rows("witbe_cycles_info", f"id = {old}")[0]["cycle_status"], "Closed")

    def test_later_start_waits_paused(self):
        pk = store.create_suite("qa", "Smoke", "pixel")
        store.add_suite_script("qa", pk, LOGIN)
        cycle, _ = store.create_cycle("qa", pk, "Smoke", "26.3.1", start=datetime.now() + timedelta(hours=3))
        self.assertEqual(self.rows("witbe_cycles_info", f"id = {cycle}")[0]["cycle_status"], "Paused")

    def test_pause_resume_and_rerun(self):
        pk = store.create_suite("qa", "Smoke", "pixel")
        store.add_suite_script("qa", pk, LOGIN)
        cycle, _ = store.create_cycle("qa", pk, "Smoke", "26.3.1")
        store.set_cycle("qa", cycle, None, 7, paused=True)
        info = self.rows("witbe_cycles_info", f"id = {cycle}")[0]
        self.assertEqual((info["cycle_status"], info["priority"], info["scheduled_start"]), ("Paused", 7, None))
        store.set_cycle("qa", cycle, None, None, paused=False)
        self.assertEqual(self.rows("witbe_cycles_info", f"id = {cycle}")[0]["cycle_status"], "New")

        row = self.rows("witbe_cycles_details", f"cycle_info_id = {cycle}")[0]["id"]
        with connections["witbe"].cursor() as c:
            c.execute("UPDATE witbe_cycles_details SET jenkins_url = 'x', result_status = 'Incomplete' WHERE id = %s",
                      [row])
            c.execute("UPDATE witbe_cycles_info SET cycle_status = 'Completed' WHERE id = %s", [cycle])
        store.rerun_row("qa", row)
        rows = self.rows("witbe_cycles_details", f"cycle_info_id = {cycle}")
        self.assertEqual([r["jenkins_url"] for r in rows], ["x", None])  # the attempt stays, a copy waits
        self.assertEqual(self.rows("witbe_cycles_info", f"id = {cycle}")[0]["cycle_status"], "Running")
        with self.assertRaises(store.Refused):  # it ran, so it is history
            store.delete_cycle("qa", cycle)

    def test_rerun_after_the_deadline_is_refused(self):
        pk = store.create_suite("qa", "Smoke", "pixel")
        store.add_suite_script("qa", pk, LOGIN)
        cycle, _ = store.create_cycle("qa", pk, "Smoke", "26.3.1", deadline=datetime.now() + timedelta(hours=1))
        with connections["witbe"].cursor() as c:
            c.execute("UPDATE witbe_cycles_info SET deadline = %s WHERE id = %s",
                      [datetime.now() - timedelta(hours=1), cycle])
        row = self.rows("witbe_cycles_details", f"cycle_info_id = {cycle}")[0]["id"]
        with self.assertRaises(store.Refused):
            store.rerun_row("qa", row)

    def test_plans(self):
        daily = store.create_suite("qa", "Daily", "pixel", group="daily")
        store.add_suite_script("qa", daily, LOGIN)
        stress = store.create_suite("qa", "Stress", "pixel", group="stress")
        weekly = store.save_plan("qa", None, "Weekly stress", stress, "18:00-06:00", date.today(), repeat_days=7)
        self.assertEqual(src.CyclePlan.objects.get(id=weekly).repeat_days, 7)  # any suite, its group stays
        with self.assertRaises(store.Refused):
            store.save_plan("qa", None, "x", stress, "06:00-10:00", date.today(), repeat_days=0)
        store.delete_plan("qa", weekly)
        with self.assertRaises(store.Refused):
            store.save_plan("qa", None, "x", daily, "6-10", date.today())
        pk = store.save_plan("qa", None, "Daily Sky Go", daily, "6:00-10:00", date.today())
        plan = src.CyclePlan.objects.get(id=pk)
        self.assertEqual((plan.test_window, plan.active), ("06:00-10:00", 1))
        store.save_plan("qa", pk, "Daily Sky Go", daily, "22:00-04:00", date.today(), active=False)
        self.assertEqual(src.CyclePlan.objects.get(id=pk).active, 0)
        store.delete_plan("qa", pk)
        self.assertFalse(src.CyclePlan.objects.exists())

    def test_dataset_copy_and_delete(self):
        ds = self.dataset()
        copy = store.create_dataset("qa", "pins 2", copy_from=ds)
        self.assertEqual(src.DatasetDetail.objects.filter(dataset_info_id=copy).count(), 2)
        pk = store.create_suite("qa", "Shed", "pixel")
        store.add_suite_script("qa", pk, SHED, "pins")
        with self.assertRaises(store.Refused):
            store.delete_dataset("qa", ds)
        store.delete_dataset("qa", copy)
        self.assertFalse(src.DatasetInfo.objects.filter(id=copy).exists())


class Pages(Base):
    databases = {"default", "witbe"}

    def setUp(self):
        super().setUp()
        self.suite = store.create_suite("setup", "Daily", "pixel", group="daily")
        store.add_suite_script("setup", self.suite, LOGIN)
        self.script = src.SuiteDetail.objects.get().id
        self.cycle, _ = store.create_cycle("setup", self.suite, "Daily", "26.3.1")
        self.ds = store.create_dataset("setup", "pins")
        self.plan = store.save_plan("setup", None, "Daily", self.suite, "06:00-10:00", date.today())

    def sign_in(self, role):
        user = User.objects.create_user(f"{role}@example.com", password="portal-test-pass",
                                        is_superuser=role == "admin")
        user.groups.add(AuthGroup.objects.get(name=role))
        self.client.force_login(user)

    def test_pages_render_for_admins(self):
        self.sign_in("admin")
        for url in ["/planner/suites/", f"/planner/suites/?id={self.suite}", "/planner/cycles/",
                    f"/planner/cycles/?id={self.cycle}", f"/planner/cycles/?suite={self.suite}", "/planner/plans/",
                    f"/planner/plans/?id={self.plan}", "/planner/plans/?new=1", "/planner/datasets/",
                    f"/planner/datasets/?id={self.ds}", "/planner/log/", "/planner/suites/?new=1",
                    f"/planner/suites/?id={self.suite}&edit=1", "/planner/cycles/?new=1",
                    f"/planner/cycles/?id={self.cycle}&edit=1", f"/planner/plans/?id={self.plan}&edit=1",
                    f"/planner/datasets/?new=1&copy={self.ds}"]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_only_admins_can_open_it(self):
        self.assertRedirects(self.client.get("/planner/suites/"), "/login/?next=/planner/suites/")
        for role in ("viewer", "qa"):
            with self.subTest(role=role):
                self.sign_in(role)
                self.assertEqual(self.client.get("/planner/suites/").status_code, 403)
                self.assertEqual(self.client.post("/planner/suites/", {"do": "create", "name": "x", "model": "y"})
                                 .status_code, 403)

    def test_form_creates_and_refusals_are_shown(self):
        self.sign_in("admin")
        response = self.client.post("/planner/suites/", {"do": "create", "name": "Stress", "model": "pixel",
                                                         "group": "stress"}, follow=True)
        self.assertContains(response, "Suite created")
        response = self.client.post("/planner/suites/", {"do": "create", "name": "Stress", "model": "pixel"},
                                    follow=True)
        self.assertContains(response, "exists")
        response = self.client.post("/planner/cycles/", {"do": "create", "suite": self.suite, "name": "x",
                                                         "version": "1", "priority": "abc",
                                                         "script": self.script}, follow=True)
        self.assertContains(response, "not valid")
        self.assertEqual(Change.objects.filter(user="admin@example.com").count(), 1)

    def test_start_shows_search_not_a_list(self):
        self.sign_in("admin")
        response = self.client.get("/planner/suites/")
        self.assertContains(response, 'id="pl-q"')
        self.assertNotContains(response, 'name="name"')  # no form until New or Edit
        self.assertIn(self.suite, [i["id"] for i in response.context["find"]["items"]])
        self.client.get(f"/planner/suites/?id={self.suite}")
        self.assertEqual(self.client.get("/planner/suites/").context["find"]["recent"], [(self.suite, "Daily")])
        self.assertContains(self.client.get("/planner/suites/?new=1"), 'name="name"')

    def test_cycle_status_chips_count(self):
        self.sign_in("admin")
        chips = {c["label"]: c["count"] for c in self.client.get("/planner/cycles/").context["find"]["filters"]}
        self.assertEqual(chips, {"Running": 0, "Waiting": 1, "Done": 0})

    def test_start_now_ignores_a_typed_time(self):
        self.sign_in("admin")
        self.client.post("/planner/cycles/", {"do": "create", "suite": self.suite, "name": "Now", "version": "1",
                                              "when": "now", "start": "2099-01-01T10:00", "script": self.script})
        status = Store.rows(self, "witbe_cycles_info", "cycle_name = 'Now'")[0]["cycle_status"]
        self.assertEqual(status, "New")

    def ran(self, status, **kw):
        return self.add(src.CycleDetail, cycle_info_id=self.cycle, script_name=kw.pop("script", LOGIN),
                        jenkins_url="x" if status else None, jenkins_status="SUCCESS" if status else None,
                        result_status=status, **kw).id

    def not_passed(self):
        cycle = src.CycleInfo.objects.get(id=self.cycle)
        rows = list(src.CycleDetail.objects.filter(cycle_info_id=self.cycle).order_by("id"))
        return [(row.id, state) for row, state in _not_passed(cycle, rows)]

    def close(self, status="Closed", **kw):
        src.CycleInfo.objects.using("witbe").filter(id=self.cycle).update(cycle_status=status, **kw)

    def test_not_passed_counts_each_run_of_a_script(self):
        waiting = src.CycleDetail.objects.get(cycle_info_id=self.cycle).id
        self.ran("Passed")
        failed, incomplete = self.ran("Failed"), self.ran("Incomplete")
        self.ran("Passed")
        self.assertEqual(self.not_passed(), [(failed, "F"), (incomplete, "I")])  # the waiting row still runs
        store.rerun_row("qa", failed)
        self.assertEqual(self.not_passed(), [(incomplete, "I")])  # its copy waits
        self.close()
        copy = src.CycleDetail.objects.latest("id").id
        self.assertEqual(self.not_passed(), [(waiting, "W"), (incomplete, "I"), (copy, "W")])

    def test_not_passed_takes_a_dataset_row_once(self):
        self.close("Completed")
        src.CycleDetail.objects.using("witbe").all().delete()

        def case(age, *states):
            return [self.ran(s, script=SHED, pin_state="Standard", test_content_age=age,
                             test_time_window="06:00-20:00") for s in states]
        case(12, "Incomplete", "Passed")
        failed = case(16, "Incomplete", "Failed")[1]
        incomplete = case(18, "Incomplete", None)[0]  # its last copy never ran
        self.assertEqual(self.not_passed(), [(failed, "F"), (incomplete, "I")])

    def test_rerun_not_passed_from_the_page(self):
        self.sign_in("admin")
        failed = self.ran("Failed")
        self.close(plan_id=self.plan)
        page = self.client.get(f"/planner/cycles/?id={self.cycle}")
        self.assertContains(page, "Run 2 not-passed again")
        self.assertContains(page, "plan's window, 06:00-10:00")
        form = self.client.get(f"/planner/cycles/?again={self.cycle}")
        self.assertContains(form, "never ran")
        self.assertContains(form, 'value="Daily rerun"')
        response = self.client.post(f"/planner/cycles/?again={self.cycle}", {
            "do": "again", "id": self.cycle, "row": [failed], "name": "Daily rerun", "version": "26.3.1",
            "when": "now"}, follow=True)
        self.assertContains(response, "Cycle created with 1 test to run again")
        self.assertNotEqual(response.context["chosen"].id, self.cycle)
        self.assertEqual(response.context["chosen"].plan_id, None)

    def test_new_cycle_form_sends_scripts_and_runs(self):
        self.sign_in("admin")
        self.assertContains(self.client.get(f"/planner/cycles/?suite={self.suite}"), 'name="runs"')
        post = {"do": "create", "suite": self.suite, "name": "Five", "version": "1", "when": "now", "runs": "5"}
        self.assertContains(self.client.post("/planner/cycles/", post, follow=True), "Choose at least one script")
        response = self.client.post("/planner/cycles/", post | {"script": [self.script]}, follow=True)
        self.assertContains(response, "Cycle created with 5 rows")

    def test_cycle_shows_the_priority_the_queue_uses(self):
        self.sign_in("admin")
        store.update_suite("setup", self.suite, "Daily", "pixel", group="daily", priority=10)
        self.assertContains(self.client.get(f"/planner/cycles/?id={self.cycle}"), "priority 10")
        store.set_cycle("setup", self.cycle, None, 3)
        self.assertContains(self.client.get(f"/planner/cycles/?id={self.cycle}"), "priority 3")
