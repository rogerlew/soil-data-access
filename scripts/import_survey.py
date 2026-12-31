"""Prepare the pinned national USDA SSURGO evidence for PostgreSQL and offline replay."""

import argparse
import hashlib
import json
import sqlite3
import subprocess
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
META = json.loads((ROOT / "contracts/survey/metadata.json").read_text())
# The lookup key identifies either the requesting MUKEY or a parent row.
RELATIONS = {
    "mapunit": "mukey",
    "component": "mukey",
    "corestrictions": "cokey",
    "chorizon": "cokey",
    "chfrags": "chkey",
    "chtexturegrp": "chkey",
    "chtexture": "chtgkey",
    "chtexturemod": "chtkey",
}


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def connect(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)


def rows(db, table, column, ids):
    fields = META["tables"][table]["fields"]
    ids = list(ids)
    for i in range(0, len(ids), 900):
        block = ids[i : i + 900]
        sql = f"SELECT {','.join(fields)} FROM {table} WHERE {column} IN ({','.join('?' for _ in block)})"
        for values in db.execute(sql, block):
            yield {
                k: str(v) if k.endswith("key") and v is not None else v
                for k, v in zip(fields, values)
            }


def partition(job):
    src, out, keys = job
    db = connect(src)
    result = {str(k): {t: [] for t in META["tables"]} for k in keys}
    parents = {"mukey": {k: k for k in result}}
    counts = Counter()
    for t, fk in RELATIONS.items():
        pk = META["tables"][t]["key"]
        owners = parents[fk]
        children = {}
        for row in rows(db, t, fk, owners):
            owner = owners[row[fk]]
            children[row[pk]] = owner
            result[owner][t].append(row)
            counts[t] += 1
        if pk != "mukey":
            parents[pk] = children
    legends = {
        r["lkey"]: r
        for r in rows(
            db, "legend", "lkey", {t["mapunit"][0]["lkey"] for t in result.values()}
        )
    }
    tmp = out.with_suffix(".partial")
    with tmp.open("w", encoding="utf8") as f:
        for key, tables in result.items():
            tables["legend"] = [legends[tables["mapunit"][0]["lkey"]]]
            for table, items in tables.items():
                pk = META["tables"][table]["key"]
                items.sort(key=lambda r: int(r[pk]))
            f.write(dump(tables) + "\n")
    tmp.replace(out)
    db.close()
    return out.name, digest(out), counts


def prepare(src, dest, workers):
    if not src.is_file():
        raise ValueError("missing database")
    dest.mkdir(parents=True, exist_ok=False)
    db = connect(src)
    keys = [v for (v,) in db.execute("SELECT mukey FROM mapunit ORDER BY mukey")]
    expected = {
        t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in RELATIONS
    }
    if len(keys) != 331762:
        raise ValueError("incomplete map unit set")
    jobs = [
        (src, dest / f"{i:06d}.ndjson", keys[i : i + 1024])
        for i in range(0, len(keys), 1024)
    ]
    manifest = {"metadata": META, "counts": expected, "parts": {}}
    totals = Counter()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        source_hash = pool.submit(digest, src)
        for name, sha, n in pool.map(partition, jobs):
            totals.update(n)
            manifest["parts"][name] = sha
            if len(manifest["parts"]) % 20 == 0:
                print(name, flush=True)
        if source_hash.result() != META["source_sha256"]:
            raise ValueError("source digest mismatch")
    if totals != expected:
        raise ValueError((totals, expected))
    donor = dest / "donors.ndjson"
    with donor.open("w", encoding="utf8") as f:
        for row in db.execute("""SELECT areasymbol,compname,compkind,mukey,cokey
           FROM component JOIN mapunit USING(mukey) JOIN legend USING(lkey) ORDER BY cokey"""):
            f.write(dump([*row[:3], str(row[3]), str(row[4])]) + "\n")
    db.close()
    manifest["donor_sha256"] = digest(donor)
    (dest / "manifest.json").write_text(dump(manifest) + "\n")
    print(totals, flush=True)


def load(dest):
    info = json.loads((dest / "manifest.json").read_text())
    if (
        info["metadata"] != META
        or digest(dest / "donors.ndjson") != info["donor_sha256"]
    ):
        raise ValueError("incompatible snapshot")
    # No activation until the complete immutable snapshot and index agree.
    with subprocess.Popen(
        ["psql", "-X", "-v", "ON_ERROR_STOP=1"], stdin=subprocess.PIPE
    ) as proc:
        write = proc.stdin.write
        write(
            b"BEGIN;\nCOPY soil.survey_unit (payload) FROM STDIN WITH (FORMAT csv, QUOTE E'\\x01', DELIMITER E'\\x02');\n"
        )
        for name, sha in info["parts"].items():
            path = dest / name
            with path.open("rb") as f:
                hasher = hashlib.sha256()
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    hasher.update(chunk)
                    write(chunk)
            if hasher.hexdigest() != sha:
                raise ValueError(f"corrupt partition {name}")
        write(b"\\.\n")
        write(
            b"DO $$ BEGIN IF (SELECT count(*) FROM soil.survey_unit) <> 331762 THEN RAISE EXCEPTION 'incomplete'; END IF; END $$;\n"
        )
        write(
            (
                "INSERT INTO soil.survey_snapshot VALUES ('"
                + META["source_sha256"]
                + "');\nANALYZE soil.survey_unit;\nCOMMIT;\n"
            ).encode()
        )
        proc.stdin.close()
        if proc.wait() != 0:
            raise RuntimeError("survey import failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--load", action="store_true")
    args = parser.parse_args()
    if args.source:
        prepare(args.source, args.directory, args.workers)
    if args.load:
        load(args.directory)
    if not args.source and not args.load:
        parser.error("supply --source or --load")
