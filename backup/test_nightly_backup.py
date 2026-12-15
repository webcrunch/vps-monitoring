"""Tests for nightly-backup's decisions (no Docker needed): python3 -m unittest discover -s backup"""
import os
import tempfile
import unittest

from nightly_backup import kind_of, prune_plan, sha256sums, stale_partials


class Kinds(unittest.TestCase):
    def test_database_images(self):
        self.assertEqual(kind_of("postgres:16"), "postgres")
        self.assertEqual(kind_of("postgres:14-alpine"), "postgres")
        self.assertEqual(kind_of("pgvector/pgvector:pg16"), "postgres")
        self.assertEqual(kind_of("mysql:8.0"), "mysql")
        self.assertEqual(kind_of("mariadb:11"), "mysql")
        self.assertEqual(kind_of("mongo:7"), "mongo")

    def test_left_out_on_purpose_or_not_databases(self):
        for image in ("influxdb:2.7.3", "redis:7-alpine", "n8nio/n8n:3.4.1", "grafana/grafana:11",
                      "passwordnotsafe/heimstate:b2d5", "ghcr.io/mlflow/mlflow:v3"):
            self.assertIsNone(kind_of(image), image)


class Pruning(unittest.TestCase):
    def test_keeps_the_newest_seven(self):
        days = [f"2026-12-{d:02d}" for d in range(1, 11)]
        self.assertEqual(prune_plan(days, keep=7), ["2026-12-01", "2026-12-02", "2026-12-03"])

    def test_nothing_to_prune_with_few_nights(self):
        self.assertEqual(prune_plan(["2026-12-10", "2026-12-11"], keep=7), [])

    def test_never_touches_other_names(self):
        names = ["2026-12-01", "notes.txt", ".2026-12-02.partial", "2026-13-40", "manual-copy"]
        self.assertEqual(prune_plan(names, keep=0), [])
        self.assertEqual(prune_plan(names + [f"2026-12-{d:02d}" for d in range(2, 10)], keep=7), ["2026-12-01", "2026-12-02"])

    def test_stale_partials_are_earlier_days_only(self):
        names = [".2026-12-10.partial", ".2026-12-11.partial", "2026-12-09"]
        self.assertEqual(stale_partials(names, "2026-12-11"), [".2026-12-10.partial"])


class Sums(unittest.TestCase):
    def test_every_file_but_the_markers_is_summed(self):
        with tempfile.TemporaryDirectory() as d:
            for name, data in (("a.sql.gz", b"x"), ("MANIFEST.json", b"{}"), ("DONE", b""), ("SHA256SUMS", b"old")):
                with open(os.path.join(d, name), "wb") as f:
                    f.write(data)
            lines = sha256sums(d).strip().split("\n")
            self.assertEqual([l.split("  ")[1] for l in lines], ["MANIFEST.json", "a.sql.gz"])
            self.assertEqual(lines[1].split("  ")[0], "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881")


if __name__ == "__main__":
    unittest.main()
