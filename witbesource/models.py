"""Read-only models over the existing Witbe MySQL database.

Every model here is `managed = False`: Django never creates, alters or drops
these tables, and the router (witbesource/router.py) blocks all writes and
migrations against this connection.

Mapped from the schema dump in docs/design/witbe-db-analysis.md. Three
deliberate decisions:

1. Account and device secrets are NOT mapped: witbe_apps password, pin,
   email_address, customer_number; witbe_devices and witbe_devices_results
   pc_pin, smartcard. A field that is not on the model can never be in a SELECT
   the portal issues. The DB grant must exclude them too -- see .env.example.

2. No ForeignKeys. The source declares no foreign keys at all, so orphan rows
   exist; FK fields would raise on access. The `*_id` columns are plain
   integers and joins happen explicitly in Python.

3. No cross-table joins in SQL. The source mixes latin1_swedish_ci and
   utf8mb4_general_ci, sometimes on columns meant to join (witbe_devices
   vs witbe_apps on witbe_name). Joining across that boundary cannot use an
   index and can raise "Illegal mix of collations".
"""

from django.db import models


class WitbeBase(models.Model):
    class Meta:
        abstract = True
        managed = False


class Result(WitbeBase):
    """One script execution. This is the portal's TestResult grain."""

    id = models.AutoField(primary_key=True)
    device_name = models.CharField(max_length=255)
    model_name = models.CharField(max_length=255)
    script = models.CharField(max_length=512)
    start_time = models.DateTimeField()
    end_time = models.DateTimeField(null=True)
    status = models.CharField(max_length=32)
    jenkins_url = models.CharField(max_length=255, null=True)
    log_path = models.CharField(max_length=512)
    run_uuid = models.CharField(max_length=255, null=True)
    device_uuid = models.CharField(max_length=36)
    region_source = models.CharField(max_length=255)
    environment = models.TextField(null=True)
    device_info = models.TextField(null=True)
    blockiness = models.CharField(max_length=2048, null=True)
    jerkiness = models.CharField(max_length=2048, null=True)
    bluriness = models.CharField(max_length=2048, null=True)
    mos_status = models.CharField(max_length=32, null=True)
    mos_comment = models.CharField(max_length=4096, null=True)

    class Meta(WitbeBase.Meta):
        db_table = "witbe_results"

    def __str__(self):
        return f"#{self.id} {self.script}"


class Triage(WitbeBase):
    """Why a run failed, per failure: written by the triage project (witbe_triage). state: agreed or
    proven (category says who), not_proven, also_failed (a further failure of a run that has its own row).
    user_* and checked_* are a person's check, saved by planner.store.check_triage; it wins over the model's answer.
    Not mapped: rules_text and case_text, what the model got (about 26,000 characters a row)."""

    id = models.AutoField(primary_key=True)
    result_id = models.IntegerField()
    step_idx = models.IntegerField(default=-1)  # witbe_steps.step_idx, -1 = only an exception
    failed_step = models.CharField(max_length=255, default="")
    group_id = models.CharField(max_length=16, default="")  # the same id = the same kind of failure
    image_path = models.CharField(max_length=1024, null=True)
    state = models.CharField(max_length=16)
    category = models.CharField(max_length=16, null=True)
    subtype = models.CharField(max_length=32, null=True)
    cause = models.TextField(null=True)
    candidates = models.TextField(null=True)  # JSON, only for not_proven: [{label, for, against}]
    missing = models.TextField(null=True)  # only for not_proven: the check that would decide
    next_action = models.CharField(max_length=16, null=True)
    votes = models.CharField(max_length=512, null=True)  # JSON: {"script/timing": 5}
    same_as = models.IntegerField(null=True)  # an earlier result_id with the same failure
    version = models.CharField(max_length=128, default="")  # prompt and model
    created_at = models.DateTimeField()
    user_category = models.CharField(max_length=16, null=True)
    user_subtype = models.CharField(max_length=32, null=True)
    user_comment = models.TextField(null=True)
    checked_by = models.CharField(max_length=64, null=True)
    checked_at = models.DateTimeField(null=True)

    class Meta(WitbeBase.Meta):
        db_table = "witbe_triage"


class Step(WitbeBase):
    """Steps within one result. The only sub-script granularity available."""

    id = models.AutoField(primary_key=True)
    result_id = models.IntegerField()
    step_idx = models.IntegerField()
    step_level = models.CharField(max_length=16)
    step_type = models.CharField(max_length=64)
    step_name = models.CharField(max_length=255)
    step_status = models.CharField(max_length=32)
    image_path = models.CharField(max_length=1024, null=True)
    step_time = models.DateTimeField()
    thumb_path = models.CharField(max_length=1024, null=True)
    step_comment = models.TextField(null=True)

    class Meta(WitbeBase.Meta):
        db_table = "witbe_steps"
        ordering = ["step_idx"]


class Device(WitbeBase):
    """Physical device inventory."""

    id = models.AutoField(primary_key=True)
    uuid = models.CharField(max_length=256, unique=True)
    witbe_name = models.CharField(max_length=128, unique=True)
    witbe_model = models.CharField(max_length=128, null=True)
    device_type = models.CharField(max_length=45, null=True)
    mac_address = models.CharField(max_length=128, unique=True)
    ip_address = models.CharField(max_length=128, null=True)
    provider = models.CharField(max_length=32, null=True)
    serial_number = models.CharField(max_length=128, null=True)
    software_version = models.CharField(max_length=1024, null=True)
    details = models.CharField(max_length=8192, null=True)
    fixed_ip = models.SmallIntegerField(null=True)

    class Meta(WitbeBase.Meta):
        db_table = "witbe_devices"

    def __str__(self):
        return self.witbe_name


class DeviceResult(WitbeBase):
    """Snapshot of the device row at execution time, one per result.

    The source captures this deliberately -- device state is a fact about the
    run, not about the device today. Use it rather than joining to Device when
    reporting on a past run.
    """

    id = models.AutoField(primary_key=True)
    result_id = models.IntegerField(unique=True)
    uuid = models.CharField(max_length=256)
    witbe_name = models.CharField(max_length=128)
    witbe_model = models.CharField(max_length=128)
    device_type = models.CharField(max_length=45)
    mac_address = models.CharField(max_length=128)
    ip_address = models.CharField(max_length=128, null=True)
    provider = models.CharField(max_length=32, null=True)
    serial_number = models.CharField(max_length=128, null=True)
    software_version = models.CharField(max_length=1024, null=True)
    details = models.CharField(max_length=8192, null=True)
    fixed_ip = models.SmallIntegerField(null=True)

    class Meta(WitbeBase.Meta):
        db_table = "witbe_devices_results"


class CycleInfo(WitbeBase):
    """A cycle: a suite executed against one software version.

    Schedule-driven runs have no cycle; their build is the software_version in
    the device snapshot (witbe_devices_results).
    """

    id = models.AutoField(primary_key=True)
    cycle_name = models.CharField(max_length=128, null=True)
    suite_info_id = models.IntegerField()
    software_version = models.CharField(max_length=128, null=True)
    cycle_status = models.CharField(max_length=64, default="New")
    read_date = models.DateTimeField(null=True)
    scheduled_start = models.DateTimeField(null=True)
    deadline = models.DateTimeField(null=True)
    priority = models.SmallIntegerField(null=True)
    plan_id = models.IntegerField(null=True)

    class Meta(WitbeBase.Meta):
        db_table = "witbe_cycles_info"

    def __str__(self):
        return self.cycle_name or f"cycle {self.id}"


class CycleDetail(WitbeBase):
    """One script within a cycle, linked to its result.

    Carries the dataset parameter values inline but NOT the dataset name --
    see catalog.resolve.resolve_dataset_name for how the name is recovered.
    """

    id = models.AutoField(primary_key=True)
    cycle_info_id = models.IntegerField()
    script_name = models.CharField(max_length=1024)
    jenkins_url = models.CharField(max_length=255, null=True)
    jenkins_status = models.CharField(max_length=255, null=True)
    result_id = models.IntegerField(null=True)
    result_status = models.CharField(max_length=255, null=True)
    start_time = models.DateTimeField(null=True)
    end_time = models.DateTimeField(null=True)
    pin_age = models.IntegerField(null=True)
    pin_state = models.CharField(max_length=64, null=True)
    pin_viewing_window_always = models.IntegerField(null=True)
    test_time_window = models.CharField(max_length=1024, null=True)
    test_content_age = models.IntegerField(null=True)
    test_pin_expected = models.IntegerField(null=True)
    read_date = models.DateTimeField(null=True)
    priority = models.SmallIntegerField(null=True)

    class Meta(WitbeBase.Meta):
        db_table = "witbe_cycles_details"

    @property
    def dataset_params(self):
        """The six-field tuple that identifies which dataset was used."""
        return (
            self.pin_age,
            self.pin_state,
            self.pin_viewing_window_always,
            self.test_time_window,
            self.test_content_age,
            self.test_pin_expected,
        )


class SuiteInfo(WitbeBase):
    """Columns known from the execution code (witbe_queue.py); the dump had none."""

    id = models.AutoField(primary_key=True)
    suite_name = models.CharField(max_length=128, null=True)
    witbe_model = models.CharField(max_length=128, null=True)
    test_group = models.CharField(max_length=32, null=True)
    provider = models.CharField(max_length=32, null=True)
    priority = models.SmallIntegerField(null=True)

    class Meta(WitbeBase.Meta):
        db_table = "witbe_suites_info"


class SuiteDetail(WitbeBase):
    """The (script, dataset) pairs a suite declares.

    This is the only place the two are paired, which makes it the source of
    expected-test lists -- and therefore of NOT_RUN detection.
    """

    id = models.AutoField(primary_key=True)
    witbe_suites_info_id = models.IntegerField()
    script_name = models.CharField(max_length=1024)
    dataset_name = models.CharField(max_length=128, null=True)
    read_date = models.DateTimeField(null=True)

    class Meta(WitbeBase.Meta):
        db_table = "witbe_suites_details"


class DatasetInfo(WitbeBase):
    id = models.AutoField(primary_key=True)
    dataset_name = models.CharField(max_length=1024, unique=True)
    read_date = models.DateTimeField(null=True)

    class Meta(WitbeBase.Meta):
        db_table = "witbe_dataset_info"

    def __str__(self):
        return self.dataset_name


class DatasetDetail(WitbeBase):
    """Parameter values per dataset. Matched against CycleDetail.dataset_params
    to recover which dataset a cycle row actually used."""

    id = models.AutoField(primary_key=True)
    dataset_info_id = models.IntegerField()
    pin_age = models.IntegerField(null=True)
    pin_state = models.CharField(max_length=64)
    pin_viewing_window_always = models.IntegerField(null=True)
    test_time_window = models.CharField(max_length=1024)
    test_content_age = models.IntegerField()
    test_pin_expected = models.IntegerField()
    read_date = models.DateTimeField(null=True)
    priority = models.SmallIntegerField(null=True)

    class Meta(WitbeBase.Meta):
        db_table = "witbe_dataset_details"

    @property
    def params(self):
        return (
            self.pin_age,
            self.pin_state,
            self.pin_viewing_window_always,
            self.test_time_window,
            self.test_content_age,
            self.test_pin_expected,
        )


class App(WitbeBase):
    """Test-account provisioning per device.

    `territory` is a candidate source for market when witbe_results.region_source
    is unmapped. NOTE: the `password` column is deliberately not mapped.
    """

    id = models.AutoField(primary_key=True)
    provider = models.CharField(max_length=32, null=True)
    witbe_name = models.CharField(max_length=128, null=True)
    app_name = models.CharField(max_length=128, null=True)
    enabled = models.SmallIntegerField()
    details = models.TextField(null=True)
    created_at = models.DateTimeField()
    updated_at = models.DateTimeField()
    territory = models.CharField(max_length=8, null=True)
    b_type = models.CharField(max_length=32, null=True)
    bouquet = models.IntegerField(null=True)
    subbouquet = models.IntegerField(null=True)

    class Meta(WitbeBase.Meta):
        db_table = "witbe_apps"


class Log(WitbeBase):
    """Per-run QoE log. blockiness/jerkiness/bluriness are varchar(2048),
    so series or JSON rather than scalars -- parse before treating as numbers."""

    id = models.AutoField(primary_key=True)
    log_key = models.CharField(max_length=64)
    log_value = models.TextField(null=True)
    model_number = models.CharField(max_length=64, null=True)
    device_name = models.CharField(max_length=64, null=True)
    scenario_name = models.CharField(max_length=64, null=True)
    log_time = models.DateTimeField()
    run_uuid = models.CharField(max_length=64)
    campaign_id = models.CharField(max_length=64, null=True)
    blockiness = models.CharField(max_length=2048, null=True)
    jerkiness = models.CharField(max_length=2048, null=True)
    bluriness = models.CharField(max_length=2048, null=True)
    report_status = models.CharField(max_length=64, null=True)
    comments = models.CharField(max_length=2048, null=True)
    feed = models.CharField(max_length=32, null=True)

    class Meta(WitbeBase.Meta):
        db_table = "witbe_log"


class Schedule(WitbeBase):
    """Cron-driven execution. `devices` is a delimited list in one column, so
    "which schedules target device X" needs a scan."""

    id = models.AutoField(primary_key=True)
    script = models.CharField(max_length=1024)
    devices = models.CharField(max_length=2048)
    cron = models.CharField(max_length=128, null=True)
    start_time = models.DateTimeField()
    end_time = models.DateTimeField()
    active = models.IntegerField()
    once_off = models.IntegerField()
    read_date = models.DateTimeField(null=True)
    priority = models.SmallIntegerField(default=5)

    class Meta(WitbeBase.Meta):
        db_table = "witbe_schedule"


class CyclePlan(WitbeBase):
    """V2: a suite that makes its own cycle in a time window, every repeat_days days (execution's witbe_plans.py)."""

    id = models.AutoField(primary_key=True)
    plan_name = models.CharField(max_length=128)
    suite_info_id = models.IntegerField()
    test_window = models.CharField(max_length=16)
    priority = models.SmallIntegerField(null=True)
    valid_from = models.DateField()
    valid_until = models.DateField(null=True)
    active = models.SmallIntegerField(default=1)
    last_run = models.DateTimeField(null=True)
    read_date = models.DateTimeField(null=True)
    repeat_days = models.SmallIntegerField(default=1)  # 1 daily, 7 weekly (on the weekday of valid_from)

    class Meta(WitbeBase.Meta):
        db_table = "witbe_cycle_plans"


class ScheduleLog(WitbeBase):
    id = models.AutoField(primary_key=True)
    schedule_id = models.IntegerField()
    device = models.CharField(max_length=1024)
    run_time = models.DateTimeField()
    jenkins_url = models.CharField(max_length=2048, unique=True)
    jenkins_status = models.CharField(max_length=1024, null=True)
    test_id = models.IntegerField(null=True)
    test_status = models.CharField(max_length=1024, null=True)
    read_date = models.DateTimeField()

    class Meta(WitbeBase.Meta):
        db_table = "witbe_schedule_log"


class ActionLog(WitbeBase):
    id = models.AutoField(primary_key=True)
    device_name = models.CharField(max_length=255)
    action_name = models.CharField(max_length=64)
    action_info = models.TextField(null=True)
    read_date = models.DateTimeField()

    class Meta(WitbeBase.Meta):
        db_table = "witbe_action_log"


#: Every status-bearing column in the source, for the discovery command.
#: Nine columns, all free-text varchar, all needing a mapping.
STATUS_COLUMNS = [
    ("witbe_results", "status"),
    ("witbe_results", "mos_status"),
    ("witbe_cycles_info", "cycle_status"),
    ("witbe_cycles_details", "result_status"),
    ("witbe_cycles_details", "jenkins_status"),
    ("witbe_schedule_log", "jenkins_status"),
    ("witbe_schedule_log", "test_status"),
    ("witbe_steps", "step_status"),
    ("witbe_log", "report_status"),
]
