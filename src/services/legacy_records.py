"""Normalize legacy MongoDB records without modifying the source documents."""
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import PureWindowsPath
from uuid import UUID, uuid5

from bson import ObjectId

from models import AssetTypeEnum
from .postgres_catalog import LEGACY_ORG_ID


class InvalidRecord(ValueError):
    """A safe reason code for the reconciliation report."""


def legacy_id(value) -> str:
    if not isinstance(value, (ObjectId, str)) or not str(value).strip() or "\x00" in str(value):
        raise InvalidRecord("invalid_id")
    return str(ObjectId(value)) if ObjectId.is_valid(value) else str(value)


def timestamp(record, field="created_at") -> dict:
    value = record.get(field)
    if value is None:
        key = record["_id"]
        if not ObjectId.is_valid(key):
            return {}
        value = ObjectId(key).generation_time
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise InvalidRecord("invalid_timestamp") from None
    if not isinstance(value, datetime):
        raise InvalidRecord("invalid_timestamp")
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return {"created_at": value.astimezone(timezone.utc)}


def canonical(value):
    if isinstance(value, (datetime, UUID)):
        return str(value)
    raise TypeError("Invalid metadata value")


@dataclass(frozen=True)
class LegacyRow:
    entity: str
    legacy_id: str
    values: dict

    @property
    def target_id(self) -> UUID:
        return self.values["id"]

    @property
    def checksum(self) -> str:
        payload = json.dumps(self.values, sort_keys=True, separators=(",", ":"), default=canonical,
                             allow_nan=False, ensure_ascii=False)
        return hashlib.sha256(payload.encode()).hexdigest()


def row(source: str, entity: str, key: str, **values) -> LegacyRow:
    identity = json.dumps([source, entity, key], separators=(",", ":"))
    return LegacyRow(entity, key, dict(id=uuid5(LEGACY_ORG_ID, identity), org_id=LEGACY_ORG_ID, **values))


def project_row(source, record):
    name = record.get("project_id")
    if not isinstance(name, str) or not name.isalnum():
        raise InvalidRecord("invalid_project_id")
    return row(source, "project", legacy_id(record["_id"]), public_id=name, name=name, **timestamp(record))


def asset_rows(source, record, project, files):
    if record.get("asset_type") != AssetTypeEnum.FILE.value:
        raise InvalidRecord("invalid_asset_type")
    key = legacy_id(record["_id"])
    file_id = record.get("asset_name")
    name = record.get("asset_original_name") or file_id
    size = record.get("asset_size")
    if not isinstance(file_id, str) or not isinstance(name, str) or "\x00" in name:
        raise InvalidRecord("invalid_filename")
    if size is not None and (type(size) is not int or size < 0):
        raise InvalidRecord("invalid_size")
    checksum = files.inspect(project.values["public_id"], file_id, size)
    mime = "application/pdf" if file_id.lower().endswith(".pdf") else "text/plain"
    shared = dict(kb_id=project.target_id, checksum=checksum, **timestamp(record, "asset_pushed_at"))
    document = row(source, "asset", key, name=name, mime=mime, **shared)
    version = row(source, "version", key, document_id=document.target_id, version_no=1,
                  storage_key=file_id, **shared)
    return document, version


def chunk_row(source, record, project, assets):
    order, text = record.get("chunk_order"), record.get("chunk_text")
    if type(order) is not int or not 1 <= order <= 2147483647:
        raise InvalidRecord("invalid_chunk_order")
    if not isinstance(text, str) or not text.strip() or "\x00" in text:
        raise InvalidRecord("invalid_chunk_text")
    metadata = record.get("chunk_metadata")
    if not isinstance(metadata, dict):
        raise InvalidRecord("invalid_metadata")
    location = metadata.get("source") or metadata.get("file_path")
    if not isinstance(location, str):
        raise InvalidRecord("missing_chunk_source")
    path = PureWindowsPath(location)
    if ".." in path.parts or (path.parent.parent.name == "projects"
                             and path.parent.name != project.values["public_id"]):
        raise InvalidRecord("invalid_chunk_source")
    version = assets.get((project.target_id, path.name))
    if version is None:
        raise InvalidRecord("orphan_chunk")

    # Rebuild the source path from the verified storage key. Legacy absolute
    # paths, tenant IDs and vector IDs must never become trusted target metadata.
    reserved = {"org_id", "kb_id", "document_id", "version_id", "chunk_id", "embedding_config_id",
                "file_name", "file_path", "display_page", "score"}
    data = {k: v for k, v in metadata.items() if k not in reserved}
    data["source"] = version.values["storage_key"]
    page = data.get("page")
    if page is not None and (type(page) is not int or page < 0):
        raise InvalidRecord("invalid_page")
    try:
        payload = json.dumps(data, allow_nan=False, ensure_ascii=False)
        if "\\u0000" in payload:
            raise ValueError
        payload.encode()
    except (TypeError, ValueError):
        raise InvalidRecord("invalid_metadata") from None
    return row(source, "chunk", legacy_id(record["_id"]), kb_id=project.target_id,
               document_id=version.values["document_id"], version_id=version.target_id,
               chunk_order=order, text=text, chunk_metadata=data, **timestamp(record))
