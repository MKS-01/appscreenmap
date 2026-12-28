"""`crawl --device <profile>`: crawl on the emulator a device profile names (adaptive audit, docs/PLAN.md §8.7).

The profile resolves to an installed AVD; one already running is used and left running, one this crawl boots is shut
down afterwards. A missing AVD stops with the command that creates it: nothing is created or downloaded here.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass

from appscreenmap.adaptive.profiles import find_avd, load_profiles, setup_command
from appscreenmap.drivers import emulator
from appscreenmap.drivers.base import DriverError

ORIENTATIONS = ("portrait", "landscape")


@dataclass
class DeviceRun:
    profile: str
    avd: str
    serial: str
    booted: bool  # we started it, so we stop it
    restore: Callable[[], None] | None = None

    def prepare(self, driver, orientation: str | None) -> None:
        driver.unlock()
        if orientation:
            before = driver.set_orientation(orientation)
            self.restore = lambda: driver.restore_rotation(before)
        else:
            driver.display_size()  # a device left rotated still reports its real size

    def close(self) -> None:
        if self.restore:
            try:
                self.restore()
            except DriverError as e:
                print(f"  ! could not restore the rotation on {self.serial}: {e}", file=sys.stderr)
        if self.booted:
            print(f"shutting down {self.avd} (this crawl started it)")
            emulator.shutdown(self.serial)


def profiles() -> list[str]:
    return list(load_profiles())


def status() -> list[tuple[str, str | None, str]]:
    """(profile, installed AVD or None, the command that creates it), for `doctor`."""
    return [(p, find_avd(p), setup_command(p)) for p in load_profiles()]


def start(profile: str) -> DeviceRun | int:
    """The running or freshly booted emulator for `profile`, or an exit code after saying what to set up."""
    avd = find_avd(profile)
    if not avd:
        label = load_profiles()[profile]["label"]
        print(
            f"No {label} emulator is set up for `--device {profile}`. Create one (a system image is a few GB), then"
            f" run the crawl again:\n  {setup_command(profile)}",
            file=sys.stderr,
        )
        return 2
    up = emulator.running()
    if avd in up:
        print(f"device: {avd} ({up[avd]}), already running")
        return DeviceRun(profile, avd, up[avd], booted=False)
    print(f"device: booting {avd} for the {profile} profile…")
    try:
        serial = emulator.boot(avd)
    except DriverError as e:
        print(f"could not start {avd}: {e}", file=sys.stderr)
        return 1
    return DeviceRun(profile, avd, serial, booted=True)


def condition(profile: str, device: dict, orientation: str | None = None) -> dict:
    """`run.condition`: which window this crawl saw, from the device facts read at the start."""
    disp = device.get("display") or {}
    w, h = disp.get("width_dp"), disp.get("height_dp")
    orient = orientation or (("landscape" if w > h else "portrait") if w and h else None)
    cid = "-".join(x for x in (profile, orient) if x)
    return {
        "id": cid,
        "profile": profile,
        "width_dp": w,
        "height_dp": h,
        "window_class": disp.get("window_class"),
        "orientation": orient,
        "posture": None,
    }
