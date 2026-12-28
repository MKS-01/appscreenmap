"""Device profiles (`devices.json`) and which installed emulator answers each one. Reads files only: never creates an
AVD or downloads a system image (several GB; the developer runs the printed command).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

DEVICES = Path(__file__).with_name("devices.json")


def load_profiles() -> dict:
    return json.loads(DEVICES.read_text())["profiles"]


def avd_home() -> Path:
    if env := os.environ.get("ANDROID_AVD_HOME"):
        return Path(env)
    if root := os.environ.get("ANDROID_USER_HOME") or os.environ.get("ANDROID_EMULATOR_HOME"):
        return Path(root) / "avd"
    return Path.home() / ".android" / "avd"


def _ini(p: Path) -> dict[str, str]:
    out = {}
    try:
        for line in p.read_text(errors="replace").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def installed_avds(home: Path | None = None) -> dict[str, dict]:
    """{avd name: {"hardware", "sysimage", "width", "height", "density", "hinge"}} from each AVD's config.ini."""
    home = home or avd_home()
    out = {}
    for ini in sorted(home.glob("*.ini")) if home.is_dir() else []:
        path = _ini(ini).get("path")
        folder = Path(path) if path and Path(path).is_dir() else home / f"{ini.stem}.avd"
        cfg = _ini(folder / "config.ini")
        if not cfg:
            continue
        out[ini.stem] = {
            "hardware": cfg.get("hw.device.name"),
            "sysimage": cfg.get("image.sysdir.1"),
            "width": int(cfg.get("hw.lcd.width") or 0) or None,
            "height": int(cfg.get("hw.lcd.height") or 0) or None,
            "density": int(cfg.get("hw.lcd.density") or 0) or None,
            "hinge": cfg.get("hw.sensor.hinge") == "yes",
        }
    return out


def find_avd(profile: str, home: Path | None = None) -> str | None:
    """The installed AVD for a profile, preferring the hardware listed first in devices.json."""
    hardware = load_profiles()[profile]["android"]["hardware"]
    avds = installed_avds(home)
    for hw in hardware:
        for name, a in avds.items():
            if a["hardware"] == hw:
                return name
    return None


def setup_command(
    profile: str, sysimage: str = "system-images;android-37.0;google_apis_playstore;arm64-v8a"
) -> str:
    """The one line that creates the profile's AVD; the developer runs it (and `sdkmanager` for the image first)."""
    hw = load_profiles()[profile]["android"]["hardware"][0]
    return f'sdkmanager "{sysimage}" && avdmanager create avd -n {hw.title()} -k "{sysimage}" -d {hw}'


def dp(px: int | None, density: int | None) -> int | None:
    return round(px * 160 / density) if px and density else None
