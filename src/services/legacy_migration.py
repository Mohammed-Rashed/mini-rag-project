"""Read MongoDB in dependency order and checkpoint complete SQL batches."""
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import islice
from uuid import uuid4

from bson import ObjectId

from models.enums.DataBaseEnum import DataBaseEnum
from repositories.legacy_migration_repository import StagingConflict
from .legacy_files import LegacyFileError
from .legacy_records import InvalidRecord, asset_rows, chunk_row, legacy_id, project_row


COLLECTIONS = {
    "project": DataBaseEnum.COLLECTION_PROJECT_NAME.value,
    "asset": DataBaseEnum.COLLECTION_ASSET_NAME.value,
    "chunk": DataBaseEnum.COLLECTION_CHUNK_NAME.value,
}


class LegacyMigration:
    def __init__(self, db, files, repository, *, mode, batch_size, resume=False, project_ids=(),
                 check_vectors=False):
        self.db = db
        self.source = "mongodb:" + db.name
        self.files = files
        self.repo = repository
        self.mode = mode
        self.batch_size = batch_size
        self.resume = resume
        self.project_ids = set(project_ids)
        self.projects = {}
        self.assets = {}
        # Vector work requires an exact match, even for a read-only vector preview.
        self.check_vectors = check_vectors
        self.verified_chunks = defaultdict(dict)
        self.counts = {key: Counter() for key in ("source", "planned", "matched", "inserted", "files")}
        self.report = {
            "run_id": str(uuid4()), "mode": mode, "source_system": self.source,
            "target_checked": repository is not None, "counts": self.counts, "projects": {},
            "mappings": [], "errors": [], "vectors": "not_checked",
        }

    def error(self, entity, key, code):
        self.report["errors"].append({"source_entity": entity, "legacy_id": key, "code": code})

    def _query(self, entity):
        if not self.project_ids:
            return {}
        if entity == "project":
            return {"project_id": {"$in": sorted(self.project_ids)}}
        ids = list(self.projects)
        ids.extend(ObjectId(key) for key in self.projects if ObjectId.is_valid(key))
        return {f"{entity}_project_id": {"$in": ids}}

    def _convert(self, entity, record):
        if entity == "project":
            return (project_row(self.source, record),)
        owner = legacy_id(record.get(f"{entity}_project_id"))
        project = self.projects.get(owner)
        if not project:
            raise InvalidRecord("orphan_project")
        if entity == "asset":
            return asset_rows(self.source, record, project, self.files)
        return (chunk_row(self.source, record, project, self.assets),)

    def _conflicts(self, entity, collection):
        # ObjectId("...") and the same string are distinct Mongo keys, but they
        # normalize to one import key. Reject both before either can be committed.
        # Scan project identities even outside a selection to avoid ambiguous owners.
        projection = {"project": {"project_id": 1}, "asset": {"asset_project_id": 1, "asset_name": 1},
                      "chunk": {"_id": 1}}[entity]
        query = {} if entity == "project" else self._query(entity)
        ids, names = set(), {}
        conflicts = {}
        with collection.find(query, projection).batch_size(self.batch_size) as cursor:
            for record in cursor:
                try:
                    key = legacy_id(record["_id"])
                    if key in ids:
                        conflicts[key] = "duplicate_id"
                    ids.add(key)
                    if entity == "chunk":
                        continue
                    if entity == "project":
                        name = record.get("project_id")
                    else:
                        file_id = record.get("asset_name")
                        if not isinstance(file_id, str):
                            continue
                        name = (legacy_id(record.get("asset_project_id")), file_id)
                    if not isinstance(name, (str, tuple)):
                        continue
                    previous = names.setdefault(name, key)
                    if previous != key:
                        conflicts[key] = conflicts[previous] = "duplicate_" + entity + "_key"
                except InvalidRecord:
                    continue  # Report invalid fields during the main scan.
        return conflicts

    def _groups(self, entity):
        seen_slots = set()
        collection = self.db[COLLECTIONS[entity]]
        conflicts = self._conflicts(entity, collection)
        with collection.find(self._query(entity)).sort("_id", 1).batch_size(self.batch_size) as cursor:
            for record in cursor:
                self.counts["source"][entity] += 1
                key = None
                try:
                    key = legacy_id(record["_id"])
                    if key in conflicts:
                        raise InvalidRecord(conflicts[key])
                    group = self._convert(entity, record)
                    if entity == "chunk":
                        fields = group[0].values
                        slot = (fields["version_id"], fields["chunk_order"])
                        if slot in seen_slots:
                            raise InvalidRecord("duplicate_chunk_key")
                        seen_slots.add(slot)
                    yield group
                except (InvalidRecord, LegacyFileError) as exc:
                    self.error(entity, key, str(exc))

    def _file(self, project_id, version):
        file_id, checksum = version.values["storage_key"], version.values["checksum"]
        existing = self.files.target_checksum(project_id, file_id)
        if existing is not None and existing != checksum:
            raise LegacyFileError("target_conflict")
        if self.mode == "import-files":
            if existing and not self.resume:
                raise LegacyFileError("resume_required")
            copied = self.files.copy(project_id, file_id, checksum)
            return "copied" if copied else "matched"
        if existing is None and (self.mode == "validate" or self.check_vectors):
            raise LegacyFileError("missing_target_file")
        return "matched" if existing else "planned"

    def _record(self, group, state):
        first = group[0]
        if state == "planned" and (self.mode in ("import-files", "validate") or self.check_vectors):
            state = "missing_metadata"
        if state == "matched" and self.mode == "import-metadata" and not self.resume:
            state = "resume_required"
        for item in group:
            self.remaining.discard((item.entity, item.legacy_id))
            mapping = {
                "source_entity": item.entity, "legacy_id": item.legacy_id,
                "target_uuid": str(item.target_id), "checksum": item.checksum, "status": state,
            }
            if item.entity == "asset":
                mapping["file_sha256"] = item.values["checksum"]
            self.report["mappings"].append(mapping)
        if state not in ("planned", "matched", "inserted"):
            self.error(first.entity, first.legacy_id, state)
            return
        for item in group:
            self.counts[state][item.entity] += 1
        if first.entity == "project":
            self.projects[first.legacy_id] = first
            self.report["projects"][str(first.target_id)] = {
                "project_id": first.values["public_id"], "assets": 0, "chunks": 0,
            }
            return
        kb = first.values["kb_id"]
        stats = self.report["projects"][str(kb)]
        if first.entity == "chunk":
            stats["chunks"] += 1
            if self.check_vectors:
                # Keep only verified identities and digests, never the full corpus in memory.
                chunks = self.verified_chunks[first.values["version_id"]]
                chunks[first.target_id] = sha256(first.values["text"].encode()).digest()
            return
        stats["assets"] += 1
        version = group[-1]
        self.assets[(kb, version.values["storage_key"])] = version
        try:
            status = self._file(stats["project_id"], version)
            self.counts["files"][status] += 1
        except LegacyFileError as exc:
            self.counts["files"]["failed"] += 1
            self.error("asset", first.legacy_id, str(exc))

    async def stage_cutover(self, settings, config_id):
        vectors = self.report["vectors"]
        if (self.mode != "stage-cutover" or self.report["errors"]
                or not isinstance(vectors, dict) or not vectors.get("complete")
                or vectors["embedding_config_id"] != str(config_id)
                or settings.MIGRATION_EMBEDDING_CONFIG_ID != config_id
                or settings.EMBEDDING_BACKEND != vectors["provider"]
                or settings.EMBEDDING_MODEL_ID != vectors["model"]):
            self.error("staging", None, "staging_config_mismatch")
            return
        try:
            activated = await self.repo.stage_cutover(
                config_id, {p.target_id for p in self.projects.values()},
                {v.target_id: v.values for v in self.assets.values()}, self.verified_chunks,
            )
        except StagingConflict:
            self.error("staging", None, "staging_conflict")
            return
        self.report["staging"] = {"activated": activated, "projects": len(self.projects)}

    async def run(self):
        self.remaining = await self.repo.inventory() if self.repo else set()
        for entity in COLLECTIONS:
            records = self._groups(entity)
            while batch := list(islice(records, self.batch_size)):
                if self.repo is None:
                    states = ["planned"] * len(batch)
                else:
                    states = await self.repo.reconcile(batch, write=self.mode == "import-metadata")
                for group, state in zip(batch, states):
                    self._record(group, state)

        imported = {p.values["public_id"] for p in self.projects.values()}
        for name in sorted(self.project_ids - imported):
            self.error("project", name, "project_not_found_or_blocked")
        if not self.project_ids:
            for entity, key in sorted(self.remaining):
                self.error(entity, key, "unreconciled_mapping")
        if self.repo:
            targets = await self.repo.target_counts([p.target_id for p in self.projects.values()])
            self.counts["target"] = targets
            expected = self.counts["matched"] + self.counts["inserted"]
            for entity, count in targets.items():
                if count != expected[entity]:
                    self.error(entity, None, "target_count_mismatch")
        return self.report
