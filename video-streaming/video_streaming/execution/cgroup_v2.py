"""Attempt-scoped CPU and memory enforcement with cgroup v2.

The caller must pass a delegated cgroup-v2 directory whose cpu, memory and
pids controllers are already enabled. Every workload process is created with
clone3(CLONE_INTO_CGROUP); there is deliberately no post-fork migration fallback.
"""
import os
import shutil
import subprocess
import time
import uuid
from datetime import datetime, timezone


class CgroupV2Unavailable(RuntimeError):
    """Required cgroup v2 delegation or controller support is unavailable."""


class CgroupV2CleanupError(RuntimeError):
    """The attempt cgroup still contains processes and cannot be removed."""


def _write(path, value):
    with open(path, "w") as stream:
        stream.write(str(value))


def _read_key_values(path):
    values = {}
    with open(path, "r") as stream:
        for line in stream:
            key, value = line.split(None, 1)
            values[key] = int(value.strip())
    return values


class AttemptCgroupV2:
    """One cgroup per Attempt; CPU, memory and PID limits apply at process creation.

    A small native launcher uses clone3(CLONE_INTO_CGROUP), so the target
    process is born inside the Attempt cgroup. Unsupported kernels or seccomp
    policies fail closed; there is no unsafe fork-then-migrate fallback.
    """

    REQUIRED_CONTROLLERS = ("cpu", "memory", "pids")

    def __init__(self, delegated_root, cpu_max, memory_max, attempt_id=None,
                 pids_max=64, helper_path="/usr/local/bin/video-cgroup-exec"):
        self.root = os.path.realpath(delegated_root)
        self.attempt_id = str(attempt_id or uuid.uuid4().hex)
        if not self.attempt_id or any(
                char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
                for char in self.attempt_id):
            raise ValueError("attempt_id must be a safe path component")
        if not isinstance(cpu_max, str) or len(cpu_max.split()) != 2:
            raise ValueError("cpu_max must be '<quota> <period>'")
        quota, period = cpu_max.split()
        if not quota.isdigit() or not period.isdigit() or int(quota) <= 0 or int(period) <= 0:
            raise ValueError("cpu_max quota and period must be positive integers")
        if not isinstance(memory_max, int) or isinstance(memory_max, bool) or memory_max <= 0:
            raise ValueError("memory_max must be a positive integer")

        if not isinstance(pids_max, int) or isinstance(pids_max, bool) or pids_max <= 0:
            raise ValueError("pids_max must be a positive integer")
        if not isinstance(helper_path, str) or not helper_path:
            raise ValueError("helper_path is required")
        self.pids_max = pids_max
        self.helper_path = helper_path

        controllers_path = os.path.join(self.root, "cgroup.controllers")
        subtree_path = os.path.join(self.root, "cgroup.subtree_control")
        if not os.path.isfile(controllers_path) or not os.path.isfile(subtree_path):
            raise CgroupV2Unavailable("delegated_root is not a cgroup v2 directory")
        with open(controllers_path, "r") as stream:
            available = set(stream.read().split())
        with open(subtree_path, "r") as stream:
            enabled = set(stream.read().split())
        missing = set(self.REQUIRED_CONTROLLERS) - available
        disabled = set(self.REQUIRED_CONTROLLERS) - enabled
        if missing or disabled:
            raise CgroupV2Unavailable(
                "required controllers unavailable={} disabled={}".format(
                    sorted(missing), sorted(disabled)
                )
            )

        self.path = os.path.join(self.root, "attempt-" + self.attempt_id)
        os.mkdir(self.path)
        try:
            _write(os.path.join(self.path, "cpu.max"), cpu_max)
            _write(os.path.join(self.path, "memory.max"), memory_max)
            _write(os.path.join(self.path, "pids.max"), pids_max)
            required = (
                "cgroup.procs", "cgroup.events", "cgroup.kill",
                "cpu.stat", "memory.peak", "memory.events",
                "pids.current", "pids.events",
            )
            absent = [
                name for name in required
                if not os.path.exists(os.path.join(self.path, name))
            ]
            if absent:
                raise CgroupV2Unavailable(
                    "kernel lacks required cgroup files: {}".format(", ".join(absent))
                )
        except BaseException:
            os.rmdir(self.path)
            raise
        self._closed = False
        self._sealed = False
        self._processes = []
        self._termination_requested = False

    def spawn(self, command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
              stderr=subprocess.PIPE, env=None):
        """Create the target directly inside this cgroup with atomic PID admission."""
        if self._closed or self._sealed:
            raise CgroupV2CleanupError("attempt cgroup is sealed for termination")
        if not command or not isinstance(command, (list, tuple)):
            raise ValueError("command must be a non-empty argument sequence")
        if not os.path.isfile(self.helper_path) or not os.access(
                self.helper_path, os.X_OK):
            raise CgroupV2Unavailable(
                "atomic cgroup launcher is missing or not executable"
            )

        child_env = dict(os.environ if env is None else env)
        executable = command[0]
        if not isinstance(executable, str) or not executable:
            raise ValueError("command executable must be a non-empty string")
        if os.path.dirname(executable):
            resolved_executable = os.path.abspath(executable)
        else:
            resolved_executable = shutil.which(
                executable, path=child_env.get("PATH", os.defpath)
            )
            if resolved_executable:
                resolved_executable = os.path.abspath(resolved_executable)
        if not resolved_executable or not os.path.isabs(resolved_executable):
            raise FileNotFoundError(
                "Attempt command executable could not be resolved to an absolute path"
            )
        command = [resolved_executable] + list(command[1:])

        cgroup_fd = os.open(self.path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        # The worker signs termination receipts; media binaries process
        # untrusted inputs and must never inherit the receipt-signing seed.
        child_env.pop("ATTEMPT_TERMINATION_RECEIPT_PRIVATE_KEY_B64", None)
        try:
            process = subprocess.Popen(
                [self.helper_path, str(cgroup_fd), "--"] + list(command),
                stdin=stdin, stdout=stdout, stderr=stderr, env=child_env,
                pass_fds=(cgroup_fd,), start_new_session=True, bufsize=0,
            )
        finally:
            os.close(cgroup_fd)

        process._video_service_process_group = True
        process._video_service_cgroup = self
        self._processes.append(process)
        return process

    def usage(self):
        """Return Attempt-wide kernel counters, not per-process measurements."""
        with open(os.path.join(self.path, "memory.peak"), "r") as stream:
            memory_peak_bytes = int(stream.read().strip())
        return {
            "cpu": _read_key_values(os.path.join(self.path, "cpu.stat")),
            "memory_peak_bytes": memory_peak_bytes,
            "memory_events": _read_key_values(
                os.path.join(self.path, "memory.events")
            ),
            "pids_current": self._read_pids_current(),
            "pids_events": _read_key_values(os.path.join(self.path, "pids.events")),
        }

    def _read_pids_current(self):
        with open(os.path.join(self.path, "pids.current"), "r") as stream:
            return int(stream.read().strip())

    def seal(self):
        """Prevent any new process from entering this Attempt cgroup."""
        if self._closed:
            raise CgroupV2CleanupError("Attempt cgroup is already closed")
        if self._sealed:
            return
        pids_max_path = os.path.join(self.path, "pids.max")
        _write(pids_max_path, 0)
        with open(pids_max_path, "r", encoding="ascii") as stream:
            if stream.read().strip() != "0":
                raise CgroupV2CleanupError(
                    "kernel did not seal Attempt cgroup with pids.max=0"
                )
        self._sealed = True

    def terminate(self):
        """Seal and kill every process in this Attempt cgroup."""
        if self._closed:
            return
        seal_error = None
        try:
            self.seal()
        except Exception as exc:
            # A failed admission seal must not prevent a best-effort cgroup-wide
            # kill. The caller still receives an error and must not issue a
            # termination receipt or release capacity without verified emptiness.
            seal_error = exc
        try:
            _write(os.path.join(self.path, "cgroup.kill"), 1)
        except Exception as kill_error:
            if seal_error is not None:
                raise CgroupV2CleanupError(
                    "Attempt cgroup sealing and kill both failed"
                ) from kill_error
            raise
        self._termination_requested = True
        if seal_error is not None:
            raise CgroupV2CleanupError(
                "Attempt cgroup kill requested after admission seal failed"
            ) from seal_error

    def wait_empty(self, timeout_seconds):
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        deadline = time.monotonic() + timeout_seconds
        events_path = os.path.join(self.path, "cgroup.events")
        while time.monotonic() < deadline:
            events = _read_key_values(events_path)
            if events.get("populated") == 0:
                return True
            time.sleep(min(0.05, max(0, deadline - time.monotonic())))
        return False

    def scope_identity(self):
        """Return the exact host-local cgroup identity before any child is admitted."""
        if self._closed:
            raise CgroupV2CleanupError(
                "scope identity requires a still-present Attempt cgroup"
            )
        stat = os.stat(self.path)
        with open(
                "/proc/sys/kernel/random/boot_id", "r", encoding="ascii") as stream:
            boot_id = stream.read().strip()
        return {
            "scope_id": os.path.basename(self.path),
            "scope_device": int(stat.st_dev),
            "scope_inode": int(stat.st_ino),
            "boot_id": boot_id,
        }

    def termination_receipt_payload(self, context):
        """Seal the scope and build claims only after the kernel reports it empty."""
        if self._closed:
            raise CgroupV2CleanupError(
                "termination receipt requires a still-present cgroup"
            )
        self.seal()
        if not self.wait_empty(0.05):
            raise CgroupV2CleanupError(
                "termination receipt requires an empty, sealed cgroup"
            )
        required = {
            "job_id", "workflow_id", "stage_id",
            "lease_identity_sha256", "worker_id",
        }
        if not isinstance(context, dict) or set(context) != required:
            raise ValueError("termination receipt context is incomplete")
        stat = os.stat(self.path)
        with open(
                "/proc/sys/kernel/random/boot_id", "r", encoding="ascii") as stream:
            boot_id = stream.read().strip()
        exit_codes = []
        for process in self._processes:
            code = process.poll()
            if code is None:
                raise CgroupV2CleanupError(
                    "supervised process has not been reaped; refusing receipt"
                )
            exit_codes.append(int(code))
        if len(exit_codes) > 256:
            raise CgroupV2CleanupError(
                "Attempt spawned too many processes for a bounded receipt"
            )
        return {
            "schema_version": 1,
            "attempt_id": self.attempt_id,
            "job_id": context["job_id"],
            "workflow_id": context["workflow_id"],
            "stage_id": context["stage_id"],
            "lease_identity_sha256": context["lease_identity_sha256"],
            "worker_id": context["worker_id"],
            "scope_id": os.path.basename(self.path),
            "scope_device": int(stat.st_dev),
            "scope_inode": int(stat.st_ino),
            "boot_id": boot_id,
            "monotonic_ns": time.monotonic_ns(),
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "outcome": (
                "CGROUP_KILL" if self._termination_requested
                else "NATURAL_EXIT"
            ),
            "process_exit_codes": exit_codes,
        }

    def cleanup(self, timeout_seconds=5.0):
        """Remove only after sealing and confirming the entire cgroup is empty."""
        if self._closed:
            return
        self.seal()
        if not self.wait_empty(timeout_seconds):
            raise CgroupV2CleanupError(
                "attempt cgroup is still populated; refusing to remove it"
            )
        os.rmdir(self.path)
        self._closed = True
