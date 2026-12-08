"""SQLite persistence for users and saved scenarios.

Scenarios store the user's *input overrides and options*, never computed
results: opening a scenario always re-runs the current model, so results
follow model and base-input updates automatically. The model version at
save time is recorded for traceability.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    email         TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name          TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('admin','analyst','viewer')),
    active        INTEGER NOT NULL DEFAULT 1,
    session_epoch INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scenarios (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    owner_id      INTEGER NOT NULL REFERENCES users(id),
    shared        INTEGER NOT NULL DEFAULT 0,
    overrides     TEXT NOT NULL,
    options       TEXT NOT NULL,
    model_version TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scenarios_owner ON scenarios(owner_id);
CREATE TABLE IF NOT EXISTS seeded_presets (
    name          TEXT PRIMARY KEY,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS monte_carlo_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    cache_key     TEXT NOT NULL,
    owner_id      INTEGER NOT NULL REFERENCES users(id),
    scenario_id   INTEGER REFERENCES scenarios(id) ON DELETE CASCADE,
    label         TEXT NOT NULL DEFAULT '',
    n_runs        INTEGER NOT NULL,
    seed          INTEGER NOT NULL,
    request       TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('running','done','failed')),
    result        TEXT,
    error         TEXT,
    model_version TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    finished_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_mc_key ON monte_carlo_runs(cache_key);
CREATE TABLE IF NOT EXISTS pipeline_projects (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    company       TEXT NOT NULL DEFAULT '',
    cvr           TEXT NOT NULL DEFAULT '',
    site          TEXT NOT NULL DEFAULT '',
    contact_name  TEXT NOT NULL DEFAULT '',
    contact_email TEXT NOT NULL DEFAULT '',
    contact_phone TEXT NOT NULL DEFAULT '',
    stage         TEXT NOT NULL,
    size_kw       REAL,
    annual_gas_mwh REAL,
    next_step     TEXT NOT NULL DEFAULT '',
    next_date     TEXT NOT NULL DEFAULT '',
    notes         TEXT NOT NULL DEFAULT '',
    checklist     TEXT NOT NULL DEFAULT '{}',
    scenario_ids  TEXT NOT NULL DEFAULT '[]',
    owner_id      INTEGER NOT NULL REFERENCES users(id),
    crm_system    TEXT NOT NULL DEFAULT '',
    crm_id        TEXT NOT NULL DEFAULT '',
    crm_synced_at TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pipeline_stage ON pipeline_projects(stage);
CREATE INDEX IF NOT EXISTS idx_mc_scenario ON monte_carlo_runs(scenario_id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.executescript(SCHEMA)
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(scenarios)")}
        if "folder" not in cols:  # added 2026-10-02: scenarios can be grouped in folders
            self._conn.execute("ALTER TABLE scenarios ADD COLUMN folder TEXT NOT NULL DEFAULT ''")
        # a Monte Carlo job only lives in this process: one left running by a restart never finishes
        self._conn.execute("UPDATE monte_carlo_runs SET status = 'failed', error = 'Interrupted by a restart.', "
                           "finished_at = ? WHERE status = 'running'", (_now(),))
        self._conn.commit()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    # ---- users -------------------------------------------------------------
    def count_users(self) -> int:
        with self.tx() as c:
            return c.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def create_user(self, email: str, name: str, password_hash: str, role: str) -> int:
        with self.tx() as c:
            cur = c.execute(
                "INSERT INTO users (email, name, password_hash, role, created_at) VALUES (?,?,?,?,?)",
                (email.strip(), name.strip(), password_hash, role, _now()),
            )
            return int(cur.lastrowid)

    def get_user_by_email(self, email: str) -> Optional[sqlite3.Row]:
        with self.tx() as c:
            return c.execute("SELECT * FROM users WHERE email = ?", (email.strip(),)).fetchone()

    def get_user(self, user_id: int) -> Optional[sqlite3.Row]:
        with self.tx() as c:
            return c.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()

    def list_users(self) -> List[Dict[str, Any]]:
        with self.tx() as c:
            rows = c.execute(
                "SELECT id, email, name, role, active, created_at FROM users ORDER BY id"
            ).fetchall()
        return [dict(r) for r in rows]

    def update_user(self, user_id: int, **fields: Any) -> None:
        allowed = {"name", "role", "active", "password_hash"}
        sets = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not sets:
            return
        with self.tx() as c:
            cols = ", ".join(f"{k} = ?" for k in sets)
            # Any change to password, role or active state invalidates open sessions;
            # a name change alone does not.
            bump = ", session_epoch = session_epoch + 1" if set(sets) - {"name"} else ""
            c.execute(
                f"UPDATE users SET {cols}{bump} WHERE id = ?",
                (*sets.values(), user_id),
            )

    # ---- scenarios ---------------------------------------------------------
    @staticmethod
    def _scenario(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["overrides"] = json.loads(d["overrides"])
        d["options"] = json.loads(d["options"])
        d["shared"] = bool(d["shared"])
        return d

    def list_scenarios(self, user_id: int, include_all: bool) -> List[Dict[str, Any]]:
        q = (
            "SELECT s.*, u.name AS owner_name FROM scenarios s JOIN users u ON u.id = s.owner_id "
            + ("" if include_all else "WHERE s.owner_id = ? OR s.shared = 1 ")
            + "ORDER BY s.folder COLLATE NOCASE, s.updated_at DESC"
        )
        with self.tx() as c:
            rows = c.execute(q, () if include_all else (user_id,)).fetchall()
        return [self._scenario(r) for r in rows]

    def get_scenario(self, scenario_id: int) -> Optional[Dict[str, Any]]:
        with self.tx() as c:
            row = c.execute(
                "SELECT s.*, u.name AS owner_name FROM scenarios s JOIN users u ON u.id = s.owner_id WHERE s.id = ?",
                (scenario_id,),
            ).fetchone()
        return self._scenario(row) if row else None

    def create_scenario(self, owner_id: int, name: str, description: str, shared: bool,
                        overrides: Dict[str, Any], options: Dict[str, Any], model_version: str,
                        folder: str = "") -> int:
        now = _now()
        with self.tx() as c:
            cur = c.execute(
                "INSERT INTO scenarios (name, description, owner_id, shared, overrides, options, model_version, created_at, updated_at, folder) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (name, description, owner_id, int(shared), json.dumps(overrides), json.dumps(options),
                 model_version, now, now, folder),
            )
            return int(cur.lastrowid)

    def update_scenario(self, scenario_id: int, *, name: str, description: str, shared: bool,
                        overrides: Dict[str, Any], options: Dict[str, Any], model_version: str,
                        folder: str = "") -> None:
        with self.tx() as c:
            c.execute(
                "UPDATE scenarios SET name=?, description=?, shared=?, overrides=?, options=?, model_version=?, updated_at=?, folder=? WHERE id=?",
                (name, description, int(shared), json.dumps(overrides), json.dumps(options),
                 model_version, _now(), folder, scenario_id),
            )

    def seed_preset_scenario(self, name: str, description: str, overrides: Dict[str, Any],
                             options: Dict[str, Any], model_version: str, folder: str = "") -> Optional[int]:
        """Create a preset scenario once, owned by the first active admin and
        shared with everyone. A marker row means it is never re-created, so
        deleting or renaming the preset sticks. Returns the new id, or None."""
        with self.tx() as c:
            if c.execute("SELECT 1 FROM seeded_presets WHERE name = ?", (name,)).fetchone():
                # file a preset seeded before folders existed, if nobody has filed it since
                if folder:
                    c.execute("UPDATE scenarios SET folder = ? WHERE name = ? AND folder = ''", (folder, name))
                return None
            admin = c.execute("SELECT id FROM users WHERE role = 'admin' AND active = 1 ORDER BY id LIMIT 1").fetchone()
            if admin is None:
                return None
            now = _now()
            exists = c.execute("SELECT id FROM scenarios WHERE name = ?", (name,)).fetchone()
            new_id = None
            if exists is None:
                cur = c.execute(
                    "INSERT INTO scenarios (name, description, owner_id, shared, overrides, options, model_version, created_at, updated_at, folder) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (name, description, admin["id"], 1, json.dumps(overrides), json.dumps(options), model_version, now, now, folder),
                )
                new_id = int(cur.lastrowid)
            c.execute("INSERT INTO seeded_presets (name, created_at) VALUES (?, ?)", (name, now))
            return new_id

    def make_scenario_size_explicit(self, marker: str, size_overrides: Dict[str, Any]) -> int:
        """One-off migration: scenarios saved without size inputs get the given
        size values (without touching anything the
        scenario already sets) so they keep their results when the base case
        changes. Runs once (marker row). Returns the number of scenarios updated."""
        with self.tx() as c:
            if c.execute("SELECT 1 FROM seeded_presets WHERE name = ?", (marker,)).fetchone():
                return 0
            n = 0
            for row in c.execute("SELECT id, overrides FROM scenarios").fetchall():
                ov = json.loads(row["overrides"] or "{}")
                if "thermal_capacity_kw" in ov:
                    continue
                c.execute("UPDATE scenarios SET overrides = ? WHERE id = ?",
                          (json.dumps({**size_overrides, **ov}), row["id"]))
                n += 1
            c.execute("INSERT INTO seeded_presets (name, created_at) VALUES (?, ?)", (marker, _now()))
            return n

    def delete_scenario(self, scenario_id: int) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM scenarios WHERE id = ?", (scenario_id,))

    # ---- project pipeline (added 2026-10-09) --------------------------------
    PIPELINE_FIELDS = ("name", "company", "cvr", "site", "contact_name", "contact_email", "contact_phone", "stage",
                       "size_kw", "annual_gas_mwh", "next_step", "next_date", "notes", "checklist", "scenario_ids")

    @staticmethod
    def _project(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["checklist"] = json.loads(d["checklist"] or "{}")
        d["scenario_ids"] = json.loads(d["scenario_ids"] or "[]")
        return d

    def list_projects(self) -> List[Dict[str, Any]]:
        with self.tx() as c:
            rows = c.execute("SELECT p.*, u.name AS owner_name FROM pipeline_projects p JOIN users u ON u.id = p.owner_id "
                             "ORDER BY p.updated_at DESC").fetchall()
        return [self._project(r) for r in rows]

    def get_project(self, project_id: int) -> Optional[Dict[str, Any]]:
        with self.tx() as c:
            row = c.execute("SELECT p.*, u.name AS owner_name FROM pipeline_projects p JOIN users u ON u.id = p.owner_id "
                            "WHERE p.id = ?", (project_id,)).fetchone()
        return self._project(row) if row else None

    def find_project_by_crm(self, system: str, crm_id: str) -> Optional[Dict[str, Any]]:
        with self.tx() as c:
            row = c.execute("SELECT id FROM pipeline_projects WHERE crm_system = ? AND crm_id = ?", (system, crm_id)).fetchone()
        return self.get_project(row["id"]) if row else None

    def _project_values(self, fields: Dict[str, Any]) -> Dict[str, Any]:
        v = {k: fields[k] for k in self.PIPELINE_FIELDS if k in fields}
        if "checklist" in v:
            v["checklist"] = json.dumps(v["checklist"])
        if "scenario_ids" in v:
            v["scenario_ids"] = json.dumps(v["scenario_ids"])
        return v

    def create_project(self, owner_id: int, fields: Dict[str, Any]) -> int:
        v = self._project_values(fields)
        now = _now()
        v.update({"owner_id": owner_id, "created_at": now, "updated_at": now})
        cols = ", ".join(v)
        with self.tx() as c:
            cur = c.execute(f"INSERT INTO pipeline_projects ({cols}) VALUES ({', '.join('?' for _ in v)})", tuple(v.values()))
            return int(cur.lastrowid)

    def update_project(self, project_id: int, fields: Dict[str, Any]) -> None:
        v = self._project_values(fields)
        v["updated_at"] = _now()
        with self.tx() as c:
            c.execute(f"UPDATE pipeline_projects SET {', '.join(k + ' = ?' for k in v)} WHERE id = ?",
                      (*v.values(), project_id))

    def set_project_crm(self, project_id: int, system: str, crm_id: str) -> None:
        with self.tx() as c:
            c.execute("UPDATE pipeline_projects SET crm_system = ?, crm_id = ?, crm_synced_at = ? WHERE id = ?",
                      (system, crm_id, _now(), project_id))

    def delete_project(self, project_id: int) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM pipeline_projects WHERE id = ?", (project_id,))

    # ---- Monte Carlo runs ----------------------------------------------------
    # Results are stored (unlike scenarios) because a run takes seconds to
    # minutes; the cache key includes the model version, so a model change
    # never serves an old result as current.
    @staticmethod
    def _mc(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["request"] = json.loads(d["request"])
        d["result"] = json.loads(d["result"]) if d["result"] else None
        return d

    def create_mc_run(self, *, cache_key: str, owner_id: int, scenario_id: Optional[int], label: str,
                      n_runs: int, seed: int, request: Dict[str, Any], model_version: str,
                      status: str = "running", result: Optional[Dict[str, Any]] = None) -> int:
        now = _now()
        with self.tx() as c:
            cur = c.execute(
                "INSERT INTO monte_carlo_runs (cache_key, owner_id, scenario_id, label, n_runs, seed, request, status, "
                "result, model_version, created_at, finished_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (cache_key, owner_id, scenario_id, label, n_runs, seed, json.dumps(request), status,
                 json.dumps(result) if result is not None else None, model_version, now,
                 now if status != "running" else None),
            )
            return int(cur.lastrowid)

    def finish_mc_run(self, run_id: int, *, result: Optional[Dict[str, Any]] = None, error: Optional[str] = None) -> None:
        with self.tx() as c:
            c.execute("UPDATE monte_carlo_runs SET status = ?, result = ?, error = ?, finished_at = ? WHERE id = ?",
                      ("failed" if error else "done", json.dumps(result) if result is not None else None,
                       error, _now(), run_id))

    def get_mc_run(self, run_id: int) -> Optional[Dict[str, Any]]:
        with self.tx() as c:
            row = c.execute("SELECT m.*, s.name AS scenario_name FROM monte_carlo_runs m "
                            "LEFT JOIN scenarios s ON s.id = m.scenario_id WHERE m.id = ?", (run_id,)).fetchone()
        return self._mc(row) if row else None

    def find_mc_run(self, cache_key: str, owner_id: Optional[int] = None,
                    scenario_id: Optional[int] = None, statuses=("done",)) -> Optional[Dict[str, Any]]:
        q = f"SELECT * FROM monte_carlo_runs WHERE cache_key = ? AND status IN ({','.join('?' * len(statuses))})"
        args: List[Any] = [cache_key, *statuses]
        if owner_id is not None:
            q += " AND owner_id = ? AND scenario_id IS ?"
            args += [owner_id, scenario_id]
        q += " ORDER BY id DESC LIMIT 1"
        with self.tx() as c:
            row = c.execute(q, args).fetchone()
        return self._mc(row) if row else None

    def list_mc_runs(self, *, scenario_id: Optional[int], owner_id: int, include_all: bool,
                     limit: int = 20) -> List[Dict[str, Any]]:
        """Newest first. With a scenario id: that scenario's runs (the caller
        has checked the user may view it). Without: the user's runs on the
        current inputs (not tied to a scenario)."""
        if scenario_id is not None:
            q, args = "SELECT * FROM monte_carlo_runs WHERE scenario_id = ?", [scenario_id]
        else:
            q, args = "SELECT * FROM monte_carlo_runs WHERE scenario_id IS NULL", []
            if not include_all:
                q += " AND owner_id = ?"
                args.append(owner_id)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self.tx() as c:
            rows = c.execute(q, args).fetchall()
        return [self._mc(r) for r in rows]
