"""Private durable attachment metadata and bounded content, in the owner database."""

import base64
import hashlib
import json
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager
    from sqlite3 import Connection, Row

from .errors import BridgeError
from .media import MAX_CACHE, MAX_MEDIA, MAX_STAGE, image_preview, safe_name

MEDIA_ERRORS = {"media_key_invalid", "media_invalid", "media_endpoint_rejected", "media_too_large",
                "media_timeout", "media_http_error", "media_http_rejected", "media_network_failed", "media_decryption_failed",
                "media_image_invalid", "media_cache_full", "media_failed", "media_upload_failed",
                "media_cancelled", "media_interrupted"}


def media_identity(ref):
    if ref.get("error") or not ref.get("url"):
        return None
    return (ref.get("kind"),ref.get("url"),ref.get("key"),safe_name(ref.get("name")))


class AttachmentStore:
    """Mixin hosted by Store's one connection and reentrant lock.

    Owner checks and transactions belong to the host; this mixin does not
    initialize a database or commit independently of a larger Store operation.
    """

    if TYPE_CHECKING:
        db: Connection
        lock: AbstractContextManager[object]
        clock: Callable[[], float]

        def _binding(self) -> Row: ...
        def _message(self, message_id: str, binding: Row) -> Row: ...
        def _transaction(self) -> AbstractContextManager[None]: ...

    def _cache_room(self, size):
        total = self.db.execute("SELECT COALESCE(SUM(length(data)),0) FROM attachments").fetchone()[0]
        total += self.db.execute("SELECT COALESCE(SUM(length(data)),0) FROM attachment_uploads").fetchone()[0]
        if size > MAX_MEDIA or total + size > getattr(self,"media_policy",{}).get("cache_mib",MAX_CACHE//1048576)*1048576:
            raise BridgeError("media_cache_full")

    def _ingest_attachments(self, binding, message_id, refs):
        seen=set()
        for index, ref in enumerate(refs):
            identity=media_identity(ref)
            if identity is not None:
                if identity in seen:continue
                seen.add(identity)
            aid = "att_" + hashlib.sha256((message_id + ":" + str(index)).encode()).hexdigest()
            error = ref.get("error")
            error = error if error in MEDIA_ERRORS else "media_invalid" if error else None
            self.db.execute("""INSERT INTO attachments
                (id,account,peer,message_id,kind,name,descriptor,status,error,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)""", (aid, binding["id"], binding["owner"], message_id,
                ref["kind"], safe_name(ref.get("name")), json.dumps(ref), "failed" if error else "pending", error,self.clock()))

    def attachment_metadata(self, message_id):
        with self.lock:
            binding = self._binding()
            self._message(message_id, binding)
            return [dict(r) for r in self.db.execute("""
                SELECT id AS attachment_id,kind,name,status,error,length(data) AS size,
                       CASE WHEN message_id=? THEN 'current' ELSE 'linked' END AS source
                FROM attachments WHERE account=? AND peer=? AND
                (message_id=? OR id IN (SELECT attachment_id FROM attachment_links WHERE message_id=?))
                ORDER BY source,rowid""", (message_id, binding["id"], binding["owner"], message_id, message_id))]

    def _attachment(self, attachment_id):
        binding = self._binding()
        row = self.db.execute("SELECT * FROM attachments WHERE id=? AND account=? AND peer=?",
                              (attachment_id, binding["id"], binding["owner"])).fetchone()
        if row is None:
            raise BridgeError("unknown_owner_attachment")
        return row

    def read_attachment(self, attachment_id):
        with self.lock:
            row = self._attachment(attachment_id)
            if row["status"] != "ready":
                raise BridgeError(row["error"] or ("attachment_expired" if row["status"] == "expired" else "attachment_pending"))
            return {key: row[key] for key in ("id", "kind", "name", "data")}

    def next_attachment(self):
        with self._transaction():
            binding = self._binding()
            if not binding["enabled"] or binding["status"] != "ready":
                return None
            row = self.db.execute("""SELECT a.id,a.descriptor FROM attachments a
                WHERE a.account=? AND a.peer=? AND a.status='pending' AND a.attempts<3
                AND a.next_attempt<=? ORDER BY a.rowid LIMIT 1""",
                (binding["id"], binding["owner"], self.clock())).fetchone()
            if row is None:
                return None
            self.db.execute("UPDATE attachments SET attempts=attempts+1,status='downloading' WHERE id=?", (row["id"],))
            return dict(row)

    def finish_attachment(self, attachment_id, data):
        with self._transaction():
            self._attachment(attachment_id)
            self._cache_room(len(data))
            self.db.execute("UPDATE attachments SET data=?,status='ready',error=NULL WHERE id=?", (data, attachment_id))

    def fail_attachment(self, attachment_id, error):
        error = error if error in MEDIA_ERRORS else "media_failed"
        with self._transaction():
            row = self._attachment(attachment_id)
            if error == 'media_cancelled':
                # Only an active inbound GET claim can surrender its reserved
                # attempt. Completed and independently failed rows stay intact.
                if row['status'] == 'downloading':
                    self.db.execute("""UPDATE attachments SET status='pending',error=?,
                        attempts=MAX(0,attempts-1),next_attempt=? WHERE id=?""",
                        (error, self.clock(), attachment_id))
                return
            retry = error in {"media_timeout", "media_network_failed", "media_http_error"} and row["attempts"] < 3
            self.db.execute("UPDATE attachments SET status=?,error=?,next_attempt=? WHERE id=?",
                            ("pending" if retry else "failed", error, self.clock() + 5 * 2 ** row["attempts"], attachment_id))

    def stage_attachment(self, data_base64, kind, name, upload_id=None, offset=0, final=True):
        requested_kind = kind
        if kind not in ("auto", "image", "file", "video", "voice") or not isinstance(data_base64, str) or len(data_base64) > ((MAX_STAGE + 2) // 3) * 4:
            raise BridgeError("media_invalid")
        try:
            data = base64.b64decode(data_base64, validate=True)
        except (ValueError, TypeError):
            raise BridgeError("media_invalid") from None
        if not data or len(data) > MAX_STAGE:
            raise BridgeError("media_too_large")
        name = safe_name(name)
        with self._transaction():
            binding = self._binding()
            if upload_id is not None:
                if not isinstance(upload_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", upload_id) or type(offset) is not int or offset < 0 or type(final) is not bool:
                    raise BridgeError("media_invalid")
                uid = hashlib.sha256(json.dumps([binding["id"], binding["owner"], upload_id]).encode()).hexdigest()
                completed = self.db.execute("SELECT * FROM completed_uploads WHERE id=?", (uid,)).fetchone()
                if completed:
                    if not final or completed["kind"] != kind or completed["name"] != name or completed["offset"] != offset or completed["digest"] != hashlib.sha256(data).hexdigest():
                        raise BridgeError("upload_conflict")
                    existing = self.read_attachment(completed["attachment_id"])
                    return {"attachment_id": existing["id"], "kind": existing["kind"], "name": name, "size": len(existing["data"])}
                final_digest = hashlib.sha256(data).hexdigest()
                row = self.db.execute("SELECT * FROM attachment_uploads WHERE id=?", (uid,)).fetchone()
                previous = row["data"] if row else b""
                if row and (row["kind"] != kind or row["name"] != name):
                    raise BridgeError("upload_conflict")
                if offset > len(previous) or offset + len(data) > MAX_MEDIA:
                    raise BridgeError("upload_offset_invalid")
                if offset < len(previous):
                    if previous[offset:offset + len(data)] != data:
                        raise BridgeError("upload_conflict")
                    combined = previous
                else:
                    self._cache_room(len(data))
                    combined = previous + data
                self.db.execute("INSERT INTO attachment_uploads VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data,updated=excluded.updated",
                                (uid, binding["id"], binding["owner"], kind, name, combined, self.clock()))
                if not final:
                    return {"upload_id": upload_id, "next_offset": len(combined), "complete": False}
                data = combined
                self.db.execute("DELETE FROM attachment_uploads WHERE id=?", (uid,))
            elif offset or not final:
                raise BridgeError("upload_id_required")
            result = self._save_staged(binding, data, kind, name)
            if upload_id is not None:
                self.db.execute("INSERT INTO completed_uploads VALUES(?,?,?,?,?,?)",
                                (uid, requested_kind, name, offset, final_digest, result["attachment_id"]))
            return result

    def stage_import(self, data, kind, name):
        """Full local bytes need one atomic write, no resumable upload state."""
        if kind not in ("auto", "image", "file", "video", "voice"):
            raise BridgeError("media_invalid")
        if not data or len(data) > MAX_MEDIA:
            raise BridgeError("media_too_large")
        with self._transaction():
            return self._save_staged(self._binding(), data, kind, safe_name(name))

    def _save_staged(self, binding, data, kind, name):
        if kind == "auto":
            from .artifacts import detect_kind
            kind = detect_kind(data,name)
        if kind == "image":
            image_preview(data)
        digest = hashlib.sha256(json.dumps([binding["id"], binding["owner"], kind, name]).encode())
        digest.update(data)
        aid = "att_" + digest.hexdigest()
        if not self.db.execute("SELECT 1 FROM attachments WHERE id=?", (aid,)).fetchone():
            self._cache_room(len(data))
            self.db.execute("""INSERT INTO attachments
                (id,account,peer,kind,name,descriptor,data,status,created_at) VALUES(?,?,?,?,?,'{}',?,'ready',?)""",
                (aid, binding["id"], binding["owner"], kind, name, data,self.clock()))
        else:
            existing = self.db.execute("SELECT status FROM attachments WHERE id=?", (aid,)).fetchone()
            if existing["status"] == "expired":
                self._cache_room(len(data))
                self.db.execute("UPDATE attachments SET data=?,status='ready',error=NULL,created_at=? WHERE id=?", (data,self.clock(),aid))
        return {"attachment_id": aid, "kind": kind, "name": name, "size": len(data)}

    def cleanup_media(self, retention_days=None, upload_hours=None):
        policy = getattr(self,"media_policy",{})
        retention_days = retention_days if retention_days is not None else policy.get("retention_days",7)
        upload_hours = upload_hours if upload_hours is not None else policy.get("upload_hours",24)
        with self._transaction():
            self.db.execute("DELETE FROM attachment_uploads WHERE updated<?", (self.clock()-upload_hours*3600,))
            changed = self.db.execute("""UPDATE attachments SET data=NULL,status='expired',error=NULL
                WHERE status='ready' AND created_at<?
                AND NOT EXISTS(SELECT 1 FROM messages m JOIN message_work w ON w.message_id=m.id WHERE w.state!='completed' AND
                    (m.id=attachments.message_id OR EXISTS(SELECT 1 FROM attachment_links l WHERE l.message_id=m.id AND l.attachment_id=attachments.id)))
                AND NOT EXISTS(SELECT 1 FROM replies r WHERE r.attachment_id=attachments.id
                    AND r.status IN ('queued','sending','uncertain','context_required','auth_required'))""", (self.clock()-retention_days*86400,)).rowcount
            return changed

    def retry_attachment(self, attachment_id):
        with self._transaction():
            row = self._attachment(attachment_id)
            if row["status"] in ('ready','pending','downloading'):
                return {"attachment_id":attachment_id,"status":row["status"]}
            if not json.loads(row["descriptor"]).get("url"):
                raise BridgeError("attachment_source_unavailable")
            self.db.execute("UPDATE attachments SET status='pending',attempts=0,error=NULL,next_attempt=0,created_at=? WHERE id=?", (self.clock(),attachment_id))
            return {"attachment_id":attachment_id,"status":"pending"}
