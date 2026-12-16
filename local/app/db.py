"""SQLite 成绩库（复用隔壁云端版 db.py，仅改默认路径为本地数据目录）。

默认数据库路径 <项目>/data/tingxie.db（可用环境变量 TINGXIE_DB 覆盖）。
所有写操作都在同一进程锁内完成，Gradio 多线程调用安全。
"""

import json
import os
import sqlite3
import threading
import time

# 本地默认路径：<项目>/data/tingxie.db（云端版为 /mnt/workspace/data/tingxie.db）。
_PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(_PROJECT_DIR, "data", "tingxie.db")

_lock = threading.RLock()


def db_path():
    """返回当前数据库文件路径。"""
    return os.environ.get("TINGXIE_DB", DEFAULT_DB)


def _connect():
    path = db_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    """建表（已存在则不动）。"""
    with _lock:
        conn = _connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS quizzes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    class_name TEXT NOT NULL,
                    paper_type TEXT NOT NULL DEFAULT '作业本',
                    sections TEXT NOT NULL,
                    answers TEXT NOT NULL,
                    points_per_q REAL NOT NULL DEFAULT 1.0,
                    mode TEXT NOT NULL DEFAULT 'loose_review',
                    partial_credit INTEGER NOT NULL DEFAULT 0,
                    print_template TEXT,
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rosters (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    class_name TEXT NOT NULL,
                    name TEXT NOT NULL,
                    student_no TEXT NOT NULL,
                    UNIQUE(class_name, student_no)
                );
                CREATE TABLE IF NOT EXISTS results (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    quiz_id INTEGER NOT NULL REFERENCES quizzes(id),
                    name TEXT,
                    student_no TEXT,
                    image_path TEXT,
                    section_scores TEXT NOT NULL,
                    total REAL NOT NULL,
                    full REAL NOT NULL,
                    accuracy REAL NOT NULL,
                    wrong_count INTEGER NOT NULL DEFAULT 0,
                    review_count INTEGER NOT NULL DEFAULT 0,
                    raw_ocr TEXT,
                    name_confirmed INTEGER NOT NULL DEFAULT 1,
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    result_id INTEGER NOT NULL REFERENCES results(id),
                    qnum INTEGER NOT NULL,
                    section TEXT,
                    kind TEXT,
                    standard TEXT,
                    written TEXT,
                    score REAL NOT NULL DEFAULT 0,
                    full REAL NOT NULL DEFAULT 1,
                    confidence TEXT,
                    needs_review INTEGER NOT NULL DEFAULT 0,
                    review_status TEXT NOT NULL DEFAULT 'none',
                    crop_path TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_results_quiz ON results(quiz_id);
                CREATE INDEX IF NOT EXISTS idx_items_result ON items(result_id);
                CREATE INDEX IF NOT EXISTS idx_items_review ON items(review_status);
                """
            )
            conn.commit()
        finally:
            conn.close()


# ---------------- 小测 ----------------

def create_quiz(title, class_name, paper_type, sections, answers,
                points_per_q=1.0, mode="loose_review", partial_credit=False,
                print_template=None):
    """新建一次小测，返回 quiz_id。sections/answers 传 Python 对象，内部转 JSON。"""
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute(
                "INSERT INTO quizzes (title, class_name, paper_type, sections, answers,"
                " points_per_q, mode, partial_credit, print_template, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (title, class_name, paper_type, json.dumps(sections, ensure_ascii=False),
                 json.dumps(answers, ensure_ascii=False), points_per_q, mode,
                 1 if partial_credit else 0,
                 json.dumps(print_template, ensure_ascii=False) if print_template else None,
                 int(time.time())),
            )
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()


def _quiz_from_row(row):
    quiz = dict(row)
    quiz["sections"] = json.loads(quiz["sections"])
    quiz["answers"] = json.loads(quiz["answers"])
    quiz["partial_credit"] = bool(quiz["partial_credit"])
    quiz["print_template"] = json.loads(quiz["print_template"]) if quiz["print_template"] else None
    return quiz


def get_quiz(quiz_id):
    """取一次小测的完整定义（含答案清单），不存在返回 None。"""
    with _lock:
        conn = _connect()
        try:
            row = conn.execute("SELECT * FROM quizzes WHERE id = ?", (quiz_id,)).fetchone()
            return _quiz_from_row(row) if row else None
        finally:
            conn.close()


def list_quizzes(class_name=None, limit=50):
    """列出小测（新的在前），每条只含概要字段。"""
    with _lock:
        conn = _connect()
        try:
            if class_name:
                rows = conn.execute(
                    "SELECT id, title, class_name, paper_type, created_at FROM quizzes"
                    " WHERE class_name = ? ORDER BY id DESC LIMIT ?",
                    (class_name, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, title, class_name, paper_type, created_at FROM quizzes"
                    " ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def get_latest_quiz(class_name=None):
    """取最近一次小测的完整定义，没有返回 None。"""
    with _lock:
        conn = _connect()
        try:
            if class_name:
                row = conn.execute(
                    "SELECT * FROM quizzes WHERE class_name = ? ORDER BY id DESC LIMIT 1",
                    (class_name,),
                ).fetchone()
            else:
                row = conn.execute("SELECT * FROM quizzes ORDER BY id DESC LIMIT 1").fetchone()
            return _quiz_from_row(row) if row else None
        finally:
            conn.close()


# ---------------- 花名册 ----------------

def save_roster(class_name, rows):
    """保存一个班的花名册。rows 为 [{"name": 姓名, "student_no": 学号}]，同班同学号覆盖。

    返回实际写入的条数。
    """
    with _lock:
        conn = _connect()
        try:
            count = 0
            for r in rows:
                name = (r.get("name") or "").strip()
                no = str(r.get("student_no") or "").strip()
                if not name or not no:
                    continue
                conn.execute(
                    "INSERT INTO rosters (class_name, name, student_no) VALUES (?, ?, ?)"
                    " ON CONFLICT(class_name, student_no) DO UPDATE SET name = excluded.name",
                    (class_name, name, no),
                )
                count += 1
            conn.commit()
            return count
        finally:
            conn.close()


def get_roster(class_name):
    """取一个班的花名册，按学号排序。返回 [{"name": 姓名, "student_no": 学号}]。"""
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT name, student_no FROM rosters WHERE class_name = ?"
                " ORDER BY CAST(student_no AS INTEGER), student_no",
                (class_name,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def list_classes():
    """列出所有有花名册或有小测的班级名。"""
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT class_name FROM rosters UNION SELECT class_name FROM quizzes"
                " ORDER BY class_name"
            ).fetchall()
            return [r["class_name"] for r in rows]
        finally:
            conn.close()


# ---------------- 成绩 ----------------

def save_result(quiz_id, name, student_no, image_path, grading, raw_ocr,
                name_confirmed=True, crops=None):
    """保存一张试卷的批改结果。grading 为 grader.grade_paper 的返回值；
    crops 为 {题号: 裁剪图路径}。返回 result_id。
    """
    crops = crops or {}
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute(
                "INSERT INTO results (quiz_id, name, student_no, image_path, section_scores,"
                " total, full, accuracy, wrong_count, review_count, raw_ocr, name_confirmed, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (quiz_id, name, student_no, image_path,
                 json.dumps(grading["section_scores"], ensure_ascii=False),
                 grading["total"], grading["full"], grading["accuracy"],
                 grading["wrong_count"], grading["review_count"],
                 json.dumps(raw_ocr, ensure_ascii=False) if raw_ocr else None,
                 1 if name_confirmed else 0, int(time.time())),
            )
            result_id = cur.lastrowid
            for it in grading["items"]:
                conn.execute(
                    "INSERT INTO items (result_id, qnum, section, kind, standard, written,"
                    " score, full, confidence, needs_review, review_status, crop_path)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (result_id, it["qnum"], it.get("section"), it.get("kind"),
                     it.get("standard"), it.get("written"), it["score"], it["full"],
                     it.get("confidence"),
                     1 if it.get("needs_review") else 0,
                     "pending" if it.get("needs_review") else "none",
                     crops.get(it["qnum"])),
                )
            conn.commit()
            return result_id
        finally:
            conn.close()


def get_results_for_quiz(quiz_id):
    """取一次小测的全部成绩，每条含逐题明细 items。按总分降序、同分学号升序。"""
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT * FROM results WHERE quiz_id = ?"
                " ORDER BY total DESC, CAST(student_no AS INTEGER), student_no",
                (quiz_id,),
            ).fetchall()
            results = []
            for r in rows:
                res = dict(r)
                res["section_scores"] = json.loads(res["section_scores"])
                res["name_confirmed"] = bool(res["name_confirmed"])
                item_rows = conn.execute(
                    "SELECT * FROM items WHERE result_id = ? ORDER BY qnum",
                    (res["id"],),
                ).fetchall()
                res["items"] = [dict(i) for i in item_rows]
                results.append(res)
            return results
        finally:
            conn.close()


def get_result(result_id):
    """取单张试卷成绩（含逐题明细），不存在返回 None。"""
    with _lock:
        conn = _connect()
        try:
            row = conn.execute("SELECT * FROM results WHERE id = ?", (result_id,)).fetchone()
            if not row:
                return None
            res = dict(row)
            res["section_scores"] = json.loads(res["section_scores"])
            res["name_confirmed"] = bool(res["name_confirmed"])
            item_rows = conn.execute(
                "SELECT * FROM items WHERE result_id = ? ORDER BY qnum",
                (result_id,),
            ).fetchall()
            res["items"] = [dict(i) for i in item_rows]
            return res
        finally:
            conn.close()


def _recompute_result(conn, result_id):
    """按逐题得分重算一张试卷的分区得分、总分、正确率、错题数、待复核数。"""
    item_rows = conn.execute(
        "SELECT section, score, full, needs_review, review_status FROM items"
        " WHERE result_id = ?",
        (result_id,),
    ).fetchall()
    section_scores = {}
    total = 0.0
    full = 0.0
    wrong_count = 0
    review_count = 0
    for it in item_rows:
        sec = it["section"] or ""
        section_scores[sec] = section_scores.get(sec, 0.0) + float(it["score"])
        total += float(it["score"])
        full += float(it["full"])
        if float(it["score"]) < float(it["full"]):
            wrong_count += 1
        if it["review_status"] == "pending":
            review_count += 1
    accuracy = (total / full) if full > 0 else 0.0
    conn.execute(
        "UPDATE results SET section_scores = ?, total = ?, full = ?, accuracy = ?,"
        " wrong_count = ?, review_count = ? WHERE id = ?",
        (json.dumps(section_scores, ensure_ascii=False), total, full, accuracy,
         wrong_count, review_count, result_id),
    )


def get_review_queue(quiz_id):
    """取一次小测的待复核队列（按学生、题号排序）。

    每条含：item_id、result_id、学生姓名、学号、题号、题型、标准答案、学生答案、
    建议（对/错）、裁剪图路径。
    """
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT i.id AS item_id, i.result_id, r.name, r.student_no, i.qnum,"
                " i.section, i.kind, i.standard, i.written, i.score, i.full,"
                " i.confidence, i.crop_path"
                " FROM items i JOIN results r ON r.id = i.result_id"
                " WHERE r.quiz_id = ? AND i.review_status = 'pending'"
                " ORDER BY r.name, i.qnum",
                (quiz_id,),
            ).fetchall()
            queue = []
            for r in rows:
                d = dict(r)
                # 建议：复核项在宽松复核模式下都是“差一点就对”，默认建议判对
                d["suggestion"] = "对"
                queue.append(d)
            return queue
        finally:
            conn.close()


def apply_review(item_id, correct):
    """复核裁定：correct 为 True 判对（得满分），False 判错（得 0 分）。
    裁定后自动重算该试卷总分。返回该 result_id，item 不存在返回 None。
    """
    with _lock:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT result_id, full FROM items WHERE id = ?", (item_id,)
            ).fetchone()
            if not row:
                return None
            score = float(row["full"]) if correct else 0.0
            conn.execute(
                "UPDATE items SET score = ?, needs_review = 0, review_status = 'done'"
                " WHERE id = ?",
                (score, item_id),
            )
            _recompute_result(conn, row["result_id"])
            conn.commit()
            return row["result_id"]
        finally:
            conn.close()


def apply_review_batch(quiz_id, qnum, correct):
    """批量复核：把一次小测里某题号的全部待复核项按同一结论裁定。
    返回裁定的条数。
    """
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT i.id, i.result_id, i.full FROM items i"
                " JOIN results r ON r.id = i.result_id"
                " WHERE r.quiz_id = ? AND i.qnum = ? AND i.review_status = 'pending'",
                (quiz_id, qnum),
            ).fetchall()
            affected = set()
            for r in rows:
                score = float(r["full"]) if correct else 0.0
                conn.execute(
                    "UPDATE items SET score = ?, needs_review = 0, review_status = 'done'"
                    " WHERE id = ?",
                    (score, r["id"]),
                )
                affected.add(r["result_id"])
            for rid in affected:
                _recompute_result(conn, rid)
            conn.commit()
            return len(rows)
        finally:
            conn.close()


def assign_name(result_id, name, student_no):
    """人工认人：把一张未识别出姓名的试卷指派给某个学生。"""
    with _lock:
        conn = _connect()
        try:
            conn.execute(
                "UPDATE results SET name = ?, student_no = ?, name_confirmed = 1 WHERE id = ?",
                (name, student_no, result_id),
            )
            conn.commit()
        finally:
            conn.close()


def get_unassigned_results(quiz_id):
    """取一次小测里姓名未确认的试卷（认不出人，需要老师点选）。"""
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT id, name, student_no, image_path, total, full FROM results"
                " WHERE quiz_id = ? AND name_confirmed = 0 ORDER BY id",
                (quiz_id,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


# ---------------- 历史 ----------------

def get_student_history(class_name, name, limit=30):
    """查一个学生历次小测成绩（按时间升序，画成绩曲线用）。

    每条含：quiz_id、测验标题、时间戳、总分、满分、正确率、错题数。
    """
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT r.quiz_id, q.title, q.created_at, r.total, r.full, r.accuracy,"
                " r.wrong_count FROM results r JOIN quizzes q ON q.id = r.quiz_id"
                " WHERE q.class_name = ? AND r.name = ? AND r.name_confirmed = 1"
                " ORDER BY q.created_at ASC LIMIT ?",
                (class_name, name, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def get_student_wrong_words(class_name, name, limit=10):
    """查一个学生的个人高频错词榜（按错的次数降序）。"""
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT i.standard, COUNT(*) AS n FROM items i"
                " JOIN results r ON r.id = i.result_id"
                " JOIN quizzes q ON q.id = r.quiz_id"
                " WHERE q.class_name = ? AND r.name = ? AND i.score < i.full"
                " GROUP BY i.standard ORDER BY n DESC, i.standard LIMIT ?",
                (class_name, name, limit),
            ).fetchall()
            return [(r["standard"], r["n"]) for r in rows]
        finally:
            conn.close()


def get_class_history(class_name, limit=30):
    """查一个班历次小测的整体情况（按时间升序，画班级走势用）。

    每条含：quiz_id、标题、时间戳、人数、平均分、平均正确率、及格率。
    """
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT q.id AS quiz_id, q.title, q.created_at, COUNT(*) AS n,"
                " AVG(r.total) AS avg_total, AVG(r.accuracy) AS avg_acc,"
                " AVG(CASE WHEN r.accuracy >= 0.6 THEN 1.0 ELSE 0.0 END) AS pass_rate"
                " FROM quizzes q JOIN results r ON r.quiz_id = q.id"
                " WHERE q.class_name = ? GROUP BY q.id ORDER BY q.created_at ASC LIMIT ?",
                (class_name, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def get_all_history_rows(class_name=None):
    """导出全部历史备份用：每条为一次学生成绩记录。"""
    with _lock:
        conn = _connect()
        try:
            if class_name:
                rows = conn.execute(
                    "SELECT q.title, q.class_name, q.created_at, r.name, r.student_no,"
                    " r.total, r.full, r.accuracy, r.wrong_count FROM results r"
                    " JOIN quizzes q ON q.id = r.quiz_id WHERE q.class_name = ?"
                    " ORDER BY q.created_at, r.name",
                    (class_name,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT q.title, q.class_name, q.created_at, r.name, r.student_no,"
                    " r.total, r.full, r.accuracy, r.wrong_count FROM results r"
                    " JOIN quizzes q ON q.id = r.quiz_id"
                    " ORDER BY q.created_at, r.name"
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
