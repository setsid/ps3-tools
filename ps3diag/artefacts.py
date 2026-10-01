import fnmatch
import json
import zipfile

SCHEMA_VERSION = 1

CATEGORY_KEYS = ("system", "storage", "plugins", "crash_reports", "accounts",
                 "network", "webman_config", "games")

ABSENT = "absent"


class ArtefactSet:
    def __init__(self, manifest=None, files=None):
        self.manifest = manifest or {}
        self.files = dict(files or {})
        self._facts_cache = {}

    @classmethod
    def from_zip(cls, path):
        files = {}
        manifest = {}
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                try:
                    text = archive.read(info.filename).decode("utf-8")
                except (UnicodeDecodeError, OSError):
                    continue
                files[info.filename.replace("\\", "/")] = text
        raw_manifest = files.get("manifest.json")
        if raw_manifest:
            try:
                manifest = json.loads(raw_manifest)
            except ValueError:
                manifest = {}
        return cls(manifest, files)

    @classmethod
    def from_run(cls, run):
        files = {}
        for result in run.results:
            for name, text in result.artefacts:
                files[name] = text
            if result.facts:
                files[f"{result.key}/facts.json"] = json.dumps(
                    result.facts, indent=2, sort_keys=True, default=str)
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "tool": "ps3-diag",
            "tool_version": run.tool_version,
            "generated_local": run.generated_local,
            "generated_utc": run.generated_utc,
            "target": run.host,
            "duration_seconds": round(run.seconds, 2),
            "read_only": True,
            "identifiers_included": run.include_identifiers,
            "requested_categories": sorted(run.requested),
            "categories": [
                {
                    "key": result.key,
                    "title": result.title,
                    "status": result.status,
                    "seconds": round(result.seconds, 2),
                    "error": result.error,
                    "notes": list(result.notes),
                    "artefacts": [name for name, _text in result.artefacts],
                }
                for result in run.results
            ],
            "endpoints": [
                {
                    "path": attempt.path,
                    "status": attempt.status,
                    "bytes": len(attempt.body),
                    "content_type": attempt.content_type,
                    "seconds": round(attempt.elapsed, 2),
                    "error": attempt.error,
                }
                for attempt in run.attempts
            ],
        }
        return cls(manifest, files)

    @property
    def host(self):
        return self.manifest.get("target", "")

    @property
    def tool_version(self):
        return self.manifest.get("tool_version", "")

    @property
    def generated_local(self):
        return self.manifest.get("generated_local", "")

    @property
    def generated_utc(self):
        return self.manifest.get("generated_utc", "")

    @property
    def duration_seconds(self):
        return self.manifest.get("duration_seconds", 0)

    @property
    def identifiers_included(self):
        return bool(self.manifest.get("identifiers_included", False))

    @property
    def endpoints(self):
        return list(self.manifest.get("endpoints", []))

    @property
    def categories(self):
        return list(self.manifest.get("categories", []))

    @property
    def requested_categories(self):
        return list(self.manifest.get("requested_categories", []))

    def category(self, key):
        for entry in self.categories:
            if entry.get("key") == key:
                return entry
        return {}

    def status(self, key):
        return self.category(key).get("status", ABSENT)

    def collected(self, key):
        return self.status(key) in ("ok", "partial")

    def notes(self, key):
        return list(self.category(key).get("notes", []))

    def error(self, key):
        return self.category(key).get("error")

    def facts(self, key):
        if key not in self._facts_cache:
            raw = self.files.get(f"{key}/facts.json")
            try:
                value = json.loads(raw) if raw else {}
            except ValueError:
                value = {}
            self._facts_cache[key] = value if isinstance(value, dict) else {}
        return self._facts_cache[key]

    def text(self, name, default=None):
        return self.files.get(name, default)

    def json(self, name, default=None):
        raw = self.files.get(name)
        if not raw:
            return default
        try:
            return json.loads(raw)
        except ValueError:
            return default

    def names(self, pattern="*"):
        return sorted(name for name in self.files
                      if fnmatch.fnmatch(name, pattern))

    def put(self, name, text):
        self.files[name] = text
        self._facts_cache.pop(name.split("/", 1)[0], None)

    def devices(self):
        return list(self.facts("storage").get("devices", []))

    def game_folders(self):
        return dict(self.facts("games").get("folders", {}))

    def game_entries(self):
        rows = []
        for key, folder in self.game_folders().items():
            for entry in folder.get("entries", []):
                row = dict(entry)
                row["device"] = folder.get("device")
                row["folder"] = folder.get("folder")
                row["folder_key"] = key
                rows.append(row)
        return rows

    def boot_plugins(self):
        return list(self.facts("plugins").get("boot_plugins.txt", []))

    def __repr__(self):
        return (f"<ArtefactSet {self.host or 'unknown'} "
                f"{len(self.files)} files "
                f"{len(self.categories)} categories>")
