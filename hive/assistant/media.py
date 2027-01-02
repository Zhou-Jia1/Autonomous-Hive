"""Private durable media jobs using stored connections and current session authority.

Creation never retries a dispatched generation. A failed read may be retried through
refresh only when an upstream interaction identifier has already been saved.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import ipaddress
import json
import os
import re
import socket
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx

from hive.models import TaskCreate
from hive.provider import api_bases
from hive.store import AccessError, ConflictError, NotFoundError
from hive.task_creation import initial_task_record
from hive.web import host_matches

from .media_inputs import image_type
from .service import canonical, grant_digest, stable

BASE = "/api/platform/v1/ai/media"
JOBS, ASSETS, SETTINGS = "assistant_media_jobs", "assistant_media_assets", "assistant_media_settings"
KINDS = {"image.generate", "audio.transcribe", "audio.speak", "video.generate"}
UPLOAD_LIMIT = 24 * 1024 * 1024
DOWNLOAD_LIMIT = 32 * 1024 * 1024
JSON_LIMIT = (DOWNLOAD_LIMIT + 2) // 3 * 4 + 1024 * 1024
TERMINAL = {"completed", "failed", "unknown", "cancelled"}
VOICES = {
    "alloy",
    "ash",
    "ballad",
    "coral",
    "echo",
    "sage",
    "shimmer",
    "verse",
    "marin",
    "cedar",
    "fable",
    "onyx",
    "nova",
}
CONTENT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/mp4": ".m4a",
    "audio/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/flac": ".flac",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "text/plain": ".txt",
}


class MediaUnavailable(RuntimeError):
    pass


class MediaTransportError(RuntimeError):
    def __init__(self, message, *, rejected=False, sent=True):
        super().__init__(message)
        self.rejected, self.sent = rejected, sent


def _mime(value):
    return (value or "").split(";", 1)[0].strip().lower()


def _valid_bytes(raw, mime):
    if not raw or mime not in CONTENT:
        raise ValueError("Media data or Content-Type is invalid")
    if mime.startswith("image/"):
        return image_type(raw) == mime
    if mime in {"audio/wav", "audio/x-wav"}:
        return raw[:4] == b"RIFF" and raw[8:12] == b"WAVE"
    if mime in {"audio/mpeg", "audio/mp3"}:
        return raw.startswith(b"ID3") or (len(raw) > 1 and raw[0] == 255 and raw[1] & 224 == 224)
    if mime in {"video/mp4", "audio/mp4"}:
        return len(raw) > 12 and raw[4:8] == b"ftyp"
    if mime in {"audio/webm", "video/webm"}:
        return raw.startswith(b"\x1aE\xdf\xa3")
    if mime == "audio/ogg":
        return raw.startswith(b"OggS")
    if mime == "audio/flac":
        return raw.startswith(b"fLaC")
    return mime == "text/plain"


class AssistantMedia:
    def __init__(self, service):
        self.service, self.store = service, service.store
        self.root = Path(service.data_dir).resolve() / "assistant-media"

    @staticmethod
    def _key(key):
        if not isinstance(key, str) or not key.strip() or len(key) > 200:
            raise ValueError("Provide an Idempotency-Key of 1-200 characters")

    def _owned(self, actor, kind, identifier, c=None):
        return self.service._owned(actor, kind, identifier, c=c)

    def _receipt(self, actor, kind, identifier, c):
        """Internal accounting survives revoked context; it never authorizes delivery."""
        from hive.identity import membership_guard

        membership_guard(self.store, c, actor.tenant_id)
        record = c.execute(
            "SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=? AND owner_id=?",
            (kind, identifier, actor.tenant_id, actor.user_id),
        ).fetchone()
        if not record:
            raise NotFoundError("Private media receipt is unavailable")
        return self.store._document(record)

    def _receipt_lock(self, c, actor, identifier):
        from hive.identity import membership_guard

        membership_guard(self.store, c, actor.tenant_id)
        if hasattr(self.store, "pool"):
            c.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(?,0))", ("assistant:media-job:" + identifier,)
            )

    def _authority(self, actor, row, *, c=None, execute=False):
        session = self.service.get_session(actor, row["session_id"], c=c)
        profile = self.service.get_assistant(actor, session["assistant_id"], c=c)
        grant = self.service._grant(actor, session["grant_id"], c=c)
        self.service._provider(actor, row.get("provider_id") or session["provider_id"], c=c)
        if session.get("status") != "active" or not profile.get("enabled", True):
            raise AccessError("Media assistant or session is disabled")
        if row.get("grant_digest") and row["grant_digest"] != grant_digest(grant):
            raise AccessError("Media authorization changed")
        if row.get("grant_id") and row["grant_id"] != session["grant_id"]:
            raise AccessError("Media session grant changed")
        kind = row.get("media_kind") or (row.get("kind") if row.get("kind") in KINDS else None)
        if kind and not ({"*", "assistant.media", "assistant.media." + kind} & set(grant.get("tools", []))):
            raise AccessError("This operation requires an assistant.media tool grant")
        if row.get("reference_sources"):
            self.service.features.validate_context_sources(actor, row["reference_sources"])
        if row.get("task_id"):
            task = (
                self.store._get(c, "tasks", row["task_id"], actor)
                if c is not None
                else self.store.get("tasks", row["task_id"], actor)
            )
            if task["owner_id"] != actor.user_id or task.get("assistant_session_id") != session["id"]:
                raise AccessError("Media task does not belong to this session")
            if execute and task.get("status") in {"cancelled", "paused", "failed", "completed"}:
                raise AccessError("Media task is no longer executable")
            if (
                execute
                and row.get("task_fence")
                and any(task.get(key) != value for key, value in row["task_fence"].items())
            ):
                raise ConflictError("Media task execution context changed")
        return session, profile, grant

    def _settings(self, actor, session_id, c=None):
        identifier = stable("media-settings", actor.tenant_id, actor.user_id, session_id)
        try:
            return self._owned(actor, SETTINGS, identifier, c)
        except NotFoundError:
            return {"id": identifier, "version": 0, "session_id": session_id, "providers": {}}

    def settings(self, actor, session_id):
        self._authority(actor, {"session_id": session_id})
        row = self._settings(actor, session_id)
        return {key: row[key] for key in ("session_id", "version", "providers")}

    def update_settings(self, actor, body):
        if set(body) != {"session_id", "version", "providers"} or type(body["version"]) is not int:
            raise ValueError("Media settings require session_id, version and providers")
        providers = body["providers"]
        if not isinstance(providers, dict) or set(providers) - KINDS:
            raise ValueError("Media settings contain unsupported scenarios")
        with self.store._transaction() as c:
            self.service.lock(c, actor, "media-settings:" + body["session_id"])
            self._authority(actor, body, c=c)
            for kind, value in providers.items():
                protocol = "gemini-interactions" if kind == "video.generate" else "openai"
                if (
                    not isinstance(value, dict)
                    or set(value) != {"provider_id", "protocol"}
                    or value["protocol"] != protocol
                ):
                    raise ValueError("Media connection protocol is invalid for this scenario")
                self.service._provider(actor, value["provider_id"], c=c)
            old = self._settings(actor, body["session_id"], c)
            if old["version"] != body["version"]:
                raise ConflictError("Media settings version changed")
            data = {"session_id": body["session_id"], "providers": providers}
            row = (
                self.store._update(c, old, actor, data, old["version"])
                if old["version"]
                else self.store._create(c, SETTINGS, data, actor, "private", None, old["id"])
            )
            return {key: row[key] for key in ("session_id", "version", "providers")}

    def _connection(self, actor, session, profile, kind, *, c=None):
        settings = self._settings(actor, session["id"], c)
        selection = settings["providers"].get(kind)
        if selection:
            provider = self.service._provider(actor, selection["provider_id"], c=c)
            protocol = selection["protocol"]
        else:
            provider = self.service._provider(actor, session["provider_id"], c=c)
            model = provider.get("model", "")
            matching = {
                "image.generate": model.startswith("gpt-image") and model != "gpt-image-1",
                "audio.transcribe": model.startswith(
                    ("whisper", "gpt-transcribe", "gpt-4o-transcribe", "gpt-4o-mini-transcribe")
                ),
                "audio.speak": model.startswith(("tts-", "gpt-4o-mini-tts")),
                "video.generate": model.startswith("gemini-omni-"),
            }
            if not matching[kind]:
                raise MediaUnavailable(
                    "Select a saved media model connection in this session's media settings"
                )
            protocol = "gemini-interactions" if kind == "video.generate" else "openai"
        # Retired official protocols are never presented as executable capabilities.
        if kind == "video.generate" and not provider.get("model", "").startswith("gemini-omni-"):
            raise MediaUnavailable(
                "Video requires a current Gemini Omni model; Sora and Veo preview APIs are retired"
            )
        if urlsplit(provider.get("base_url", "")).hostname == "api.openai.com" and provider.get("model") in {
            "gpt-image-1",
            "dall-e-2",
            "dall-e-3",
        }:
            raise MediaUnavailable(
                "This official OpenAI image model is retired; select a current GPT Image model"
            )
        base = self._base(provider, protocol)
        return provider, protocol, base

    @staticmethod
    def _base(provider, protocol):
        base = provider.get("base_url", "")
        parsed = urlsplit(base)
        path = parsed.path.rstrip("/")
        for suffix in ("/interactions", "/images/generations", "/audio/speech", "/audio/transcriptions"):
            if path.endswith(suffix):
                base = urlunsplit(
                    (parsed.scheme, parsed.netloc, path[: -len(suffix)], parsed.query, parsed.fragment)
                )
                break
        return api_bases(base)[0]

    def health(self, actor, session_id):
        session, profile, grant = self._authority(actor, {"session_id": session_id})
        scenarios = []
        for kind in sorted(KINDS):
            item = {
                "kind": kind,
                "ready": False,
                "reason": None,
                "provider_id": None,
                "model": None,
                "protocol": "gemini-interactions" if kind == "video.generate" else "openai",
            }
            try:
                self._authority(actor, {"session_id": session_id, "kind": kind})
                provider, protocol, _ = self._connection(actor, session, profile, kind)
                item.update(
                    ready=True,
                    provider_id=provider["id"],
                    model=provider["model"],
                    protocol=protocol,
                    verification="configured",
                    upstream_verified=False,
                )
            except (MediaUnavailable, AccessError, NotFoundError, ValueError) as error:
                item["reason"] = str(error)
            scenarios.append(item)
        return {
            "scenarios": scenarios,
            "limits": {
                "upload_bytes": UPLOAD_LIMIT,
                "download_bytes": min(DOWNLOAD_LIMIT, grant.get("max_download_bytes", DOWNLOAD_LIMIT)),
            },
            "billing": "Reported tokens when available; otherwise conservative estimated budget units. No price claim or paid probe.",
        }

    capabilities = health

    def _path(self, row):
        path = self.root / stable(row["tenant_id"])[:24] / stable(row["owner_id"])[:24] / row["id"]
        if not path.resolve().is_relative_to(self.root):
            raise AccessError("Media storage boundary is invalid")
        parent = path
        while parent != self.root.parent:
            if parent.is_symlink():
                raise AccessError("Media storage boundary is invalid")
            parent = parent.parent
        return path

    @staticmethod
    def _public_asset(row):
        return {
            **{
                key: row.get(key)
                for key in (
                    "id",
                    "session_id",
                    "task_id",
                    "name",
                    "content_type",
                    "bytes",
                    "sha256",
                    "status",
                )
            },
            "download_url": BASE + "/assets/" + row["id"] + "/content",
        }

    def _write_asset(self, actor, session_id, raw, mime, name, *, job=None, identifier=None):
        if len(raw) > DOWNLOAD_LIMIT or not _valid_bytes(raw, mime):
            raise ValueError("Media content type, signature or size is invalid")
        identifier = identifier or uuid.uuid4().hex
        with self.store._transaction() as c:
            self.service.lock(c, actor, "media-asset:" + identifier)
            self._authority(actor, job or {"session_id": session_id}, c=c, execute=bool(job))
            if job:
                current = self._owned(actor, JOBS, job["id"], c)
                if current["status"] == "cancelled":
                    raise AccessError("Media job was cancelled")
            asset_data = {
                "session_id": session_id,
                "job_id": job["id"] if job else None,
                "media_kind": job.get("media_kind") if job else None,
                "provider_id": job.get("provider_id") if job else None,
                "grant_id": job.get("grant_id") if job else None,
                "grant_digest": job.get("grant_digest") if job else None,
                "reference_sources": job.get("reference_sources", []) if job else [],
                "name": name,
                "content_type": mime,
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "status": "writing",
            }
            previous = c.execute(
                "SELECT id FROM documents WHERE kind=? AND id=?", (ASSETS, identifier)
            ).fetchone()
            if previous:
                row = self._owned(actor, ASSETS, identifier, c)
                if any(
                    row.get(key) != asset_data.get(key)
                    for key in ("session_id", "job_id", "sha256", "bytes", "content_type", "name")
                ):
                    raise ConflictError("This media file intent is bound to different content")
                if row["status"] == "ready":
                    return row
            else:
                row = self.store._create(
                    c, ASSETS, asset_data, actor, "private", job.get("task_id") if job else None, identifier
                )
        path = self._path(row)
        path.parent.mkdir(parents=True, exist_ok=True)
        # An intent is durable before private bytes are written. Rename is atomic.
        temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".part")
        try:
            with temp.open("xb") as stream:
                os.chmod(temp, 0o600)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
            with self.store._transaction() as c:
                self._authority(actor, job or {"session_id": session_id}, c=c, execute=bool(job))
                if job and self._owned(actor, JOBS, job["id"], c)["status"] == "cancelled":
                    raise AccessError("Media job was cancelled")
                return self.store._update(
                    c, self._owned(actor, ASSETS, identifier, c), actor, {"status": "ready"}
                )
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        finally:
            temp.unlink(missing_ok=True)

    def upload(self, actor, session_id, name, raw, mime, key):
        self._key(key)
        self._authority(actor, {"session_id": session_id, "kind": "audio.transcribe"})
        mime = _mime(mime)
        if not mime.startswith(("audio/", "image/")) or len(raw) > UPLOAD_LIMIT:
            raise ValueError("Upload must be a supported bounded audio or image file")
        if not isinstance(name, str) or not name or len(name) > 200 or re.search(r"[\x00-\x1f/\\]", name):
            raise ValueError("Media filename is invalid")
        identifier = stable("media-upload", actor.tenant_id, actor.user_id, session_id, key)
        digest = hashlib.sha256(raw).hexdigest()
        try:
            old = self._owned(actor, ASSETS, identifier)
            if (old["sha256"], old["name"], old["content_type"]) != (digest, name, mime):
                raise ConflictError("This upload key is bound to different content")
            if old["status"] == "ready":
                return self._public_asset(old)
        except NotFoundError:
            pass
        return self._public_asset(
            self._write_asset(actor, session_id, raw, mime, name, identifier=identifier)
        )

    def asset(self, actor, identifier):
        row = self._owned(actor, ASSETS, identifier)
        self._authority(actor, row)
        if row.get("job_id"):
            job = self._owned(actor, JOBS, row["job_id"])
            self._authority(actor, job)
            if job["status"] != "completed":
                raise AccessError("Media result is not available")
        if row["status"] != "ready":
            raise ConflictError("Media file has not finished saving")
        path = self._path(row)
        if not path.is_file() or path.stat().st_size != row["bytes"]:
            raise NotFoundError("Media file is unavailable")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != row["sha256"]:
            raise AccessError("Media file integrity check failed")
        return row, raw

    def _public(self, actor, row):
        fields = (
            "id",
            "session_id",
            "task_id",
            "status",
            "error",
            "text",
            "provider_id",
            "model",
            "protocol",
            "created_at",
            "updated_at",
            "request_sent",
            "accounting_status",
            "charged_tokens",
            "upstream_status",
            "cancellation_note",
        )
        result = {**{key: row.get(key) for key in fields}, "kind": row["media_kind"]}
        result["assets"] = []
        if row["status"] == "completed":
            result["assets"] = [
                self._public_asset(self._owned(actor, ASSETS, identifier))
                for identifier in row.get("asset_ids", [])
            ]
        return result

    def get(self, actor, identifier):
        row = self._owned(actor, JOBS, identifier)
        self._authority(actor, row)
        if row["status"] == "running" and row.get("lease_until", 0) < time.time():
            row = self._finish(
                actor,
                row,
                "unknown",
                error="Execution ended without a durable provider receipt; generation will not be repeated",
            )
        return self._public(actor, row)

    def list(self, actor, session_id):
        self._authority(actor, {"session_id": session_id})
        result = []
        with self.store._read_snapshot() as c:
            rows = self.service._rows(c, actor, JOBS, session_id=session_id)
        for row in reversed(rows[-200:]):
            try:
                result.append(self.get(actor, row["id"]))
            except (AccessError, NotFoundError):
                continue
        return {"items": result}

    @staticmethod
    def _body(body):
        if not isinstance(body, dict) or set(body) - {
            "session_id",
            "kind",
            "prompt",
            "input_asset_id",
            "voice",
            "size",
            "seconds",
            "aspect_ratio",
            "reference_sources",
        }:
            raise ValueError("Media request contains unsupported fields")
        if not isinstance(body.get("session_id"), str) or body.get("kind") not in KINDS:
            raise ValueError("Media requires session_id and a supported kind")
        data = {
            "session_id": body["session_id"],
            "kind": body["kind"],
            "prompt": body.get("prompt", ""),
            "reference_sources": body.get("reference_sources", []),
        }
        if not isinstance(data["prompt"], str) or len(data["prompt"]) > (
            4096 if data["kind"] == "audio.speak" else 16000
        ):
            raise ValueError("Media prompt is too long or invalid")
        if data["kind"] != "audio.transcribe" and not data["prompt"].strip():
            raise ValueError("Media prompt is required")
        refs = data["reference_sources"]
        if not isinstance(refs, list) or len(refs) > 128 or len(canonical(refs).encode()) > 65536:
            raise ValueError("Media source references exceed the allowed size")
        if data["kind"] == "audio.transcribe":
            if not isinstance(body.get("input_asset_id"), str):
                raise ValueError("Transcription requires an uploaded input_asset_id")
            data["input_asset_id"] = body["input_asset_id"]
        if data["kind"] == "audio.speak":
            data["voice"] = body.get("voice", "alloy")
            if data["voice"] not in VOICES:
                raise ValueError("Select a supported built-in voice")
        if data["kind"] == "image.generate":
            data["size"] = body.get("size", "1024x1024")
            if data["size"] not in {
                "1024x1024",
                "1024x1536",
                "1536x1024",
                "1024x1792",
                "1792x1024",
                "512x512",
                "256x256",
                "auto",
            }:
                raise ValueError("Image size is unsupported")
        if data["kind"] == "video.generate":
            seconds = body.get("seconds", 4)
            if isinstance(seconds, str) and re.fullmatch(r"[0-9]{1,2}", seconds):
                seconds = int(seconds)
            if type(seconds) is not int or not 3 <= seconds <= 15:
                raise ValueError("Video duration must be between 3 and 15 whole seconds")
            data.update(seconds=seconds, aspect_ratio=body.get("aspect_ratio", "16:9"))
            if data["aspect_ratio"] not in {"16:9", "9:16"}:
                raise ValueError("Video aspect ratio must be 16:9 or 9:16")
        # Irrelevant fields are rejected so an idempotency key binds exactly one operation.
        if set(body) - set(data):
            raise ValueError("Media request includes fields irrelevant to this operation")
        return data

    def prepare(self, actor, body, key):
        """Persist the owner-bound operation and task without contacting a provider."""
        self._key(key)
        data = self._body(body)
        self.service.features.validate_context_sources(actor, data["reference_sources"])
        identifier = stable("media-job", actor.tenant_id, actor.user_id, key)
        with self.store._transaction() as c:
            self.service.lock(c, actor, "media-job:" + identifier)
            session, profile, grant = self._authority(actor, data, c=c)
            old = c.execute("SELECT id FROM documents WHERE kind=? AND id=?", (JOBS, identifier)).fetchone()
            if old:
                row = self._owned(actor, JOBS, identifier, c)
                if row["fingerprint"] != stable(data):
                    raise ConflictError("This key is bound to another media generation")
                self._authority(actor, row, c=c)
                return self._public(actor, row)
            provider, protocol, _base = self._connection(actor, session, profile, data["kind"], c=c)
            if data.get("input_asset_id"):
                asset = self._owned(actor, ASSETS, data["input_asset_id"], c)
                if (
                    asset["session_id"] != session["id"]
                    or not asset["content_type"].startswith("audio/")
                    or asset["status"] != "ready"
                ):
                    raise AccessError("Transcription input must be a private audio upload in this session")
            estimate = len(data["prompt"].encode()) + (131072 if data["kind"] == "video.generate" else 32768)
            if data.get("input_asset_id"):
                estimate += asset["bytes"]
            _, fields = initial_task_record(
                TaskCreate(
                    title=data["kind"] + ": " + (data["prompt"][:140] or "uploaded audio"),
                    goal=data["prompt"] or "Transcribe private uploaded audio",
                    grant_id=session["grant_id"],
                    provider_id=provider["id"],
                ),
                extra={
                    "execution_engine": "assistant_media",
                    "assistant_session_id": session["id"],
                    "max_steps": 1,
                },
            )
            task = self.store._create(c, "tasks", fields, actor, "private", None)
            row = self.store._create(
                c,
                JOBS,
                {
                    **{k: v for k, v in data.items() if k != "kind"},
                    "media_kind": data["kind"],
                    "fingerprint": stable(data),
                    "provider_id": provider["id"],
                    "provider_version": provider["version"],
                    "model": provider["model"],
                    "grant_id": grant["id"],
                    "task_fence": {
                        key: task.get(key)
                        for key in (
                            "grant_id",
                            "provider_id",
                            "lease_epoch",
                            "goal_version",
                            "policy_version",
                        )
                    },
                    "protocol": protocol,
                    "status": "prepared",
                    "request_sent": False,
                    "grant_digest": grant_digest(grant),
                    "reservation_id": stable("media-reservation", identifier),
                    "estimate": estimate,
                    "asset_ids": [],
                    "text": None,
                    "error": None,
                    "upstream_id": None,
                    "lease_until": 0,
                },
                actor,
                "private",
                task["id"],
                identifier,
            )
            # Both objects become visible in this same commit. Linking after the
            # job exists lets the Store fail closed for missing source receipts.
            self.store._update(c, task, actor, {"assistant_media_job_id": identifier})
            self.service._emit(
                c,
                actor,
                session,
                "assistant.media_state",
                {"media_job_id": identifier, "task_id": task["id"], "status": "prepared"},
            )
        return self._public(actor, row)

    def execute_prepared(self, actor, identifier):
        """Only a durable unsent intent is dispatchable; claims fence concurrent runners."""
        row = self._owned(actor, JOBS, identifier)
        if row["status"] != "prepared" or row.get("request_sent"):
            self._authority(actor, row)
            return self._public(actor, row)
        return self._execute(actor, row)

    def create(self, actor, body, key):
        receipt = self.prepare(actor, body, key)
        return self.execute_prepared(actor, receipt["id"]) if receipt["status"] == "prepared" else receipt

    def reconcile(self, actor, *, limit=20):
        """Bounded crash audit, with no provider calls and no resubmission of effects.

        Unsent prepared jobs remain resumable through the explicit refresh endpoint.
        """
        count = 0
        # Accounting-only audit explicitly scopes tenant and owner. Public source
        # gates must not strand a reservation when its context was later revoked.
        for row in self.store.system_query(
            JOBS,
            actor.tenant_id,
            filters={"owner_id": actor.user_id, "status": "running", "lease_until": ("lt", time.time())},
            limit=min(max(limit, 1), 200),
        ):
            if (
                row["owner_id"] == actor.user_id
                and row["status"] == "running"
                and row.get("lease_until", 0) < time.time()
            ):
                self._finish(
                    actor,
                    row,
                    "unknown",
                    error="Execution expired without a durable receipt; generation will not be repeated",
                )
                count += 1
        return {"reconciled": count}

    def _reload(self, actor, row, *, execute=True):
        _session, _profile, grant = self._authority(actor, row, execute=execute)
        provider = self.service._provider(actor, row["provider_id"])
        if provider["version"] != row["provider_version"]:
            raise ConflictError("Media provider changed after this intent; create a new generation")
        return provider, grant

    def _save(self, actor, identifier, changes, *, allow_cancelled=False):
        with self.store._transaction() as c:
            self._receipt_lock(c, actor, identifier)
            row = self._receipt(actor, JOBS, identifier, c)
            if row["status"] == "cancelled" and not allow_cancelled:
                raise AccessError("Media job was cancelled")
            return self.store._update(c, row, actor, changes)

    def _settle(self, actor, row, amount, accounting):
        try:
            self.store.get("reservations", row["reservation_id"], actor)
        except (AccessError, NotFoundError):
            # Settlement itself authorizes by reservation owner after source revocation.
            with self.store._read_snapshot() as c:
                record = c.execute(
                    "SELECT id FROM documents WHERE kind='reservations' AND id=?", (row["reservation_id"],)
                ).fetchone()
            if not record:
                return None
        return self.store.settle_budget(
            actor,
            row["reservation_id"],
            amount,
            receipt={
                "provider_id": row["provider_id"],
                "scenario": row["media_kind"],
                "accounting_status": accounting,
                "estimated": accounting != "reported",
                "charged_tokens": amount,
                "request_sent": bool(row.get("request_sent")),
                "stream_completed": row["status"] == "completed",
                "dispatch_state": row["status"].upper(),
            },
        )

    def _finish(self, actor, row, status, *, error=None, tokens=None, changes=None):
        # Uncertain and cancelled requests retain a conservative charge; a rejection
        # or a pre-dispatch denial can release the whole reservation.
        amount = (
            tokens
            if type(tokens) is int and tokens >= 0
            else row["estimate"]
            if row.get("request_sent")
            else 0
        )
        accounting = (
            "reported"
            if tokens is not None
            else "unknown"
            if status in {"unknown", "cancelled"} and row.get("request_sent")
            else "estimated"
        )
        with self.store._transaction() as c:
            self._receipt_lock(c, actor, row["id"])
            current = self._receipt(actor, JOBS, row["id"], c)
            if current["status"] in TERMINAL:
                row = current
            else:
                row = self.store._update(
                    c,
                    current,
                    actor,
                    {
                        "status": status,
                        "error": error,
                        "charged_tokens": amount,
                        "accounting_status": accounting,
                        **(changes or {}),
                    },
                )
                task = self._receipt(actor, "tasks", row["task_id"], c)
                self.store._update(
                    c,
                    task,
                    actor,
                    {
                        "status": "completed"
                        if status == "completed"
                        else "cancelled"
                        if status == "cancelled"
                        else "failed",
                        "last_error": error,
                    },
                )
                # A context may have been revoked while bytes were in flight. Keep
                # only a state event here; it is filtered by the normal session gate.
                self.store._event(
                    c,
                    actor,
                    row["task_id"],
                    "assistant.media_state",
                    {
                        "session_id": row["session_id"],
                        "media_job_id": row["id"],
                        "task_id": row["task_id"],
                        "status": row["status"],
                    },
                    source_kind="assistant_sessions",
                    source_id=row["session_id"],
                )
        settled = self._settle(
            actor, row, row.get("charged_tokens", amount), row.get("accounting_status", accounting)
        )
        if settled and settled["actual_tokens"] != row.get("charged_tokens"):
            row = self._save(
                actor, row["id"], {"charged_tokens": settled["actual_tokens"]}, allow_cancelled=True
            )
        return row

    def cancel(self, actor, identifier):
        row = self._owned(actor, JOBS, identifier)
        self._authority(actor, row)
        if row["status"] not in TERMINAL:
            row = self._finish(
                actor,
                row,
                "cancelled",
                changes={
                    "cancellation_note": "Local delivery cancelled. The provider may still finish and charge a request already sent; it will not be repeated."
                },
            )
        return self._public(actor, row)

    def _request(self, actor, row, method, resource, *, payload=None, multipart=None, binary=False):
        provider, grant = self._reload(actor, row)
        url = self._base(provider, row["protocol"]) + "/" + resource
        key = self.service.vault.open(provider["api_key"]) if provider.get("api_key") else ""
        headers = (
            {"x-goog-api-key": key, "Api-Revision": "2026-05-20"}
            if row["protocol"] == "gemini-interactions"
            else {"Authorization": "Bearer " + key}
        )
        if method == "POST":
            headers["Idempotency-Key"] = row["id"]
        maximum = (
            min(DOWNLOAD_LIMIT, grant.get("max_download_bytes", DOWNLOAD_LIMIT)) if binary else JSON_LIMIT
        )
        timeout = min(provider.get("timeout_seconds", 120), 600)
        deadline = time.monotonic() + timeout
        try:
            with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:  # noqa: SIM117 - explicit transport and response lifetimes
                with client.stream(
                    method,
                    url,
                    headers=headers,
                    **({"json": payload} if payload is not None else {}),
                    **(multipart or {}),
                ) as response:
                    if response.status_code >= 300:
                        raise MediaTransportError(
                            "Media provider returned HTTP " + str(response.status_code),
                            rejected=400 <= response.status_code < 500
                            and response.status_code not in {408, 409},
                        )
                    response_mime = _mime(response.headers.get("content-type"))
                    if (
                        not binary
                        and response_mime != "application/json"
                        and not response_mime.endswith("+json")
                    ):
                        raise MediaTransportError("Media provider returned an invalid Content-Type")
                    length = response.headers.get("content-length")
                    if length and (not length.isdigit() or int(length) > maximum):
                        raise MediaTransportError("Media response exceeds the configured byte limit")
                    raw = bytearray()
                    for chunk in response.iter_bytes(65536):
                        if time.monotonic() > deadline:
                            raise MediaTransportError("Media request exceeded its time limit")
                        self._reload(actor, row)
                        if self._owned(actor, JOBS, row["id"])["status"] == "cancelled":
                            raise AccessError("Media job was cancelled")
                        raw.extend(chunk)
                        if len(raw) > maximum:
                            raise MediaTransportError("Media response exceeds the configured byte limit")
                    self._reload(actor, row)
                    return bytes(raw), _mime(response.headers.get("content-type"))
        except httpx.HTTPError as error:
            raise MediaTransportError(
                "Media transport failed: " + type(error).__name__,
                sent=not isinstance(
                    error, (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol)
                ),
            ) from None

    def _external_asset(self, actor, row, url):
        """Pin DNS and never carry provider credentials to returned asset URLs."""
        provider, grant = self._reload(actor, row)
        try:
            parsed = urlsplit(url)
            port = parsed.port or 443
            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.fragment
            ):
                raise ValueError("Invalid upstream asset URL")
            provider_host = urlsplit(provider["base_url"]).hostname
            if parsed.hostname != provider_host and not any(
                host_matches(parsed.hostname, domain) for domain in grant.get("domains", [])
            ):
                raise AccessError("Upstream media asset host is outside the authorization")
            addresses = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
            ips = {item[4][0] for item in addresses}
            if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):
                raise AccessError("Upstream media assets must resolve to public addresses")
            address = min(ips, key=lambda value: ":" in value)
        except (ValueError, OSError):
            raise AccessError("Upstream media asset URL is invalid or unavailable") from None
        limit = min(DOWNLOAD_LIMIT, grant.get("max_download_bytes", DOWNLOAD_LIMIT))
        deadline = time.monotonic() + 30
        with httpx.Client(timeout=30, trust_env=False, follow_redirects=False) as client:  # noqa: SIM117 - explicit transport and response lifetimes
            with client.stream(
                "GET",
                httpx.URL(url).copy_with(host=address),
                headers={"Host": parsed.netloc},
                extensions={"sni_hostname": parsed.hostname},
            ) as response:
                if response.status_code != 200:
                    raise MediaTransportError(
                        "Upstream asset download failed; generation will not be repeated"
                    )
                raw = bytearray()
                for chunk in response.iter_bytes(65536):
                    if time.monotonic() > deadline:
                        raise MediaTransportError("Upstream media asset exceeded its time limit")
                    self._reload(actor, row)
                    raw.extend(chunk)
                    if len(raw) > limit:
                        raise MediaTransportError("Upstream asset exceeds the download limit")
                return bytes(raw), _mime(response.headers.get("content-type"))

    @staticmethod
    def _json(raw):
        try:
            value = json.loads(raw)
        except (ValueError, UnicodeError):
            raise MediaTransportError("Media provider returned invalid JSON") from None
        if not isinstance(value, dict):
            raise MediaTransportError("Media provider returned invalid JSON shape")
        return value

    @staticmethod
    def _tokens(raw):
        usage = raw.get("usage") or {}
        total = usage.get("total_tokens") if isinstance(usage, dict) else None
        return total if type(total) is int and total >= 0 else None

    @staticmethod
    def _base64(value, maximum=DOWNLOAD_LIMIT):
        if not isinstance(value, str) or len(value) > (maximum + 2) // 3 * 4:
            raise MediaTransportError("Media base64 exceeds the size limit")
        try:
            raw = base64.b64decode(value, validate=True)
        except (ValueError, binascii.Error):
            raise MediaTransportError("Media provider returned invalid base64") from None
        if not raw or len(raw) > maximum:
            raise MediaTransportError("Media data exceeds the size limit")
        return raw

    def _execute(self, actor, row):
        observed_tokens = None
        try:
            provider, grant = self._reload(actor, row)
            self.store.reserve_budget(
                actor,
                row["task_id"],
                grant["id"],
                row["reservation_id"],
                row["estimate"],
                time.time() + 86400,
            )
            with self.store._transaction() as c:
                self.service.lock(c, actor, "media-job:" + row["id"])
                current = self._owned(actor, JOBS, row["id"], c)
                self._authority(actor, current, c=c, execute=True)
                if current["status"] != "prepared":
                    return self._public(actor, current)
                row = self.store._update(
                    c,
                    current,
                    actor,
                    {
                        "status": "running",
                        "request_sent": True,
                        "lease_until": time.time() + provider.get("timeout_seconds", 120) + 60,
                    },
                )
                task = self.store._get(c, "tasks", row["task_id"], actor)
                self.store._update(c, task, actor, {"status": "running"})
            kind = row["media_kind"]
            payload = {"model": provider["model"]}
            if kind == "image.generate":
                payload.update(prompt=row["prompt"], n=1, size=row["size"])
                if provider["model"].startswith("gpt-image"):
                    payload["output_format"] = "png"
                else:
                    payload["response_format"] = "b64_json"
                raw, _ = self._request(actor, row, "POST", "images/generations", payload=payload)
                result = self._json(raw)
                observed_tokens = self._tokens(result)
                entries = result.get("data")
                if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict):
                    raise MediaTransportError("Image provider returned no single image")
                entry = entries[0]
                if entry.get("b64_json"):
                    blob = self._base64(
                        entry["b64_json"],
                        min(DOWNLOAD_LIMIT, grant.get("max_download_bytes", DOWNLOAD_LIMIT)),
                    )
                    mime = image_type(blob)
                elif entry.get("url"):
                    blob, mime = self._external_asset(actor, row, entry["url"])
                else:
                    raise MediaTransportError("Image provider returned no image bytes")
                asset = self._write_asset(
                    actor, row["session_id"], blob, mime, "generated" + CONTENT.get(mime, ".bin"), job=row
                )
                row = self._finish(
                    actor, row, "completed", tokens=self._tokens(result), changes={"asset_ids": [asset["id"]]}
                )
            elif kind == "audio.speak":
                payload.update(input=row["prompt"], voice=row["voice"], response_format="mp3")
                raw, mime = self._request(actor, row, "POST", "audio/speech", payload=payload, binary=True)
                if mime not in {"audio/mpeg", "audio/mp3"}:
                    raise MediaTransportError("Speech provider returned an unsupported Content-Type")
                asset = self._write_asset(actor, row["session_id"], raw, mime, "speech.mp3", job=row)
                row = self._finish(actor, row, "completed", changes={"asset_ids": [asset["id"]]})
            elif kind == "audio.transcribe":
                source, blob = self.asset(actor, row["input_asset_id"])
                raw, _ = self._request(
                    actor,
                    row,
                    "POST",
                    "audio/transcriptions",
                    multipart={
                        "data": {"model": provider["model"], "response_format": "json"},
                        "files": {"file": (source["name"], blob, source["content_type"])},
                    },
                )
                result = self._json(raw)
                observed_tokens = self._tokens(result)
                text = result.get("text")
                if not isinstance(text, str) or len(text.encode()) > 1024 * 1024:
                    raise MediaTransportError("Transcription provider returned invalid text")
                assets = []
                if text:
                    assets = [
                        self._write_asset(
                            actor, row["session_id"], text.encode(), "text/plain", "transcript.txt", job=row
                        )["id"]
                    ]
                row = self._finish(
                    actor,
                    row,
                    "completed",
                    tokens=self._tokens(result),
                    changes={"text": text, "asset_ids": assets},
                )
            else:
                payload.update(
                    input=row["prompt"],
                    background=True,
                    store=True,
                    response_format={
                        "type": "video",
                        "duration": str(row["seconds"]) + "s",
                        "aspect_ratio": row["aspect_ratio"],
                    },
                )
                raw, _ = self._request(actor, row, "POST", "interactions", payload=payload)
                result = self._json(raw)
                observed_tokens = self._tokens(result)
                identifier = result.get("id")
                if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,512}", identifier):
                    raise MediaTransportError("Video provider returned an invalid interaction identifier")
                row = self._save(
                    actor,
                    row["id"],
                    {
                        "upstream_id": identifier,
                        "status": "waiting_provider",
                        "upstream_status": result.get("status"),
                    },
                )
                row = self._video_result(actor, row, result)
        except (AccessError, NotFoundError, ConflictError, ValueError, MediaTransportError, OSError) as error:
            if isinstance(error, MediaTransportError) and not error.sent:
                row = self._save(actor, row["id"], {"request_sent": False}, allow_cancelled=True)
            rejected = isinstance(error, MediaTransportError) and error.rejected
            row = self._finish(
                actor,
                row,
                "failed" if rejected or not row.get("request_sent") else "unknown",
                error=str(error)[:400],
                tokens=0 if rejected or not row.get("request_sent") else observed_tokens,
            )
        self._authority(actor, row)
        return self._public(actor, row)

    def _video_result(self, actor, row, result):
        status = result.get("status")
        if status in {"in_progress", "queued"}:
            return row
        if status in {"failed", "cancelled"}:
            return self._finish(
                actor, row, "failed", error="Video provider reported " + status, tokens=self._tokens(result)
            )
        if status != "completed":
            raise MediaTransportError("Video provider returned an unknown interaction status")
        steps = result.get("steps")
        if not isinstance(steps, list) or any(
            not isinstance(step, dict) or not isinstance(step.get("content", []), list) for step in steps
        ):
            raise MediaTransportError("Video provider returned invalid output steps")
        videos = [
            block
            for step in steps
            if step.get("type") == "model_output"
            for block in step.get("content", [])
            if isinstance(block, dict) and block.get("type") == "video"
        ]
        if len(videos) != 1 or videos[0].get("mime_type") != "video/mp4":
            raise MediaTransportError("Video provider returned no single MP4 output")
        _, _, grant = self._authority(actor, row, execute=True)
        blob = self._base64(
            videos[0].get("data"), min(DOWNLOAD_LIMIT, grant.get("max_download_bytes", DOWNLOAD_LIMIT))
        )
        asset = self._write_asset(actor, row["session_id"], blob, "video/mp4", "generated.mp4", job=row)
        return self._finish(
            actor,
            row,
            "completed",
            tokens=self._tokens(result),
            changes={"asset_ids": [asset["id"]], "upstream_status": "completed"},
        )

    def refresh(self, actor, identifier):
        row = self._owned(actor, JOBS, identifier)
        self._authority(actor, row)
        if row["status"] != "waiting_provider" or not row.get("upstream_id"):
            return self._public(actor, row)
        with self.store._transaction() as c:
            self.service.lock(c, actor, "media-job:" + identifier)
            current = self._owned(actor, JOBS, identifier, c)
            if current["status"] != "waiting_provider" or current.get("refresh_until", 0) > time.time():
                return self._public(actor, current)
            row = self.store._update(c, current, actor, {"refresh_until": time.time() + 660})
        # GET only. The original effect is never re-submitted even after a timeout.
        try:
            raw, _ = self._request(actor, row, "GET", "interactions/" + row["upstream_id"])
            result = self._json(raw)
            if result.get("id") != row["upstream_id"]:
                raise MediaTransportError("Video provider changed the interaction identifier")
            row = self._video_result(actor, row, result)
        except (MediaTransportError, OSError) as error:
            row = self._save(actor, row["id"], {"error": str(error)[:400]})
        finally:
            row = self._save(actor, row["id"], {"refresh_until": 0}, allow_cancelled=True)
        self._authority(actor, row)
        return self._public(actor, row)
