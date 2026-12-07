"""Our own tables: the dimensions and mappings the source does not have.

The Witbe database has no market dimension, no feature taxonomy, no stable test
identity and nine free-text status vocabularies. Everything needed to turn its
rows into reportable facts lives here.

Small and slow-changing, so SQLite is adequate until rollups arrive.
"""

import re

from django.db import models


class Status(models.TextChoices):
    """The five-value vocabulary, plus UNKNOWN for unmapped source values.

    PASS/FAIL are the only statuses that count toward quality. ERROR means the
    test could not reach a verdict (device offline, probe lost signal) and is
    infrastructure noise, not a product defect. UNKNOWN means we have not
    mapped the raw value yet -- it is excluded from every KPI and surfaced on
    the data-quality page rather than guessed.
    """

    PASS = "PASS", "Pass"
    FAIL = "FAIL", "Fail"
    ERROR = "ERROR", "Error"
    SKIPPED = "SKIPPED", "Skipped"
    NOT_RUN = "NOT_RUN", "Not run"
    UNKNOWN = "UNKNOWN", "Unknown"


VERDICT_STATUSES = (Status.PASS, Status.FAIL)


class Market(models.Model):
    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=80)
    country_code = models.CharField(max_length=2, blank=True)
    sort_order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "slug"]

    def __str__(self):
        return self.name


class DeviceClass(models.Model):
    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=80)
    icon = models.CharField(max_length=8, blank=True)
    sort_order = models.IntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "slug"]
        verbose_name_plural = "device classes"

    def __str__(self):
        return self.name


class Feature(models.Model):
    """Single-parent tree. Single parent is deliberate: it guarantees rollups
    sum correctly with no double counting. Cross-cutting concerns are tags."""

    slug = models.SlugField()
    name = models.CharField(max_length=120)
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="children"
    )
    path = models.CharField(max_length=400, db_index=True, editable=False)
    depth = models.IntegerField(default=0, editable=False)
    sort_order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["path"]
        constraints = [
            models.UniqueConstraint(fields=["path"], name="feature_path_unique"),
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        self.path = f"{self.parent.path}/{self.slug}" if self.parent else self.slug
        self.depth = self.path.count("/")
        super().save(*args, **kwargs)
        # Reparenting rewrites descendant paths. Rare admin action, so doing it
        # inline is fine; move to a background job if the tree grows large.
        for child in self.children.all():
            child.save()

    @property
    def subtree_filter(self):
        return self.path + "/"


class TestCase(models.Model):
    """Stable test identity, owned by us.

    `key` never changes when scripts are renamed or moved, which is what makes
    trends survive refactors. Identity is (script, dataset): one script run
    against twenty datasets is twenty test cases, because the dataset carries
    the actual test condition.
    """

    class StepMode(models.TextChoices):
        ALGORITHMIC = "algorithmic", "Algorithmic"
        AGENTIC = "agentic", "Agentic"
        HYBRID = "hybrid", "Hybrid"

    key = models.CharField(max_length=200, unique=True)
    name = models.CharField(max_length=200, blank=True)
    feature = models.ForeignKey(Feature, on_delete=models.PROTECT, related_name="test_cases")
    priority = models.CharField(max_length=4, default="p3")
    step_mode = models.CharField(
        max_length=16, choices=StepMode.choices, default=StepMode.ALGORITHMIC
    )
    owner = models.CharField(max_length=80, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["key"]

    def __str__(self):
        return self.key


def normalise_script_path(raw: str) -> str:
    """Minimal normalisation. Deliberately conservative: over-normalising
    silently merges genuinely different scripts, which is worse than leaving
    two rows to map by hand. Case is preserved."""
    if not raw:
        return ""
    path = raw.strip().replace("\\", "/")
    path = re.sub(r"/+", "/", path)
    return path.lstrip("./")


class ScriptMapping(models.Model):
    """(script path, dataset) -> TestCase.

    The source identifies tests only by script path, so this table is what
    gives them stable identity. `dataset_name` empty means "any dataset".
    """

    script_path = models.CharField(max_length=512, help_text="Normalised path.")
    dataset_name = models.CharField(max_length=128, blank=True)
    test_case = models.ForeignKey(TestCase, on_delete=models.CASCADE, related_name="mappings")
    is_pattern = models.BooleanField(
        default=False, help_text="Treat script_path as a regex instead of a literal."
    )
    priority = models.IntegerField(default=100, help_text="Lower wins among patterns.")
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["is_pattern", "priority", "script_path"]
        constraints = [
            models.UniqueConstraint(
                fields=["script_path", "dataset_name"],
                condition=models.Q(is_pattern=False),
                name="scriptmapping_literal_unique",
            )
        ]

    def __str__(self):
        ds = f" [{self.dataset_name}]" if self.dataset_name else ""
        return f"{self.script_path}{ds} -> {self.test_case.key}"


class StatusMapping(models.Model):
    """(source column, raw value) -> canonical status.

    Seeded by `manage.py witbe_discover`. An unmapped value is never guessed:
    it resolves to UNKNOWN, is excluded from quality, and is counted.
    """

    source_table = models.CharField(max_length=64)
    source_column = models.CharField(max_length=64)
    raw_value = models.CharField(max_length=255)
    canonical = models.CharField(max_length=10, choices=Status.choices)
    is_terminal = models.BooleanField(
        default=True, help_text="Does this value mean the run has finished?"
    )

    class Meta:
        ordering = ["source_table", "source_column", "raw_value"]
        constraints = [
            models.UniqueConstraint(
                fields=["source_table", "source_column", "raw_value"],
                name="statusmapping_unique",
            )
        ]

    def __str__(self):
        return f"{self.source_table}.{self.source_column}={self.raw_value!r} -> {self.canonical}"


class MarketMapping(models.Model):
    """Raw region/territory string -> Market.

    region_source (on the result, NOT NULL) is authoritative; territory (via
    the device's app row) is the fallback. `provider` is excluded until someone
    confirms whether it means country or operator.
    """

    class Source(models.TextChoices):
        REGION_SOURCE = "region_source", "witbe_results.region_source"
        TERRITORY = "territory", "witbe_apps.territory"

    source_column = models.CharField(
        max_length=32, choices=Source.choices, default=Source.REGION_SOURCE
    )
    raw_value = models.CharField(max_length=255)
    market = models.ForeignKey(Market, on_delete=models.CASCADE, related_name="mappings")

    class Meta:
        ordering = ["source_column", "raw_value"]
        constraints = [
            models.UniqueConstraint(
                fields=["source_column", "raw_value"], name="marketmapping_unique"
            )
        ]

    def __str__(self):
        return f"{self.raw_value!r} -> {self.market.slug}"


class DeviceTypeMapping(models.Model):
    """witbe_devices.device_type -> DeviceClass."""

    raw_value = models.CharField(max_length=64, unique=True)
    device_class = models.ForeignKey(
        DeviceClass, on_delete=models.CASCADE, related_name="mappings"
    )

    class Meta:
        ordering = ["raw_value"]

    def __str__(self):
        return f"{self.raw_value!r} -> {self.device_class.slug}"


class UnmappedValue(models.Model):
    """Quarantine. Nothing is rejected and nothing is auto-created -- unknown
    values land here, are counted, and someone maps them.

    A growing table here is the signal that the catalog has no owner.
    """

    class Kind(models.TextChoices):
        SCRIPT = "script", "Script path"
        STATUS = "status", "Status value"
        MARKET = "market", "Region / territory"
        DEVICE_TYPE = "device_type", "Device type"

    kind = models.CharField(max_length=16, choices=Kind.choices)
    context = models.CharField(max_length=128, blank=True, help_text="e.g. source column")
    raw_value = models.CharField(max_length=512)
    occurrences = models.IntegerField(default=0)
    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(auto_now=True)
    resolved = models.BooleanField(default=False)

    class Meta:
        ordering = ["-occurrences", "raw_value"]
        constraints = [
            models.UniqueConstraint(
                fields=["kind", "context", "raw_value"], name="unmappedvalue_unique"
            )
        ]

    def __str__(self):
        return f"{self.kind}: {self.raw_value!r} ({self.occurrences})"
