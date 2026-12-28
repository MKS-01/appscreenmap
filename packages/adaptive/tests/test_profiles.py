"""Profiles resolve to installed AVDs from config.ini files alone: no emulator needed."""

from __future__ import annotations

from appscreenmap.adaptive.profiles import dp, find_avd, installed_avds, load_profiles, setup_command


def _avd(home, name, hardware, w=1080, h=2400, density=420, hinge=False):
    folder = home / f"{name}.avd"
    folder.mkdir(parents=True)
    (home / f"{name}.ini").write_text(f"avd.ini.encoding=UTF-8\npath={folder}\ntarget=android-37\n")
    (folder / "config.ini").write_text(
        f"hw.device.name={hardware}\nhw.lcd.width={w}\nhw.lcd.height={h}\nhw.lcd.density={density}\n"
        + ("hw.sensor.hinge=yes\n" if hinge else "")
    )


def test_profiles_resolve_by_hardware(tmp_path):
    _avd(tmp_path, "Alpha_Phone", "pixel_10_pro")
    _avd(tmp_path, "Bravo_Fold", "pixel_10_pro_fold", 2076, 2152, 390, hinge=True)
    assert find_avd("phone", tmp_path) == "Alpha_Phone"
    assert find_avd("foldable", tmp_path) == "Bravo_Fold"
    assert find_avd("tablet", tmp_path) is None
    fold = installed_avds(tmp_path)["Bravo_Fold"]
    assert fold["hinge"] and dp(fold["width"], fold["density"]) == 852


def test_first_listed_hardware_wins(tmp_path):
    _avd(tmp_path, "Old", "pixel_fold")
    _avd(tmp_path, "New", "pixel_10_pro_fold")
    assert find_avd("foldable", tmp_path) == "New"


def test_missing_profile_gets_a_setup_line_and_nothing_is_created(tmp_path):
    cmd = setup_command("tablet")
    assert "sdkmanager" in cmd and "avdmanager create avd" in cmd and "-d medium_tablet" in cmd
    assert list(tmp_path.iterdir()) == []


def test_every_profile_names_android_hardware():
    for p in load_profiles().values():
        assert p["label"] and p["android"]["hardware"]
