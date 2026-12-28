"""Store: repository over SQLite. All persistent APE state (ADR-003)."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from ape.infra import db as dbmod
from ape.domain.fsm import TaskState, is_legal


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


class Store:
    def __init__(self, db_path: Path | str):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn: sqlite3.Connection = dbmod.connect(self.path)
        dbmod.migrate(self.conn)
        self._tx_depth: int = 0

    def close(self) -> None:
        self.conn.close()

    @contextlib.contextmanager
    def transaction(self):
        outer = self._tx_depth == 0
        if outer and not self.conn.in_transaction:
            self.conn.execute("BEGIN")
        self._tx_depth += 1
        try:
            yield
        except BaseException:
            self._tx_depth -= 1
            if outer and self.conn.in_transaction:
                self.conn.rollback()
            raise
        else:
            self._tx_depth -= 1
            if outer and self.conn.in_transaction:
                self.conn.commit()

    def execute(self, sql: str, params=()) -> sqlite3.Cursor:
        cur = self.conn.execute(sql, params)
        if not self._tx_depth:
            self.conn.commit()
        return cur

    # ---------------------------------------------------------------- projects
    def create_project(self, name: str, objective: str, workspace: str,
                       repo_url: str = "", prompt: str = "") -> dict:
        pid = new_id("P")
        ts = now()
        self.execute(
            "INSERT INTO projects(id,name,objective,workspace,repo_url,prompt,"
            "status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (pid, name, objective, str(workspace), repo_url, prompt, "intake", ts, ts),
        )
        return self.get_project(pid)

    def get_project(self, pid: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        return dict(row) if row else None

    def list_projects(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM projects ORDER BY created_at")]

    def set_project_status(self, pid: str, status: str) -> None:
        self.execute("UPDATE projects SET status=?, updated_at=? WHERE id=?",
                     (status, now(), pid))

    def resolve_project(self, pid_or_name: str) -> dict:
        row = self.conn.execute(
            "SELECT * FROM projects WHERE id=? OR name=? ORDER BY created_at LIMIT 1",
            (pid_or_name, pid_or_name)).fetchone()
        if not row:
            raise KeyError(f"project not found: {pid_or_name}")
        return dict(row)

    # ---------------------------------------------------------- requirements
    def add_requirement(self, pid: str, text: str, kind: str = "requirement",
                        mandatory: int = 1) -> dict:
        seq = (self.conn.execute(
            "SELECT COALESCE(MAX(seq),0)+1 FROM requirements WHERE project_id=?",
            (pid,)).fetchone()[0])
        rid = new_id("R")
        self.execute(
            "INSERT INTO requirements(id,project_id,seq,text,kind,mandatory,status,created_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (rid, pid, seq, text, kind, mandatory, "open", now()))
        return self.get_requirement(rid)

    def get_requirement(self, rid: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM requirements WHERE id=?", (rid,)).fetchone()
        return dict(row) if row else None

    def list_requirements(self, pid: str) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM requirements WHERE project_id=? ORDER BY seq", (pid,))]

    def set_requirement_status(self, rid: str, status: str) -> None:
        self.execute("UPDATE requirements SET status=? WHERE id=?", (status, rid))

    # ------------------------------------------------------------------ tasks
    def add_task(self, pid: str, title: str, role: str, description: str = "",
                 expected_outcome: str = "", requirement_id: str | None = None,
                 parent_id: str | None = None, depth: int = 0, mandatory: int = 1,
                 test_command: str | None = None,
                 verify_command: str | None = None) -> dict:
        seq = (self.conn.execute(
            "SELECT COALESCE(MAX(seq),0)+1 FROM tasks WHERE project_id=?",
            (pid,)).fetchone()[0])
        tid = new_id("T")
        ts = now()
        self.execute(
            "INSERT INTO tasks(id,project_id,parent_id,seq,title,role,description,"
            "expected_outcome,requirement_id,status,depth,mandatory,test_command,"
            "verify_command,started_at,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,'PENDING',?,?,?,?,?,?,?)",
            (tid, pid, parent_id, seq, title, role, description, expected_outcome,
             requirement_id, depth, mandatory, test_command, verify_command,
             None, ts, ts))
        return self.get_task(tid)

    def get_task(self, tid: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        return dict(row) if row else None

    def list_tasks(self, pid: str) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM tasks WHERE project_id=? ORDER BY seq", (pid,))]

    def count_tasks(self, pid: str) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE project_id=?", (pid,)).fetchone()[0]

    def task_counts_by_project(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for r in self.conn.execute(
                "SELECT project_id, status, COUNT(*) FROM tasks"
                " GROUP BY project_id, status"):
            out.setdefault(r[0], {})[r[1]] = r[2]
        return out

    def update_task(self, tid: str, **fields) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        self.execute(f"UPDATE tasks SET {cols}, updated_at=? WHERE id=?",
                     (*fields.values(), now(), tid))

    def set_task_status(self, tid: str, status: str) -> None:
        self.update_task(tid, status=status)

    def task_deps(self, tid: str) -> list[str]:
        return [r[0] for r in self.conn.execute(
            "SELECT depends_on FROM task_deps WHERE task_id=?", (tid,))]

    def all_deps(self, pid: str) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for r in self.conn.execute(
                "SELECT td.task_id, td.depends_on FROM task_deps td"
                " JOIN tasks t ON t.id = td.task_id"
                " WHERE t.project_id=?", (pid,)):
            out.setdefault(r[0], []).append(r[1])
        return out

    def unblock_task(self, pid: str, tid: str) -> dict:
        """Reset a BLOCKED or FAILED task back to READY for manual retry."""
        with self.transaction():
            task = self.get_task(tid)
            if task is None or task["project_id"] != pid:
                raise KeyError(f"task not found: {tid}")
            frm = task["status"]
            if frm == TaskState.BLOCKED.value:
                self.transition(tid, TaskState.READY, "manual unblock")
            elif frm == TaskState.FAILED.value:
                ts = now()
                self.execute(
                    "INSERT INTO task_transitions(task_id,from_state,to_state,reason,at)"
                    " VALUES(?,?,?,?,?)",
                    (tid, frm, TaskState.READY.value, "manual unblock", ts))
                self.execute(
                    "UPDATE tasks SET status=?, updated_at=? WHERE id=?",
                    (TaskState.READY.value, ts, tid))
                self.add_event(pid, tid, "task_state",
                               {"from": frm, "to": TaskState.READY.value,
                                "reason": "manual unblock"})
            else:
                raise ValueError(
                    f"cannot unblock task {tid} in state {frm} (must be BLOCKED or FAILED)")
            self.execute(
                "DELETE FROM error_signatures WHERE project_id=? AND task_id=?",
                (pid, tid))
            self.execute(
                "DELETE FROM counters WHERE project_id=? AND name=?",
                (pid, f"calls:task:{tid}"))
            self.add_event(pid, tid, "manual_unblock",
                           {"from": frm, "to": TaskState.READY.value})
            return self.get_task(tid)

    def add_dep(self, task_id: str, depends_on: str) -> None:
        self.execute("INSERT OR IGNORE INTO task_deps(task_id,depends_on) VALUES(?,?)",
                     (task_id, depends_on))

    def next_ready(self, pid: str) -> dict | None:
        """First READY task (lowest seq) whose dependencies are all COMPLETED."""
        for task in self.list_tasks(pid):
            if task["status"] != TaskState.READY.value:
                continue
            deps = self.task_deps(task["id"])
            if all(self._task_status(d) == TaskState.COMPLETED.value for d in deps):
                return task
        return None

    def _task_status(self, tid: str) -> str | None:
        t = self.get_task(tid)
        return t["status"] if t else None

    def refresh_ready(self, pid: str) -> list[str]:
        """PENDING → READY for every task whose deps are COMPLETED."""
        promoted = []
        for task in self.list_tasks(pid):
            if task["status"] != TaskState.PENDING.value:
                continue
            deps = self.task_deps(task["id"])
            if all(self._task_status(d) == TaskState.COMPLETED.value for d in deps):
                self.transition(task["id"], TaskState.READY, "dependencies satisfied")
                promoted.append(task["id"])
        return promoted

    # ----------------------------------------------------------- transitions
    def transition(self, tid: str, to_state, reason: str = "") -> dict:
        task = self.get_task(tid)
        if task is None:
            raise KeyError(f"task not found: {tid}")
        frm = task["status"]
        to = to_state.value if isinstance(to_state, TaskState) else str(to_state)
        if frm != to and not is_legal(frm, to):
            raise ValueError(f"illegal transition {frm} -> {to} for task {tid}: {reason}")
        self.execute(
            "INSERT INTO task_transitions(task_id,from_state,to_state,reason,at)"
            " VALUES(?,?,?,?,?)", (tid, frm, to, reason, now()))
        if to == TaskState.RUNNING.value and not task["started_at"]:
            self.execute("UPDATE tasks SET status=?, started_at=?, updated_at=?"
                         " WHERE id=?", (to, now(), now(), tid))
        else:
            self.execute("UPDATE tasks SET status=?, updated_at=? WHERE id=?",
                         (to, now(), tid))
        self.add_event(task["project_id"], tid, "task_state",
                      {"from": frm, "to": to, "reason": reason})
        return {"task_id": tid, "from": frm, "to": to, "reason": reason}

    def transitions(self, tid: str) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM task_transitions WHERE task_id=? ORDER BY id", (tid,))]

    # ---------------------------------------------------------------- events
    def add_event(self, pid: str, tid: str | None, kind: str,
                  payload: dict | None = None) -> int:
        cur = self.execute(
            "INSERT INTO events(project_id,task_id,kind,payload,at) VALUES(?,?,?,?,?)",
            (pid, tid, kind, json.dumps(payload or {}, default=str), now()))
        return cur.lastrowid

    def recent_events(self, pid: str, tid: str | None = None,
                      limit: int = 20) -> list[dict]:
        if tid:
            rows = self.conn.execute(
                "SELECT * FROM events WHERE project_id=? AND task_id=? ORDER BY id DESC LIMIT ?",
                (pid, tid, limit)).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM events WHERE project_id=? ORDER BY id DESC LIMIT ?",
                (pid, limit)).fetchall()
        out = []
        for r in reversed(rows):
            d = dict(r)
            d["payload"] = json.loads(d["payload"])
            out.append(d)
        return out

    # -------------------------------------------------------------- evidence
    def add_evidence(self, pid: str, tid: str, kind: str, passed: bool,
                     summary: str = "", payload: dict | None = None) -> int:
        cur = self.execute(
            "INSERT INTO evidence(project_id,task_id,kind,passed,summary,payload,at)"
            " VALUES(?,?,?,?,?,?,?)",
            (pid, tid, kind, int(passed), summary,
             json.dumps(payload or {}, default=str), now()))
        return cur.lastrowid

    def task_evidence(self, tid: str, kind: str | None = None) -> list[dict]:
        if kind:
            rows = self.conn.execute(
                "SELECT * FROM evidence WHERE task_id=? AND kind=? ORDER BY id",
                (tid, kind)).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM evidence WHERE task_id=? ORDER BY id", (tid,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d["payload"])
            out.append(d)
        return out

    def has_passing_evidence(self, tid: str, kind: str) -> bool:
        row = self.conn.execute(
            "SELECT COUNT(*) FROM evidence WHERE task_id=? AND kind=? AND passed=1",
            (tid, kind)).fetchone()
        return row[0] > 0

    def project_evidence(self, pid: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM evidence WHERE project_id=? ORDER BY id", (pid,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d["payload"])
            out.append(d)
        return out

    # ----------------------------------------------------------- checkpoints
    def add_checkpoint(self, pid: str, tid: str | None, git_commit: str | None,
                       reason: str = "") -> int:
        cur = self.execute(
            "INSERT INTO checkpoints(project_id,task_id,git_commit,reason,at)"
            " VALUES(?,?,?,?,?)", (pid, tid, git_commit, reason, now()))
        return cur.lastrowid

    def last_checkpoint(self, pid: str, tid: str | None = None) -> dict | None:
        if tid:
            row = self.conn.execute(
                "SELECT * FROM checkpoints WHERE project_id=? AND task_id=?"
                " ORDER BY id DESC LIMIT 1", (pid, tid)).fetchone()
        else:
            row = self.conn.execute(
                "SELECT * FROM checkpoints WHERE project_id=? ORDER BY id DESC LIMIT 1",
                (pid,)).fetchone()
        return dict(row) if row else None

    # -------------------------------------------------------- inference calls
    def log_inference(self, pid: str, tid: str | None, role: str | None,
                      model: str | None, prompt_tokens: int | None,
                      completion_tokens: int | None, latency_ms: int | None,
                      status: str, error: str | None = None) -> None:
        self.execute(
            "INSERT INTO inference_calls(project_id,task_id,role,model,prompt_tokens,"
            "completion_tokens,latency_ms,status,error,at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (pid, tid, role, model, prompt_tokens, completion_tokens, latency_ms,
             status, error, now()))

    def inference_usage(self, pid: str) -> dict:
        row = self.conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(prompt_tokens),0) pt,"
            " COALESCE(SUM(completion_tokens),0) ct FROM inference_calls"
            " WHERE project_id=?", (pid,)).fetchone()
        return {"calls": row["n"], "prompt_tokens": row["pt"],
                "completion_tokens": row["ct"]}

    # ------------------------------------------------------- error signatures
    def bump_error(self, pid: str, tid: str, signature: str,
                   detail: str = "") -> int:
        row = self.conn.execute(
            "SELECT * FROM error_signatures WHERE project_id=? AND task_id=? AND signature=?",
            (pid, tid, signature)).fetchone()
        if row:
            self.execute(
                "UPDATE error_signatures SET count=count+1, last_at=?, detail=?"
                " WHERE project_id=? AND task_id=? AND signature=?",
                (now(), detail, pid, tid, signature))
            return row["count"] + 1
        self.execute(
            "INSERT INTO error_signatures(project_id,task_id,signature,count,first_at,"
            "last_at,detail) VALUES(?,?,?,1,?,?,?)",
            (pid, tid, signature, now(), now(), detail))
        return 1

    def error_count(self, pid: str, tid: str, signature: str) -> int:
        row = self.conn.execute(
            "SELECT count FROM error_signatures WHERE project_id=? AND task_id=?"
            " AND signature=?", (pid, tid, signature)).fetchone()
        return row[0] if row else 0

    # ---------------------------------------------------------------- policy
    def get_policy(self, pid: str) -> dict:
        return {r["key"]: json.loads(r["value"]) for r in self.conn.execute(
            "SELECT * FROM policy WHERE project_id=?", (pid,))}

    def set_policy(self, pid: str, key: str, value_json: str) -> None:
        self.execute("INSERT OR REPLACE INTO policy(project_id,key,value)"
                     " VALUES(?,?,?)", (pid, key, value_json))

    def snapshot_policy(self, pid: str, limits: dict) -> None:
        for k, v in limits.items():
            self.set_policy(pid, k, json.dumps(v))

    # -------------------------------------------------------------- counters
    def get_counter(self, pid: str, name: str) -> int:
        row = self.conn.execute("SELECT used FROM counters WHERE project_id=? AND name=?",
                                (pid, name)).fetchone()
        return row[0] if row else 0

    def bump_counter(self, pid: str, name: str, by: int = 1) -> int:
        self.execute(
            "INSERT INTO counters(project_id,name,used) VALUES(?,?,?)"
            " ON CONFLICT(project_id,name) DO UPDATE SET used=used+excluded.used",
            (pid, name, by))
        return self.get_counter(pid, name)

    def counters_for_project(self, pid: str) -> dict[str, int]:
        return {r[0]: r[1] for r in self.conn.execute(
            "SELECT name, used FROM counters WHERE project_id=?", (pid,))}

    # ---------------------------------------------------------------- control
    def control_state(self, pid: str) -> dict:
        row = self.conn.execute("SELECT * FROM control WHERE project_id=?",
                                (pid,)).fetchone()
        if row:
            return dict(row)
        return {"project_id": pid, "desired_state": "idle", "generation": 0,
                "reason": "", "updated_at": now()}

    def set_control(self, pid: str, desired: str, generation: int,
                    reason: str = "") -> dict:
        self.execute(
            "INSERT INTO control(project_id,desired_state,generation,reason,updated_at)"
            " VALUES(?,?,?,?,?)"
            " ON CONFLICT(project_id) DO UPDATE SET desired_state=excluded.desired_state,"
            " generation=excluded.generation, reason=excluded.reason,"
            " updated_at=excluded.updated_at",
            (pid, desired, generation, reason, now()))
        return self.control_state(pid)

    # --------------------------------------------------------- conversations
    def upsert_conversation(self, pid: str, external_id: str | None,
                            kind: str, resume_payload: dict | None = None) -> str:
        cid = new_id("C")
        ts = now()
        self.execute(
            "INSERT INTO conversations(id,project_id,external_id,kind,started_at,"
            "last_seen_at,resume_payload) VALUES(?,?,?,?,?,?,?)",
            (cid, pid, external_id, kind, ts, ts,
             json.dumps(resume_payload or {}, default=str)))
        return cid

    def touch_conversation(self, cid: str, resume_payload: dict | None = None) -> None:
        if resume_payload is None:
            self.execute("UPDATE conversations SET last_seen_at=? WHERE id=?",
                         (now(), cid))
        else:
            self.execute("UPDATE conversations SET last_seen_at=?, resume_payload=?"
                         " WHERE id=?", (now(), json.dumps(resume_payload, default=str), cid))

    def latest_conversation(self, pid: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM conversations WHERE project_id=? ORDER BY last_seen_at DESC"
            " LIMIT 1", (pid,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["resume_payload"] = json.loads(d["resume_payload"])
        return d
