"""Incremental SQLite index of library media and their generation metadata."""

import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from uuid import uuid4

from PIL import Image

from library import Settings, normalized
from media import media_kind
from metadata import extract_summary, load_generation

_SCHEMA = """
CREATE TABLE IF NOT EXISTS images (
    path TEXT PRIMARY KEY, orig_path TEXT NOT NULL, folder_key TEXT NOT NULL,
    filename TEXT NOT NULL, ext TEXT NOT NULL, kind TEXT NOT NULL,
    mtime_ns INTEGER NOT NULL, file_size INTEGER NOT NULL,
    width INTEGER, height INTEGER, aspect_ratio REAL, source TEXT NOT NULL DEFAULT '',
    model TEXT COLLATE NOCASE, sampler TEXT COLLATE NOCASE, scheduler TEXT,
    steps INTEGER, cfg REAL, seed TEXT, positive TEXT, negative TEXT,
    loras_json TEXT NOT NULL DEFAULT '[]', has_workflow INTEGER NOT NULL DEFAULT 0,
    has_prompt_api INTEGER NOT NULL DEFAULT 0, caption_text TEXT NOT NULL DEFAULT '',
    flag TEXT NOT NULL DEFAULT '', indexed_at TEXT NOT NULL,
    caption_mtime_ns INTEGER, caption_file_size INTEGER, metadata_version INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS image_loras (
    path TEXT NOT NULL REFERENCES images(path) ON DELETE CASCADE,
    lora_name TEXT NOT NULL COLLATE NOCASE, weight REAL
);
CREATE INDEX IF NOT EXISTS images_folder ON images(folder_key);
CREATE INDEX IF NOT EXISTS images_model ON images(model);
CREATE INDEX IF NOT EXISTS images_sampler ON images(sampler);
CREATE INDEX IF NOT EXISTS images_mtime ON images(mtime_ns);
CREATE INDEX IF NOT EXISTS image_loras_path ON image_loras(path);
CREATE INDEX IF NOT EXISTS image_loras_name ON image_loras(lora_name, path);
"""

_SORTS = {
    "mtime_desc": "mtime_ns DESC", "mtime_asc": "mtime_ns ASC",
    "name_asc": "fold(filename) ASC", "name_desc": "fold(filename) DESC",
    "resolution_desc": "width * height DESC",
}
_ORIENTATIONS = {"portrait": "height > width", "landscape": "width > height",
                 "square": "width > 0 AND width = height"}
_METADATA = ("width", "height", "aspect_ratio", "model", "sampler", "scheduler", "steps", "cfg", "seed",
             "positive", "negative")
_METADATA_VERSION = 1
_SEARCH_COLUMNS = ("filename", "positive", "negative", "caption_text")


def _fingerprint(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None, None
    return info.st_mtime_ns, info.st_size


def _record(row):
    result = dict(row)
    result.pop("rating", None)
    result["seed"] = int(result["seed"]) if result["seed"] is not None else None
    result["loras"] = json.loads(result["loras_json"])
    for key in ("has_workflow", "has_prompt_api"):
        result[key] = bool(result[key])
    return result


class MetadataIndex:
    def __init__(self, db_path=None):
        self.db_path = (Path(db_path) if db_path is not None else Settings().path.parent / "metadata_index.db").absolute()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._fts_available = None
        self._schema_lock = Lock()
        with closing(self._connect()) as connection, connection:
            connection.execute("PRAGMA journal_mode = WAL").fetchone()
            connection.executescript(_SCHEMA)
            connection.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(images)")}
            if "metadata_version" not in columns:
                connection.execute("ALTER TABLE images ADD COLUMN metadata_version INTEGER NOT NULL DEFAULT 0")

    def _connect(self):
        connection = sqlite3.connect(self.db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.create_function("fold", 1, lambda value: (value or "").casefold(), deterministic=True)
        connection.create_function("search_fold", 1, lambda value: (value or "").casefold().replace("\x00", "\ufffd"),
                                   deterministic=True)
        return connection

    def ensure_search_index(self):
        with self._schema_lock:
            if self._fts_available is not None:
                return self._fts_available
            columns = ", ".join(_SEARCH_COLUMNS)
            folded = ", ".join(f"search_fold({column})" for column in _SEARCH_COLUMNS)
            new_values = ", ".join(f"search_fold(new.{column})" for column in _SEARCH_COLUMNS)
            target = f"image_search(rowid, {columns})"
            insert = f"INSERT INTO {target} VALUES (new.rowid, {new_values})"
            delete = "DELETE FROM image_search WHERE rowid = old.rowid"
            with closing(self._connect()) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                if not connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'image_search'").fetchone():
                    statement = f"CREATE VIRTUAL TABLE image_search USING fts5({columns}, tokenize='trigram case_sensitive 1'"
                    try:
                        connection.execute(statement + ", content='', contentless_delete=1)")
                    except sqlite3.OperationalError as error:
                        if "contentless_delete" in str(error):
                            connection.execute(statement + ")")
                        elif "no such module" in str(error) or "no such tokenizer" in str(error):
                            self._fts_available = False
                            return False
                        else:
                            raise
                    connection.execute(f"INSERT INTO {target} SELECT rowid, {folded} FROM images")
                    for name, event, body in (("insert", "INSERT", insert), ("delete", "DELETE", delete),
                                              ("update", f"UPDATE OF {columns}", f"{delete}; {insert}")):
                        connection.execute(f"CREATE TRIGGER image_search_{name} AFTER {event} ON images BEGIN {body}; END")
            self._fts_available = True
            return True

    def sync_photos(self, photos, progress_cb=None, cancel_check=None, *, force=False) -> dict:
        """Sync a full library snapshot of Photo objects or paths.

        progress_cb(done, total) runs on the caller's thread. Cancellation rolls back the sync.
        With force=True, reread metadata and captions while preserving flags.
        """
        counts = dict.fromkeys(("added", "updated", "unchanged", "deleted"), 0)
        paths = {}
        for photo in photos:
            if cancel_check and cancel_check():
                return {**counts, "errors": {}, "cancelled": True}
            path = Path(os.path.abspath(getattr(photo, "path", photo)))
            paths[normalized(path)] = path
        errors = {}
        self.ensure_search_index()

        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            old = {row["path"]: row for row in connection.execute(
                "SELECT path, orig_path, mtime_ns, file_size, caption_mtime_ns, caption_file_size, metadata_version FROM images")}
            cancelled = False
            for done, (key, path) in enumerate(paths.items(), 1):
                if cancel_check and cancel_check():
                    cancelled = True
                    break
                previous = old.pop(key, None)
                try:
                    changed = self._sync_one(connection, path, key, previous, errors, force)
                except OSError as exc:
                    errors[str(path)] = str(exc)
                else:
                    counts[changed] += 1
                if progress_cb:
                    progress_cb(done, len(paths))
            if cancelled or (cancel_check and cancel_check()):
                connection.rollback()
                return {**dict.fromkeys(counts, 0), "errors": errors, "cancelled": True}
            connection.executemany("DELETE FROM images WHERE path = ?", ((key,) for key in old))
            counts["deleted"] += len(old)
        return {**counts, "errors": errors, "cancelled": False}

    def _sync_one(self, connection, path, key, previous, errors, force):
        stamp, size = _fingerprint(path)
        if stamp is None:
            if previous is not None:
                connection.execute("DELETE FROM images WHERE path = ?", (key,))
                return "deleted"
            return "unchanged"
        kind = media_kind(path)
        caption = path.with_suffix(".txt")
        caption_sig = _fingerprint(caption) if kind in ("image", "gif") else (None, None)
        image_changed = (force or previous is None or previous["metadata_version"] != _METADATA_VERSION
                         or (stamp, size) != (previous["mtime_ns"], previous["file_size"]))
        caption_changed = force or previous is None or caption_sig != (previous["caption_mtime_ns"], previous["caption_file_size"])
        if not (image_changed or caption_changed or previous["orig_path"] != str(path)):
            return "unchanged"

        fields = {"orig_path": str(path), "folder_key": normalized(path.parent), "filename": path.name,
                  "ext": path.suffix.lower(), "kind": kind, "mtime_ns": stamp, "file_size": size,
                  "indexed_at": datetime.now(timezone.utc).isoformat()}
        if caption_changed:
            caption_text = caption.read_text(encoding="utf-8-sig", errors="replace") if caption_sig[0] is not None else ""
            fields.update(caption_text=caption_text, caption_mtime_ns=caption_sig[0], caption_file_size=caption_sig[1])
        if image_changed:
            summary = {}
            if kind in ("image", "gif"):
                try:
                    summary = extract_summary(load_generation(path))
                except (OSError, ValueError, SyntaxError, TypeError, AttributeError, IndexError, Image.DecompressionBombError) as exc:
                    errors[str(path)] = str(exc)
            loras = summary.get("loras", [])
            fields.update({name: summary.get(name) for name in _METADATA})
            seed = fields["seed"]
            fields.update(seed=str(seed) if seed is not None else None, source=summary.get("source", ""),
                          metadata_version=_METADATA_VERSION,
                          loras_json=json.dumps(loras, ensure_ascii=False), has_workflow=bool(summary.get("has_workflow")),
                          has_prompt_api=bool(summary.get("has_prompt_api")))

        if previous is None:
            columns = ", ".join(fields)
            placeholders = ", ".join("?" for _ in fields)
            connection.execute(f"INSERT INTO images (path, {columns}) VALUES (?, {placeholders})", (key, *fields.values()))
        else:
            assignments = ", ".join(f"{name} = ?" for name in fields)
            connection.execute(f"UPDATE images SET {assignments} WHERE path = ?", (*fields.values(), key))
        if image_changed:
            connection.execute("DELETE FROM image_loras WHERE path = ?", (key,))
            weights = dict.fromkeys((item["name"], item["model_weight"] if item["model_weight"] is not None
                                     else item["clip_weight"]) for item in loras)
            connection.executemany("INSERT INTO image_loras VALUES (?, ?, ?)", ((key, name, w) for name, w in weights))
        return "added" if previous is None else "updated"

    def query(self, filter_spec: dict) -> list[dict]:
        conditions, values = [], []
        for option, columns in (("keyword", _SEARCH_COLUMNS),
                                ("positive_query", ("positive",)), ("negative_query", ("negative",))):
            if text := str(filter_spec.get(option) or "").strip().casefold():
                if len(text) >= 3 and "\x00" not in text and self.ensure_search_index():
                    escaped = text.replace('"', '""')
                    conditions.append("rowid IN (SELECT rowid FROM image_search WHERE image_search MATCH ?)")
                    values.append(f'{{{" ".join(columns)}}} : "{escaped}"')
                conditions.append("(" + " OR ".join(f"instr(fold({column}), ?) > 0" for column in columns) + ")")
                values.extend([text] * len(columns))
        for name in ("model", "sampler"):
            if value := filter_spec.get(name):
                conditions.append(f"{name} = ?")
                values.append(value)
        if lora := filter_spec.get("lora"):
            conditions.append("path IN (SELECT path FROM image_loras WHERE lora_name = ?)")
            values.append(lora)
        if folders := filter_spec.get("folder_keys"):
            if isinstance(folders, (str, os.PathLike)):
                folders = [folders]
            folders = list(dict.fromkeys(normalized(path) for path in folders))
            conditions.append(f"folder_key IN ({', '.join('?' for _ in folders)})")
            values.extend(folders)
        for option, column, comparison in (("min_width", "width", ">="), ("max_width", "width", "<="),
                                           ("min_height", "height", ">="), ("max_height", "height", "<="),
                                           ("has_workflow", "has_workflow", "=")):
            if (value := filter_spec.get(option)) is not None:
                conditions.append(f"{column} {comparison} ?")
                values.append(int(value))
        if orientation := _ORIENTATIONS.get(filter_spec.get("orientation")):
            conditions.append(orientation)
        flag = filter_spec.get("flag", "all")
        if flag in ("pick", "reject", "unflagged"):
            conditions.append("flag = ?")
            values.append("" if flag == "unflagged" else flag)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        order = _SORTS.get(filter_spec.get("sort_by"), _SORTS["mtime_desc"])
        limit = filter_spec.get("limit")
        values.extend((-1 if limit is None else int(limit), int(filter_spec.get("offset") or 0)))
        with closing(self._connect()) as connection:
            rows = connection.execute(f"SELECT * FROM images{where} ORDER BY {order}, path ASC LIMIT ? OFFSET ?", values)
            return [_record(row) for row in rows]

    def facets(self) -> dict:
        """Return models, loras, samplers and sources as lists of name/count records."""
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN")
            result = {}
            for key, column in (("models", "model"), ("samplers", "sampler"), ("sources", "source")):
                result[key] = [dict(row) for row in connection.execute(
                    f"SELECT {column} AS name, count(*) AS count FROM images WHERE {column} != '' "
                    f"GROUP BY {column} ORDER BY fold({column}), {column}")]
            result["loras"] = [dict(row) for row in connection.execute(
                "SELECT lora_name AS name, count(DISTINCT path) AS count FROM image_loras "
                "GROUP BY lora_name ORDER BY fold(lora_name), lora_name")]
            return result

    def get_record(self, path) -> dict | None:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT * FROM images WHERE path = ?", (normalized(path),)).fetchone()
            return _record(row) if row is not None else None

    def remap_paths(self, moves):
        """Move existing index and annotation records along with renamed media."""
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("PRAGMA defer_foreign_keys = ON")
            staged = []
            for source, target in moves.items():
                old, temporary = normalized(source), f"@studio-rename/{uuid4().hex}"
                result = connection.execute("UPDATE images SET path = ? WHERE path = ?", (temporary, old))
                if result.rowcount:
                    connection.execute("UPDATE image_loras SET path = ? WHERE path = ?", (temporary, old))
                staged.append((temporary if result.rowcount else None, target))
            for temporary, target in staged:
                key = normalized(target)
                connection.execute("DELETE FROM images WHERE path = ?", (key,))
                if temporary:
                    connection.execute("UPDATE images SET path = ?, orig_path = ?, filename = ? WHERE path = ?",
                                       (key, str(target), target.name, temporary))
                    connection.execute("UPDATE image_loras SET path = ? WHERE path = ?", (key, temporary))

    def set_flag(self, path, flag: str) -> bool:
        if flag not in ("", "unflagged", "pick", "reject"):
            raise ValueError("标记必须是 pick、reject 或 unflagged")
        with closing(self._connect()) as connection, connection:
            return connection.execute("UPDATE images SET flag = ? WHERE path = ?",
                                      ("" if flag == "unflagged" else flag, normalized(path))).rowcount > 0
