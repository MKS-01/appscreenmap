"""Check the setup and crawl an app: `doctor`, `crawl`."""

from __future__ import annotations

import os
import shutil
import signal
import sys
import tempfile
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path

from appscreenmap.a11y.checks import audit_run
from appscreenmap.a11y.report import write_reports
from appscreenmap.adaptive import add_sizes
from appscreenmap.adaptive import android_facts as adaptive_android
from appscreenmap.adaptive import build_audit as adaptive_audit
from appscreenmap.adaptive import ios_facts as adaptive_ios
from appscreenmap.adaptive import write_audit as write_adaptive_audit
from appscreenmap.core import __version__, accounts, activity, locales
from appscreenmap.core.config import CrawlConfig
from appscreenmap.core.model import AppMap
from appscreenmap.core.runs import new_run_dir, update_index
from appscreenmap.core.timeline import finish as finish_timeline
from appscreenmap.crawler.explorer import CrawlAborted, Explorer
from appscreenmap.drivers.android import AdbDriver
from appscreenmap.drivers.apkinfo import apk_info, find_aapt2
from appscreenmap.drivers.base import DriverError
from appscreenmap.drivers.device import describe
from appscreenmap.drivers.logcat import LOG as LOGS_LOG
from appscreenmap.drivers.logcat import LogcatCapture
from appscreenmap.exporters.export import export_run
from appscreenmap.reports.pdf import INSTALL as PDF_INSTALL
from appscreenmap.reports.pdf import find_chrome
from appscreenmap.reports.perf import summarize as summarize_perf
from appscreenmap.security import network
from appscreenmap.security.applogs import masker
from appscreenmap.store import android_facts, build_audit, ios_facts
from appscreenmap.store import write_audit as write_store_audit

from . import devices
from .serve import _web_dist


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _doctor_ios(row) -> None:
    """iOS Simulator tooling. Optional: nothing here fails `doctor` unless an iOS simulator is booted without idb."""
    if sys.platform != "darwin":
        return
    xcrun = shutil.which("xcrun")
    if not xcrun:
        print("  · iOS: Xcode not installed (optional: only needed to crawl iOS apps)")
        return
    from appscreenmap.drivers.ios import IosSimulatorDriver

    sims = IosSimulatorDriver.list_devices()
    idb = bool(shutil.which("idb") or shutil.which("uvx"))
    companion = bool(shutil.which("idb_companion"))
    row(
        True,
        "iOS simulators booted",
        ", ".join(f"{u[:8]} {n}" for u, n in sims) or "none (boot one in Device Hub)",
    )
    if sims or idb or companion:
        row(
            idb,
            "idb client (iOS taps and accessibility tree)",
            "found" if idb else "`uv tool install fb-idb`",
        )
        row(companion, "idb_companion", "found" if companion else "`brew install facebook/fb/idb-companion`")


def cmd_doctor(args) -> int:
    ok = True

    def row(good: bool, label: str, detail: str = "") -> None:
        nonlocal ok
        ok &= good
        print(f"  {'ok' if good else 'fail':<5} {label}{' · ' + detail if detail else ''}")

    print(f"AppScreenMap {__version__}")
    adb = shutil.which("adb")
    row(bool(adb), "adb", adb or "install Android platform-tools")
    attached = AdbDriver.list_devices()
    ready = [s for s, st in attached if st == "device"]
    row(bool(ready), "device", ", ".join(f"{s} ({st})" for s, st in attached) or "none connected")
    for serial in ready:
        d = AdbDriver(serial)
        info = d.info()
        row(True, f"{serial}", f"{describe(info)}, {info['width']}x{info['height']}")
        proxy = d.get_http_proxy()
        if proxy.startswith(network.EMULATOR_HOST + ":"):  # a killed `crawl --network` left it: no internet
            row(
                False,
                f"{serial} proxy left on",
                f"{proxy}: adb -s {serial} shell settings put global http_proxy :0",
            )
        elif proxy:
            row(True, f"{serial} http proxy", proxy)
    _doctor_ios(row)
    for name, avd, setup in devices.status():
        row(True, f"device profile {name} (optional: crawl --device)", avd or f"not set up: {setup}")
    mitm = network.find_mitmdump()
    row(True, "mitmproxy (optional: crawl --network)", mitm or network.INSTALL)
    aapt2 = find_aapt2()
    row(bool(aapt2), "aapt2 (optional: activity coverage)", aapt2 or "not found in Android SDK build-tools")
    chrome = find_chrome()
    row(True, "Chrome / Chromium (optional: report --format pdf)", chrome or PDF_INSTALL)
    dist = _web_dist()
    row(
        dist is not None,
        "web viewer build (for `serve`)",
        str(dist) if dist else "run `bun install && make viewer`",
    )
    return 0 if ok else 1


def _setup_android(args, cfg: CrawlConfig):
    """Connect, install if asked, and describe the app. Returns (driver, app, package, launch_activity) or an exit code."""
    d = AdbDriver(args.serial)
    app: dict = {}
    if args.apk:
        apk = Path(args.apk)
        if not apk.is_file():
            print(f"APK not found: {apk}", file=sys.stderr)
            return 2
        app = apk_info(apk)
        package = args.package or app.get("package")
        if not package:
            print(
                "Could not read the package name from the APK (aapt2 missing?). Pass --package.",
                file=sys.stderr,
            )
            return 2
        print(f"installing {apk.name} ({package})")
        d.install(apk, grant=cfg.grant_permissions)
    else:
        package = args.package
        if not d.is_installed(package):
            print(f"{package} is not installed on {d.serial}. Pass --apk to install it.", file=sys.stderr)
            return 2
        remote = d.apk_path(package)
        if remote and find_aapt2():
            with tempfile.TemporaryDirectory() as tmp:
                try:
                    d.pull(remote, Path(tmp) / "base.apk")
                    app = apk_info(Path(tmp) / "base.apk")
                except DriverError:
                    app = {}
    app.setdefault("package", package)
    app.setdefault("version", d.app_version(package))
    app.setdefault("label", package.rsplit(".", 1)[-1])
    app.setdefault("activities", [])
    launch = args.activity or app.get("launch_activity") or d.resolve_launch_activity(package)
    app["launch_activity"] = launch

    return d, app, package, launch


def _setup_ios(args, cfg: CrawlConfig):
    """Same for an iOS Simulator: install a `.app` if given, read its Info.plist. Returns (driver, app, bundle_id, None)."""
    import plistlib

    from appscreenmap.drivers.ios import IosSimulatorDriver

    d = IosSimulatorDriver(args.serial)
    app: dict = {}
    if args.app:
        bundle = Path(args.app)
        plist = bundle / "Info.plist"
        if not plist.is_file():
            print(
                f"Not an app bundle (no Info.plist): {bundle}. Pass the .app from an iphonesimulator build.",
                file=sys.stderr,
            )
            return 2
        info = plistlib.loads(plist.read_bytes())
        package = args.package or info.get("CFBundleIdentifier")
        app = {
            "package": package,
            "version": info.get("CFBundleShortVersionString"),
            "build": info.get("CFBundleVersion"),
            "label": info.get("CFBundleDisplayName") or info.get("CFBundleName"),
            "min_os": info.get("MinimumOSVersion"),
        }
        print(f"installing {bundle.name} ({package})")
        d.install(bundle)
    else:
        package = args.package
        if not d.is_installed(package):
            print(f"{package} is not installed on {d.udid}. Pass --app to install it.", file=sys.stderr)
            return 2
        app = {"version": d.app_version(package)}
    app.setdefault("package", package)
    app.setdefault("label", package.rsplit(".", 1)[-1])
    app["platform"] = "ios"
    app["activities"] = []
    app["launch_activity"] = None
    return d, app, package, None


def _store_audit(run_dir: Path, args, d, package: str, ios: bool) -> dict | None:
    """Write audits/store.json and audits/adaptive.json from the crawled build (SDK levels, manifest / Info.plist).
    Never fails a crawl; returns the store audit, or None if it couldn't run."""

    def both(build: Path | str) -> dict:
        facts = ios_facts(build) if ios else android_facts(build)
        audit = build_audit(facts)
        write_store_audit(run_dir, audit)
        try:
            adaptive = adaptive_audit(adaptive_ios(build) if ios else adaptive_android(build))
            write_adaptive_audit(run_dir, add_sizes(run_dir, adaptive))
        except Exception as e:  # noqa: BLE001 (only here to keep the crawl alive; the audit is optional)
            print(f"  adaptive check skipped: {e}", file=sys.stderr)
        return audit

    try:
        if ios:
            return both(args.app) if args.app else None
        if args.apk:
            return both(args.apk)
        # crawled an installed app: read a pulled copy of its APK
        remote = d.apk_path(package)
        if not remote:
            return None
        with tempfile.TemporaryDirectory() as tmp:
            d.pull(remote, Path(tmp) / "base.apk")
            return both(Path(tmp) / "base.apk")
    except (DriverError, OSError, ValueError, KeyError) as e:
        print(f"  store readiness skipped: {e}", file=sys.stderr)
        return None


def _apply_locale(d, package: str, cfg: CrawlConfig, device: dict) -> dict:
    """Put the app in `cfg.locale` (when asked), and say so when we have no safety words for the language it is shown in."""
    shown = cfg.locale or ((device.get("settings") or {}).get("locale") or "")
    out: dict = {"requested": cfg.locale or None, "applied": False, "before": "", "shown": shown or None}
    if cfg.locale:
        try:
            out["before"] = d.get_app_locales(package)
            out["applied"] = d.set_app_locales(package, cfg.locale)
        except DriverError as e:
            print(f"  could not set the app language: {e}", file=sys.stderr)
        if out["applied"]:
            print(f"app language: {cfg.locale}")
        else:
            print(
                f"  ! could not set the app language to {cfg.locale} (Android 13+ is needed, and the app must have "
                "that language); the crawl continues in whatever language the app shows.",
                file=sys.stderr,
            )
    out["words_for_language"] = locales.covers(shown)
    if not out["words_for_language"]:
        print(
            f"  ! no safety words for the language '{shown}': buttons like log out, delete or pay in that language "
            "are not recognised. Add them under [safety] blocked_text in your config.",
            file=sys.stderr,
        )
    return out


def cmd_crawl(args) -> int:
    if args.orientation and not args.device:
        print("--orientation goes with --device.", file=sys.stderr)
        return 2
    if args.device and (args.serial or args.app or args.platform == "ios"):
        print(
            "--device picks the Android emulator itself: drop --serial / --app / --platform ios.",
            file=sys.stderr,
        )
        return 2
    with ExitStack() as cleanup:  # shuts down the emulator a device profile booted, however the crawl ends
        return _crawl(args, cleanup)


def _crawl(args, cleanup: ExitStack) -> int:
    cfg = CrawlConfig.load(
        args.config,
        max_steps=args.max_steps,
        max_minutes=args.max_minutes,
        clear_data=True if args.clear_data else None,
        settle_seconds=args.settle,
        font_scale=args.font_scale,
        locale=args.locale,
        disable_animations=False if args.keep_animations else None,
    )
    if missing := cfg.missing_secrets():
        print(
            f"Set {', '.join(missing)} in the environment: [inputs] uses them as ${{NAME}} placeholders.",
            file=sys.stderr,
        )
        return 2
    activity.add_secrets(os.environ.get(n) for n in cfg.secret_names())
    ios = bool(args.app) or args.platform == "ios"
    if (args.network or args.logs) and ios:
        print("--network and --logs work on Android for now (iOS simulators are planned).", file=sys.stderr)
        return 2
    if args.network and not network.find_mitmdump():
        print(f"--network needs mitmproxy: {network.INSTALL}", file=sys.stderr)
        return 2
    if ios:
        cfg.measure_load = (
            False  # load timing reads Android's frame counters; iOS has no equivalent wired yet
        )
    device_run = None
    if args.device:
        device_run = devices.start(args.device)
        if isinstance(device_run, int):
            return device_run
        cleanup.callback(device_run.close)
        args.serial = device_run.serial
    setup = (_setup_ios if ios else _setup_android)(args, cfg)
    if isinstance(setup, int):
        return setup
    d, app, package, launch = setup
    if device_run:
        device_run.prepare(d, args.orientation)

    if cfg.uses_account():
        acct = accounts.load_or_create(package, cfg.account_email)
        os.environ.update(accounts.env_for(acct))
        activity.add_secrets([acct["password"]])
        print(
            f"test account: {acct['email']} ({'new, saved to' if acct['new'] else 'reusing'} {acct['path']}; "
            f"status {acct['status']})"
        )

    original_font_scale = None
    if cfg.font_scale:
        original_font_scale = d.get_font_scale()
        d.set_font_scale(cfg.font_scale)

    runs_root = Path(args.out)
    # Android and iOS builds of one app have different screens: keep their runs in separate project folders.
    project = args.project or (f"{package.rsplit('.', 1)[-1]}-ios" if ios else None)
    run_dir = new_run_dir(runs_root, package, args.name, project)
    activity.bind_run(run_dir)
    run = {
        "id": run_dir.name,
        "status": "running",
        "started_at": _now(),
        "finished_at": None,
        "tool": f"appscreenmap {__version__}",
        "app": app,
        "device": d.info(),
        "config": cfg.to_dict(),
    }
    if device_run:
        run["device"]["profile"] = args.device
        # The plain phone crawl is the baseline the other sizes are compared with, so it carries no condition.
        if args.device != "phone" or args.orientation:
            run["condition"] = devices.condition(args.device, run["device"], args.orientation)
    amap = AppMap(run)
    amap.save(run_dir / "map.json")
    update_index(runs_root)
    print(
        f"mapping {app.get('label')} {app.get('version') or ''} on {run['device']['name']} ({run['device']['type']}) into {run_dir}"
    )
    print(
        f"   budget: {cfg.max_steps} steps / {cfg.max_minutes:g} min   "
        f"(live view: appscreenmap serve --runs {runs_root})"
    )

    anim = None
    if cfg.disable_animations:
        anim = d.get_animations()
        d.set_animations(0)
    if cfg.clear_data:
        d.clear_data(package)
    if cfg.grant_permissions:
        d.grant_all(package)
    d.clear_crash_log()
    original_locale = None
    run["locale"] = _apply_locale(d, package, cfg, run["device"])
    if run["locale"]["applied"]:
        original_locale = run["locale"].pop("before")
    run["locale"].pop("before", None)
    amap.save(run_dir / "map.json")

    explorer = Explorer(d, package, launch, cfg, run_dir, amap)
    code = 0
    net_stack = ExitStack()
    if args.network:

        def _proxy_lost() -> None:
            print(
                "\n  ! the network proxy stopped: the device's proxy setting is back, and the crawl goes on "
                f"without network capture (see {run_dir / 'network-proxy.log'})",
                file=sys.stderr,
            )

        capture = network.MitmCapture(run_dir / network.LOG, args.network, cfg.secret_names())
        try:
            net = net_stack.enter_context(network.proxied(d, capture, on_lost=_proxy_lost))
        except (network.CaptureError, DriverError) as e:
            print(f"network capture could not start: {e}", file=sys.stderr)
            run.update(status="failed", error=f"network capture: {e}", finished_at=_now())
            amap.save(run_dir / "map.json")
            update_index(runs_root)
            return 1
        run["network"] = {
            "mode": args.network,
            "tool": "mitmproxy",
            "log": network.LOG,
            "status": "recording",
        }
        print(f"   network: {args.network} through mitmproxy on port {net.port} ({network.LOG})")
    app_logs = None
    try:
        if args.logs or args.network:
            app_logs = LogcatCapture(
                d, package, run_dir / LOGS_LOG, mask=masker(os.environ.get(n) for n in cfg.secret_names())
            )
            app_logs.start()
            net_stack.callback(app_logs.stop)
            run["logs"] = {"log": LOGS_LOG, "source": "logcat", "lines": 0}
    except BaseException:
        net_stack.close()  # the device must not keep a proxy that dies with this process
        raise

    def _terminate(signum, frame):
        raise KeyboardInterrupt

    try:
        signal.signal(signal.SIGTERM, _terminate)
        signal.signal(signal.SIGHUP, _terminate)
        explorer.run()
        run["status"] = "done"
    except KeyboardInterrupt:
        run["status"] = "stopped"
        explorer.stop_reason = "stopped by user"
        print("\nstopped: saving what we have")
    except CrawlAborted as e:
        run["status"] = "failed"
        run["error"] = str(e)
        print(f"error: {e}", file=sys.stderr)
        code = 1
    except DriverError as e:
        run["status"] = "failed"
        run["error"] = str(e)
        print(f"device error: {e}", file=sys.stderr)
        code = 1
    finally:
        try:
            net_stack.close()  # first: the device gets its own proxy setting back before anything else
        except DriverError as e:
            print(
                f"  ! could not put the device's proxy back ({e}): adb -s {d.serial} shell settings put global "
                "http_proxy :0",
                file=sys.stderr,
            )
        counts = finish_timeline(
            run_dir,
            {sid: s.title for sid, s in amap.screens.items()},
            [LOGS_LOG] * bool(app_logs) + [network.LOG] * bool(args.network and "network" in run),
        )
        if app_logs:
            run["logs"]["lines"] = counts[LOGS_LOG]
        if args.network and "network" in run:
            net_summary = network.summarize(network.read_log(run_dir / network.LOG))
            run["network"].update(
                status="lost" if net.lost else "done",
                events=net_summary["events"],
                hosts=len(net_summary["hosts"]),
                cleartext_hosts=net_summary["cleartext_hosts"],
            )
        if cfg.stay_in_app:
            try:
                d.unpin()
            except DriverError:
                pass
        if anim is not None:
            try:
                d.set_animations(anim)
            except DriverError:
                pass
        if original_font_scale is not None:
            try:
                d.set_font_scale(original_font_scale)
            except DriverError:
                pass
        if original_locale is not None:
            try:
                d.set_app_locales(package, original_locale)
            except DriverError:
                pass
        run["finished_at"] = _now()
        explorer.save()
        export = export_run(run_dir)
        audit = audit_run(run_dir)
        write_reports(run_dir)
        store = _store_audit(run_dir, args, d, package, ios)
        perf = summarize_perf(run_dir, budget_ms=cfg.perf_budget_ms)
        update_index(runs_root)
    st = amap.stats()
    print(
        f"\ndone: {st['screens']} screens, {st['transitions']} transitions, {st['crashes']} crashes, "
        f"{run['steps']} steps in {run['elapsed_s']:.0f}s"
    )
    if st["activity_coverage"] is not None:
        print(f"  activity coverage: {st['activity_coverage']:.0%} of {st['activities_declared']} declared")
    print(f"  {export['flows']} Maestro flows in {run_dir / 'flows'}")
    if perf["screens"]:
        slowest = perf["screens"][0]
        print(
            f"  slowest screen: {slowest['screen']} '{slowest['title']}' {slowest['median_ms']} ms "
            f"(median); {len(perf['findings'])} perf finding(s): appscreenmap perf {run_dir}"
        )
    if run.get("network"):
        n = run["network"]
        clear = f", plain http:// to {', '.join(n['cleartext_hosts'])}" if n.get("cleartext_hosts") else ""
        lost = " (the proxy stopped mid-crawl)" if n["status"] == "lost" else ""
        print(
            f"  network: {n.get('events', 0)} events, {n.get('hosts', 0)} hosts{clear}{lost}: {run_dir / network.LOG}"
        )
    print(f"  {audit['summary']['issues']} WCAG 2.2 findings: {run_dir / 'a11y-report.html'}")
    if store and store["status"] != "not_run":
        print(f"  store readiness: {store.get('status_label') or store['status']}: {store['summary']}")
    print(f"  view it: appscreenmap serve --runs {runs_root}")
    return code


def register(sub) -> None:
    s = sub.add_parser("doctor", help="check adb, devices and optional tools")
    s.set_defaults(fn=cmd_doctor)

    s = sub.add_parser("crawl", help="explore an app and build its screen map")
    src = s.add_mutually_exclusive_group(required=True)
    src.add_argument("--apk", help="APK to install and crawl")
    src.add_argument(
        "--app", help="iOS Simulator build (.app folder from an iphonesimulator build) to install and crawl"
    )
    src.add_argument(
        "--package", help="package name (Android) or bundle id (iOS) of an already installed app"
    )
    s.add_argument(
        "--platform",
        choices=["android", "ios"],
        default="android",
        help="android (default) or ios (simulator)",
    )
    s.add_argument(
        "--device",
        choices=devices.profiles(),
        help="crawl on the emulator of a device profile, booting it if needed (Android; see `doctor`)",
    )
    s.add_argument("--orientation", choices=devices.ORIENTATIONS, help="rotate the --device emulator first")
    s.add_argument("--activity", help="launch activity (default: the app's launcher activity)")
    s.add_argument("--serial", help="device serial, or simulator UDID (default: the only connected device)")
    s.add_argument("--config", help="appscreenmap.toml with budgets, input values, blocked actions")
    s.add_argument("--max-steps", type=int)
    s.add_argument("--max-minutes", type=float)
    s.add_argument("--settle", type=float, help="seconds to wait after each action")
    s.add_argument("--clear-data", action="store_true", help="wipe app data before crawling")
    s.add_argument(
        "--keep-animations",
        action="store_true",
        help="leave system animations on: load times include transitions, as a user sees them",
    )
    s.add_argument(
        "--locale",
        help="crawl the app in this language, e.g. fr-FR, ja, ar (Android 13+; iOS relaunches the app). "
        "Pseudo-locales en-XA and ar-XB test long text and right-to-left layouts",
    )
    s.add_argument(
        "--network",
        nargs="?",
        const="observe",
        choices=["observe"],
        help="record the hosts the app talks to with mitmproxy (observe: TLS passes through untouched, plain http:// "
        "is read in full); writes network.jsonl. Android emulator; needs `uv tool install mitmproxy`",
    )
    s.add_argument(
        "--logs",
        action="store_true",
        help="record the app's own log lines (logcat, masked) into logs.jsonl; on with --network. Android",
    )
    s.add_argument("--font-scale", type=float, help="crawl at this system font scale, e.g. 2.0 (WCAG 1.4.4)")
    s.add_argument("--project", help="project folder under runs/ (default: last part of the package)")
    s.add_argument("--name", help="run name prefix (default: the project name)")
    s.add_argument("--out", default="runs", help="runs directory (default: ./runs)")
    s.set_defaults(fn=cmd_crawl)
