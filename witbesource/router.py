"""Database router keeping the Witbe connection strictly read-only.

Three guarantees:
  * witbesource models always read from the `witbe` connection
  * everything else reads and writes `default`
  * nothing ever writes to or migrates `witbe`
"""

WITBE_APP = "witbesource"
WITBE_DB = "witbe"
#: Only planner.store writes through this one, with raw SQL; the ORM never does.
WITBE_DBS = {WITBE_DB, "witbe_write"}


class WitbeRouter:
    def db_for_read(self, model, **hints):
        if model._meta.app_label == WITBE_APP:
            return WITBE_DB
        return "default"

    def db_for_write(self, model, **hints):
        if model._meta.app_label == WITBE_APP:
            raise RuntimeError(
                "The Witbe database is read-only. "
                f"Refusing to write {model._meta.label}."
            )
        return "default"

    def allow_relation(self, obj1, obj2, **hints):
        # Objects from the two connections are never related in the ORM --
        # the source declares no foreign keys, so joins happen in Python.
        labels = {obj1._meta.app_label, obj2._meta.app_label}
        if WITBE_APP in labels and len(labels) > 1:
            return False
        return True

    def allow_migrate(self, db, app_label, **hints):
        if db in WITBE_DBS:
            return False
        if app_label == WITBE_APP:
            return False
        return True
