import os
import re
from datetime import datetime
from dotenv import load_dotenv
from api.database import engine, SessionLocal
from api.models import (
    Student,
    Submission,
    ProgressTracking,
    CorrectionResult,
    PhaseEvaluation,
    CorrectionError,
    FeedbackReport,
    ChatThread,
    ChatMessage,
)

load_dotenv()

_PG_IDENTIFIERS = [
    "Users", "Students", "Submissions", "ProgressTracking",
    "CorrectionResults", "PhaseEvaluations", "CorrectionErrors",
    "FeedbackReports", "ChatThread", "ChatMessage",
    "UserID", "Email", "HashedPassword", "Role", "IsActive", "UserIdentifier", "CreatedAt",
    "StudentID", "SessionID", "Subject_Submission", "DocumentType", "SubmissionText",
    "SubmissionDate", "Langue", "DifficultyID", "DifficultyText", "Status",
    "TotalScore", "Passed", "GradedAt", "EvaluationID", "PhaseName", "Score",
    "Justification", "ErrorID", "ErrorText", "ReportID", "ProfessorSummary",
    "PedagogicalWarning", "StudentDraftReport", "ApprovalStatus", "GeneratedAt",
    "ApprovedAt", "ProfessorObservations", "CorrectedBy", "ThreadID", "LastUpdatedAt",
    "MessageID", "SenderRole", "MessageContent", "SentAt",
]
_IDENT_PATTERN = re.compile(r'(?<!")\b(' + "|".join(_PG_IDENTIFIERS) + r')\b(?!")')
_BOOL_COLS = {"IsActive", "Passed"}


class _PgRow(tuple):
    """Tuple subclass supporting both positional indexing row[0] and attribute access row.ColumnName."""
    def __new__(cls, values, col_names):
        instance = super().__new__(cls, values)
        instance._map = {name.lower(): val for name, val in zip(col_names, values)}
        return instance

    def __getattr__(self, name):
        try:
            return self._map[name.lower()]
        except KeyError:
            raise AttributeError(name)


def _translate_tsql_to_pg(query: str, params=()):
    params_list = list(params) if params else []

    # 1. Quote mixed-case identifiers and replace ? placeholders
    pg_query = _IDENT_PATTERN.sub(r'"\1"', query).replace("?", "%s")

    # 2. Translate common T-SQL scalar functions
    pg_query = re.sub(r'\bGETUTCDATE\(\)|\bGETDATE\(\)', 'NOW()', pg_query, flags=re.IGNORECASE)
    pg_query = re.sub(r'\bISNULL\s*\(', 'COALESCE(', pg_query, flags=re.IGNORECASE)
    pg_query = re.sub(r'\bLEN\s*\(', 'LENGTH(', pg_query, flags=re.IGNORECASE)
    pg_query = re.sub(r'\bNEWID\s*\(\)', 'gen_random_uuid()::text', pg_query, flags=re.IGNORECASE)

    # 3. Translate T-SQL "SELECT [DISTINCT] TOP N ..." -> "SELECT [DISTINCT] ... LIMIT N"
    top_match = re.search(r'\bSELECT\s+(DISTINCT\s+)?TOP\s+(\d+)\b', pg_query, flags=re.IGNORECASE)
    if top_match:
        distinct_kw = top_match.group(1) or ""
        limit_val = top_match.group(2)
        pg_query = pg_query[:top_match.start()] + f"SELECT {distinct_kw}" + pg_query[top_match.end():]
        pg_query = pg_query.rstrip().rstrip(";") + f" LIMIT {limit_val}"

    # 4. Translate T-SQL "OUTPUT INSERTED.<col>" -> "RETURNING <col>"
    output_match = re.search(
        r'\bOUTPUT\s+((?:INSERTED\.[^\s,;]+(?:\s*,\s*)?)+)',
        pg_query,
        flags=re.IGNORECASE,
    )
    if output_match:
        pg_query = pg_query[:output_match.start()] + pg_query[output_match.end():]
        returning_cols = re.sub(r'\bINSERTED\.', '', output_match.group(1), flags=re.IGNORECASE).strip()
        pg_query = pg_query.rstrip().rstrip(";") + f" RETURNING {returning_cols}"

    # 5. Convert literal boolean assignments/comparisons: "Passed" = 0 / "IsActive" = 1
    pg_query = re.sub(
        r'("(?:IsActive|Passed)")\s*=\s*1\b',
        r'\1 = TRUE',
        pg_query,
        flags=re.IGNORECASE,
    )
    pg_query = re.sub(
        r'("(?:IsActive|Passed)")\s*=\s*0\b',
        r'\1 = FALSE',
        pg_query,
        flags=re.IGNORECASE,
    )

    # 6. Handle INSERT column-to-value mapping (both literals and %s params)
    ins_match = re.search(
        r'(INSERT\s+INTO\s+"[^"]+"\s*\(([^)]+)\)\s*VALUES\s*)\(([^)]+)\)',
        pg_query,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if ins_match:
        prefix = ins_match.group(1)
        cols = [c.strip().strip('"') for c in ins_match.group(2).split(",")]
        vals = [v.strip() for v in ins_match.group(3).split(",")]
        param_idx = 0
        for i, val in enumerate(vals):
            col_name = cols[i] if i < len(cols) else ""
            if val == "%s":
                if col_name in _BOOL_COLS and param_idx < len(params_list):
                    params_list[param_idx] = bool(int(params_list[param_idx])) if str(params_list[param_idx]) in ("0", "1") else bool(params_list[param_idx])
                param_idx += 1
            elif col_name in _BOOL_COLS and val in ("1", "0"):
                vals[i] = "TRUE" if val == "1" else "FALSE"

        pg_query = (
            pg_query[:ins_match.start()]
            + f"{prefix}({', '.join(vals)})"
            + pg_query[ins_match.end():]
        )
    else:
        # 7. For UPDATE/SELECT/DELETE, cast any %s bound directly to "IsActive" = %s or "Passed" = %s
        tokens = list(re.finditer(r'("(?:IsActive|Passed)")\s*=\s*%s|%s', pg_query))
        for idx, match in enumerate(tokens):
            if match.group(1) and idx < len(params_list):
                val = params_list[idx]
                params_list[idx] = bool(int(val)) if str(val) in ("0", "1") else bool(val)

    return pg_query, tuple(params_list)


class _PgCursorWrapper:
    def __init__(self, raw_cursor):
        self._cur = raw_cursor

    def execute(self, query: str, params=()):
        pg_query, pg_params = _translate_tsql_to_pg(query, params)
        self._cur.execute(pg_query, pg_params)
        return self

    def executemany(self, query: str, seq_of_params):
        for params in seq_of_params:
            self.execute(query, params)
        return self

    @property
    def rowcount(self):
        return self._cur.rowcount

    @property
    def description(self):
        if not self._cur.description:
            return None
        cased_lookup = {ident.lower(): ident for ident in _PG_IDENTIFIERS}
        return [
            (cased_lookup.get(col[0].lower(), col[0]),) + tuple(col[1:])
            for col in self._cur.description
        ]

    def _wrap(self, row):
        if row is None:
            return None
        col_names = [d[0] for d in (self.description or [])]
        return _PgRow(row, col_names)

    def fetchone(self):
        return self._wrap(self._cur.fetchone())

    def fetchmany(self, size=None):
        rows = self._cur.fetchmany(size) if size is not None else self._cur.fetchmany()
        return [self._wrap(r) for r in rows]

    def fetchall(self):
        return [self._wrap(r) for r in self._cur.fetchall()]

    def close(self):
        return self._cur.close()

    def __iter__(self):
        for row in self._cur:
            yield self._wrap(row)

    def __getattr__(self, name):
        return getattr(self._cur, name)


class _PgConnectionWrapper:
    def __init__(self):
        self._raw = engine.raw_connection()

    def cursor(self):
        return _PgCursorWrapper(self._raw.cursor())

    def commit(self):
        self._raw.commit()

    def rollback(self):
        self._raw.rollback()

    def close(self):
        self._raw.close()

    def __getattr__(self, name):
        return getattr(self._raw, name)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type:
            self._raw.rollback()
        self.close()


class _PgConnectionWrapper:
    def __init__(self):
        self._raw = engine.raw_connection()

    def cursor(self):
        return _PgCursorWrapper(self._raw.cursor())

    def commit(self):
        self._raw.commit()

    def rollback(self):
        self._raw.rollback()

    def close(self):
        self._raw.close()

    def __getattr__(self, name):
        return getattr(self._raw, name)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type:
            self._raw.rollback()
        self.close()


def get_db_connection():
    """Returns a PostgreSQL wrapped connection when DATABASE_URL is set, else local SQL Server."""
    if os.getenv("DATABASE_URL"):
        return _PgConnectionWrapper()

    import pyodbc
    conn_str = os.getenv(
        "SQL_SERVER_CONN_STR",
        "Driver={ODBC Driver 17 for SQL Server};"
        "Server=DESKTOP-CK7HVDE;"
        "Database=MAS_Pedagogic;"
        "Trusted_Connection=yes;",
    )
    return pyodbc.connect(conn_str)


# --- Synchronous ORM Helpers (Identical behavior on PostgreSQL & SQL Server) ---

def fetch_active_difficulties(student_id: int, subject: str) -> str:
    try:
        with SessionLocal() as db:
            rows = (
                db.query(ProgressTracking.DifficultyText)
                .join(Submission, ProgressTracking.SessionID == Submission.SessionID)
                .filter(
                    Submission.StudentID == student_id,
                    Submission.Subject_Submission == subject,
                    ProgressTracking.Status == "Active",
                )
                .order_by(Submission.SubmissionDate.desc())
                .limit(3)
                .all()
            )
            if not rows:
                return "No previous difficulties recorded."
            return "\n".join([f"- {r.DifficultyText}" for r in rows])
    except Exception as e:
        print(f"DB Read Error: {e}")
        return "Could not fetch historical data."


def save_new_difficulties(session_id: str, difficulties: list[str]):
    if not difficulties:
        return
    try:
        with SessionLocal() as db:
            for diff in difficulties:
                db.add(ProgressTracking(SessionID=session_id, DifficultyText=diff, Status="Active"))
            db.commit()
    except Exception as e:
        print(f"DB Write Error: {e}")


def ensure_student_exists(student_id: int):
    try:
        with SessionLocal() as db:
            if not db.query(Student).filter(Student.StudentID == student_id).first():
                db.add(Student(StudentID=student_id, UserIdentifier=f"student_{student_id}"))
                db.commit()
    except Exception as e:
        print(f"DB Ensure Student Error: {e}")


def ensure_submission_exists(
    session_id: str,
    student_id: int,
    subject: str,
    document_type: str = "Assignment",
    submission_text: str = None,
    langue: str = None,
):
    try:
        with SessionLocal() as db:
            student = db.query(Student).filter(Student.UserID == student_id).first()
            if not student:
                raise Exception(f"CRITICAL: No Student profile found for UserID {student_id}")

            sub = db.query(Submission).filter(Submission.SessionID == session_id).first()
            if not sub:
                db.add(
                    Submission(
                        SessionID=session_id,
                        StudentID=student.StudentID,
                        Subject_Submission=subject,
                        DocumentType=document_type,
                        SubmissionText=submission_text,
                        Langue=langue,
                    )
                )
            else:
                sub.SubmissionText = submission_text
                sub.Langue = langue
            db.commit()
    except Exception as e:
        print(f"DB Ensure Submission Error: {e}")


def save_correction_results(session_id: str, correction_data: dict):
    try:
        with SessionLocal() as db:
            total_score = correction_data.get("total_score", 0)
            db.add(CorrectionResult(SessionID=session_id, TotalScore=total_score, Passed=(total_score >= 10)))

            for phase in correction_data.get("academic_evaluations", []):
                db.add(
                    PhaseEvaluation(
                        SessionID=session_id,
                        PhaseName=phase.get("phase_name"),
                        Score=phase.get("score"),
                        Justification=phase.get("justification"),
                    )
                )

            for error_text in correction_data.get("critical_errors", []):
                db.add(CorrectionError(SessionID=session_id, ErrorText=error_text))

            db.commit()
    except Exception as e:
        print(f"DB Write Error (Correction Results): {e}")


def save_feedback_report(session_id: str, feedback_data: dict):
    if not feedback_data:
        return
    try:
        with SessionLocal() as db:
            report = db.query(FeedbackReport).filter(FeedbackReport.SessionID == session_id).first()
            if report:
                report.ProfessorSummary = feedback_data.get("professor_summary", "")
                report.PedagogicalWarning = feedback_data.get("pedagogical_warning", "")
                report.StudentDraftReport = feedback_data.get("student_draft_report", "")
                report.ApprovalStatus = "Pending"
            else:
                db.add(
                    FeedbackReport(
                        SessionID=session_id,
                        ProfessorSummary=feedback_data.get("professor_summary", ""),
                        PedagogicalWarning=feedback_data.get("pedagogical_warning", ""),
                        StudentDraftReport=feedback_data.get("student_draft_report", ""),
                        ApprovalStatus="Pending",
                    )
                )
            db.commit()
            print(f"DB: Saved Feedback Report for Session {session_id}")
    except Exception as e:
        print(f"DB Error (Save Feedback Report): {e}")


def log_chat_interaction(thread_id: str, session_id: str, user_id: int, user_message: str, ai_response: str):
    try:
        with SessionLocal() as db:
            student = db.query(Student).filter(Student.UserID == user_id).first()
            if not student:
                print(f"DB Write Error: No student profile found for UserID {user_id}")
                return

            now = datetime.utcnow()
            thread = db.query(ChatThread).filter(ChatThread.ThreadID == thread_id).first()
            if not thread:
                db.add(
                    ChatThread(
                        ThreadID=thread_id,
                        StudentID=student.StudentID,
                        SessionID=session_id,
                        CreatedAt=now,
                        LastUpdatedAt=now,
                    )
                )
            else:
                thread.LastUpdatedAt = now

            db.add(ChatMessage(ThreadID=thread_id, SenderRole="student", MessageContent=user_message, SentAt=now))
            db.add(ChatMessage(ThreadID=thread_id, SenderRole="tutor_ai", MessageContent=ai_response, SentAt=now))
            db.commit()
    except Exception as e:
        print(f"DB Write Error (Chat Logging): {e}")


def get_student_threads(user_id: int):
    try:
        with SessionLocal() as db:
            student = db.query(Student).filter(Student.UserID == user_id).first()
            if not student:
                return []

            threads = (
                db.query(ChatThread)
                .filter(ChatThread.StudentID == student.StudentID)
                .order_by(ChatThread.LastUpdatedAt.desc())
                .all()
            )
            return [
                {
                    "ThreadID": str(t.ThreadID),
                    "SessionID": t.SessionID,
                    "CreatedAt": t.CreatedAt,
                    "LastUpdatedAt": t.LastUpdatedAt,
                }
                for t in threads
            ]
    except Exception as e:
        print(f"DB Read Error (Threads): {e}")
        return []


def get_thread_messages(thread_id: str):
    try:
        with SessionLocal() as db:
            msgs = (
                db.query(ChatMessage)
                .filter(ChatMessage.ThreadID == thread_id)
                .order_by(ChatMessage.SentAt.asc())
                .all()
            )
            return [
                {
                    "SenderRole": m.SenderRole,
                    "MessageContent": m.MessageContent,
                    "SentAt": m.SentAt,
                }
                for m in msgs
            ]
    except Exception as e:
        print(f"DB Read Error (Messages): {e}")
        return []