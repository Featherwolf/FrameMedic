"""Dev tool: build a demo data folder (fake library, run history, replacements, drives) for
screenshots and trying the app without a real library. All paths and names are invented.

    python tools/demo_data.py <folder>
    set FRAMEMEDIC_HOME=<folder>   (then start the app)"""
import json
import os
import random
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

SHOWS = ["Harbor Lights", "The Quiet Orchard", "Signal Fire", "Paper Moons", "North of Nowhere", "Copper Valley",
         "Glass Town", "Little Engineers", "Cloudberry Farm", "The Long Field", "Starling Street", "Pocket Rockets"]
MOVIES = ["Echoes of Tomorrow", "The Last Lighthouse", "Midnight Garden", "Iron Meadow", "A Map of Clouds",
          "Rivers Run South", "The Clockmaker", "Blue Hour", "Snowline", "Westward Bound"]


def main():
    home = sys.argv[1] if len(sys.argv) > 1 else "demo-home"
    os.makedirs(home, exist_ok=True)
    os.environ["FRAMEMEDIC_HOME"] = os.path.abspath(home)
    from framemedic import settings, store
    s = settings.load()
    son = settings.new_connection("sonarr", "Sonarr", "http://localhost:8989")
    son["libraries"] = [{"path": r"D:\Media\TV", "local": "", "enabled": True},
                        {"path": r"E:\Media\Kids TV", "local": "", "enabled": True}]
    rad = settings.new_connection("radarr", "Radarr", "http://localhost:7878")
    rad["libraries"] = [{"path": r"D:\Media\Movies", "local": "", "enabled": True}]
    s["connections"] = [son, rad]
    s["folders"] = [{"path": r"F:\Home videos", "enabled": True}]     # a folder without Sonarr/Radarr
    s["ui"]["setup_done"] = True
    s["mode"] = "replace"
    s["plex"]["enabled"] = True
    settings.save(s)
    from framemedic import paths
    db = paths.db_file()
    if os.path.exists(db):
        os.remove(db)
    con = store.connect(db)
    rnd = random.Random(7)
    now = time.time()
    start = now - 21 * 86400
    rows = []
    for root, kind, n in ((r"D:\Media\TV", "tv", 9000), (r"E:\Media\Kids TV", "tv", 12500), (r"D:\Media\Movies", "mv", 1800)):
        for i in range(n):
            if kind == "tv":
                show = rnd.choice(SHOWS)
                se, ep = rnd.randint(1, 9), rnd.randint(1, 24)
                path = os.path.join(root, show, f"Season {se}", f"{show} - S{se:02d}E{ep:02d} - Episode {i} WEBDL-1080p.mkv")
                size = rnd.randint(300, 2500) * 1024 ** 2
            else:
                m = rnd.choice(MOVIES)
                y = rnd.randint(1985, 2025)
                path = os.path.join(root, f"{m} ({y})", f"{m} ({y}) Bluray-2160p {i}.mkv")
                size = rnd.randint(8, 60) * 1024 ** 3
            mtime = now - rnd.randint(1, 1500) * 86400
            r = rnd.random()
            probe_at = start + rnd.random() * 2 * 86400
            deep_frac = 0.62
            if r < 0.0012:
                v, ps, pd, ds, dd = "corrupt", "corrupt", "unreadable: Invalid data found when processing input", None, None
            elif r < 0.0022:
                v, ps, pd, ds, dd = "corrupt", "ok", "", "corrupt", "truncated: file data stops at 31.2min of 44.0min"
            elif r < 0.0035:
                v, ps, pd, ds, dd = "suspect", "ok", "", "suspect", "7 decode errors e.g. [h264] mmco: unref short failure"
            elif r < deep_frac:
                v, ps, pd, ds, dd = "ok", "ok", "", "ok", "6 segments clean"
            else:
                v, ps, pd, ds, dd = "pending", "ok", "", None, None
            deep_at = start + (r / deep_frac) * (now - start) if ds else None
            rows.append((os.path.normcase(path), path, root, size, mtime, start, now, probe_at, ps, pd, 2640.0,
                         json.dumps({"video": ["h264 1920x1080"], "audio": ["eac3 6ch"]}), deep_at, ds, dd, 0, v))
    con.executemany("""INSERT OR IGNORE INTO files(pkey,path,root,size,mtime,first_seen,last_seen,probe_at,probe_status,
        probe_detail,duration,info,deep_at,deep_status,deep_detail,deep_errors,verdict) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
    for d in range(21):
        t0 = start + d * 86400 + 3600
        found = rnd.choice([0, 0, 1, 1, 2, 3, 5, 9]) if d < 3 else rnd.choice([0, 0, 0, 1, 1, 2])
        rep = min(found, 5) if d > 1 else 0
        st = {"probed": 23300 if d == 0 else rnd.randint(20, 90), "deep_checked": rnd.randint(1800, 2600),
              "new_corrupt": ["x"] * found, "new_suspect": ["x"] * rnd.randint(0, 3),
              "outcomes": [{"outcome": "replaced"}] * rep, "minutes": 300}
        st["time"] = {"probe": st["probed"] * 0.31, "deep": st["deep_checked"] * 14.6, "hash": 0.0, "verify": 0.0}
        last = d == 20
        if last:
            st.update(unchecked=0, deep_left=8818, abandoned=1)
        con.execute("INSERT INTO runs(started,ended,mode,stats,status,reason,resume_at,updated) VALUES(?,?,?,?,?,?,?,?)",
                    (t0, t0 + 5 * 3600, "replace" if d > 1 else "report", json.dumps(st),
                     "paused" if last else "completed", "end of FrameMedic active hours" if last else "",
                     (t0 + 86400) if last else None, t0 + 5 * 3600))
    acts = [("Harbor Lights S02E05", "pending", 1, "search started", None),
            ("The Last Lighthouse (2014)", "replaced", 1, "search started", None),
            ("Paper Moons S01E11", "verified", 1, "search started", None),
            ("Copper Valley S03E02", "needs_attention", 2, "bad copy #2 of this item - please check it; "
                                                           "blocklisted release: Copper.Valley.S03E02.1080p.WEB", None),
            ("Midnight Garden (2009)", "needs_attention", 0, "no replacement downloaded within 96h", None)]
    for i, (label, status, strike, note, _) in enumerate(acts):
        t = now - (i + 1) * 86400
        con.execute("""INSERT INTO actions(pkey,path,service,item_key,parent_id,item_ids,file_id,label,reason,
            quarantine_path,status,strike,created,updated,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (f"demo{i}", rf"D:\Media\TV\{label}.mkv", son["id"], f"{son['id']}:{i}", i, "[1]", i, label,
                     "truncated: file data stops at 20.1min of 42.0min", rf"D:\FrameMedic-quarantine\{label}.mkv",
                     status, strike, t, t, note))
        con.execute("UPDATE actions SET quarantine_qid='demo', stage='searched' WHERE pkey=?", (f"demo{i}",))
        if note.startswith("bad copy") or status == "replaced":     # (a copy that arrived)
            con.execute("UPDATE actions SET new_path=path WHERE pkey=?", (f"demo{i}",))
        if status == "verified":            # (a new copy that passed its check a day ago: the period counts down)
            con.execute("UPDATE actions SET verified_at=? WHERE pkey=?", (now - 86400, f"demo{i}"))
    from framemedic import drives
    at = now - 3600
    for number, model, letter, size, temp, hours, found in (
            (0, "WD Red Plus 14TB", "D", 14e12, 34, 31_204, {}),
            (1, "Seagate IronWolf 16TB", "E", 16e12, 38, 22_871, {
                "smartctl:realloc": {"level": "warning", "n": 8, "at": at}, "smartctl:crc": {"level": "note", "n": 2, "at": at}}),
            (2, "Seagate IronWolf 16TB", "F", 16e12, 36, 22_870, {}),
            (3, "Samsung 990 EVO 1TB", "C", 1e12, 41, 4_112, {})):
        s = {**drives.blank(), "by": "windows", "number": number, "name": f"Disk {number}", "model": model, "size": size,
             "serial": f"DEMO000{number}", "letters": [letter], "health": 0, "temp": temp, "hours": hours, "findings": found,
             "smart_at": at}
        r = drives.row(s, at, now)
        con.execute("INSERT INTO drive_health(at,disk,model,serial,status,detail,state) VALUES(?,?,?,?,?,?,?)",
                    (at, r["disk"], r["model"], r["serial"], r["status"], r["detail"], json.dumps(s)))
    # checksums for most OK files, one of which has changed since (silent corruption)
    ok = [r[0] for r in con.execute("SELECT pkey FROM files WHERE verdict='ok'")]
    for k in ok[: int(len(ok) * 0.72)]:
        con.execute("UPDATE files SET hash=?, hash_at=?, hash_status='ok' WHERE pkey=?",
                    ("0" * 64, now - rnd.randint(1, 60) * 86400, k))
    con.execute("UPDATE files SET hash_status='suspect', verdict='suspect', hash_detail=? WHERE pkey=?",
                ("checksum changed (last verified 2026-09-02 03:14) although the file wasn't modified: "
                 "silent corruption (bitrot)", ok[0]))
    # junk and leftovers found in the library folders
    for p, kind, size in ((r"D:\Media\TV\Glass Town\Season 2\Glass.Town.S02E04.1080p.WEB.mkv.lnk", "dangerous", 1840),
                          (r"D:\Media\Movies\Blue Hour (2019)\setup.exe", "dangerous", 2_310_144),
                          (r"E:\Media\Kids TV\Pocket Rockets\Season 1\Pocket Rockets - S01E09.mkv.part", "leftover", 412_090_368),
                          (r"D:\Media\Movies\Snowline (2021)\snowline.r00", "leftover", 50_000_000)):
        con.execute("INSERT OR REPLACE INTO junk(pkey,path,root,kind,size,mtime,first_seen) VALUES(?,?,?,?,?,?,?)",
                    (os.path.normcase(p), p, os.path.dirname(p), kind, size, now - 86400 * 3, now - 86400 * 3))
    # a few requests waiting for the next run, so the Files page shows its Scheduled column in use
    con.execute("UPDATE files SET queued='recheck', queued_at=? WHERE pkey IN "
                "(SELECT pkey FROM files WHERE verdict='suspect' ORDER BY mtime DESC LIMIT 2)", (time.time(),))
    con.execute("UPDATE files SET user_override='replace' WHERE pkey IN (SELECT pkey FROM files WHERE "
                "verdict='corrupt' AND pkey NOT IN (SELECT pkey FROM actions) ORDER BY mtime DESC LIMIT 1)")
    con.commit()
    print("demo data in", os.path.abspath(home))


if __name__ == "__main__":
    main()
