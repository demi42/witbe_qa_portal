"""Every write the Planner makes to the Witbe database. Nothing else writes there.

Only these tables are touched: witbe_suites_info, witbe_suites_details,
witbe_cycles_info, witbe_cycles_details, witbe_cycle_plans,
witbe_dataset_info, witbe_dataset_details. Each change runs in one transaction
and is written to planner.Change in the portal's own database.

The rules follow the execution project (witbe_queue.py, witbe_plans.py,
witbe_cycles.py): a cycle row runs while jenkins_url is NULL; a suite row with
a dataset becomes one cycle row per dataset row; a scheduled cycle is
'Paused' with scheduled_start, and the queue sets it to 'New'.
"""

from __future__ import annotations

import re
from datetime import date, datetime

from django.conf import settings
from django.db import connections, transaction

from planner.models import Change


def _db():
    """witbe_write; the tests point it at the throwaway witbe tables (settings.PLANNER_DB)."""
    return getattr(settings, "PLANNER_DB", "witbe_write")

WINDOW = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")
DATASET_COLUMNS = ("pin_age", "pin_state", "pin_viewing_window_always", "test_time_window", "test_content_age",
                   "test_pin_expected", "priority")


class Refused(Exception):
    """A change that would break running work or lose history. The message says why."""


def _cursor():
    return connections[_db()].cursor()


def _one(sql, params=()):
    with _cursor() as c:
        c.execute(sql, params)
        return c.fetchone()


def _all(sql, params=()):
    with _cursor() as c:
        c.execute(sql, params)
        return c.fetchall()


def _run(sql, params=()):
    with _cursor() as c:
        c.execute(sql, params)
        return c.lastrowid


def _log(user, action, table, row_id, details=""):
    Change.objects.create(user=str(user)[:150], action=action, table=table, row_id=row_id, details=details[:2000])


def _priority(value):
    if value in (None, ""):
        return None
    value = int(value)
    if not 1 <= value <= 10:
        raise Refused("Priority is 1 to 10.")
    return value


def _text(value, name, size, required=True):
    value = (value or "").strip()
    if required and not value:
        raise Refused(f"{name} is needed.")
    if len(value) > size:
        raise Refused(f"{name} is longer than {size} characters.")
    return value


def check_window(text):
    """HH:MM-HH:MM, as witbe_plans.getWindow reads it."""
    m = WINDOW.match(text or "")
    if not m or any(int(h) > 23 for h in m.group(1, 3)) or any(int(x) > 59 for x in m.group(2, 4)):
        raise Refused("Time window is HH:MM-HH:MM, e.g. 06:00-10:00 or 22:00-04:00.")
    return f"{int(m[1]):02d}:{m[2]}-{int(m[3]):02d}:{m[4]}"


def check_script(path):
    path = _text(path, "Script", 1024).replace("\\", "/")
    if not path.startswith("Scripts/") or not path.endswith(".py") or ".." in path:
        raise Refused("A script is a path inside python-scripts, like Scripts/mobile/smoke/skygo/mobile_login.py.")
    return path


# --------------------------------------------------------------- suites


def create_suite(user, name, model, provider="", group="", priority=None):
    name, model = _text(name, "Name", 128), _text(model, "Model", 128)
    with transaction.atomic(using=_db()):
        if _one("SELECT id FROM witbe_suites_info WHERE suite_name = %s AND witbe_model = %s", (name, model)):
            raise Refused("A suite with this name and model exists.")
        pk = _run("INSERT INTO witbe_suites_info (suite_name, witbe_model, provider, test_group, priority) "
                  "VALUES (%s, %s, %s, %s, %s)",
                  (name, model, _text(provider, "Provider", 32, False) or None,
                   _text(group, "Group", 32, False).lower() or None, _priority(priority)))
        _log(user, "create", "witbe_suites_info", pk, f"{name} / {model}")
    return pk


def update_suite(user, pk, name, model, provider="", group="", priority=None):
    name, model = _text(name, "Name", 128), _text(model, "Model", 128)
    with transaction.atomic(using=_db()):
        if _one("SELECT id FROM witbe_suites_info WHERE suite_name = %s AND witbe_model = %s AND id <> %s",
                (name, model, pk)):
            raise Refused("A suite with this name and model exists.")
        _run("UPDATE witbe_suites_info SET suite_name = %s, witbe_model = %s, provider = %s, test_group = %s, "
             "priority = %s WHERE id = %s",
             (name, model, _text(provider, "Provider", 32, False) or None,
              _text(group, "Group", 32, False).lower() or None, _priority(priority), pk))
        _log(user, "update", "witbe_suites_info", pk, f"{name} / {model}, group {group or '-'}")


def delete_suite(user, pk):
    with transaction.atomic(using=_db()):
        if _one("SELECT COUNT(*) FROM witbe_cycles_info WHERE suite_info_id = %s", (pk,))[0]:
            # The foreign key would delete its cycles too, and their history with them.
            raise Refused("This suite has cycles. Its cycles are the history, so it can't be deleted.")
        if _one("SELECT COUNT(*) FROM witbe_cycle_plans WHERE suite_info_id = %s", (pk,))[0]:
            raise Refused("A plan uses this suite. Delete or move the plan first.")
        _run("DELETE FROM witbe_suites_details WHERE witbe_suites_info_id = %s", (pk,))
        _run("DELETE FROM witbe_suites_info WHERE id = %s", (pk,))
        _log(user, "delete", "witbe_suites_info", pk)


def add_suite_script(user, suite_id, script, dataset=""):
    script, dataset = check_script(script), _text(dataset, "Dataset", 128, False)
    with transaction.atomic(using=_db()):
        if dataset and not _one("SELECT id FROM witbe_dataset_info WHERE dataset_name = %s", (dataset,)):
            raise Refused("Unknown dataset.")
        if _one("SELECT id FROM witbe_suites_details WHERE witbe_suites_info_id = %s AND script_name = %s",
                (suite_id, script)):
            raise Refused("This script is already in the suite.")
        pk = _run("INSERT INTO witbe_suites_details (witbe_suites_info_id, script_name, dataset_name) "
                  "VALUES (%s, %s, %s)", (suite_id, script, dataset or None))
        _log(user, "create", "witbe_suites_details", pk, f"suite {suite_id}: {script} {dataset}")


def remove_suite_script(user, row_id):
    with transaction.atomic(using=_db()):
        _run("DELETE FROM witbe_suites_details WHERE id = %s", (row_id,))
        _log(user, "delete", "witbe_suites_details", row_id)


def replace_suite_script(user, row_id, script):
    """Fix a moved script path; cycles made later use the new one."""
    script = check_script(script)
    with transaction.atomic(using=_db()):
        _run("UPDATE witbe_suites_details SET script_name = %s WHERE id = %s", (script, row_id))
        _log(user, "update", "witbe_suites_details", row_id, script)


def move_schedule_script(user, schedule_id, script):
    """Fix a moved script path in an old cron schedule; its next run uses the new one."""
    script = check_script(script)
    with transaction.atomic(using=_db()):
        _run("UPDATE witbe_schedule SET script = %s WHERE id = %s", (script, schedule_id))
        _log(user, "update", "witbe_schedule", schedule_id, script)


# --------------------------------------------------------------- cycles


def create_cycle(user, suite_id, name, version, start=None, deadline=None, priority=None):
    """A cycle and its rows, in suite order. Rows with a dataset: one per dataset row."""
    name, version = _text(name, "Name", 128), _text(version, "Version", 128)
    if deadline and start and deadline <= start:
        raise Refused("The deadline is before the start.")
    with transaction.atomic(using=_db()):
        rows = _all("SELECT script_name, dataset_name FROM witbe_suites_details "
                    "WHERE witbe_suites_info_id = %s ORDER BY id", (suite_id,))
        if not rows:
            raise Refused("The suite has no scripts.")
        if any(d for _s, d in rows) and not deadline:
            # Execution retries unfinished dataset rows until the deadline; without one it never stops.
            raise Refused("A suite with a dataset needs a deadline.")
        paused = bool(start and start > datetime.now())
        pk = _run("INSERT INTO witbe_cycles_info (cycle_name, suite_info_id, software_version, cycle_status, "
                  "scheduled_start, deadline, priority) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                  (name, suite_id, version, "Paused" if paused else "New", start, deadline, _priority(priority)))
        count = 0
        for script, dataset in rows:
            if dataset:
                data = _all(f"SELECT {', '.join(DATASET_COLUMNS)} FROM witbe_dataset_details dd "
                            "JOIN witbe_dataset_info di ON di.id = dd.dataset_info_id "
                            "WHERE di.dataset_name = %s ORDER BY dd.id", (dataset,))
                for values in data:
                    _run(f"INSERT INTO witbe_cycles_details (cycle_info_id, script_name, {', '.join(DATASET_COLUMNS)}) "
                         f"VALUES (%s, %s, {', '.join(['%s'] * len(DATASET_COLUMNS))})", (pk, script, *values))
                    count += 1
            else:
                _run("INSERT INTO witbe_cycles_details (cycle_info_id, script_name) VALUES (%s, %s)", (pk, script))
                count += 1
        _log(user, "create", "witbe_cycles_info", pk, f"{name} {version}, suite {suite_id}, {count} rows")
    return pk, count


def set_cycle(user, pk, deadline=None, priority=None, paused=None):
    with transaction.atomic(using=_db()):
        status = _one("SELECT cycle_status FROM witbe_cycles_info WHERE id = %s", (pk,))
        if not status:
            raise Refused("Unknown cycle.")
        new = status[0]
        _run("UPDATE witbe_cycles_info SET deadline = %s, priority = %s WHERE id = %s",
             (deadline, _priority(priority), pk))
        if paused is True and status[0] in ("New", "Running"):
            # Without a start time: the queue only unpauses cycles whose scheduled_start has come.
            new = "Paused"
            _run("UPDATE witbe_cycles_info SET cycle_status = 'Paused', scheduled_start = NULL WHERE id = %s", (pk,))
        elif paused is False and status[0] == "Paused":
            new = "New"
            _run("UPDATE witbe_cycles_info SET cycle_status = 'New' WHERE id = %s", (pk,))
        _log(user, "update", "witbe_cycles_info", pk, f"status {new}, deadline {deadline}, priority {priority}")


def rerun_row(user, row_id):
    """A new queued copy. The finished row stays: it is the history of that attempt."""
    with transaction.atomic(using=_db()):
        row = _one(f"SELECT cycle_info_id, script_name, {', '.join(DATASET_COLUMNS)} "
                   "FROM witbe_cycles_details WHERE id = %s", (row_id,))
        if not row:
            raise Refused("Unknown row.")
        status, deadline = _one("SELECT cycle_status, deadline FROM witbe_cycles_info WHERE id = %s", (row[0],))
        if deadline and deadline <= datetime.now():
            raise Refused("The cycle's deadline has passed, so the queue won't start the row. Move the deadline first.")
        pk = _run(f"INSERT INTO witbe_cycles_details (cycle_info_id, script_name, {', '.join(DATASET_COLUMNS)}) "
                  f"VALUES (%s, %s, {', '.join(['%s'] * len(DATASET_COLUMNS))})", row)
        if status in ("Completed", "Closed"):
            _run("UPDATE witbe_cycles_info SET cycle_status = 'Running' WHERE id = %s", (row[0],))
        _log(user, "create", "witbe_cycles_details", pk, f"rerun of row {row_id}")
    return pk


def delete_cycle(user, pk):
    with transaction.atomic(using=_db()):
        if _one("SELECT COUNT(*) FROM witbe_cycles_details WHERE cycle_info_id = %s AND jenkins_url IS NOT NULL",
                (pk,))[0]:
            raise Refused("Rows of this cycle have run. Its results would lose their build and group, so it stays.")
        _run("DELETE FROM witbe_cycles_details WHERE cycle_info_id = %s", (pk,))
        _run("DELETE FROM witbe_cycles_info WHERE id = %s", (pk,))
        _log(user, "delete", "witbe_cycles_info", pk)


# ---------------------------------------------------------------- plans


def save_plan(user, pk, name, suite_id, window, valid_from, valid_until=None, priority=None, active=True,
              repeat_days=1):
    """Any suite without a dataset; a cycle every repeat_days days (7 = on the weekday of valid_from)."""
    name, window = _text(name, "Name", 128), check_window(window)
    if not isinstance(repeat_days, int) or not 1 <= repeat_days <= 31:
        raise Refused("Repeat is every 1 to 31 days.")
    if not isinstance(valid_from, date):
        raise Refused("Valid from is a date.")
    if valid_until and valid_until < valid_from:
        raise Refused("Valid until is before valid from.")
    with transaction.atomic(using=_db()):
        if not _one("SELECT id FROM witbe_suites_info WHERE id = %s", (suite_id,)):
            raise Refused("Unknown suite.")
        if _one("SELECT COUNT(*) FROM witbe_suites_details WHERE witbe_suites_info_id = %s "
                "AND dataset_name IS NOT NULL AND dataset_name <> ''", (suite_id,))[0]:
            raise Refused("Suites with a dataset are not planned: make their cycles by hand.")
        values = (name, suite_id, window, _priority(priority), valid_from, valid_until, 1 if active else 0, repeat_days)
        if pk:
            _run("UPDATE witbe_cycle_plans SET plan_name = %s, suite_info_id = %s, test_window = %s, priority = %s, "
                 "valid_from = %s, valid_until = %s, active = %s, repeat_days = %s WHERE id = %s", (*values, pk))
            _log(user, "update", "witbe_cycle_plans", pk, f"{name} {window} every {repeat_days} d, active {active}")
        else:
            pk = _run("INSERT INTO witbe_cycle_plans (plan_name, suite_info_id, test_window, priority, valid_from, "
                      "valid_until, active, repeat_days) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)", values)
            _log(user, "create", "witbe_cycle_plans", pk, f"{name} {window} every {repeat_days} d")
    return pk


def delete_plan(user, pk):
    with transaction.atomic(using=_db()):
        if _one("SELECT COUNT(*) FROM witbe_cycles_info WHERE plan_id = %s", (pk,))[0]:
            raise Refused("This plan has made cycles. Switch it off instead.")
        _run("DELETE FROM witbe_cycle_plans WHERE id = %s", (pk,))
        _log(user, "delete", "witbe_cycle_plans", pk)


# ------------------------------------------------------------- datasets


def create_dataset(user, name, copy_from=None):
    name = _text(name, "Name", 128)
    with transaction.atomic(using=_db()):
        if _one("SELECT id FROM witbe_dataset_info WHERE dataset_name = %s", (name,)):
            raise Refused("A dataset with this name exists.")
        pk = _run("INSERT INTO witbe_dataset_info (dataset_name) VALUES (%s)", (name,))
        if copy_from:
            _run(f"INSERT INTO witbe_dataset_details (dataset_info_id, {', '.join(DATASET_COLUMNS)}) "
                 f"SELECT %s, {', '.join(DATASET_COLUMNS)} FROM witbe_dataset_details "
                 "WHERE dataset_info_id = %s ORDER BY id", (pk, copy_from))
        _log(user, "create", "witbe_dataset_info", pk, f"{name}" + (f", copy of {copy_from}" if copy_from else ""))
    return pk


def add_dataset_row(user, dataset_id, pin_state, pin_age, always, window, content_age, pin_expected, priority=None):
    pin_state = _text(pin_state, "PIN setting", 64)
    with transaction.atomic(using=_db()):
        pk = _run(f"INSERT INTO witbe_dataset_details (dataset_info_id, {', '.join(DATASET_COLUMNS)}) "
                  f"VALUES (%s, {', '.join(['%s'] * len(DATASET_COLUMNS))})",
                  (dataset_id, pin_age, pin_state, always, _text(window, "Time window", 1024), content_age,
                   1 if pin_expected else 0, _priority(priority)))
        _log(user, "create", "witbe_dataset_details", pk, f"dataset {dataset_id}: {pin_state} {window} {content_age}")
    return pk


def delete_dataset_row(user, row_id):
    with transaction.atomic(using=_db()):
        _run("DELETE FROM witbe_dataset_details WHERE id = %s", (row_id,))
        _log(user, "delete", "witbe_dataset_details", row_id)


def delete_dataset(user, pk):
    with transaction.atomic(using=_db()):
        name = _one("SELECT dataset_name FROM witbe_dataset_info WHERE id = %s", (pk,))
        if not name:
            raise Refused("Unknown dataset.")
        if _one("SELECT COUNT(*) FROM witbe_suites_details WHERE dataset_name = %s", (name[0],))[0]:
            raise Refused("A suite uses this dataset.")
        _run("DELETE FROM witbe_dataset_details WHERE dataset_info_id = %s", (pk,))
        _run("DELETE FROM witbe_dataset_info WHERE id = %s", (pk,))
        _log(user, "delete", "witbe_dataset_info", pk, name[0])
