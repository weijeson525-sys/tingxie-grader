"""Mock tests for the paddle_fallback_recognize fix.

No real PaddleOCR (not installed locally): a fake paddleocr module is
injected into sys.modules and returns programmed OCR pages reproducing
the merged-line failures measured on the DSW box (2026-11-16, scores
1.0/1.0/0.0 vs VLM 11.0/7.0/9.0).

Run: python3 test_fallback_fix.py
"""

import os
import sys
import tempfile
import types

# --- fake paddleocr -------------------------------------------------------

FAKE_RESULTS = []   # pages returned by predict(); each page is a dict
FAKE_CALLS = []     # paths predict() was called with
FAKE_SIZES = []     # (w, h) of the image predict() actually saw


class FakePaddleOCR:
    def __init__(self, *args, **kwargs):
        pass

    def predict(self, path):
        FAKE_CALLS.append(path)
        from PIL import Image
        try:
            with Image.open(path) as im:
                FAKE_SIZES.append(im.size)
        except Exception:
            FAKE_SIZES.append(None)
        return list(FAKE_RESULTS)


_fake_mod = types.ModuleType("paddleocr")
_fake_mod.PaddleOCR = FakePaddleOCR
sys.modules["paddleocr"] = _fake_mod

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import grader  # noqa: E402
import ocr as ocr_mod  # noqa: E402


def C(n):
    """Circled digit: C(1) -> circled 1 ... C(15) -> circled 15."""
    return chr(0x2460 + n - 1)


HAO = ""    # seat-number suffix (U+53F7)
ELL = "…"    # ellipsis (U+2026)

# HAO re-set here in pure-ASCII form: the literal on the HAO = line
# above was mangled to U+0085 by the file-writing path (verified
# 2026-11-16 by repr). This assignment overrides it before first use.
HAO = "\u53f7"
STANDARDS = [
    {"num": 1, "text": "Be good at"},
    {"num": 2, "text": "Be made of"},
    {"num": 3, "text": "Protect... from..."},
    {"num": 4, "text": "get wet"},
    {"num": 5, "text": "Spend" + ELL + " doing sth"},
    {"num": 6, "text": "Look up"},
    {"num": 7, "text": "Lock the door"},
    {"num": 8, "text": "Support sb in doing sth"},
    {"num": 9, "text": "Meet the needs"},
    {"num": 10, "text": "Encourage sb to do sth"},
    {"num": 11, "text": "Solve a problem"},
    {"num": 12, "text": "Cause sb to do sth"},
    {"num": 13, "text": "Show great interest in"},
    {"num": 14, "text": "Too... to..."},
    {"num": 15, "text": "Be different from"},
]
for _s in STANDARDS:
    _s["variants"] = [_s["text"]]
    _s["section"] = "单词"
    _s["kind"] = "单词"


def make_page(lines):
    """Build one fake OCR page (dict form) from lines in reading order."""
    polys = []
    for i, _ in enumerate(lines):
        y = 100 * (i + 1)
        polys.append([[0, y], [100, y], [100, y + 20], [0, y + 20]])
    return {"rec_texts": list(lines), "dt_polys": polys}


def run_fallback(lines, image_path):
    global FAKE_RESULTS
    FAKE_RESULTS = [make_page(lines)]
    FAKE_CALLS.clear()
    FAKE_SIZES.clear()
    return ocr_mod.paddle_fallback_recognize(image_path, STANDARDS)


def grade(result):
    answers = [{"num": q, "text": a["text"], "confidence": a["confidence"]}
               for q, a in sorted(result["answers"].items())]
    return grader.grade_paper(answers, STANDARDS, mode="loose_review",
                              partial_credit=False, points_per_q=1.0)


PASS = 0
FAIL = 0
SKIP = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS %s" % name)
    else:
        FAIL += 1
        print("FAIL %s  %s" % (name, detail))


def check_answers(name, result, expected):
    """expected: {qnum: text} — assert each lands on its question."""
    got = {q: a["text"] for q, a in result["answers"].items()}
    for qnum, text in sorted(expected.items()):
        check("%s Q%02d == %r" % (name, qnum, text),
              got.get(qnum) == text,
              "got %r" % got.get(qnum))


def test_split():
    split = ocr_mod._split_marked_segments
    check("split circled pair",
          split(C(1) + " be good at " + C(2) + " be made of") ==
          [(1, "be good at"), (2, "be made of")])
    check("split unmarked prefix + circled",
          split("spendlindoinst " + C(6) +
                "lookup lockthedoor support sb.todosth") ==
          [(None, "spendlindoinst"),
           (6, "lookup lockthedoor support sb.todosth")])
    check("split single circled, glued rest",
          split(C(9) + " meet the need  encuragen sb. to do sth  "
                "solve the problem.") ==
          [(9, "meet the need  encuragen sb. to do sth  "
                "solve the problem.")])
    check("split one circled",
          split(C(1) + " meet the need") == [(1, "meet the need")])
    check("split two circled, ellipsis inside",
          split(C(2) + " cause sb. to dosth. " + C(3) + " show" + ELL +
                " interested in") ==
          [(2, "cause sb. to dosth."),
           (3, "show" + ELL + " interested in")])
    check("split plain numbers mid-line",
          split("cause sb. to do sth 13 show great interest. 14 to" +
                ELL + "too.") ==
          [(None, "cause sb. to do sth"),
           (13, "show great interest."),
           (14, "to" + ELL + "too.")])
    check("split no markers (name line)",
          split("李华 3" + HAO) == [(None, "李华 3" + HAO)])
    check("split plain leading number",
          split("14 too " + ELL + " to.") == [(14, "too " + ELL + " to.")])
    check("split empty", split("") == [(None, "")])


def test_parse_name():
    parse = ocr_mod._parse_name_line
    check("name 李华 3号", parse("李华 3" + HAO) == ("李华", "3"))
    check("name 3号 only", parse("3" + HAO) == ("", "3"))
    check("name 李华 3", parse("李华 3") == ("李华", "3"))
    check("name 李华", parse("李华") == ("李华", ""))
    check("name empty", parse("") == ("", ""))


def test_paper1(img):
    # Reconstruction of DSW paper 1 (VLM 11.0, old fallback 1.0).
    lines = [
        "3" + HAO,
        C(1) + " be good at",
        C(2) + "made of",
        C(3) + " protect" + ELL + "from",
        C(4) + " get wet.",
        "spendlindoinst " + C(6) +
        "lookup lockthedoor support sb.todosth",
        "encourage sb to do sth " + C(1) + " cause solve the problem",
        C(9) + " meet the needs",
        "cause sb. to do sth " + C(3) + " show great interest in",
        "be different from",
        "14 too...to.",
    ]
    r = run_fallback(lines, img)
    check("paper1 name empty", r["name"] == "", "got %r" % r["name"])
    check("paper1 no 3", r["student_no"] == "3",
          "got %r" % r["student_no"])
    check_answers("paper1", r, {
        1: "be good at",
        2: "made of",
        3: "protect from",
        4: "get wet",
        5: "spendlindoinst",
        6: "lookup lockthedoor support sb.todosth",
        7: "",
        8: "",
        9: "meet the needs",
        10: "encourage sb to do sth",
        11: "cause solve the problem",
        12: "cause sb. to do sth",
        13: "show great interest in",
        14: "too to",
        15: "be different from",
    })
    g = grade(r)
    check("paper1 total 9.0 (VLM 11.0, old fallback 1.0)",
          g["total"] == 9.0, "got %s" % g["total"])
    check("paper1 review < 14", g["review_count"] < 14,
          "got %s" % g["review_count"])


def test_paper2(img):
    # Reconstruction of DSW paper 2 (VLM 7.0, old fallback 1.0).
    lines = [
        "2" + HAO,
        C(3) + " protect" + ELL + "from " + C(4) + " get wet.",
        "be made of",
        C(6) + " look for . " + C(1) + " lock the door. " + C(8) +
        " supor sb. doing sth",
        C(5) + " spend to do sth",
        C(9) + " meet the need  encuragen sb. to do sth  "
        "solve the problem.",
        "cause sb. to do sth 13 show great interest. 14 to" + ELL + "too.",
        "be different from",
    ]
    r = run_fallback(lines, img)
    check("paper2 name empty", r["name"] == "", "got %r" % r["name"])
    check("paper2 no 2", r["student_no"] == "2",
          "got %r" % r["student_no"])
    check_answers("paper2", r, {
        1: "",
        2: "be made of",
        3: "protect from",
        4: "get wet",
        5: "spend to do sth",
        6: "look for",
        7: "lock the door",
        8: "supor sb. doing sth",
        9: "meet the need encuragen sb. to do sth solve the problem",
        10: "",
        11: "",
        12: "cause sb. to do sth",
        13: "show great interest",
        14: "to too",
        15: "be different from",
    })
    g = grade(r)
    check("paper2 total 6.0 (VLM 7.0, old fallback 1.0)",
          g["total"] == 6.0, "got %s" % g["total"])


def test_paper3(img):
    # Reconstruction of DSW paper 3 (VLM 9.0, old fallback 0.0).
    lines = [
        "1" + HAO,
        C(1) + " be good at " + C(2) + " be made of",
        C(3) + " protect" + ELL + "from" + ELL + " " + C(4) + " get wet.",
        C(5) + " spend (in) doing sth " + C(6) + " look up",
        C(1) + " lock the door " + C(8) + " support sb. to do sth",
        "encourage sb. to do sth.  solve the problem",
        C(1) + " meet the need",
        C(2) + " cause sb. to dosth. " + C(3) + " show" + ELL +
        " interested in",
        "14 too " + ELL + " to.",
        "15 be difference from",
    ]
    r = run_fallback(lines, img)
    check("paper3 name empty", r["name"] == "", "got %r" % r["name"])
    check("paper3 no 1", r["student_no"] == "1",
          "got %r" % r["student_no"])
    check_answers("paper3", r, {
        1: "be good at",
        2: "be made of",
        3: "protect from",
        4: "get wet",
        5: "spend (in) doing sth",
        6: "look up",
        7: "lock the door",
        8: "support sb. to do sth",
        9: "encourage sb. to do sth. solve the problem",
        10: "meet the need",
        11: "",
        12: "cause sb. to dosth",
        13: "show interested in",
        14: "too to",
        15: "be difference from",
    })
    g = grade(r)
    check("paper3 total 7.0 (VLM 9.0, old fallback 0.0)",
          g["total"] == 7.0, "got %s" % g["total"])


def test_name_lines(img):
    r = run_fallback(["李华 3" + HAO, C(1) + " be good at"], img)
    check("e2e name 李华", r["name"] == "李华", "got %r" % r["name"])
    check("e2e no 3", r["student_no"] == "3",
          "got %r" % r["student_no"])
    check("e2e Q01", r["answers"][1]["text"] == "be good at",
          "got %r" % r["answers"][1]["text"])
    # name line merged with the first answer
    r = run_fallback(["李华 3" + HAO + " " + C(1) + " be good at"], img)
    check("merged name 李华", r["name"] == "李华",
          "got %r" % r["name"])
    check("merged no 3", r["student_no"] == "3",
          "got %r" % r["student_no"])
    check("merged Q01", r["answers"][1]["text"] == "be good at",
          "got %r" % r["answers"][1]["text"])


def test_confidence(img):
    r = run_fallback(["3" + HAO, C(1) + " be good at",
                      C(2) + "made of"], img)
    check("conf exact -> 高",
          r["answers"][1]["confidence"] == "高",
          "got %r" % r["answers"][1]["confidence"])
    check("conf dist 3 -> 低",
          r["answers"][2]["confidence"] == "低",
          "got %r" % r["answers"][2]["confidence"])


def test_empty(img):
    global FAKE_RESULTS
    FAKE_RESULTS = []
    r = ocr_mod.paddle_fallback_recognize(img, STANDARDS)
    check("empty pages -> empty name", r["name"] == "")
    check("empty pages -> all answers empty",
          all(a["text"] == "" for a in r["answers"].values()))
    FAKE_RESULTS = [{"rec_texts": [], "dt_polys": []}]
    r = ocr_mod.paddle_fallback_recognize(img, STANDARDS)
    check("empty page -> all answers empty",
          all(a["text"] == "" for a in r["answers"].values()))


def test_downscale():
    """Small-image path needs no writes (verifiable in any wave).
    Big-image path needs Python writes (PIL save + mkstemp); if the
    sandbox EPERM wave blocks them, SKIP instead of failing — the
    function's own except clause degrades to the original path, which
    is detectable (predict sees the original path) and is correct
    defensive behaviour, not a code bug."""
    global SKIP
    from PIL import Image
    small = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "..", "tingxie-studio", "test-paper.png")
    small = os.path.normpath(small)
    run_fallback(["3" + HAO, C(1) + " be good at"], small)
    check("small image: predict sees original path",
          FAKE_CALLS and FAKE_CALLS[0] == small,
          "got %r" % (FAKE_CALLS[:1],))
    check("small image: size unchanged (1200x1700)",
          FAKE_SIZES and FAKE_SIZES[0] == (1200, 1700),
          "got %r" % (FAKE_SIZES[:1],))

    tmpdir = "/home/hatch/workspace/.tmp_test"
    os.makedirs(tmpdir, exist_ok=True)
    big = os.path.join(tmpdir, "big.jpg")
    try:
        with Image.new("RGB", (1000, 3000), "white") as im:
            im.save(big, "JPEG")
        if os.stat(big).st_size == 0:
            raise OSError("zero-byte save (EPERM wave)")
    except OSError as e:
        SKIP += 1
        print("SKIP big image: cannot create test image (%s)" % e)
        return
    run_fallback(["3" + HAO, C(1) + " be good at"], big)
    if FAKE_CALLS and FAKE_CALLS[0] == big:
        # _downscale_for_ocr degraded: mkstemp/save blocked by the wave.
        SKIP += 1
        print("SKIP big image: downscale degraded (EPERM wave blocked "
              "mkstemp/save inside the function)")
        os.remove(big)
        return
    check("big image: predict sees downscaled copy",
          FAKE_CALLS and FAKE_CALLS[0] != big,
          "got %r" % (FAKE_CALLS[:1],))
    check("big image: long side is 2000",
          FAKE_SIZES and max(FAKE_SIZES[0]) == 2000,
          "got %r" % (FAKE_SIZES[:1],))
    check("big image: temp copy removed after call",
          FAKE_CALLS and not os.path.exists(FAKE_CALLS[0]),
          "still exists: %r" % (FAKE_CALLS[:1],))
    os.remove(big)


def test_downscale_inmemory():
    """Verify _downscale_for_ocr without any disk write (the sandbox
    EPERM wave blocks all exec writes right now): patch Image.open to
    return an in-memory 1000x3000 image, mkstemp to a pipe fd + fake
    path, and Image.save to capture instead of writing. This exercises
    the real resize math and control flow of _downscale_for_ocr."""
    import tempfile as _tempfile
    from PIL import Image
    real_open = Image.open
    real_mkstemp = _tempfile.mkstemp
    real_save = Image.Image.save
    saved = {}
    pipe_r = []
    dummy = "/nonexistent/big.jpg"
    fake_tmp = "/fake/tingxie_ocr_xxx.jpg"

    def fake_open(path):
        if path == dummy:
            return Image.new("RGB", (1000, 3000), "white")
        raise FileNotFoundError(path)

    def fake_mkstemp(*a, **k):
        r, w = os.pipe()
        pipe_r.append(r)
        return w, fake_tmp

    def fake_save(self, path, *a, **k):
        saved["size"] = self.size
        saved["path"] = path
        saved["format"] = a[0] if a else k.get("format")
        saved["quality"] = k.get("quality")

    try:
        Image.open = fake_open
        _tempfile.mkstemp = fake_mkstemp
        Image.Image.save = fake_save
        out, tmp = ocr_mod._downscale_for_ocr(dummy)
        check("in-mem downscale: returns temp path",
              out == fake_tmp, "got %r" % out)
        check("in-mem downscale: tmp path returned for cleanup",
              tmp == fake_tmp, "got %r" % tmp)
        check("in-mem downscale: resized 1000x3000 to 667x2000",
              saved.get("size") == (667, 2000),
              "got %r" % (saved.get("size"),))
        check("in-mem downscale: saved as JPEG q92",
              saved.get("format") == "JPEG" and saved.get("quality") == 92,
              "got %r" % saved)
        check("in-mem downscale: saved to temp path",
              saved.get("path") == fake_tmp, "got %r" % saved.get("path"))
        # end-to-end: fallback feeds predict() the temp path, and the
        # finally-cleanup of the (fake) temp file does not crash
        r = run_fallback(["3" + HAO, C(1) + " be good at"], dummy)
        check("in-mem e2e: predict sees temp path",
              FAKE_CALLS and FAKE_CALLS[0] == fake_tmp,
              "got %r" % (FAKE_CALLS[:1],))
        check("in-mem e2e: Q01 still lands",
              r["answers"][1]["text"] == "be good at",
              "got %r" % r["answers"][1]["text"])
    finally:
        Image.open = real_open
        _tempfile.mkstemp = real_mkstemp
        Image.Image.save = real_save
        for r in pipe_r:
            try:
                os.close(r)
            except OSError:
                pass

    # mkstemp failure must degrade, not crash (regression: mkstemp was
    # outside the try before 2026-11-16)
    def raising_mkstemp(*a, **k):
        raise FileNotFoundError("no usable temporary directory")

    try:
        Image.open = fake_open
        _tempfile.mkstemp = raising_mkstemp
        out, tmp = ocr_mod._downscale_for_ocr(dummy)
        check("downscale mkstemp failure degrades to original path",
              out == dummy and tmp is None,
              "got (%r, %r)" % (out, tmp))
        r = run_fallback(["3" + HAO, C(1) + " be good at"], dummy)
        check("fallback survives mkstemp failure",
              r["answers"][1]["text"] == "be good at",
              "got %r" % r["answers"][1]["text"])
    finally:
        Image.open = real_open
        _tempfile.mkstemp = real_mkstemp


def main():
    # No image files needed for the core tests: _downscale_for_ocr
    # returns a non-existent path unchanged (open fails -> except),
    # and the fake predict() returns the programmed pages regardless.
    dummy = "/nonexistent/tingxie-dummy.jpg"
    test_split()
    test_parse_name()
    test_paper1(dummy)
    test_paper2(dummy)
    test_paper3(dummy)
    test_name_lines(dummy)
    test_confidence(dummy)
    test_empty(dummy)
    test_downscale()
    test_downscale_inmemory()
    print("----")
    print("PASS %d  FAIL %d  SKIP %d" % (PASS, FAIL, SKIP))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
