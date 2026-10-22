"""B15 ETF 說明文件（etf_doc.py）：LLM 以假函式取代。"""
import json

import pytest

import config
import etf_doc as ed

GOOD = {"name": "主動台灣AI供應鏈動能輪動", "theme": "聚焦台灣 AI 供應鏈，每週輪動動能最強的子產業",
        "philosophy": "本 ETF 聚焦台灣 AI 供應鏈 103 檔股票，" + "依產業動能、技術面、法人籌碼與新聞事件選股並控管風險，" * 4,
        "factors": ["動能／技術面", "籌碼", "事件／新聞", "產業輪動", "風險控管"]}


def test_validate():
    assert ed.validate(GOOD) == []
    bad = dict(GOOD, name="AI 供應鏈", theme="x" * 51, philosophy="太短", factors=["基本面"])
    errs = ed.validate(bad)
    assert any("主動" in e for e in errs) and any("50 字" in e for e in errs)
    assert any("100～300" in e for e in errs) and any("factors" in e for e in errs)
    assert any("基本面" in e for e in ed.validate(dict(GOOD, philosophy=GOOD["philosophy"] + "並參考基本面")))


def test_regenerate_with_feedback(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "output"))
    monkeypatch.setattr(ed, "_p", lambda rel: tmp_path / rel)
    prompts = []

    def ask(prompt):
        prompts.append(prompt)
        return json.dumps(GOOD if len(prompts) > 1 else dict(GOOD, name="台灣AI"), ensure_ascii=False)

    res = ed.run(ask=ask, model_version="fake-1")
    assert res["tries"] == 2 and "上一次的問題" in prompts[1] and "主動" in prompts[1]
    from docx import Document
    text = "\n".join(c.text for t in Document(res["file"]).tables for r in t.rows for c in r.cells)
    assert GOOD["name"] in text and GOOD["philosophy"] in text
    log = json.loads(open(res["log"], encoding="utf-8").read())
    assert log["model_version"] == "fake-1" and len(log["tries"]) == 2


def test_fill_official_template(tmp_path):
    from docx import Document
    tpl = Document()
    t = tpl.add_table(rows=3, cols=2)
    for i, k in enumerate(("ETF 名稱", "ETF 投資主題", "ETF 投資理念")):
        t.rows[i].cells[0].text, t.rows[i].cells[1].text = k, "範例文字"
    src = tmp_path / "tpl.docx"
    tpl.save(str(src))
    out = tmp_path / "out.docx"
    assert ed.fill_template(src, GOOD, out)
    cells = [r.cells[1].text for r in Document(str(out)).tables[0].rows]
    assert cells == [GOOD["name"], GOOD["theme"], GOOD["philosophy"]]


def test_all_tries_fail():
    with pytest.raises(RuntimeError):
        ed.generate(ask=lambda p: "不是 JSON", model_version="x")


def test_official_template_output_matches_format(tmp_path, monkeypatch):
    """填進官方範本：表格三列、左欄文字不變、沒有多出其他段落（10/22 修正：之前多了兩行字）。"""
    from pathlib import Path
    from docx import Document
    root = Path(ed.__file__).resolve().parent
    tpl = root / config.ETF_DOC_TEMPLATE
    assert tpl.exists()
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "output"))
    monkeypatch.setattr(ed, "_p", lambda rel: (root / rel) if str(rel).startswith("templates") else tmp_path / rel)
    res = ed.run(ask=lambda p: json.dumps(GOOD, ensure_ascii=False), model_version="fake-1")
    assert res["template_used"]
    out, orig = Document(res["file"]), Document(str(tpl))
    assert [p.text for p in out.paragraphs if p.text.strip()] == [p.text for p in orig.paragraphs if p.text.strip()]
    rows = [[c.text for c in r.cells] for r in out.tables[0].rows]
    assert [r[0] for r in rows] == [r.cells[0].text for r in orig.tables[0].rows]
    assert [r[-1] for r in rows] == [GOOD["name"], GOOD["theme"], GOOD["philosophy"]]
    # --from-log：不呼叫 LLM，用剛剛的紀錄重寫
    res2 = ed.run(ask=lambda p: (_ for _ in ()).throw(AssertionError("不應呼叫 LLM")), from_log=True)
    assert [r.cells[-1].text for r in Document(res2["file"]).tables[0].rows][0] == GOOD["name"]
