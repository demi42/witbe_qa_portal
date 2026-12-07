"""Create the dimensions the source database does not have.

    python manage.py catalog_bootstrap
    python manage.py catalog_bootstrap --no-features

Idempotent: safe to re-run. Creates markets, device classes and the device-type
mappings, plus a starter feature tree.

The feature tree is a guess at your taxonomy, not a fact from the data -- edit
it to match how you actually group tests. Pass --no-features to skip it.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from catalog.models import DeviceClass, DeviceTypeMapping, Feature, Market

MARKETS = [
    ("at", "Austria", "AT", 1),
    ("de", "Germany", "DE", 2),
]

DEVICE_CLASSES = [
    ("mobile", "Mobile", "📱", 1),
    ("stb", "STB", "📺", 2),
    ("smarttv", "SmartTV", "🖥️", 3),
]

#: Raw witbe_devices.device_type values -> our device classes. These are
#: guesses at the spelling; run `witbe_discover` and add whatever it actually
#: finds. Unmapped values appear on the data-quality page.
DEVICE_TYPES = {
    "mobile": ["mobile", "phone", "handset", "android", "ios", "smartphone", "tablet"],
    "stb": ["stb", "settopbox", "set-top-box", "set_top_box", "skyq", "stream", "box"],
    "smarttv": ["smarttv", "smart-tv", "tv", "tizen", "webos", "androidtv"],
}

FEATURES = [
    ("playback", "Playback", None),
    ("drm", "DRM", "playback"),
    ("start-up", "Start-up", "playback"),
    ("vod", "VOD", None),
    ("zapping", "Zapping", None),
    ("navigation", "Navigation", None),
    ("epg", "EPG", None),
    ("login", "Login", None),
    ("parental-control", "Parental control", None),
]


class Command(BaseCommand):
    help = "Create markets, device classes, device-type mappings and a starter feature tree."

    def add_arguments(self, parser):
        parser.add_argument(
            "--no-features", action="store_true", help="Skip the starter feature tree."
        )

    @transaction.atomic
    def handle(self, *args, **options):
        created = {"markets": 0, "device_classes": 0, "device_types": 0, "features": 0}

        for slug, name, code, order in MARKETS:
            _, made = Market.objects.get_or_create(
                slug=slug,
                defaults={"name": name, "country_code": code, "sort_order": order},
            )
            created["markets"] += int(made)

        classes = {}
        for slug, name, icon, order in DEVICE_CLASSES:
            obj, made = DeviceClass.objects.get_or_create(
                slug=slug, defaults={"name": name, "icon": icon, "sort_order": order}
            )
            classes[slug] = obj
            created["device_classes"] += int(made)

        for class_slug, raw_values in DEVICE_TYPES.items():
            for raw in raw_values:
                _, made = DeviceTypeMapping.objects.get_or_create(
                    raw_value=raw, defaults={"device_class": classes[class_slug]}
                )
                created["device_types"] += int(made)

        if not options["no_features"]:
            by_slug = {}
            for slug, name, parent_slug in FEATURES:
                parent = by_slug.get(parent_slug) if parent_slug else None
                path = f"{parent.path}/{slug}" if parent else slug
                obj = Feature.objects.filter(path=path).first()
                if obj is None:
                    obj = Feature.objects.create(slug=slug, name=name, parent=parent)
                    created["features"] += 1
                by_slug[slug] = obj

        for label, count in created.items():
            self.stdout.write(f"  {label:<16} {count} created")

        self.stdout.write(self.style.SUCCESS("\nCatalog ready."))
        self.stdout.write(
            "\nStill to do:\n"
            "  1. python manage.py witbe_check\n"
            "  2. python manage.py witbe_discover --seed\n"
            "  3. Add the real device_type values it reports, if they differ from the guesses\n"
            "  4. Map scripts to test cases -- unmapped ones appear on /quality/\n"
        )
        if not options["no_features"]:
            self.stdout.write(
                self.style.WARNING(
                    "\nThe feature tree is a guess at your taxonomy. Edit it to match how\n"
                    "you actually group tests before mapping scripts onto it."
                )
            )
