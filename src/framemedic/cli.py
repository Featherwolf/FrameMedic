"""Headless commands. The scheduled task runs `<exe> run`; everything else is for scripting/admin."""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys

from . import APP_NAME, __version__, credstore, engine, paths, scheduler, settings as settings_mod, store
from .util import fmt_ts, human_size, key_of


def attach_console() -> None:
    """A windowed exe has no console; when started from a terminal, borrow the parent's."""
    if os.name != "nt" or (sys.stdout is not None and sys.stdout.isatty()):
        return
    try:
        import ctypes
        if ctypes.windll.kernel32.AttachConsole(-1):
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)
            sys.stderr = open("CONOUT$", "w", encoding="utf-8", buffering=1)
            sys.stdin = open("CONIN$", "r", encoding="utf-8")
    except OSError:
        pass


def _ctx():
    return engine.Context(settings_mod.load())


def _tray_wanted(ctx, a) -> bool:
    """Show a notification-area icon for this run: only on a normal desktop, and only when the run will
    actually do something (the log-on trigger outside active hours exits straight away)."""
    import datetime as dt
    from . import active_hours, proc
    if not proc.interactive_desktop():
        return False
    sch = ctx.cfg["schedule"]
    return bool(a.ignore_hours or a.minutes or
                active_hours.in_window(dt.datetime.now(), sch["start_at"], sch.get("end_at")))


def cmd_run(a):
    from .proc import hold_app_mutex
    hold_app_mutex()
    ctx = _ctx()
    # what the scheduled task starts (`run` as it is) shows as the scheduled scan; anything else as a manual one
    ctx.started_by = "task" if not (a.report_only or a.minutes or a.ignore_hours or a.quick or a.sample is not None
                                    or a.only != "full") else "command"
    from .proc import lower_own_priority
    lower_own_priority()
    def call():
        return engine.run(ctx, report_only=a.report_only, minutes=a.minutes, sample=a.sample,
                          respect_hours=not a.ignore_hours, only="quick" if a.quick else a.only)
    st = None
    if not a.no_tray and _tray_wanted(ctx, a):
        try:
            from .gui.tray_run import run_with_tray
            st = run_with_tray(ctx, call)
        except ImportError:
            st = None
    if st is None:
        st = call()
    if st.get("status") == "outside_hours":
        print(f"outside FrameMedic active hours; next window starts {fmt_ts(st['resume_at'])} "
              "(use --ignore-hours to run anyway)")
        return
    print(f"{st['status']} after {st['minutes']} min: quick {st['probed']}, deep {st['deep_checked']}, "
          f"new corrupt {len(st['new_corrupt'])}, new suspect {len(st['new_suspect'])}"
          + (f"; resumes {fmt_ts(st['resume_at'])}" if st.get("resume_at") else "") + f"; report {st['report']}")


def cmd_check(a):
    print(json.dumps(engine.check_one(_ctx(), os.path.normpath(a.path), a.dense), indent=2))


def cmd_status(a):
    con = store.connect()
    from .reports import summary
    s = summary(con)
    tot = s["files"] or 1
    print(f"files          {s['files']:>9,}  ({human_size(s['bytes'])})")
    print(f"quick-checked  {s['probed']:>9,}  ({100 * s['probed'] / tot:.1f}%)")
    print(f"deep-checked   {s['deep']:>9,}  ({100 * s['deep'] / tot:.1f}%)")
    for k, v in s["counts"].items():
        print(f"  {k:12s} {v:>9,}")
    for k, v in s["actions"].items():
        print(f"replacements {k:12s} {v}")
    b = engine.brake_message()
    if b:
        v = engine.brake_view(b)
        print(f"SAFETY BRAKE{' (since ' + v['when'] + ')' if v['when'] else ''}: "
              + engine.brake_summary(b).replace("release the brake", "release it with 'unbrake'"))
        if v["error"]:
            print("  kind of error:", v["error"])
    if s["runs"]:
        r = s["runs"][-1]
        print(f"last run: {fmt_ts(r['started'])} -> {fmt_ts(r['ended'])} ({r['mode']})")


def cmd_export(a):
    con = store.connect()
    from . import reports
    out = a.out or os.path.join(paths.report_dir(), f"export.{a.format}")
    if a.format == "csv":
        n = reports.export_csv(con, out, a.what)
        print(f"{n} rows -> {out}")
    elif a.format == "html":
        print(reports.export_html(con, out, _ctx()))
    else:
        from .gui.pdf import export_pdf
        print(export_pdf(con, out, _ctx()))


def cmd_export_logs(a):
    from . import diagnostics
    path = diagnostics.export(a.out or None, deidentified=not a.complete)
    print(f"Saved {'complete' if a.complete else 'de-identified'} logs to {path}")
    if a.complete:
        print("It includes your file names and server addresses: share it only with someone you trust.")
    return 0


def cmd_quarantine(a):
    con = store.connect()
    q = engine.quarantine_list(con)
    if not q:
        print("quarantine is empty")
    for x in q:
        print(f"#{x['id']:<4} {x['status']:16s} {fmt_ts(x['created'])}  {human_size(x['size']):>9}  {x['label']}\n"
              f"      was: {x['path']}\n      now: {x['quarantine_path']}")


def cmd_restore(a):
    con = store.connect()
    if not a.yes:
        if input(f"Restore quarantined file #{a.id}? [y/N] ").strip().lower() != "y":
            sys.exit("cancelled")
    print(engine.restore_action(con, _ctx(), a.id))


def cmd_mark(a, value):
    con = store.connect()
    k = key_of(a.path)
    if not con.execute("SELECT 1 FROM files WHERE pkey=?", (k,)).fetchone():
        sys.exit("that file isn't in the database yet (it's added on the next run)")
    print(f"{a.path}: {store.set_override(con, k, value)}")


def cmd_recheck(a):
    con = store.connect()
    q = ",".join("?" * len(a.verdict))
    print(f"{store.reset_checks(con, f'verdict IN ({q})', a.verdict)} files will be checked again on the next run")


def cmd_unbrake(a):
    try:
        on = bool(engine.brake_message())
    except OSError as e:
        print(f"couldn't read the safety brake ({e.strerror or e}); try again")
        return
    if not on:
        print("the safety brake is not set")
    elif engine.release_brake():
        print("safety brake released")
    else:
        print("couldn't release the safety brake (it's busy, or your choice couldn't be saved); try again")


def cmd_import_db(a):
    con = store.connect()
    print(store.import_database(con, a.path))


def cmd_schedule(a):
    s = settings_mod.load()
    if a.action == "install":
        sch = s["schedule"]
        ok, msg = scheduler.install(sch["start_at"], sch.get("end_at"), sch.get("run_when_logged_off", False),
                                    sch.get("grace_minutes", 3))
        print("installed" if ok else msg)
    elif a.action == "remove":
        print(scheduler.remove()[1])
    else:
        print(json.dumps(scheduler.status(), indent=2))


def cmd_set_key(a):
    s = settings_mod.load()
    if a.target == "plex":
        credstore.set_plex_token(getpass.getpass("Plex token: "), s["plex"]["url"])
        print("saved to Windows Credential Manager")
        return
    if a.target in ("jellyfin", "emby"):
        credstore.set_media_key(a.target, getpass.getpass(f"{a.target.capitalize()} API key: "), s[a.target]["url"])
        print("saved to Windows Credential Manager")
        return
    c = next((c for c in s["connections"] if c["id"] == a.target or c["name"].lower() == a.target.lower()), None)
    if not c:
        sys.exit("no such connection (use its name or id; see the Connections page)")
    credstore.set_connection_key(c["id"], getpass.getpass(f"API key for {c['name']}: "), c["url"])
    print("saved to Windows Credential Manager")


def cmd_confirm_keys(a):
    """Keys saved by an older version: confirm, one by one, the address each belongs to."""
    s = settings_mod.load()
    old = credstore.unconfirmed(s)
    if not old:
        print("no keys need confirming")
        return
    for name, label, url, origin, stamp in old:
        if not origin:
            print(f"{label}: its address ({url}) isn't a full http:// or https:// address; edit it and enter the key again")
            continue
        ans = input(f"{label}: does this key belong to {origin}? [y/N] ").strip().lower()
        if ans in ("y", "yes"):
            try:
                credstore.confirm(name, url, stamp)
                print("  confirmed")
            except ValueError as e:
                print(f"  not confirmed: {e}")
        else:
            print("  left unconfirmed (it isn't used); edit the connection and enter its key again")


def cmd_tools(a):
    """Show where ffmpeg/ffprobe/smartctl are taken from, or set/clear custom locations."""
    from . import proc
    s = settings_mod.load()
    changed = False
    for item in a.set or []:
        name, _, path = item.partition("=")
        if name not in proc.TOOLS or not path:
            sys.exit(f"use --set NAME=PATH with NAME one of {', '.join(proc.TOOLS)}")
        path = os.path.abspath(os.path.expandvars(os.path.expanduser(path.strip().strip('"'))))   # saved in full
        if os.name == "nt" and os.path.isfile(path) and not path.lower().endswith(".exe"):
            sys.exit(f"{path} isn't a program: choose {name}.exe itself (a .cmd or .bat wrapper isn't used)")
        if not proc.resolve_configured(name, path):
            sys.exit(f"{name}.exe isn't at {path} (or in its folder / 'bin' folder)")
        s["tools"][name] = path
        changed = True
    for name in a.clear or []:
        s["tools"][name] = ""
        changed = True
    if changed:
        settings_mod.save(s)
    for name, r in proc.tool_report(s["tools"]).items():
        where = {"custom": "your location", "auto": "found automatically", "missing": "NOT FOUND"}[r["source"]]
        print(f"{name:9s} {where:20s} {r['path'] or '-'}")
        if r["version"]:
            print(f"{'':30s}{r['version'][:80]}")
        if r["custom_problem"]:
            print(f"{'':30s}problem: {r['custom_problem']}")


def cmd_uninstall_cleanup(a):
    """Called by the uninstaller: remove the scheduled task; with --all also the saved keys and data."""
    import logging
    import shutil
    for h in list(engine.log.handlers):          # release the log file before deleting the data folder
        engine.log.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
    logging.shutdown()
    st = scheduler.status()
    mine, _args, _wd = scheduler.launch_command()
    task_exe = (st.get("execute") or "").strip().strip('"')
    if st.get("installed") and task_exe and os.path.normcase(os.path.normpath(task_exe)) == \
            os.path.normcase(os.path.normpath(mine)):
        scheduler.remove()
        print("removed the scheduled task")
    elif st.get("installed"):
        print(f"left the scheduled task alone: it runs another copy ({task_exe})")
    if not a.all:
        return
    try:
        s = settings_mod.load()
        for c in s.get("connections", []):
            credstore.delete_secret(f"conn:{c['id']}")
    except Exception:
        pass
    for name in ("plex", "jellyfin", "emby", *credstore.SERVICES, *credstore.NOTIFY_NAMES):
        credstore.delete_secret(name)
    # only FrameMedic's own files: the data folder could have been pointed somewhere shared
    home = paths.home()
    import fnmatch
    failed = []
    owned = {"state": ["library.db", "library.db-wal", "library.db-shm", "connections.json", "ui.json",
                       "update.json", "health.json", "brake-accepted.json", "BRAKE.txt", "STOP-REQUEST", "run.lock",
                       "brake.lock", "sidebar.json", "key_origins.json", "key_origins.json.tmp",
                       "progress.json", "progress.json.tmp", "new_imports.json", "new_imports.json.tmp",
                       "arr_health.json", "arr_health.json.tmp"],
             "logs": ["framemedic.log", "framemedic.log.*", "activity.log", "activity.log.*", "deletions.log"],
             "reports": ["[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]_[0-9][0-9][0-9][0-9].html",
                         "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]_[0-9][0-9][0-9][0-9].csv",
                         "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]_[0-9][0-9][0-9][0-9].pdf", "latest.html"],
             "tmp": ["arrow-*.png", "check-*.png", "dot-*.png", "*-*.ffconcat"],
             "updates": ["FrameMedic-*.exe", "FrameMedic-*.exe.part", "FrameMedic-Setup-*.exe",
                         "FrameMedic-Setup-*.exe.part"]}
    for name in ("settings.json", "settings.json.tmp"):
        p = os.path.join(home, name)
        try:
            if os.path.isfile(p):
                os.remove(p)
        except OSError as e:
            failed.append(f"{p}: {e}")
    def is_link(p):
        return os.path.islink(p) or (hasattr(os.path, "isjunction") and os.path.isjunction(p))
    for sub, patterns in owned.items():
        d = os.path.join(home, sub)
        if not os.path.isdir(d) or is_link(d):        # a redirected folder isn't FrameMedic's to clean
            continue
        for name in os.listdir(d):
            p = os.path.join(d, name)
            try:
                if os.path.isdir(p) and sub == "updates" and name.startswith("update-") and not is_link(p):
                    entries = os.listdir(p)
                    if all(fnmatch.fnmatch(n, "FrameMedic*.exe") and os.path.isfile(os.path.join(p, n))
                           and not is_link(os.path.join(p, n)) for n in entries):
                        for n in entries:
                            os.remove(os.path.join(p, n))
                        os.rmdir(p)                 # anything else in it: not FrameMedic's folder, left alone
                elif os.path.isfile(p) and any(fnmatch.fnmatch(name, pat) for pat in patterns):
                    if name.lower().endswith(".lock") and os.path.getsize(p) > 0:
                        continue                    # FrameMedic's lock files are empty: this one isn't ours
                    os.remove(p)
            except OSError as e:
                failed.append(f"{p}: {e}")
        try:
            os.rmdir(d)              # only if nothing else is left in it
        except OSError:
            pass
    try:
        os.rmdir(home)
    except OSError:
        pass
    if failed:
        print("could not remove:\n" + "\n".join(failed))
        sys.exit(1)
    print("removed FrameMedic's settings, results and saved keys; quarantined files stay where they are, "
          "each with a note of where it came from")
    print(f"removed saved keys and {home}")


def cmd_update(a):
    from . import updater
    info = updater.latest()
    if updater.is_newer(__version__, info["version"]):
        # going back needs the window (About > Install another version), which first makes it safe
        sys.exit(f"{info['version']} is older than this version ({__version__}); going back is only offered in "
                 "the window: About > Install another version")
    if not updater.is_newer(info["version"]) and not a.force:
        print(f"up to date ({__version__})")
        return
    print(f"FrameMedic {info['version']} is available (you have {__version__}): {info['page']}")
    if not a.install:
        return
    exe = updater.current_exe()
    if not exe:
        sys.exit("running from source: update with git pull")
    if updater.install_dir() and info.get("setup_url"):
        path = updater.download(info, lambda d, t: None, kind="setup")
        updater.run_setup(path, silent=True, restart_app=False, new_version=info.get("version"),
                          allow_same=bool(a.force))
        print(f"started the {info['version']} installer (it closes FrameMedic, updates it and finishes on its own)")
        return
    # a portable copy never replaces itself: the checked download is saved to Downloads for you to swap in
    path = updater.download(info, lambda d, t: None)
    dest = updater.save_verified_copy(path, info["version"], "app")
    print(f"saved FrameMedic {info['version']} to {dest}; close FrameMedic and use it in place of "
          f"{os.path.basename(exe)}")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog=APP_NAME.replace(" ", ""), description=f"{APP_NAME} {__version__} (headless)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run", help="a full run (what the nightly task does)")
    p.add_argument("--report-only", action="store_true")
    p.add_argument("--minutes", type=float, help="time limit instead of FrameMedic active hours")
    p.add_argument("--ignore-hours", action="store_true", help="run now even outside active hours, no end time")
    p.add_argument("--quick", action="store_true", help="only the quick check of every file (fast first pass)")
    p.add_argument("--no-tray", action="store_true", help="don't show the notification-area icon")
    p.add_argument("--only", choices=["full", "quick", "deep", "checksums", "newfiles"], default="full",
                   help="which checks to run (default: all of them)")
    p.add_argument("--sample", type=int, help="check only N random files")
    p = sub.add_parser("check", help="check one file and print details")
    p.add_argument("path")
    p.add_argument("--dense", action="store_true", help="use the denser new-file sampling")
    sub.add_parser("status")
    p = sub.add_parser("export", help="write a report")
    p.add_argument("format", choices=["csv", "html", "pdf"])
    p.add_argument("--what", choices=["flagged", "all", "replacements", "runs", "junk"], default="flagged")
    p.add_argument("--out")
    p = sub.add_parser("export-logs", help="save a zip of the logs to share when asking for help")
    p.add_argument("--complete", action="store_true",
                   help="keep file names and server addresses (only for someone you trust)")
    p.add_argument("--out", help="folder to save it in (default: your Downloads folder)")
    sub.add_parser("quarantine")
    p = sub.add_parser("restore")
    p.add_argument("id", type=int)
    p.add_argument("--yes", action="store_true")
    for name in ("ignore", "replace", "unmark"):
        p = sub.add_parser(name)
        p.add_argument("path")
    p = sub.add_parser("recheck")
    p.add_argument("verdict", nargs="+", choices=["corrupt", "suspect", "ok", "pending"])
    sub.add_parser("unbrake")
    p = sub.add_parser("import-db", help="import results from a compatible database file")
    p.add_argument("path")
    p = sub.add_parser("schedule")
    p.add_argument("action", choices=["install", "remove", "status"])
    p = sub.add_parser("tools", help="show or set where ffmpeg, ffprobe and smartctl are")
    p.add_argument("--set", action="append", metavar="NAME=PATH", help="e.g. --set ffmpeg=C:\\ffmpeg\\bin")
    p.add_argument("--clear", action="append", choices=["ffmpeg", "ffprobe", "smartctl"],
                   help="go back to finding it automatically")
    p = sub.add_parser("update", help="check for (and optionally install) a new version")
    p.add_argument("--install", action="store_true")
    p.add_argument("--force", action="store_true", help="reinstall the latest version even if it's not newer")
    p = sub.add_parser("uninstall-cleanup", help=argparse.SUPPRESS)
    p.add_argument("--all", action="store_true")
    p = sub.add_parser("set-key", help="store an API key / token in Windows Credential Manager")
    p.add_argument("target", help="connection name or id, or 'plex', 'jellyfin' or 'emby'")
    sub.add_parser("confirm-keys", help="confirm the addresses of keys saved by an older version")
    return ap


def main(argv: list[str]) -> int:
    attach_console()
    a = build_parser().parse_args(argv)
    engine.setup_logging(console=a.cmd in ("run",))
    try:                                   # finish key clean-ups; drop saved folders that share a key
        credstore.start_up(settings_mod)
    except Exception as e:
        engine.log.warning("start-up key clean-up: %s", e)
    if a.cmd != "update":
        try:
            from . import updater
            updater.cleanup_after_update()      # leftovers from an earlier update
        except Exception:
            pass
    handlers = {"run": cmd_run, "check": cmd_check, "status": cmd_status, "export": cmd_export,
                "quarantine": cmd_quarantine, "restore": cmd_restore, "recheck": cmd_recheck,
                "export-logs": cmd_export_logs,
                "unbrake": cmd_unbrake, "import-db": cmd_import_db, "schedule": cmd_schedule,
                "set-key": cmd_set_key, "confirm-keys": cmd_confirm_keys, "update": cmd_update, "tools": cmd_tools,
                "uninstall-cleanup": cmd_uninstall_cleanup,
                "ignore": lambda x: cmd_mark(x, "ignore"), "replace": lambda x: cmd_mark(x, "replace"),
                "unmark": lambda x: cmd_mark(x, None)}
    try:
        handlers[a.cmd](a)
    except Exception as e:
        from .updater import UpdateError
        if not isinstance(e, (engine.SetupError, UpdateError)):
            engine.log.exception("command failed")
            raise
        print(f"error: {e}", file=sys.stderr)
        engine.log.error("%s", e)
        return 2
    return 0
