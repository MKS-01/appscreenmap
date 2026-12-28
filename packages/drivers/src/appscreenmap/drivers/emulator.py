"""Start and stop an Android emulator by AVD name, for a crawl on a given device profile. Never creates an AVD."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

from .android import AdbDriver
from .base import DriverError

BOOT_TIMEOUT_S = 300  # a cold boot of a foldable or tablet image on Apple silicon takes 1–3 minutes


def find_emulator() -> str | None:
    if path := shutil.which("emulator"):
        return path
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if (root := os.environ.get(env)) and (p := Path(root) / "emulator" / "emulator").is_file():
            return str(p)
    for root in (Path.home() / "Library/Android/sdk", Path.home() / "Android/Sdk"):
        if (p := root / "emulator" / "emulator").is_file():
            return str(p)
    return None


def avd_name(serial: str, adb: str | None = None) -> str | None:
    """The AVD a running emulator was started from."""
    adb = adb or shutil.which("adb") or "adb"
    try:
        out = subprocess.run(
            [adb, "-s", serial, "shell", "getprop", "ro.boot.qemu.avd_name"],
            check=False, capture_output=True, text=True, timeout=10,
        ).stdout.strip()  # fmt: skip
        if out:
            return out
        lines = (
            subprocess.run(
                [adb, "-s", serial, "emu", "avd", "name"],
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
            .stdout.strip()
            .splitlines()
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return lines[0].strip() if lines and lines[0].strip() != "OK" else None


def running(adb: str | None = None) -> dict[str, str]:
    """{AVD name: serial} for every emulator that is up."""
    out = {}
    for serial, state in AdbDriver.list_devices(adb):
        if serial.startswith("emulator-") and state == "device" and (name := avd_name(serial, adb)):
            out[name] = serial
    return out


def boot(avd: str, timeout: float = BOOT_TIMEOUT_S, adb: str | None = None) -> str:
    """Start `avd` (no snapshot saved, so the developer's emulator state is untouched) and return its serial once
    Android has finished booting."""
    emu = find_emulator()
    if not emu:
        raise DriverError(
            "the Android emulator isn't installed (Android Studio → SDK Manager → Android Emulator)"
        )
    before = {s for s, _ in AdbDriver.list_devices(adb)}
    proc = subprocess.Popen(
        [emu, "-avd", avd, "-no-snapshot-save", "-no-boot-anim"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
    )  # fmt: skip
    adb = adb or shutil.which("adb") or "adb"
    try:
        return _wait_for_boot(avd, proc, before, timeout, adb)
    except BaseException:  # Ctrl-C too: the emulator has its own session and would outlive us
        proc.terminate()
        raise


def _wait_for_boot(avd: str, proc: subprocess.Popen, before: set[str], timeout: float, adb: str) -> str:
    end = time.monotonic() + timeout
    serial = None
    while time.monotonic() < end:
        if proc.poll() is not None:
            raise DriverError(f"the emulator for {avd} exited; run `emulator -avd {avd}` to see why")
        if serial is None:
            serial = next(
                (
                    s
                    for s, _ in AdbDriver.list_devices(adb)
                    if s.startswith("emulator-") and s not in before and avd_name(s, adb) == avd
                ),
                None,
            )
        if serial:
            try:
                done = subprocess.run(
                    [adb, "-s", serial, "shell", "getprop sys.boot_completed; pm path android"],
                    check=False, capture_output=True, text=True, timeout=10,
                ).stdout.split()  # fmt: skip
            except subprocess.TimeoutExpired:
                done = []
            if (
                done[:1] == ["1"] and len(done) > 1
            ):  # the package manager answers a little after the boot flag
                return serial
        time.sleep(3)
    raise DriverError(f"{avd} didn't finish booting in {timeout:.0f} s")


def shutdown(serial: str, adb: str | None = None) -> None:
    adb = adb or shutil.which("adb") or "adb"
    subprocess.run([adb, "-s", serial, "emu", "kill"], check=False, capture_output=True, timeout=30)
