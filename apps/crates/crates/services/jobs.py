"""Single-instance background job runner with zero self-deadlock locking and SSE drain.log tail."""

from __future__ import annotations

import asyncio
import datetime
import fcntl
import os
import shutil
import signal
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncIterator

from ..config import Settings, read_credential_key
from .curation import suggest_next_batch_id, validate_batch_crates, validate_batch_id
from .prune_proposals import PruneCancelledError, generate_prune_proposals
from .system import get_sync_timer_status, get_zfs_status


class JobConflictError(RuntimeError):
    """Raised when a lock or mutual-exclusion guard blocks starting a job."""


def probe_flock_busy(lock_path: Path) -> bool:
    """Non-blocking probe without truncating the lock file."""
    if not lock_path.exists():
        return False
    with open(lock_path, "a+", encoding="utf-8") as fp:
        try:
            fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fp, fcntl.LOCK_UN)
    return False


def _try_acquire_flock(lock_path: Path):
    """Acquire non-blocking exclusive flock and return open file handle, or raise JobConflictError."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fp = open(lock_path, "a+", encoding="utf-8")
    try:
        fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fp.close()
        raise JobConflictError(f"Απασχολημένο lock: {lock_path.name}")
    return fp


def _release_flock(fp) -> None:
    if fp is None:
        return
    try:
        fcntl.flock(fp, fcntl.LOCK_UN)
    finally:
        fp.close()


@dataclass
class JobState:
    job_id: str
    kind: str  # create_batch | execute_batch | undo_batch | drain
    batch_id: str = ""
    status: str = "running"  # running | completed | failed | paused
    started_at: str = ""
    finished_at: str = ""
    step: str = ""
    error: str = ""
    lines: deque[str] = field(default_factory=lambda: deque(maxlen=150))
    proc: subprocess.Popen | None = field(default=None, repr=False)
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def append_line(self, line: str) -> None:
        clean = (line or "").rstrip("\r\n")
        if clean:
            self.lines.append(clean)

    def to_dict(self) -> dict:
        return {
            "job_id": self.job_id,
            "kind": self.kind,
            "batch_id": self.batch_id,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "step": self.step,
            "error": self.error,
            "tail": list(self.lines)[-25:],
        }


class JobManager:
    """Coordinates pipeline and drain background jobs without self-deadlocking on .drain.lock."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._mutex = threading.Lock()
        self._pipeline_job: JobState | None = None
        self._drain_job: JobState | None = None
        self._history: deque[dict] = deque(maxlen=20)
        self._seq = 0

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{int(time.time())}-{self._seq}"

    def _child_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        slskd_key = read_credential_key(
            "slskd_env",
            "SLSKD_API_KEY",
            self.settings.credentials_dir,
            "/var/lib/secrets/slskd.env",
        )
        if slskd_key:
            env["SLSKD_API_KEY"] = slskd_key
        return env

    def _is_sync_active(self) -> bool:
        st = get_sync_timer_status()
        return st.get("service_active") in {"active", "activating"}

    def _run_cli_streaming(self, cmd: list[str], job: JobState) -> int:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=self._child_env(),
        )
        job.proc = proc
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                job.append_line(line)
            return proc.wait()
        finally:
            job.proc = None

    def get_status(self) -> dict:
        drain_locked = probe_flock_busy(self.settings.drain_lock_path)
        pipeline_locked = probe_flock_busy(self.settings.pipeline_lock_path)
        sync_active = self._is_sync_active()

        with self._mutex:
            p_running = self._pipeline_job is not None and self._pipeline_job.status == "running"
            d_running = self._drain_job is not None and self._drain_job.status == "running"
            p_dict = self._pipeline_job.to_dict() if self._pipeline_job else None
            d_dict = self._drain_job.to_dict() if self._drain_job else None
            history = list(self._history)

        external_drain = drain_locked and not d_running
        external_pipeline = pipeline_locked and not p_running

        return {
            "drain_locked": drain_locked,
            "pipeline_locked": pipeline_locked,
            "sync_service_active": sync_active,
            "external_drain_active": external_drain,
            "external_pipeline_active": external_pipeline,
            "pipeline_running": p_running,
            "drain_running": d_running,
            "pipeline_job": p_dict,
            "drain_job": d_dict,
            "history": history,
        }

    def start_drain(self, batch: str = "", lossless_only: bool = False, include_wishlist: bool = False) -> dict:
        """Spawn dj-curate drain WITHOUT pre-holding .drain.lock (child acquires .drain.lock itself)."""
        batch_c = validate_batch_id(batch) if batch.strip() else ""
        zfs = get_zfs_status()
        if zfs["brake_tripped"]:
            raise JobConflictError("Ενεργοποιήθηκε το όριο ZFS 72% brake — απορρίφθηκε νέο drain.")

        with self._mutex:
            if self._drain_job and self._drain_job.status == "running":
                raise JobConflictError("Τρέχει ήδη drain από το Crates.")
            if self._pipeline_job and self._pipeline_job.status == "running":
                raise JobConflictError("Τρέχει pipeline job (apply/undo/create) — περίμενε να ολοκληρωθεί.")
            if probe_flock_busy(self.settings.drain_lock_path):
                raise JobConflictError("Το .drain.lock κατέχεται ήδη (π.χ. εξωτερικό tmux dj-drain).")
            if probe_flock_busy(self.settings.pipeline_lock_path):
                raise JobConflictError("Το .pipeline.lock είναι απασχολημένο.")
            if self._is_sync_active():
                raise JobConflictError("Τρέχει το dj-library-sync.service.")

            cmd = [
                self.settings.dj_curate_bin,
                "drain",
                "--max-downloads", "4",
                "--cpu-workers", "3",
            ]
            if batch_c:
                cmd.extend(["--batch", batch_c])
            if lossless_only:
                cmd.append("--lossless-only")
            if include_wishlist:
                cmd.append("--include-wishlist")

            job = JobState(
                job_id=self._next_id("drain"),
                kind="drain",
                batch_id=batch_c or "ALL",
                started_at=datetime.datetime.now().isoformat(timespec="seconds"),
                step="Downloading backlog",
            )
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=self._child_env(),
            )
            job.proc = proc
            self._drain_job = job

        def _watch() -> None:
            paused_requested = False
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    job.append_line(line)
                    if "Paused cleanly by SIGTERM" in line or "Received SIGTERM" in line:
                        paused_requested = True
                rc = proc.wait()
                job.finished_at = datetime.datetime.now().isoformat(timespec="seconds")
                if paused_requested or rc == -signal.SIGTERM:
                    job.status = "paused"
                    job.step = "Paused cleanly"
                elif rc == 0:
                    job.status = "completed"
                    job.step = "Done"
                else:
                    job.status = "failed"
                    job.error = f"dj-curate drain exited with code {rc}"
            except Exception as exc:
                job.status = "failed"
                job.error = str(exc)
                job.finished_at = datetime.datetime.now().isoformat(timespec="seconds")
            finally:
                with self._mutex:
                    job.proc = None
                    self._history.appendleft(job.to_dict())

        threading.Thread(target=_watch, daemon=True).start()
        return job.to_dict()

    def pause_drain(self) -> dict:
        """Send SIGTERM to app-managed drain subprocess so dj_curate pauses cleanly."""
        with self._mutex:
            job = self._drain_job
            if job is None or job.status != "running" or job.proc is None:
                if probe_flock_busy(self.settings.drain_lock_path):
                    raise JobConflictError(
                        "Το drain τρέχει από εξωτερική συνεδρία (tmux dj-drain) και δεν τερματίζεται από το UI."
                    )
                raise JobConflictError("Δεν υπάρχει ενεργό drain job από το UI.")
            proc = job.proc
            job.step = "Pausing cleanly..."
        proc.send_signal(signal.SIGTERM)
        return {"pausing": True, "job_id": job.job_id}

    def cancel_pipeline_job(self) -> dict:
        """Cancel active app-managed pipeline job (SIGTERM subprocess + cancel_event)."""
        with self._mutex:
            job = self._pipeline_job
            if job is None or job.status != "running":
                if probe_flock_busy(self.settings.pipeline_lock_path):
                    raise JobConflictError("Υπάρχει εξωτερικό .pipeline.lock που δεν ελέγχεται από το UI.")
                raise JobConflictError("Δεν υπάρχει ενεργό pipeline job για ακύρωση.")
            job.cancel_event.set()
            job.step = "Ακύρωση..."
            proc = job.proc
        if proc is not None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
        return {"cancelling": True, "job_id": job.job_id, "batch_id": job.batch_id}

    def clear_history(self, job_id: str = "") -> dict:
        """Clear all job history or remove a single finished entry by job_id."""
        jid = (job_id or "").strip()
        with self._mutex:
            before = len(self._history)
            if jid:
                self._history = deque((h for h in self._history if h.get("job_id") != jid), maxlen=20)
            else:
                self._history.clear()
            cleared = before - len(self._history)
            remaining = len(self._history)
        return {"cleared": cleared, "remaining": remaining}

    def start_create_batch(
        self,
        crates: list[str],
        batch_id: str = "",
        top_n: int = 120,
        offline: bool = False,
        include_lb: bool = False,
    ) -> dict:
        """Run export -> prune proposals -> discover (+ verify-add) in background under .pipeline.lock."""
        clean_crates = validate_batch_crates(self.settings, crates)
        bid = validate_batch_id(batch_id) if batch_id.strip() else suggest_next_batch_id(self.settings)
        if (self.settings.curation_dir / bid).exists() or (self.settings.curation_dir / "_archived" / bid).exists():
            raise ValueError(f"Το batch '{bid}' υπάρχει ήδη.")
        top_n = max(10, min(250, int(top_n)))

        with self._mutex:
            if self._pipeline_job and self._pipeline_job.status == "running":
                raise JobConflictError("Τρέχει ήδη άλλο pipeline job.")
            if self._is_sync_active():
                raise JobConflictError("Τρέχει το dj-library-sync.service.")
            lock_fp = _try_acquire_flock(self.settings.pipeline_lock_path)
            job = JobState(
                job_id=self._next_id("create"),
                kind="create_batch",
                batch_id=bid,
                started_at=datetime.datetime.now().isoformat(timespec="seconds"),
                step="1/3 Εξαγωγή ευρετηρίου",
            )
            self._pipeline_job = job

        def _cleanup_partial_draft() -> None:
            bdir = self.settings.curation_dir / bid
            undo_manifest = self.settings.trash_pruned_root / bid / "undo_manifest.json"
            if bdir.is_dir() and not undo_manifest.exists():
                try:
                    shutil.rmtree(bdir)
                except OSError:
                    pass

        def _worker() -> None:
            crates_arg = ";".join(clean_crates)
            try:
                if job.cancel_event.is_set():
                    raise PruneCancelledError("Ακυρώθηκε από τον χρήστη.")

                job.step = "1/3 Εξαγωγή ευρετηρίου"
                rc = self._run_cli_streaming(
                    [self.settings.dj_curate_bin, "export", "--batch", bid, "--crates", crates_arg],
                    job,
                )
                if job.cancel_event.is_set():
                    raise PruneCancelledError("Ακυρώθηκε από τον χρήστη.")
                if rc != 0:
                    raise RuntimeError(f"dj-curate export απέτυχε (exit {rc})")

                job.step = "2/3 Υπολογισμός προτάσεων αφαίρεσης"
                generate_prune_proposals(
                    self.settings,
                    bid,
                    clean_crates,
                    offline=offline,
                    log_cb=job.append_line,
                    cancel_event=job.cancel_event,
                )
                if job.cancel_event.is_set():
                    raise PruneCancelledError("Ακυρώθηκε από τον χρήστη.")

                job.step = "3/3 Αναζήτηση & επαλήθευση κομματιών"
                disc_cmd = [
                    self.settings.dj_curate_bin,
                    "discover",
                    "--batch", bid,
                    "--crates", crates_arg,
                    "--top", str(top_n),
                ]
                if offline:
                    disc_cmd.append("--offline")
                if include_lb:
                    disc_cmd.append("--include-lb")
                rc2 = self._run_cli_streaming(disc_cmd, job)
                if job.cancel_event.is_set():
                    raise PruneCancelledError("Ακυρώθηκε από τον χρήστη.")
                if rc2 != 0:
                    raise RuntimeError(f"dj-curate discover απέτυχε (exit {rc2})")

                job.status = "completed"
                job.step = "Έτοιμο για έλεγχο"
            except PruneCancelledError as exc:
                job.status = "cancelled"
                job.step = "Ακυρώθηκε"
                job.error = ""
                job.append_line(f"[cancel] {exc}")
                _cleanup_partial_draft()
            except Exception as exc:
                job.status = "failed"
                job.error = str(exc)
            finally:
                job.finished_at = datetime.datetime.now().isoformat(timespec="seconds")
                _release_flock(lock_fp)
                with self._mutex:
                    self._history.appendleft(job.to_dict())

        threading.Thread(target=_worker, daemon=True).start()
        return job.to_dict()

    def run_dry_run(self, kind: str, batch_id: str, prune_only: bool = False) -> dict:
        """Run fast read-only apply/undo --dry-run synchronously."""
        bid = validate_batch_id(batch_id)
        if kind == "apply":
            cmd = [self.settings.dj_curate_bin, "apply", "--batch", bid, "--dry-run"]
            if prune_only:
                cmd.append("--prune-only")
        elif kind == "undo":
            cmd = [self.settings.dj_curate_bin, "undo", "--batch", bid, "--dry-run"]
        else:
            raise ValueError(f"Άγνωστο dry-run: {kind}")

        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, env=self._child_env())
        output = (r.stdout or "").strip() or (r.stderr or "").strip()
        if r.returncode != 0:
            raise RuntimeError(output or f"dry-run exited {r.returncode}")
        return {"ok": True, "output": output}

    def start_execute_batch(
        self,
        batch_id: str,
        prune_only: bool = False,
        start_drain_after: bool = True,
        lossless_only: bool = False,
    ) -> dict:
        """Apply approved decisions under .pipeline.lock, release lock, then optionally start drain."""
        bid = validate_batch_id(batch_id)
        zfs = get_zfs_status()
        if zfs["brake_tripped"]:
            raise JobConflictError("Ενεργοποιήθηκε το όριο ZFS 72% brake.")

        with self._mutex:
            if self._pipeline_job and self._pipeline_job.status == "running":
                raise JobConflictError("Τρέχει ήδη άλλο pipeline job.")
            if self._drain_job and self._drain_job.status == "running":
                raise JobConflictError("Τρέχει drain — κάνε παύση πριν την εκτέλεση αλλαγών.")
            if probe_flock_busy(self.settings.drain_lock_path):
                raise JobConflictError("Το .drain.lock κατέχεται από εξωτερικό drain.")
            if self._is_sync_active():
                raise JobConflictError("Τρέχει το dj-library-sync.service.")
            lock_fp = _try_acquire_flock(self.settings.pipeline_lock_path)
            job = JobState(
                job_id=self._next_id("apply"),
                kind="execute_batch",
                batch_id=bid,
                started_at=datetime.datetime.now().isoformat(timespec="seconds"),
                step="Applying PRUNE & ADD" if not prune_only else "Applying PRUNE only",
            )
            self._pipeline_job = job

        def _worker() -> None:
            apply_ok = False
            try:
                cmd = [self.settings.dj_curate_bin, "apply", "--batch", bid, "--confirm"]
                if prune_only:
                    cmd.append("--prune-only")
                rc = self._run_cli_streaming(cmd, job)
                if rc != 0:
                    raise RuntimeError(f"dj-curate apply απέτυχε (exit {rc})")
                apply_ok = True
                job.status = "completed"
                job.step = "Applied"
            except Exception as exc:
                job.status = "failed"
                job.error = str(exc)
            finally:
                job.finished_at = datetime.datetime.now().isoformat(timespec="seconds")
                # Release .pipeline.lock BEFORE spawning drain!
                _release_flock(lock_fp)
                with self._mutex:
                    self._history.appendleft(job.to_dict())

            if apply_ok and not prune_only and start_drain_after:
                try:
                    self.start_drain(batch=bid, lossless_only=lossless_only)
                except Exception as exc:
                    job.append_line(f"[warn] Drain auto-start skipped: {exc}")

        threading.Thread(target=_worker, daemon=True).start()
        return job.to_dict()

    def start_undo_batch(self, batch_id: str) -> dict:
        """Restore all non-restored pruned tracks for a batch from quarantine."""
        bid = validate_batch_id(batch_id)
        with self._mutex:
            if self._pipeline_job and self._pipeline_job.status == "running":
                raise JobConflictError("Τρέχει ήδη άλλο pipeline job.")
            if (self._drain_job and self._drain_job.status == "running") or probe_flock_busy(self.settings.drain_lock_path):
                raise JobConflictError("Τρέχει drain — περίμενε ή κάνε παύση πριν το Undo.")
            if self._is_sync_active():
                raise JobConflictError("Τρέχει το dj-library-sync.service.")
            lock_fp = _try_acquire_flock(self.settings.pipeline_lock_path)
            job = JobState(
                job_id=self._next_id("undo"),
                kind="undo_batch",
                batch_id=bid,
                started_at=datetime.datetime.now().isoformat(timespec="seconds"),
                step="Restoring quarantined tracks",
            )
            self._pipeline_job = job

        def _worker() -> None:
            try:
                rc = self._run_cli_streaming(
                    [self.settings.dj_curate_bin, "undo", "--batch", bid],
                    job,
                )
                if rc != 0:
                    raise RuntimeError(f"dj-curate undo απέτυχε (exit {rc})")
                job.status = "completed"
                job.step = "Restored"
            except Exception as exc:
                job.status = "failed"
                job.error = str(exc)
            finally:
                job.finished_at = datetime.datetime.now().isoformat(timespec="seconds")
                _release_flock(lock_fp)
                with self._mutex:
                    self._history.appendleft(job.to_dict())

        threading.Thread(target=_worker, daemon=True).start()
        return job.to_dict()


async def stream_drain_log(settings: Settings) -> AsyncIterator[str]:
    """Async SSE generator tailing drain.log on demand (zero background polling when disconnected)."""
    log_path = settings.drain_log_path
    pos = 0
    if log_path.is_file():
        try:
            with open(log_path, encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
                pos = f.tell()
            for line in lines[-80:]:
                yield f"data: {line.rstrip()}\n\n"
        except OSError:
            pass
    else:
        yield "data: [drain.log δεν υπάρχει ακόμη]\n\n"

    ticks = 0
    while True:
        await asyncio.sleep(1.0)
        ticks += 1
        if log_path.is_file():
            try:
                size = log_path.stat().st_size
                if size < pos:
                    pos = 0
                if size > pos:
                    with open(log_path, encoding="utf-8", errors="replace") as f:
                        f.seek(pos)
                        chunk = f.read()
                        pos = f.tell()
                    for line in chunk.splitlines():
                        yield f"data: {line}\n\n"
                    continue
            except OSError:
                pass
        if ticks % 15 == 0:
            yield ": heartbeat\n\n"
