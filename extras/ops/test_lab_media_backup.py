#!/usr/bin/env python3
"""Tests for lab-media-backup with invented data only. Run: python3 -I test_lab_media_backup.py"""
import importlib.machinery, importlib.util, os, pathlib, socket, sqlite3, stat, tarfile, tempfile, unittest

HERE = pathlib.Path(__file__).resolve().parent
loader = importlib.machinery.SourceFileLoader("lmb", str(HERE / "lab-media-backup"))
spec = importlib.util.spec_from_loader("lmb", loader)
lmb = importlib.util.module_from_spec(spec)
loader.exec_module(lmb)


def make_db(path, rows, keep_open=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=WAL"); c.execute("PRAGMA wal_autocheckpoint=0")
    c.execute("CREATE TABLE t(x)"); c.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(rows)]); c.commit()
    if keep_open: return c
    c.close()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); t = pathlib.Path(self.tmp.name)
        self.src, self.stack, self.dest, self.stage = t / "config", t / "stack", t / "dest", t / "var"
        for d in (self.src, self.stack, self.stage): d.mkdir()
        self.metrics, self.state = t / "m.prom", self.stage / "state.json"
        lmb.SRC, lmb.STACK, lmb.DEST, lmb.METRICS, lmb.STATE, lmb.STAGE_PARENT = str(self.src), str(self.stack), str(self.dest), str(self.metrics), str(self.state), str(self.stage)
        lmb.RUN_AS = ""; lmb.KEEP = 7
        (self.stack / "compose.yaml").write_text("name: mediaserver\n")
        (self.stack / ".env").write_text("RADARR_API_KEY=invented\n")
        self.live = make_db(str(self.src / "radarr" / "radarr.db"), 50, keep_open=True)      # rows only in the -wal file, connection still open
        make_db(str(self.src / "plex" / "Library" / "Application Support" / "Plex Media Server" / "Plug-in Support" / "Databases" / "com.plexapp.plugins.library.db"), 3)
        (self.src / "radarr" / "config.xml").write_text("<Config><ApiKey>invented</ApiKey></Config>")
        (self.src / "radarr" / "logs.db").write_bytes(b"x" * 10)
        (self.src / "radarr" / "logs").mkdir(); (self.src / "radarr" / "logs" / "radarr.txt").write_text("log")
        (self.src / "sonarr").mkdir(); (self.src / "sonarr" / "sonarr.log").write_text("log")
        cache = self.src / "plex" / "Library" / "Application Support" / "Plex Media Server" / "Cache"; cache.mkdir(parents=True); (cache / "big.bin").write_bytes(b"0" * 1000)
        s = socket.socket(socket.AF_UNIX); s.bind(str(self.src / "ipc-socket")); self.sock = s

    def tearDown(self):
        self.sock.close(); self.live.close(); self.tmp.cleanup()

    def archives(self): return sorted(self.dest.glob("mediaserver-config-*.tar.gz"))

    def metric(self, name):
        for l in self.metrics.read_text().splitlines():
            if l.startswith(name + "{") or l.startswith(name + " "): return float(l.rsplit(" ", 1)[1])


class Backup(Base):
    def test_good_run_content_and_modes(self):
        self.assertEqual(lmb.run_backup(), 0)
        (a,) = self.archives()
        self.assertEqual(stat.S_IMODE(a.stat().st_mode), 0o600); self.assertEqual(stat.S_IMODE(self.dest.stat().st_mode), 0o700)
        names = tarfile.open(a).getnames()
        for want in ("config/radarr/config.xml", "config/radarr/radarr.db", "stack/compose.yaml", "stack/env"):
            self.assertIn(want, names)
        for bad in ("config/radarr/logs.db", "config/radarr/radarr.db-wal", "config/radarr/radarr.db-shm", "config/ipc-socket", "config/sonarr/sonarr.log"):
            self.assertNotIn(bad, names)
        self.assertFalse([n for n in names if "/Cache" in n or "/logs/" in n])
        self.assertEqual(self.metric("lab_media_config_backup_success"), 1); self.assertGreater(self.metric("lab_media_config_backup_success_timestamp_seconds"), 0)
        self.assertEqual(self.metric("lab_media_config_backup_databases"), 2)

    def test_snapshot_contains_rows_that_only_live_in_the_wal(self):
        self.assertTrue(os.path.exists(self.src / "radarr" / "radarr.db-wal") and os.path.getsize(self.src / "radarr" / "radarr.db-wal") > 0)
        lmb.run_backup(); (a,) = self.archives()
        with tempfile.TemporaryDirectory() as d:
            tarfile.open(a).extractall(d, filter="data")
            n = sqlite3.connect(os.path.join(d, "config/radarr/radarr.db")).execute("SELECT count(*) FROM t").fetchone()[0]
        self.assertEqual(n, 50)

    def test_retention_keeps_newest_n(self):
        lmb.KEEP = 2
        self.dest.mkdir(mode=0o700)
        for d in ("2026-01-01_0000", "2026-01-02_0000", "2026-01-03_0000"): (self.dest / ("mediaserver-config-%s.tar.gz" % d)).write_bytes(b"x")
        (self.dest / "other-backup.tar.gz").write_bytes(b"x")
        lmb.run_backup()
        names = [a.name for a in self.archives()]
        self.assertEqual(len(names), 2); self.assertNotIn("mediaserver-config-2026-01-01_0000.tar.gz", names)
        self.assertTrue((self.dest / "other-backup.tar.gz").exists())        # another job's files are never touched

    def test_corrupt_database_fails_and_keeps_previous_timestamp(self):
        lmb.run_backup(); first = self.metric("lab_media_config_backup_success_timestamp_seconds")
        (self.src / "bad").mkdir(); (self.src / "bad" / "bad.db").write_bytes(b"this is not a database" * 100)
        before = len(self.archives())
        self.assertEqual(lmb.run_backup(), 1)
        self.assertEqual(self.metric("lab_media_config_backup_success"), 0)
        self.assertEqual(self.metric("lab_media_config_backup_success_timestamp_seconds"), first)       # last SUCCESS, not now
        self.assertEqual(len(self.archives()), before)
        self.assertFalse([p for p in self.dest.iterdir() if p.name.endswith(".tmp")])

    def test_missing_config_folder_fails(self):
        lmb.SRC = str(self.src / "nope")
        self.assertEqual(lmb.run_backup(), 1); self.assertEqual(self.metric("lab_media_config_backup_success"), 0)

    def test_no_databases_is_a_failure(self):
        for p in list(self.src.rglob("*.db*")): p.unlink()
        self.assertEqual(lmb.run_backup(), 1)

    def test_staging_is_always_removed(self):
        lmb.run_backup()
        self.assertFalse([p for p in self.stage.iterdir() if p.name.startswith(("stage-", "lmb-verify-"))])

    def test_restore_test(self):
        self.assertEqual(lmb.restore_test(), 1)                # nothing yet
        lmb.run_backup(); self.assertEqual(lmb.restore_test(), 0)

    def test_plex_cache_never_scanned_for_databases(self):
        make_db(str(self.src / "plex" / "Library" / "Application Support" / "Plex Media Server" / "Cache" / "x.db"), 1)
        lmb.run_backup(); self.assertEqual(self.metric("lab_media_config_backup_databases"), 2)

    def test_metrics_file_has_no_secrets(self):
        lmb.run_backup(); t = self.metrics.read_text()
        self.assertNotIn("invented", t)
        for line in t.splitlines():
            if not line.startswith("#"): self.assertRegex(line, r"^lab_media_config_backup_\w+ \d+$")     # numbers only: no path, no label
        self.assertNotIn("lab_backup_", t)                       # the shared another job's names must never be reused (see the script's docstring)

    def test_directories_and_owner_are_archived_so_a_restore_is_usable(self):
        (self.src / "radarr" / "empty").mkdir()
        lmb.run_backup(); (a,) = self.archives()
        members = {m.name: m for m in tarfile.open(a).getmembers()}
        for d in ("config", "config/radarr", "config/radarr/empty"):
            self.assertIn(d, members); self.assertTrue(members[d].isdir(), d)
        self.assertEqual(members["config/radarr"].uid, os.stat(self.src / "radarr").st_uid)      # owner kept (uid 1000 on the real host)
        self.assertEqual(members["config/radarr/config.xml"].uid, os.stat(self.src / "radarr" / "config.xml").st_uid)

    def test_symlinks_are_not_followed_and_are_counted(self):
        outside = pathlib.Path(self.tmp.name) / "outside.txt"; outside.write_text("secret outside the tree")
        os.symlink(outside, self.src / "radarr" / "link.txt")
        os.symlink(self.stage, self.src / "dirlink")
        lmb.run_backup(); (a,) = self.archives()
        self.assertFalse([n for n in tarfile.open(a).getnames() if "link" in n])
        self.assertEqual(sorted(lmb.SKIPPED_LINKS), ["dirlink", "radarr/link.txt"])

    def test_artwork_and_app_backup_folders_are_left_out(self):
        for d in ("radarr/MediaCover/1", "radarr/Backups/scheduled", "recyclarr/resources/trash"):
            (self.src / d).mkdir(parents=True); (self.src / d / "big.bin").write_bytes(b"0" * 100)
        lmb.run_backup(); (a,) = self.archives()
        self.assertFalse([n for n in tarfile.open(a).getnames() if any(x in n for x in ("MediaCover", "Backups", "recyclarr/resources"))])

    def test_leftovers_of_a_killed_run_are_swept(self):
        self.dest.mkdir(mode=0o700)
        (self.dest / ".mediaserver-config-123.tmp").write_bytes(b"x")
        (self.stage / "stage-old").mkdir(); (self.stage / "stage-old" / "radarr.db").write_bytes(b"x"); (self.stage / "lmb-verify-old").mkdir()
        lmb.run_backup()
        self.assertFalse((self.dest / ".mediaserver-config-123.tmp").exists())
        self.assertFalse((self.stage / "stage-old").exists() or (self.stage / "lmb-verify-old").exists())

    def test_archives_live_in_their_own_subfolder_not_the_shared_one(self):
        # other tools may take the newest /var/backups/*.tar.gz as the system backup; ours must not be matched by that glob
        import fnmatch, importlib.machinery as im, importlib.util as iu
        l2 = im.SourceFileLoader("lmb_default", str(HERE / "lab-media-backup")); sp = iu.spec_from_loader("lmb_default", l2); m2 = iu.module_from_spec(sp)
        saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("LAB_MEDIA_BACKUP_")}
        try: l2.exec_module(m2)
        finally: os.environ.update(saved)
        self.assertEqual(os.path.dirname(m2.DEST), "/var/backups"); self.assertEqual(os.path.basename(m2.DEST), "mediaserver")
        self.assertNotEqual(os.path.dirname(m2.DEST + "/mediaserver-config-x.tar.gz"), "/var/backups")      # a shell glob '*.tar.gz' there does not descend

    def test_database_path_with_special_characters(self):
        d = self.src / "odd #?%" ; make_db(str(d / "x.db"), 2); lmb.run_backup()
        self.assertEqual(self.metric("lab_media_config_backup_databases"), 3)


class Helpers(unittest.TestCase):
    def test_classification(self):
        self.assertTrue(lmb.is_db_file("seerr/db/db.sqlite3")); self.assertFalse(lmb.is_db_file("radarr/logs.db"))
        self.assertTrue(lmb.is_db_sidecar("radarr/radarr.db-wal")); self.assertFalse(lmb.is_db_sidecar("radarr/config.xml"))
        self.assertTrue(lmb.is_cache(lmb.PLEX_ROOT + "/Metadata/x")); self.assertFalse(lmb.is_cache(lmb.PLEX_ROOT + "/Preferences.xml"))
        self.assertTrue(lmb.skip_in_tar("a/ipc-socket", False, False)); self.assertFalse(lmb.skip_in_tar("radarr/config.xml", False, True))


if __name__ == "__main__":
    unittest.main(verbosity=1)
