"""A2-2 storage maintenance: orphan inspection, stale-lock recovery and crash recovery.

The manifest remains the only commit authority. These helpers never promote an
orphan generation to authoritative data and never delete anything without an
explicit apply request. Recovery moves unreferenced artefacts into a quarantine
directory instead of deleting them, so an operator can still inspect evidence.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping

from quant_runtime.data.errors import DataError, DataErrorCode
from quant_runtime.data.store import (
    StorePaths,
    read_parquet_file,
    validate_manifest_files,
    write_lock,
)
from quant_runtime.data.store_manifest import (
    Manifest,
    StoreValueError,
    now_iso,
    read_manifest,
    read_revision_file,
)


_DELETABLE = frozenset({"temp", "orphan_generation", "orphan_revision"})
_CORRUPT = frozenset({"corrupt_generation", "corrupt_revision"})
_QUARANTINE = frozenset(
    {"temp", "orphan_generation", "orphan_revision", "corrupt_generation", "corrupt_revision"}
)


def _dataset_id(paths: StorePaths) -> str:
    return f"{paths.source}/{paths.symbol}/{paths.timeframe}"


def _rel(path: Path, base: Path) -> str:
    return path.relative_to(base).as_posix()


def _iso_file_time(value: float) -> str:
    return datetime.fromtimestamp(value, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _age_seconds(started_at: object) -> float | None:
    if not isinstance(started_at, str):
        return None
    try:
        parsed = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return max(0.0, (datetime.now(UTC) - parsed.astimezone(UTC)).total_seconds())


def _pid_status(pid: int) -> str:
    """Returns running, missing or unknown without sending a signal."""
    if os.name == "nt":  # pragma: no cover - exercised on the Windows CI runner
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        process_query_limited_information = 0x1000
        handle = kernel32.OpenProcess(process_query_limited_information, False, int(pid))
        if not handle:
            error = ctypes.get_last_error()
            if error == 5:  # access denied: the process may exist, do not guess
                return "unknown"
            return "missing"
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return "unknown"
            return "running" if code.value == 259 else "missing"  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return "missing"
    except PermissionError:
        return "unknown"
    except OSError:
        return "unknown"
    return "running"


def current_host() -> str:
    return socket.gethostname()


def inspect_lock(paths: StorePaths, *, min_age_seconds: int = 60) -> dict[str, Any]:
    """Reports the lock holder without changing it.

    A missing PID is never enough on its own: recovery additionally requires a
    matching host, a readable token, the minimum age and an explicit token.
    """
    path = paths.lock_path
    base: dict[str, Any] = {
        "present": False,
        "path": "lock",
        "classification": "absent",
        "can_recover": False,
        "host": current_host(),
        "min_age_seconds": min_age_seconds,
    }
    if not path.is_file():
        return base
    base["present"] = True
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        base.update(
            readable=False,
            classification="corrupt",
            reason="lock payload is not readable JSON",
        )
        return base
    if not isinstance(payload, Mapping):
        base.update(
            readable=False,
            classification="corrupt",
            reason="lock payload root is not an object",
        )
        return base
    pid = payload.get("pid")
    host = payload.get("host")
    token = payload.get("token")
    started_at = payload.get("started_at")
    age = _age_seconds(started_at)
    usable_pid = isinstance(pid, int) and not isinstance(pid, bool) and pid > 0
    status = _pid_status(pid) if usable_pid else "unknown"
    if not usable_pid:
        classification = "corrupt"
        reason = "lock has no usable pid"
    elif not isinstance(host, str) or not host:
        classification = "missing_host"
        reason = "lock predates host identity; host cannot be verified"
    elif host != current_host():
        classification = "other_host"
        reason = "lock belongs to another host"
    elif pid == os.getpid():
        classification = "current_process"
        reason = "lock is held by the inspecting process"
    elif status == "running":
        classification = "active_same_host"
        reason = "holder process is still running"
    elif status == "missing":
        classification = "stale_pid_missing"
        reason = "holder pid does not exist on this host"
    else:
        classification = "unknown_process"
        reason = "process existence could not be determined"
    can_recover = (
        classification == "stale_pid_missing"
        and age is not None
        and age >= min_age_seconds
        and isinstance(token, str)
        and bool(token)
    )
    base.update(
        readable=True,
        classification=classification,
        pid=pid,
        lock_host=host,
        started_at=started_at,
        age_seconds=age,
        tool=payload.get("tool"),
        token=token,
        process_status=status,
        can_recover=can_recover,
        reason=reason,
    )
    if classification == "stale_pid_missing" and not can_recover:
        if not isinstance(token, str) or not token:
            base["reason"] = "lock token is missing; refusing to guess the holder"
        elif age is None or age < min_age_seconds:
            base["reason"] = "lock is younger than the recovery safety age"
    return base


def _ensure_audit_dir(paths: StorePaths) -> None:
    """Fails before a destructive step when no audit directory can be created."""
    try:
        (paths.dataset_dir / "audit").mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DataError(
            DataErrorCode.STORE_IO,
            "maintenance audit directory could not be created; nothing was changed",
        ) from exc


def _write_audit(paths: StorePaths, kind: str, record: Mapping[str, Any]) -> str:
    _ensure_audit_dir(paths)
    directory = paths.dataset_dir / "audit"
    target = directory / f"{kind}-{_stamp()}-{secrets.token_hex(4)}.json"
    temp = target.with_name(target.name + ".tmp")
    try:
        with temp.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(record, handle, indent=2, ensure_ascii=True, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except OSError as exc:
        raise DataError(
            DataErrorCode.STORE_IO,
            "maintenance audit record could not be written",
            details={"audit": str(target.name)},
        ) from exc
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
    return target.relative_to(paths.dataset_dir).as_posix()


def recover_lock(
    paths: StorePaths,
    *,
    confirm_token: str,
    min_age_seconds: int = 60,
    actor: str = "operator",
) -> dict[str, Any]:
    """Recovers exactly the stale lock whose token the operator confirmed."""
    before = inspect_lock(paths, min_age_seconds=min_age_seconds)
    if not before["present"]:
        raise DataError(DataErrorCode.LOCK_RECOVERY_UNSAFE, "no lock is present")
    if before["classification"] != "stale_pid_missing":
        raise DataError(
            DataErrorCode.LOCK_RECOVERY_UNSAFE,
            "lock is not a verifiable stale lock on this host",
            details={"classification": before["classification"]},
        )
    if not before["can_recover"]:
        raise DataError(
            DataErrorCode.LOCK_RECOVERY_UNSAFE,
            "lock does not meet the recovery safety conditions",
            details={"reason": before.get("reason")},
        )
    expected = before.get("token")
    if not isinstance(expected, str) or not secrets.compare_digest(expected, confirm_token):
        raise DataError(
            DataErrorCode.LOCK_RECOVERY_UNSAFE,
            "confirmation token does not match the current lock",
        )
    lock_path = paths.lock_path
    _ensure_audit_dir(paths)
    run_dir = paths.dataset_dir / "quarantine" / f"{_stamp()}-{secrets.token_hex(4)}"
    moved = run_dir / "lock.recovery.json"
    try:
        moved.parent.mkdir(parents=True, exist_ok=True)
        os.rename(lock_path, moved)
    except FileNotFoundError as exc:
        raise DataError(
            DataErrorCode.LOCK_RECOVERY_UNSAFE,
            "lock disappeared before recovery; nothing was deleted",
        ) from exc
    except OSError as exc:
        raise DataError(
            DataErrorCode.LOCK_RECOVERY_UNSAFE,
            "lock could not be moved; the current holder was not touched",
        ) from exc
    try:
        payload = json.loads(moved.read_text(encoding="utf-8"))
        moved_token = payload.get("token") if isinstance(payload, Mapping) else None
        if moved_token != expected:
            if not lock_path.exists():
                os.replace(moved, lock_path)
            raise DataError(
                DataErrorCode.LOCK_RECOVERY_UNSAFE,
                "lock changed during recovery; the new holder was not touched",
            )
        if lock_path.exists():
            raise DataError(
                DataErrorCode.LOCK_RECOVERY_UNSAFE,
                "a new lock appeared during recovery; the new holder was not touched",
            )
        try:
            audit = _write_audit(
                paths,
                "lock-recover",
                {
                    "operation": "lock-recover",
                    "actor": actor,
                    "started_at": now_iso(),
                    "dataset": _dataset_id(paths),
                    "previous": {k: v for k, v in before.items() if k != "token"},
                    "quarantine": moved.relative_to(paths.dataset_dir).as_posix(),
                    "recovered": True,
                },
            )
        except DataError:
            # Do not lose the active lock when its audit cannot be written:
            # restore the exact lock file if no new holder has appeared.
            if not lock_path.exists():
                os.replace(moved, lock_path)
            raise
        try:
            moved.unlink()
        except OSError:
            # The active lock is already gone and the quarantined copy remains
            # as evidence; this is not a recovery failure.
            pass
    except (OSError, json.JSONDecodeError) as exc:
        raise DataError(
            DataErrorCode.LOCK_RECOVERY_UNSAFE,
            "lock recovery could not verify the quarantined payload",
        ) from exc
    return {
        "status": "recovered",
        "dataset": _dataset_id(paths),
        "audit": audit,
        "previous": before,
    }


def inspect_store(paths: StorePaths, *, validate_unreferenced: bool = True) -> dict[str, Any]:
    """Read-only inventory of committed, orphan, temp and corrupt artefacts."""
    base = paths.dataset_dir
    manifest: Manifest | None = None
    manifest_state = "absent"
    manifest_error: str | None = None
    if paths.manifest_path.is_file():
        try:
            manifest = read_manifest(base, required=True)
            manifest_state = "valid"
        except DataError as exc:
            manifest_state = "corrupt"
            manifest_error = exc.message
    current: set[str] = set()
    previous: set[str] = set()
    revisions: set[str] = set()
    if manifest is not None:
        for entry in manifest.months:
            current.add(entry.path)
            if entry.previous is not None:
                previous.add(str(entry.previous.get("path")))
        revisions = {ref.path for ref in manifest.revision_files}
    artifacts: list[dict[str, Any]] = []
    if base.is_dir():
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            rel = _rel(path, base)
            if rel == "manifest.json":
                continue
            if rel.startswith("audit/") or rel.startswith("quarantine/"):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            kind: str
            detail: str | None = None
            if path == paths.lock_path:
                kind = "lock"
            elif path.name.startswith("manifest.json.tmp."):
                kind = "temp"
                detail = "interrupted manifest replace"
            elif rel.startswith("v1/"):
                if ".tmp." in path.name:
                    kind = "temp"
                    detail = "interrupted parquet write"
                elif rel in current:
                    kind = "committed"
                elif rel in previous:
                    kind = "historical_reference"
                elif manifest_state != "valid":
                    kind = "unknown"
                    detail = "manifest is not readable; reference cannot be proven"
                else:
                    kind = "orphan_generation"
                    if validate_unreferenced:
                        try:
                            read_parquet_file(base / rel)
                        except StoreValueError:
                            # A conversion failure previously aborted the scan.
                            raise
                        except DataError as exc:
                            kind = "corrupt_generation"
                            detail = exc.message
            elif rel.startswith("revisions/"):
                if ".tmp." in path.name:
                    kind = "temp"
                    detail = "interrupted revision write"
                elif rel in revisions:
                    kind = "revision_reference"
                elif manifest_state != "valid":
                    kind = "unknown"
                    detail = "manifest is not readable; revision reference cannot be proven"
                else:
                    kind = "orphan_revision"
                    if validate_unreferenced:
                        try:
                            read_revision_file(
                                base / rel,
                                source=paths.source,
                                symbol=paths.symbol,
                                timeframe=paths.timeframe,
                            )
                        except StoreValueError:
                            # A stricter read must not newly authorize cleanup.
                            raise
                        except DataError as exc:
                            kind = "corrupt_revision"
                            detail = exc.message
            elif rel == "manifest.json.tmp":
                kind = "temp"
                detail = "interrupted manifest replace"
            else:
                kind = "unknown"
                detail = "unrecognised file in the dataset directory"
            artifacts.append(
                {
                    "path": rel,
                    "kind": kind,
                    "size": stat.st_size,
                    "created_at": _iso_file_time(stat.st_ctime),
                    "modified_at": _iso_file_time(stat.st_mtime),
                    "detail": detail,
                }
            )
    counts: dict[str, int] = {}
    for item in artifacts:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    return {
        "dataset": _dataset_id(paths),
        "root": str(base),
        "manifest": {
            "state": manifest_state,
            "revision": manifest.manifest_revision if manifest is not None else None,
            "error": manifest_error,
        },
        "protected": {
            "current": sorted(current),
            "previous": sorted(previous),
            "revisions": sorted(revisions),
        },
        "artifacts": artifacts,
        "counts": counts,
    }


def cleanup_store(
    paths: StorePaths,
    *,
    apply: bool = False,
    include_corrupt: bool = False,
    actor: str = "operator",
) -> dict[str, Any]:
    """Shows or performs an explicitly scoped cleanup of unreferenced files."""
    scan = inspect_store(paths)
    if not apply:
        candidates = [
            item
            for item in scan["artifacts"]
            if item["kind"] in _DELETABLE
            or (include_corrupt and item["kind"] in _CORRUPT)
        ]
        return {
            "status": "dry_run",
            "dataset": scan["dataset"],
            "manifest": scan["manifest"],
            "artifacts": scan["artifacts"],
            "candidates": candidates,
            "counts": scan["counts"],
            "applied": False,
        }
    if scan["manifest"]["state"] != "valid":
        raise DataError(
            DataErrorCode.CLEANUP_UNSAFE,
            "cleanup requires a readable manifest so references can be proven",
            details={"manifest_state": scan["manifest"]["state"]},
        )
    with write_lock(paths):
        scan = inspect_store(paths)
        if scan["manifest"]["state"] != "valid":
            raise DataError(
                DataErrorCode.CLEANUP_UNSAFE,
                "manifest changed while cleanup acquired the lock",
            )
        try:
            validate_manifest_files(
                paths, read_manifest(paths.dataset_dir, required=True)
            )
        except DataError as exc:
            raise DataError(
                DataErrorCode.CLEANUP_UNSAFE,
                "manifest references are not intact; refusing to delete anything",
                details={"error": exc.as_dict()},
            ) from exc
        _ensure_audit_dir(paths)
        protected = set(scan["protected"]["current"])
        protected.update(scan["protected"]["previous"])
        protected.update(scan["protected"]["revisions"])
        protected.add("manifest.json")
        allowed = set(_DELETABLE)
        if include_corrupt:
            allowed.update(_CORRUPT)
        deleted: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for item in scan["artifacts"]:
            rel = item["path"]
            if item["kind"] not in allowed:
                skipped.append({**item, "reason": "kind is not cleanup eligible"})
                continue
            if rel in protected:
                skipped.append({**item, "reason": "still referenced by the manifest"})
                continue
            target = paths.dataset_dir / rel
            try:
                target.unlink()
            except OSError as exc:
                errors.append({**item, "error": str(exc)})
                continue
            deleted.append(item)
        audit = _write_audit(
            paths,
            "cleanup",
            {
                "operation": "cleanup",
                "actor": actor,
                "started_at": now_iso(),
                "dataset": scan["dataset"],
                "manifest_revision": scan["manifest"]["revision"],
                "include_corrupt": include_corrupt,
                "deleted": deleted,
                "skipped": skipped,
                "errors": errors,
            },
        )
        return {
            "status": "applied" if not errors else "applied_with_errors",
            "dataset": scan["dataset"],
            "deleted": deleted,
            "skipped": skipped,
            "errors": errors,
            "audit": audit,
            "manifest": scan["manifest"],
            "applied": True,
        }


def _temp_manifest_candidates(paths: StorePaths) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for path in sorted(paths.dataset_dir.glob("manifest.json.tmp.*")):
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, Mapping):
                continue
            candidate = Manifest.from_dict(payload)
            if (
                candidate.source != paths.source
                or candidate.symbol != paths.symbol
                or candidate.timeframe != paths.timeframe
            ):
                continue
            validate_manifest_files(paths, candidate)
        except StoreValueError as exc:
            # Preserve the candidate exclusions below for wrapped host errors.
            if isinstance(exc.__cause__, (OSError, ValueError)):
                continue
            # Dropping a previously viable temp could promote its competitor.
            raise
        except (OSError, json.JSONDecodeError, DataError, ValueError, TypeError):
            continue
        found.append(
            {
                "path": _rel(path, paths.dataset_dir),
                "manifest_revision": candidate.manifest_revision,
            }
        )
    return found


def inspect_recovery(
    paths: StorePaths, *, ignore_lock: bool = False
) -> dict[str, Any]:
    """Classifies the interrupted commit point without changing anything."""
    scan = inspect_store(paths)
    lock = inspect_lock(paths)
    state = scan["manifest"]["state"]
    base = {
        "dataset": scan["dataset"],
        "manifest": scan["manifest"],
        "lock": lock,
        "artifacts": scan["artifacts"],
        "counts": scan["counts"],
    }
    if state == "valid":
        try:
            validate_manifest_files(
                paths, read_manifest(paths.dataset_dir, required=True)
            )
        except DataError as exc:
            return {
                **base,
                "status": "unrecoverable",
                "reason": "manifest references a file that is missing or corrupt",
                "error": exc.as_dict(),
                "action": None,
            }
        anomalies = [
            item
            for item in scan["artifacts"]
            if item["kind"]
            not in {"committed", "historical_reference", "revision_reference", "lock"}
        ]
        if any(item["kind"] == "unknown" for item in anomalies):
            return {
                **base,
                "status": "unrecoverable",
                "reason": "unrecognised files make the store state uncertain",
                "anomalies": anomalies,
                "action": None,
            }
        if not anomalies:
            return {**base, "status": "clean", "action": None, "anomalies": []}
        if lock["present"] and not ignore_lock:
            return {
                **base,
                "status": "blocked_by_lock",
                "reason": "a lock is present; recover the lock before storage recovery",
                "action": "quarantine_unreferenced",
                "anomalies": anomalies,
            }
        return {
            **base,
            "status": "recoverable",
            "action": "quarantine_unreferenced",
            "anomalies": anomalies,
        }
    candidates = _temp_manifest_candidates(paths)
    if len(candidates) == 1:
        temps = [item for item in scan["artifacts"] if item["kind"] == "temp"]
        if lock["present"] and not ignore_lock:
            return {
                **base,
                "status": "blocked_by_lock",
                "reason": "a lock is present; recover the lock before storage recovery",
                "action": "promote_manifest_temp",
                "candidate": candidates[0],
                "anomalies": temps,
            }
        return {
            **base,
            "status": "recoverable",
            "action": "promote_manifest_temp",
            "candidate": candidates[0],
            "anomalies": temps,
        }
    if len(candidates) > 1:
        return {
            **base,
            "status": "unrecoverable",
            "reason": "more than one valid manifest temp exists; promotion would be a guess",
            "candidates": candidates,
            "action": None,
        }
    return {
        **base,
        "status": "unrecoverable",
        "reason": "no readable manifest and no valid manifest temp to promote",
        "candidates": [],
        "action": None,
    }


def _quarantine(
    paths: StorePaths, run_dir: Path, rel: str
) -> dict[str, str]:
    source = paths.dataset_dir / rel
    target = run_dir / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source, target)
    return {
        "source": rel,
        "quarantine": target.relative_to(paths.dataset_dir).as_posix(),
    }


def recover_store(
    paths: StorePaths,
    *,
    apply: bool = False,
    actor: str = "operator",
) -> dict[str, Any]:
    """Applies only a plan that inspect_recovery proved unambiguous."""
    analysis = inspect_recovery(paths)
    if not apply:
        return {**analysis, "dry_run": True, "applied": False}
    if analysis["status"] == "clean":
        return {**analysis, "dry_run": False, "applied": False}
    if analysis["status"] == "blocked_by_lock":
        raise DataError(
            DataErrorCode.RECOVERY_UNSAFE,
            "recover the dataset lock before applying storage recovery",
            details={"status": analysis["status"], "reason": analysis.get("reason")},
        )
    if analysis["status"] != "recoverable":
        raise DataError(
            DataErrorCode.RECOVERY_UNSAFE,
            "recovery state is not safe to apply automatically",
            details={"status": analysis["status"], "reason": analysis.get("reason")},
        )
    with write_lock(paths):
        analysis = inspect_recovery(paths, ignore_lock=True)
        if analysis["status"] == "clean":
            return {**analysis, "dry_run": False, "applied": False}
        if analysis["status"] != "recoverable":
            raise DataError(
                DataErrorCode.RECOVERY_UNSAFE,
                "recovery state changed while acquiring the lock",
                details={"status": analysis["status"]},
            )
        _ensure_audit_dir(paths)
        run_dir = paths.dataset_dir / "quarantine" / f"{_stamp()}-{secrets.token_hex(4)}"
        moved: list[dict[str, str]] = []
        action = analysis["action"]
        try:
            if action == "promote_manifest_temp":
                candidate = analysis["candidate"]["path"]
                candidate_path = paths.dataset_dir / candidate
                if not candidate_path.is_file():
                    raise DataError(
                        DataErrorCode.RECOVERY_UNSAFE,
                        "manifest temp disappeared before recovery",
                    )
                if paths.manifest_path.exists():
                    moved.append(_quarantine(paths, run_dir, "manifest.json"))
                os.replace(candidate_path, paths.manifest_path)
                # The promoted temp no longer has a quarantine copy. Record the
                # promotion separately so a failed post-check can move the
                # manifest back to its temp name before the old manifest is
                # restored from quarantine.
                moved.append({"source": candidate, "promoted": True})
                # After promotion, the manifest is authoritative again. Move
                # every remaining uncommitted or corrupt artefact aside so a
                # later recovery does not mistake it for committed data.
                post = inspect_store(paths)
                for item in post["artifacts"]:
                    if item["kind"] in _QUARANTINE:
                        moved.append(_quarantine(paths, run_dir, item["path"]))
            elif action == "quarantine_unreferenced":
                for item in analysis.get("anomalies", []):
                    if item["kind"] not in _QUARANTINE:
                        continue
                    moved.append(_quarantine(paths, run_dir, item["path"]))
            else:
                raise DataError(
                    DataErrorCode.RECOVERY_UNSAFE, "unknown recovery action"
                )
            validate_manifest_files(
                paths, read_manifest(paths.dataset_dir, required=True)
            )
        except Exception as exc:
            for item in reversed(moved):
                try:
                    if item.get("promoted"):
                        # Put the promoted temp back under its original name so
                        # the previous manifest can be restored on the next
                        # iteration without either copy being lost.
                        source = paths.dataset_dir / item["source"]
                        if not source.exists() and paths.manifest_path.exists():
                            os.replace(paths.manifest_path, source)
                        continue
                    source = paths.dataset_dir / item["source"]
                    quarantine = paths.dataset_dir / item["quarantine"]
                    if not source.exists() and quarantine.exists():
                        source.parent.mkdir(parents=True, exist_ok=True)
                        os.replace(quarantine, source)
                except OSError:
                    pass
            if isinstance(exc, DataError):
                raise
            raise DataError(
                DataErrorCode.RECOVERY_UNSAFE,
                "recovery verification failed; the previous manifest was restored",
            ) from exc
        audit = _write_audit(
            paths,
            "recover",
            {
                "operation": "recover",
                "actor": actor,
                "started_at": now_iso(),
                "dataset": analysis["dataset"],
                "action": action,
                "moved": moved,
                "manifest_before": analysis["manifest"],
                "manifest_after": read_manifest(
                    paths.dataset_dir, required=True
                ).manifest_revision,
            },
        )
        return {
            **analysis,
            "status": "recovered",
            "dry_run": False,
            "applied": True,
            "action": action,
            "moved": moved,
            "audit": audit,
        }
