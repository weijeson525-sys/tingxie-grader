# -*- coding: utf-8 -*-
"""Astra 审查成立项回归（合成数据）：相对路径 DB / 缩写歧义 /
Excel 公式注入 / 题型范围重叠 / 姓名并列匹配 / OCR 子进程失败 /
probe 唯一临时文件 / run.sh trap。

运行：python3 -m unittest tests.test_astra_review_fixes
（在仓库根目录；不依赖 gradio/pypinyin，缺 openpyxl 时跳过导出项）
"""
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "local"))


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cloud_grader = load("cloud_grader", "cloud/grader.py")
from app import grading as local_grading  # noqa: E402
from app.grader import grade_phrase as local_grade_phrase  # noqa: E402


class TestDbRelativePath(unittest.TestCase):
    def test_relative_filename_db(self):
        for rel in ("cloud/db.py", "local/app/db.py", "studio/db.py"):
            mod = load("db_" + rel.replace("/", "_"), rel)
            with tempfile.TemporaryDirectory() as td:
                cwd = os.getcwd()
                os.chdir(td)
                try:
                    with mock.patch.dict(os.environ,
                                         {"TINGXIE_DB": "tingxie.db"}):
                        mod.init_db()
                    self.assertTrue((Path(td) / "tingxie.db").is_file(),
                                    rel)
                finally:
                    os.chdir(cwd)


class TestAmbiguousContractions(unittest.TestCase):
    def test_cloud_has_and_had_readings(self):
        g = cloud_grader.grade_phrase
        self.assertEqual(g("he's gone", "he has gone",
                           mode="strict")["verdict"], "correct")
        self.assertEqual(g("he's happy", "he is happy",
                           mode="strict")["verdict"], "correct")
        self.assertEqual(g("i'd done it", "i had done it",
                           mode="strict")["verdict"], "correct")
        self.assertEqual(g("i'd like it", "i would like it",
                           mode="strict")["verdict"], "correct")

    def test_cloud_wrong_reading_still_wrong(self):
        # 标准 he is、学生 he has：不能因多义展开混为一谈
        r = cloud_grader.grade_phrase("he has gone", "he is gone",
                                      mode="strict")
        self.assertEqual(r["verdict"], "wrong")

    def test_local_has_and_had_readings(self):
        self.assertEqual(local_grade_phrase(
            "he's gone", "he has gone", mode="strict")["verdict"],
            "correct")
        self.assertEqual(local_grade_phrase(
            "i'd done it", "i had done it", mode="strict")["verdict"],
            "correct")
        self.assertEqual(local_grading.grade_item(
            "he is gone", "he has gone")["verdict"], "wrong")


class TestExportFormulaInjection(unittest.TestCase):
    def test_formula_cells_escaped(self):
        try:
            import openpyxl
        except ImportError:
            self.skipTest("openpyxl not installed")
        for rel in ("cloud/export_excel.py", "local/app/export_excel.py",
                    "studio/export_excel.py"):
            mod = load("exp_" + rel.replace("/", "_"), rel)
            quiz = {"title": "=cmd", "class_name": "一班",
                    "sections": [{"name": "单词"}],
                    "answers": [{"num": 1, "text": "apple"}],
                    "points_per_q": 1.0}
            results = [{
                "name": "=1+1", "student_no": "@SUM(A1:A9)",
                "section_scores": {"单词": 0}, "total": 0, "full": 1,
                "accuracy": 0.0,
                "items": [{"qnum": 1, "standard": "apple",
                           "written": "=HYPERLINK(1)", "score": 0,
                           "full": 1}],
            }]
            with tempfile.TemporaryDirectory() as td:
                path = mod.export_quiz_excel(quiz, results, td)
                wb = openpyxl.load_workbook(path)
                for ws in wb.worksheets:
                    for row in ws.iter_rows():
                        for cell in row:
                            self.assertNotEqual(
                                cell.data_type, "f",
                                "%s %s=%r" % (rel, cell.coordinate,
                                              cell.value))


class TestAssignOverlap(unittest.TestCase):
    def _assign(self, rel):
        src = (ROOT / rel).read_text(encoding="utf-8")
        m = re.search(r"def assign_sections.*?return assigned, sections, "
                      r"errors\n", src, re.S)
        ns = {}
        exec(m.group(0), ns)
        return ns["assign_sections"]

    def test_overlap_rejected_all_copies(self):
        for rel in ("cloud/app.py", "local/app/app.py", "studio/app.py"):
            fn = self._assign(rel)
            _a, _s, errors = fn([{"num": 5}], (1, 10), (5, 15))
            self.assertTrue(any("重叠" in e for e in errors),
                            (rel, errors))
            _a, _s, errors = fn([{"num": 5}], (1, 4), (5, 15))
            self.assertEqual(errors, [], rel)


class TestRosterTie(unittest.TestCase):
    def test_initials_tie_needs_review(self):
        # 无 pypinyin 环境：直接给两名同分候选走打分路径——
        # 用后缀规则造同分：识别名是两名学生的共同后缀
        from app.roster import match_student
        roster = [{"name": "张小明", "student_no": "1"},
                  {"name": "李小明", "student_no": "2"}]
        r = match_student("小明", "", roster)
        self.assertTrue(r["needs_review"], r)
        self.assertEqual(len(r["candidates"]), 2, r)

    def test_unique_match_still_auto(self):
        from app.roster import match_student
        roster = [{"name": "张小明", "student_no": "1"},
                  {"name": "王大锤", "student_no": "2"}]
        r = match_student("小明", "", roster)
        self.assertFalse(r["needs_review"], r)
        self.assertEqual(r["student_no"], "1")


class TestOcrReturncode(unittest.TestCase):
    def test_nonzero_exit_raises(self):
        from app.ocr_adapters import PaddleOCRVLAdapter
        adapter = PaddleOCRVLAdapter("llama-cli", "m", "mm")
        fake = subprocess.CompletedProcess(
            args=[], returncode=3, stdout="partial", stderr="load fail")
        with mock.patch("app.ocr_adapters.subprocess.run",
                        return_value=fake):
            with self.assertRaises(RuntimeError) as ctx:
                adapter.transcribe("x.png")
        self.assertIn("load fail", str(ctx.exception))


class TestProbeAndRunSh(unittest.TestCase):
    def test_probe_uses_unique_tempfile(self):
        src = (ROOT / "studio/probe.py").read_text(encoding="utf-8")
        self.assertIn("tempfile.mkstemp", src)
        self.assertNotIn('".write_probe_tmp"', src)

    def test_run_sh_no_exec_so_trap_runs(self):
        src = (ROOT / "cloud/run.sh").read_text(encoding="utf-8")
        self.assertNotIn('exec "$VENV/bin/python"', src)
        self.assertIn("trap cleanup EXIT INT TERM", src)


if __name__ == "__main__":
    unittest.main()
