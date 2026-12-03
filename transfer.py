#!/usr/bin/env python3
"""Move the platform between hosts the same way every time.

    python transfer.py export transfer.zip [--source URL]
    python transfer.py import transfer.zip [--target URL] [--replace]
    python transfer.py verify https://app.example.com [--password PASSWORD]

**export** reads every table in every application schema of the source
Postgres (default ``DATABASE_URL``) inside one read-only snapshot and streams
each to CSV in a single zip, with a manifest of row counts. A ``.sha256``
file is written next to it.

**import** checks the checksum, lets the application create its own tables on
the target (so the schema always matches the code being deployed there),
loads every table in foreign-key order inside one transaction, moves each id
sequence past the loaded rows, and checks every row count against the
manifest. It refuses a target that already holds data unless ``--replace``.
The target must run the same or a newer version of the code as the source.

**verify** checks a running deployment: the health check, admin sign-in and
the main dashboards. CI runs it against every image it builds.

Runs anywhere Python runs, including inside the app's image::

    docker compose run --rm web python transfer.py export /app/data/transfer.zip
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib import error as urlerror
from urllib import request as urlrequest

# Schema versions belong to the code running on each side; the target keeps
# its own. Everything else is data.
VERSION_TABLES = {"schema_migrations"}
STORE_URL_VARS = ("DATABASE_URL", "CLASSIFICATION_DATABASE_URL", "PIPELINE_DATABASE_URL",
                  "AI_SEARCH_DATABASE_URL", "ZONE_UNIVERSE_DATABASE_URL", "RUNTIME_CONTROL_DATABASE_URL",
                  "INTEL_DATABASE_URL")
DASHBOARDS = ("/", "/api/health", "/api/intel/weekly-deal-flow", "/api/intel/overview", "/api/retention",
              "/api/funnel", "/api/corpus/ai/stats", "/api/corpus/zone/stats")


def _connect(url: str, *, read_only: bool = False):
    import psycopg

    conn = psycopg.connect(url, autocommit=False)
    if read_only:
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        conn.read_only = True
    return conn


def _tables(conn) -> list[tuple[str, str]]:
    return [(r[0], r[1]) for r in conn.execute(
        "SELECT table_schema, table_name FROM information_schema.tables WHERE table_type='BASE TABLE' "
        "AND table_schema NOT IN ('pg_catalog', 'information_schema') AND table_schema NOT LIKE 'pg\\_%%' "
        "ORDER BY 1, 2").fetchall()]


def _columns(conn, schema: str, table: str) -> list[str]:
    """Stored columns in order; generated columns are rebuilt by the database."""
    return [r[0] for r in conn.execute(
        "SELECT a.attname FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid "
        "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relname=%s "
        "AND a.attnum>0 AND NOT a.attisdropped AND a.attgenerated='' ORDER BY a.attnum",
        (schema, table)).fetchall()]


def _ident(*parts: str):
    from psycopg import sql

    return sql.SQL(".").join(sql.Identifier(p) for p in parts)


def _column_list(columns: list[str]):
    from psycopg import sql

    return sql.SQL(", ").join(sql.Identifier(c) for c in columns)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# ------------------------------------------------------------------ export

def export(path: Path, source: str) -> dict[str, Any]:
    from psycopg import sql

    manifest: dict[str, Any] = {"created_at": datetime.now(timezone.utc).isoformat(), "format": 1, "tables": {}}
    with _connect(source, read_only=True) as conn, \
            zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        manifest["server_version"] = conn.info.server_version
        for schema, table in _tables(conn):
            columns = _columns(conn, schema, table)
            rows = conn.execute(sql.SQL("SELECT count(*) FROM {}").format(_ident(schema, table))).fetchone()[0]
            statement = sql.SQL("COPY {} ({}) TO STDOUT WITH (FORMAT csv, HEADER)").format(
                _ident(schema, table), _column_list(columns))
            with conn.cursor().copy(statement) as copy, \
                    archive.open(f"tables/{schema}.{table}.csv", "w", force_zip64=True) as out:
                for block in copy:
                    out.write(block)
            manifest["tables"][f"{schema}.{table}"] = {"rows": int(rows), "columns": columns}
        archive.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
    Path(f"{path}.sha256").write_text(_sha256(path) + "\n", encoding="utf-8")
    return {"tables": len(manifest["tables"]), "rows": sum(t["rows"] for t in manifest["tables"].values()),
            "file": str(path)}


# ------------------------------------------------------------------ import

def _prepare_schema(target: str) -> None:
    """Have the application create every store's tables on the target."""
    for name in STORE_URL_VARS:
        os.environ[name] = target
    os.environ.pop("GLASSWING_SEPARATE_DATABASES", None)
    import web_api

    deferred = web_api.prepare_stores()
    if deferred:
        raise RuntimeError(f"could not create tables for: {', '.join(deferred)}")


def _load_order(conn, names: list[str]) -> list[str]:
    """Parents before children, so every foreign key finds its row."""
    wanted = set(names)
    edges = {name: set() for name in names}
    for child, parent in conn.execute(
        "SELECT cn.nspname || '.' || c.relname, pn.nspname || '.' || p.relname FROM pg_constraint k "
        "JOIN pg_class c ON c.oid=k.conrelid JOIN pg_namespace cn ON cn.oid=c.relnamespace "
        "JOIN pg_class p ON p.oid=k.confrelid JOIN pg_namespace pn ON pn.oid=p.relnamespace "
        "WHERE k.contype='f'").fetchall():
        if child in wanted and parent in wanted and child != parent:
            edges[child].add(parent)
    ordered: list[str] = []
    done: set[str] = set()

    def visit(name: str, path: tuple[str, ...] = ()) -> None:
        if name in done:
            return
        if name in path:
            raise RuntimeError(f"foreign-key cycle through {name}")
        for parent in sorted(edges[name]):
            visit(parent, (*path, name))
        done.add(name)
        ordered.append(name)

    for name in sorted(names):
        visit(name)
    return ordered


def _has_rows(conn, names: list[str]) -> list[str]:
    from psycopg import sql

    present = {f"{s}.{t}" for s, t in _tables(conn)}
    busy = []
    for name in names:
        if name in present and conn.execute(
                sql.SQL("SELECT 1 FROM {} LIMIT 1").format(_ident(*name.split(".", 1)))).fetchone():
            busy.append(name)
    return busy


def import_(path: Path, target: str, *, replace: bool = False) -> dict[str, Any]:
    from psycopg import sql

    sidecar = Path(f"{path}.sha256")
    if sidecar.exists() and sidecar.read_text(encoding="utf-8").strip() != _sha256(path):
        raise RuntimeError(f"{path} does not match {sidecar}: the file changed or is incomplete")
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        names = [n for n in manifest["tables"] if n.split(".", 1)[1] not in VERSION_TABLES]
        with _connect(target) as conn:
            busy = _has_rows(conn, names)
            conn.rollback()
        if busy and not replace:
            raise RuntimeError(f"the target already holds data ({len(busy)} tables, e.g. {busy[0]}); "
                               "use --replace to overwrite it")
        _prepare_schema(target)
        with _connect(target) as conn:
            present = {f"{s}.{t}": _columns(conn, s, t) for s, t in _tables(conn)}
            missing = [n for n in names if n not in present]
            if missing:
                raise RuntimeError(f"the target has no table {missing[0]} (and {len(missing) - 1} more): "
                                   "deploy the same or a newer version of the code there first")
            for name in names:
                lost = set(manifest["tables"][name]["columns"]) - set(present[name])
                if lost:
                    raise RuntimeError(f"{name} on the target lacks {sorted(lost)}: deploy the same or a "
                                       "newer version of the code there first")
            # Seed rows the application wrote while creating its tables go too.
            conn.execute(sql.SQL("TRUNCATE {} CASCADE").format(
                sql.SQL(", ").join(_ident(*n.split(".", 1)) for n in names)))
            for name in _load_order(conn, names):
                columns = manifest["tables"][name]["columns"]
                statement = sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT csv, HEADER)").format(
                    _ident(*name.split(".", 1)), _column_list(columns))
                with archive.open(f"tables/{name}.csv") as source, conn.cursor().copy(statement) as copy:
                    for block in iter(lambda: source.read(1 << 20), b""):
                        copy.write(block)
            _advance_sequences(conn, names)
            counts = {n: conn.execute(sql.SQL("SELECT count(*) FROM {}").format(
                _ident(*n.split(".", 1)))).fetchone()[0] for n in names}
            wrong = {n: (counts[n], manifest["tables"][n]["rows"]) for n in names
                     if counts[n] != manifest["tables"][n]["rows"]}
            if wrong:
                conn.rollback()
                raise RuntimeError(f"row counts differ after loading (got, expected): {wrong}")
            conn.commit()
    return {"tables": len(names), "rows": sum(counts.values())}


def _advance_sequences(conn, names: list[str]) -> None:
    from psycopg import sql

    for name in names:
        schema, table = name.split(".", 1)
        for column, sequence in conn.execute(
            "SELECT a.attname, pg_get_serial_sequence(quote_ident(%s) || '.' || quote_ident(%s), a.attname) "
            "FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname=%s AND c.relname=%s AND a.attnum>0 AND NOT a.attisdropped",
            (schema, table, schema, table)).fetchall():
            if sequence:
                conn.execute(sql.SQL("SELECT setval(%s, COALESCE((SELECT MAX({}) FROM {}), 0) + 1, false)").format(
                    sql.Identifier(column), _ident(schema, table)), (sequence,))


# ------------------------------------------------------------------ verify

def verify(base_url: str, password: str = "") -> list[tuple[str, int]]:
    """Health check, admin sign-in and dashboards. Returns (path, status) pairs."""
    import http.cookiejar

    base = base_url.rstrip("/")
    jar = http.cookiejar.CookieJar()
    opener = urlrequest.build_opener(urlrequest.HTTPCookieProcessor(jar))

    def status(path: str, body: dict | None = None) -> int:
        data = json.dumps(body).encode() if body is not None else None
        req = urlrequest.Request(base + path, data=data, headers={"Content-Type": "application/json"})
        try:
            with opener.open(req, timeout=30) as response:
                return response.status
        except urlerror.HTTPError as exc:
            return exc.code

    results = [("/api/healthz", status("/api/healthz"))]
    if password:
        results.append(("POST /api/auth/login", status("/api/auth/login", {"password": password})))
        results += [(path, status(path)) for path in DASHBOARDS]
    return results


# ------------------------------------------------------------------ cli

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    out = commands.add_parser("export", help="copy every table of the source database into one file")
    out.add_argument("file", type=Path)
    out.add_argument("--source", default=os.getenv("DATABASE_URL", ""))
    into = commands.add_parser("import", help="load an export into the target database")
    into.add_argument("file", type=Path)
    into.add_argument("--target", default=os.getenv("DATABASE_URL", ""))
    into.add_argument("--replace", action="store_true", help="overwrite a target that already holds data")
    check = commands.add_parser("verify", help="check a running deployment")
    check.add_argument("url")
    check.add_argument("--password", default=os.getenv("GLASSWING_ADMIN_PASSWORD", ""))
    args = parser.parse_args(argv)

    if args.command == "export":
        if not args.source:
            parser.error("set DATABASE_URL or pass --source")
        print(json.dumps(export(args.file, args.source)))
        return 0
    if args.command == "import":
        if not args.target:
            parser.error("set DATABASE_URL or pass --target")
        print(json.dumps(import_(args.file, args.target, replace=args.replace)))
        return 0
    results = verify(args.url, args.password)
    for path, code in results:
        print(f"{code}  {path}")
    return 0 if all(code == 200 for _, code in results) else 1


if __name__ == "__main__":
    sys.exit(main())
