"""Safe file actions: quarantine removals decided during review.

Non-destructive by design — files marked "remove" are moved to a
per-drive ``_akin_video_finder_quarantine`` directory and every move is
recorded in ``file_actions`` so it can be restored later. Nothing is
ever hard-deleted.
"""

import logging
import os
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from akin_video_finder.core.path_utils import is_protected, protected_path_keys
from akin_video_finder.infrastructure.windows_platform import send_to_recycle_bin
from akin_video_finder.persistence.repository import DatabaseRepository

logger = logging.getLogger(__name__)

QUARANTINE_DIRNAME = "_akin_video_finder_quarantine"
PROTECTED_FOLDER_REASON = "protected folder"


@dataclass
class PlannedRemoval:
    """A file eligible for quarantine."""

    file_id: int
    path: Path
    size: int
    mtime_ns: int
    quarantine_path: Path


@dataclass
class SkippedRemoval:
    """A remove-marked file that failed a safety check."""

    file_id: int
    path: str
    reason: str


@dataclass
class RemovalPlan:
    """Planned quarantine batch for a scan's remove decisions."""

    removals: list[PlannedRemoval] = field(default_factory=list)
    skipped: list[SkippedRemoval] = field(default_factory=list)

    @property
    def total_bytes(self) -> int:
        return sum(r.size for r in self.removals)


def _quarantine_path_for(source: Path, date_stamp: str) -> Path | None:
    """Map a source path to its quarantine location on the same drive.

    ``E:\\a\\b\\c.mp4`` → ``E:\\_akin_video_finder_quarantine\\<date>\\a\\b\\c.mp4``
    """
    anchor = source.anchor
    if not anchor:
        return None
    try:
        relative = source.relative_to(anchor)
    except ValueError:
        return None
    return Path(anchor) / QUARANTINE_DIRNAME / date_stamp / relative


def _changed_since_plan(entry: PlannedRemoval) -> bool:
    """Whether the file changed after the plan captured its identity."""
    try:
        stat = entry.path.stat()
    except OSError:
        return True
    return stat.st_size != entry.size or stat.st_mtime_ns != entry.mtime_ns


def pending_remove_ids(decisions: dict[int, str], present: set[int]) -> set[int]:
    """Remove-marked files that still need an action.

    A mark is a request against a file that is there. Once an action has
    taken the file away — quarantine, move, delete — the inventory says
    ``missing`` and the mark is spent. If the file comes back (restored
    from the Recycle Bin, put back by hand, found again by a later scan)
    the inventory says ``present`` and the mark is pending again: the
    earlier action row is history, not a claim on the file.

    The plan used to subtract every file with an executed/deleted action
    instead, which made "delete" a permanent veto. Sixteen files restored
    from the bin and re-marked were refused by the dialog while the
    toolbar went on counting them — the marked-versus-acted mismatch.
    """
    return {
        file_id
        for file_id, decision in decisions.items()
        if decision == "remove" and file_id in present
    }


def _move_no_overwrite(src: Path, dst: Path) -> None:
    """Move a file without ever replacing an existing destination.

    Same-volume moves use an atomic rename on Windows. Cross-volume moves
    claim the destination exclusively with O_EXCL, copy the bytes, then
    remove the source; a failed copy removes the partial destination.
    """
    import errno

    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        raise FileExistsError(errno.EEXIST, "destination exists", str(dst))
    if os.name == "nt":
        try:
            os.rename(src, dst)
            return
        except FileExistsError:
            raise
        except OSError as error:
            same_device = getattr(error, "winerror", None) == 17 or error.errno == errno.EXDEV
            if not same_device:
                raise
    else:
        try:
            os.link(src, dst)
        except FileExistsError:
            raise
        except OSError as error:
            if error.errno not in (errno.EXDEV, errno.EPERM, errno.EMLINK, errno.ENOTSUP):
                raise
        else:
            try:
                os.unlink(src)
            except OSError:
                dst.unlink(missing_ok=True)
                raise
            return
    fd = os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        with os.fdopen(fd, "wb") as out_handle, src.open("rb") as in_handle:
            shutil.copyfileobj(in_handle, out_handle)
            out_handle.flush()
            os.fsync(out_handle.fileno())
        try:
            shutil.copystat(src, dst)
            os.unlink(src)
        except OSError:
            dst.unlink(missing_ok=True)
            raise
    except OSError:
        dst.unlink(missing_ok=True)
        raise


class ActionService:
    """Plans and executes quarantine moves from review decisions."""

    def __init__(
        self, repository: DatabaseRepository, protected_paths: list[str] | None = None
    ) -> None:
        self.repository = repository
        self.protected_paths = list(protected_paths or [])

    def _protected_keys(self) -> tuple[str, ...]:
        return protected_path_keys(self.protected_paths)

    def plan_removals(self, scan_id: int) -> RemovalPlan:
        """Build the quarantine plan for all 'remove' decisions.

        Safety checks per file: still exists on disk, and size/mtime match
        the scan inventory. Confirmation in the dialog is the only gate
        against removing every copy of a match. Only marks on files the
        inventory still calls present are planned — see
        ``pending_remove_ids`` for why action history alone cannot decide.
        """
        plan = RemovalPlan()
        decisions = self.repository.get_decisions(scan_id)
        if "remove" not in decisions.values():
            return plan

        files = {
            f["id"]: f
            for root in self.repository.get_all_roots()
            for f in self.repository.get_files_for_root(root["id"])
        }
        present = {fid for fid, row in files.items() if row.get("presence", "present") == "present"}
        remove_ids = pending_remove_ids(decisions, present)
        if not remove_ids:
            return plan

        date_stamp = datetime.now(UTC).strftime("%Y-%m-%d")
        protected = self._protected_keys()
        for fid in sorted(remove_ids):
            # ``remove_ids`` only ever holds ids the inventory returned, so
            # the row is guaranteed — no "not in the inventory" branch
            row = files[fid]
            path = Path(row["original_path"])
            if is_protected(path, protected):
                plan.skipped.append(SkippedRemoval(fid, str(path), PROTECTED_FOLDER_REASON))
                continue
            if not path.exists():
                plan.skipped.append(SkippedRemoval(fid, str(path), "missing on disk"))
                continue
            stat = path.stat()
            if stat.st_size != row["size"] or stat.st_mtime_ns != row["mtime_ns"]:
                plan.skipped.append(SkippedRemoval(fid, str(path), "file changed since scan"))
                continue
            dest = _quarantine_path_for(path, date_stamp)
            if dest is None:
                plan.skipped.append(
                    SkippedRemoval(fid, str(path), "cannot map to a quarantine drive")
                )
                continue
            if path.is_symlink():
                plan.skipped.append(
                    SkippedRemoval(fid, str(path), "symlink — remove the link manually")
                )
                continue
            plan.removals.append(PlannedRemoval(fid, path, stat.st_size, stat.st_mtime_ns, dest))
        return plan

    def _preflight(
        self, plan: RemovalPlan, entry: PlannedRemoval, protected: tuple[str, ...]
    ) -> bool:
        """Record a skip and return True when the entry is no longer safe to act on."""
        if is_protected(entry.path, protected):
            plan.skipped.append(
                SkippedRemoval(entry.file_id, str(entry.path), PROTECTED_FOLDER_REASON)
            )
            return True
        if _changed_since_plan(entry):
            plan.skipped.append(
                SkippedRemoval(entry.file_id, str(entry.path), "file changed since plan")
            )
            return True
        return False

    def _record_move(self, entry: PlannedRemoval, scan_id: int, action: str, dest: Path) -> int:
        """Record an action as pending and commit the intent before moving."""
        # Intent first: if the post-op commit fails, a 'pending' row
        # still proves the action was attempted — the alternative is
        # a moved file with no durable record at all
        action_id = self.repository.record_action(
            entry.file_id,
            scan_id,
            action,
            str(entry.path),
            str(dest),
            status="pending",
        )
        self.repository.commit()
        return action_id

    def _complete_action(
        self,
        action_id: int,
        entry: PlannedRemoval,
        scan_id: int,
        *,
        status: str = "executed",
        note: str | None = None,
        remember_deleted: bool = False,
    ) -> None:
        """Mark the file gone after the operation succeeded."""
        self.repository.update_action_status(action_id, status, note)
        # No longer at the scanned path — drop it from review;
        # the action consumed its 'remove' mark
        self.repository.mark_file_missing(entry.file_id, scan_id)
        if remember_deleted:
            self.repository.remember_deleted_content(entry.file_id)
        self.repository.clear_decision(scan_id, entry.file_id)

    def _move_and_record(
        self,
        entry: PlannedRemoval,
        dest: Path,
        action_id: int,
        scan_id: int,
        *,
        remember_deleted: bool,
        log_label: str,
    ) -> bool:
        """Move the file and update its action; return False on OSError."""
        try:
            _move_no_overwrite(entry.path, dest)
        except OSError as e:
            logger.warning(f"{log_label} failed for {entry.path}: {e}")
            self.repository.update_action_status(action_id, "failed", str(e))
            return False
        self._complete_action(action_id, entry, scan_id, remember_deleted=remember_deleted)
        return True

    def execute_plan(self, plan: RemovalPlan, scan_id: int) -> dict[str, int]:
        """Move planned files to quarantine and record each action.

        Per-file failures are recorded and skipped — one bad file never
        aborts the batch.
        """
        moved = failed = 0
        protected = self._protected_keys()
        for entry in plan.removals:
            if self._preflight(plan, entry, protected):
                continue
            try:
                dest = self._dedupe_destination(entry.quarantine_path)
            except OSError as e:
                logger.warning(f"Quarantine destination unavailable for {entry.path}: {e}")
                failed += 1
                continue
            action_id = self._record_move(entry, scan_id, "quarantine", dest)
            if self._move_and_record(
                entry,
                dest,
                action_id,
                scan_id,
                remember_deleted=True,
                log_label="Quarantine",
            ):
                moved += 1
            else:
                failed += 1
        self.repository.commit()
        return {"moved": moved, "failed": failed, "skipped": len(plan.skipped)}

    def move_files(self, plan: RemovalPlan, dest_dir: Path, scan_id: int) -> dict[str, int]:
        """Move planned files to a user-chosen directory; still restorable.

        shutil.move handles cross-drive destinations (copy+delete under
        the hood) that os.rename cannot span.
        """
        moved = failed = 0
        protected = self._protected_keys()
        for entry in plan.removals:
            if self._preflight(plan, entry, protected):
                continue
            try:
                dest = self._dedupe_destination(dest_dir / entry.path.name)
            except OSError as e:
                logger.warning(f"Move destination unavailable for {entry.path}: {e}")
                failed += 1
                continue
            action_id = self._record_move(entry, scan_id, "move", dest)
            if self._move_and_record(
                entry,
                dest,
                action_id,
                scan_id,
                remember_deleted=False,
                log_label="Move",
            ):
                moved += 1
            else:
                failed += 1
        self.repository.commit()
        return {"moved": moved, "failed": failed, "skipped": len(plan.skipped)}

    def delete_files(self, plan: RemovalPlan, scan_id: int) -> dict[str, int]:
        """Delete planned files — Recycle Bin first, quarantine when refused.

        A file is never permanently deleted here. When the shell refuses the
        recycle, the file moves to the same-drive quarantine folder and stays
        restorable. Permanent deletion happens only from the explicit
        ``empty_quarantine`` action.

        Recorded with action 'delete' so these rows never collide with the
        restorable move/quarantine listing. A refused recycle is recorded as
        executed with its quarantine path, so Restore still works.
        """
        trashed = quarantined = failed = 0
        protected = self._protected_keys()
        for entry in plan.removals:
            if self._preflight(plan, entry, protected):
                continue
            try:
                dest = self._dedupe_destination(entry.quarantine_path)
            except OSError as e:
                logger.warning(f"Delete destination unavailable for {entry.path}: {e}")
                failed += 1
                continue
            action_id = self._record_move(entry, scan_id, "delete", dest)
            try:
                if send_to_recycle_bin(entry.path):
                    self._complete_action(
                        action_id,
                        entry,
                        scan_id,
                        status="deleted",
                        note="recycle",
                        remember_deleted=True,
                    )
                    trashed += 1
                else:
                    _move_no_overwrite(entry.path, dest)
                    self._complete_action(
                        action_id,
                        entry,
                        scan_id,
                        note="quarantine",
                        remember_deleted=True,
                    )
                    quarantined += 1
            except OSError as e:
                logger.warning(f"Delete failed for {entry.path}: {e}")
                self.repository.update_action_status(action_id, "failed", str(e))
                failed += 1
                continue
        self.repository.commit()
        return {
            "trashed": trashed,
            "quarantined": quarantined,
            "failed": failed,
            "skipped": len(plan.skipped),
        }

    def pending_quarantine(self, scan_id: int | None = None) -> list[dict]:
        """Executed quarantine moves whose file still sits in quarantine.

        Scoped to the real quarantine action — user-destined moves must
        never be reachable by a bulk 'empty quarantine' delete.
        """
        return [
            a
            for a in self.repository.get_actions(scan_id)
            if a["status"] == "executed"
            and a["action"] == "quarantine"
            and Path(a["quarantine_path"]).exists()
        ]

    def pending_actions(self, scan_id: int | None = None) -> list[dict]:
        """Move/quarantine actions whose destination still exists.

        Pending rows are included because a crash between the move and the
        status update leaves a real file in quarantine with no other record.
        """
        return [
            a
            for a in self.repository.get_actions(scan_id)
            if a["status"] in {"executed", "pending", "failed"}
            and a["quarantine_path"]
            and Path(a["quarantine_path"]).exists()
        ]

    def empty_quarantine(self, scan_id: int | None = None) -> dict[str, int]:
        """Permanently delete every file still in quarantine.

        This is the only destructive operation in the application —
        irreversible by design, and only reachable after the review →
        quarantine → verify chain.
        """
        deleted = failed = 0
        for action in self.pending_quarantine(scan_id):
            try:
                Path(action["quarantine_path"]).unlink()
            except OSError as e:
                logger.warning(f"Delete failed for {action['quarantine_path']}: {e}")
                self.repository.update_action_status(action["id"], "failed", str(e))
                failed += 1
                continue
            self.repository.update_action_status(action["id"], "deleted")
            deleted += 1
        self.repository.commit()
        return {"deleted": deleted, "failed": failed}

    def restore_action(self, action_id: int) -> bool:
        """Move a quarantined file back to its original location.

        Refuses to overwrite an existing file at the source path.
        """
        action = self.repository.get_action_by_id(action_id)
        return self._restore(action) if action else False

    def _restore(self, action: dict) -> bool:
        if action["status"] not in {"executed", "pending", "failed"}:
            return False
        src = Path(action["quarantine_path"])
        dst = Path(action["source_path"])
        if not src.exists() or dst.exists():
            # Keep the row restorable. Marking it failed used to strand a
            # file that is still in quarantine.
            logger.warning(
                "Restore blocked for action %s: source missing or destination occupied",
                action["id"],
            )
            return False
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            # shutil.move — a user-destined move can span drives
            shutil.move(str(src), str(dst))
        except OSError as e:
            logger.warning("Restore failed for action %s: %s", action["id"], e)
            return False
        self.repository.update_action_status(action["id"], "restored")
        # Back at the scanned path — return it to review and forget any
        # removed-content memory so the restored file can match again
        self.repository.mark_file_present(action["file_id"], action["scan_id"])
        self.repository.forget_deleted_content(action["file_id"])
        self.repository.commit()
        return True

    @staticmethod
    def _dedupe_destination(dest: Path) -> Path:
        """Return a free destination name, or fail closed after the search."""
        if not dest.exists():
            return dest
        for i in range(1, 1000):
            candidate = dest.with_name(f"{dest.stem}__{i}{dest.suffix}")
            if not candidate.exists():
                return candidate
        raise FileExistsError(f"no free destination name for {dest}")
