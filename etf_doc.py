"""B15：ETF 投資策略說明文件產生器（原 A7，10/21 轉給 B，A-N31）。

依競賽辦法第二節（七）與官方範本（ETF 投資策略說明文件｜範例文件）：
    ETF 名稱    20 字內、只用中文或英文、開頭須為「主動」
    投資主題    50 字內
    投資理念    100～300 字
內容由 AI Agent（llm.ask，A 維護）依 prompts/etf_doc.md 產生；程式檢查字數與開頭，不符就把錯誤訊息附在
prompt 後重產（最多 config.ETF_DOC_MAX_TRIES 次）。人工只能審閱，不直接改字：要改就改 prompt 重產並重新 commit。

輸出：
    output/ETF說明文件_<TEAM_ID>.docx    把內容填進官方 .docx 範本（templates/etf_doc_template.docx，玉山 AI 競技場
                                          「參考文件下載專區」原檔）的表格，其他文字一律不加，格式與官方要求相同
    output/ETF說明文件_<TEAM_ID>.pdf     上面那份 docx 由程式轉成 PDF（後台只收 PDF、5 MB 內；A-N37）。轉檔依序試
                                          ① Microsoft Word（Windows，經 PowerShell 呼叫，不需另裝套件）
                                          ② LibreOffice（soffice）③ reportlab 直接畫同樣的三列表格（中文字型取自
                                          Windows 微軟正黑體／新細明體等）；人工不改字
    logs/etf_doc_<時間>.json              每次的 prompt、回覆、檢查結果、宣告的因子、model_version 與 PDF 轉檔方式（審查證據）

用法：python etf_doc.py                  呼叫 LLM 產生內容並寫 docx
      python etf_doc.py --from-log       不呼叫 LLM：用最近一次通過檢查的 logs/etf_doc_*.json 重新寫 docx
      python etf_doc.py --template 其他範本.docx
      python etf_doc.py --from-log --pdf-engine reportlab   指定 PDF 轉檔方式（auto／word／soffice／reportlab；預設 auto）
字數計算：去掉空白後的字元數（中英文、數字、標點都算 1 字）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import config
from trade_calendar import now_taipei

ROOT = Path(__file__).resolve().parent
FACTOR_CHOICES = ("動能／技術面", "籌碼", "事件／新聞", "產業輪動", "風險控管")
LABELS = {"name": "ETF 名稱", "theme": "ETF 投資主題", "philosophy": "ETF 投資理念"}


def _p(rel) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p


def nchar(s: str) -> int:
    return len(re.sub(r"\s", "", s or ""))


def validate(doc: dict) -> list[str]:
    """回傳錯誤訊息（中文完整句子，會原樣附給 LLM 重寫）；空清單 = 通過。"""
    errs = []
    name, theme, phil = (str(doc.get(k) or "").strip() for k in ("name", "theme", "philosophy"))
    if not name.startswith("主動"):
        errs.append(f"ETF 名稱必須以「主動」二字開頭，目前是「{name}」。")
    if nchar(name) > config.ETF_DOC_NAME_MAX:
        errs.append(f"ETF 名稱必須在 {config.ETF_DOC_NAME_MAX} 字以內，目前 {nchar(name)} 字。")
    if re.search(r"[^一-鿿A-Za-z0-9 ]", name):
        errs.append("ETF 名稱只能使用中文或英文（可含數字），不要使用標點符號。")
    if not theme:
        errs.append("ETF 投資主題不可空白。")
    elif nchar(theme) > config.ETF_DOC_THEME_MAX:
        errs.append(f"ETF 投資主題必須在 {config.ETF_DOC_THEME_MAX} 字以內，目前 {nchar(theme)} 字。")
    lo, hi = config.ETF_DOC_PHILOSOPHY_RANGE
    if not (lo <= nchar(phil) <= hi):
        errs.append(f"ETF 投資理念必須是 {lo}～{hi} 字，目前 {nchar(phil)} 字。")
    for bad in config.ETF_DOC_FORBIDDEN:
        if bad in theme + phil:
            errs.append(f"內容提到「{bad}」，但本隊開賽版沒有使用這個因子，請刪除。")
    facs = doc.get("factors") or []
    if not facs or any(f not in FACTOR_CHOICES for f in facs):
        errs.append(f"factors 必須從 {('、'.join(FACTOR_CHOICES))} 中選擇。")
    return errs


def generate(ask=None, model_version: str | None = None, max_tries: int | None = None,
             wait_on_quota: bool = True) -> tuple[dict, list[dict], str]:
    """呼叫 LLM 產生內容並檢查，回傳 (內容, 每次嘗試的紀錄, model_version)。全部不通過時 raise。"""
    if ask is None:
        import llm
        model_version = getattr(llm, "MODEL", "unknown")
        if hasattr(llm, "ask"):                       # A-N36：固定 temperature 0、有逾時
            def ask(prompt):
                return llm.ask(prompt, temperature=0.0, seed=0, json_mode=True, timeout_sec=120).text
        else:
            ask = llm.ask_llm
    template = (ROOT / "prompts" / "etf_doc.md").read_text(encoding="utf-8")
    tries, feedback = [], ""
    for i in range(max_tries or config.ETF_DOC_MAX_TRIES):
        prompt = template.replace("{feedback}", feedback)
        rec = {"try": i + 1, "prompt": prompt}
        try:
            try:
                text = ask(prompt)
            except Exception as e:                    # 429 額度或頻率限制：等 1 分鐘再試一次
                if "429" not in str(e) and "RESOURCE_EXHAUSTED" not in str(e):
                    raise
                rec["quota_wait"] = True
                time.sleep(config.NEWS_LLM_QUOTA_WAIT_SEC if wait_on_quota else 0)
                text = ask(prompt)
            rec["response"] = text
            m = re.search(r"\{.*\}", text or "", re.S)
            doc = json.loads(m.group(0) if m else text)
            errs = validate(doc)
        except Exception as e:
            doc, errs = {}, [f"回覆不是正確的 JSON：{str(e)[:200]}"]
        rec["errors"] = errs
        tries.append(rec)
        if not errs:
            return {k: (doc[k].strip() if isinstance(doc[k], str) else doc[k]) for k in ("name", "theme", "philosophy", "factors")}, tries, model_version or "unknown"
        feedback = "## 上一次的問題（請修正後重寫）\n\n" + "\n".join(f"- {e}" for e in errs)
    raise RuntimeError(f"{len(tries)} 次都沒有通過檢查：{tries[-1]['errors']}")


def fill_template(template: Path, doc: dict, out: Path) -> bool:
    """在官方 .docx 範本中找「ETF 名稱／投資主題／投資理念」那幾列，把最後一格換成內容。找不到回傳 False。"""
    from docx import Document
    d = Document(str(template))
    done = set()
    for t in d.tables:
        for row in t.rows:
            first = row.cells[0].text.replace(" ", "")
            for k, label in LABELS.items():
                if label.replace(" ", "") in first and k not in done:
                    cell = row.cells[-1]
                    for p in cell.paragraphs[1:]:
                        p._element.getparent().remove(p._element)
                    para = cell.paragraphs[0]
                    for r in para.runs[1:]:
                        r._element.getparent().remove(r._element)
                    if para.runs:
                        para.runs[0].text = doc[k]
                    else:
                        para.add_run(doc[k])
                    done.add(k)
    if done != set(LABELS):
        return False
    d.save(str(out))
    return True


def build_docx(doc: dict, out: Path) -> None:
    """找不到官方範本時的備案：只有和官方範本相同的三列表格（不加其他文字）。"""
    from docx import Document
    from docx.shared import Pt
    d = Document()
    t = d.add_table(rows=3, cols=2)
    t.style = "Table Grid"
    for i, k in enumerate(("name", "theme", "philosophy")):
        t.rows[i].cells[0].text = LABELS[k]
        t.rows[i].cells[1].text = doc[k]
    for row in t.rows:
        for c in row.cells:
            for p in c.paragraphs:
                for r in p.runs:
                    r.font.size = Pt(11)
    d.save(str(out))


PDF_ENGINES = ("word", "soffice", "reportlab")
FONT_CANDIDATES = (                       # (路徑, ttc 子字型)；只用 TrueType 外框的字型（reportlab 不支援 CFF）
    (r"C:\Windows\Fonts\kaiu.ttf", 0),     # 標楷體（官方範本用的字型）
    (r"C:\Windows\Fonts\msjh.ttc", 0),     # 微軟正黑體
    (r"C:\Windows\Fonts\mingliu.ttc", 0),  # 細明體／新細明體
    ("/usr/share/fonts/truetype/arphic/uming.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
    ("/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf", 0),
)


def _pdf_word(src: Path, out: Path) -> None:
    """Windows：用 PowerShell 開 Word 另存 PDF（路徑經環境變數傳入，避免中文與引號問題）。"""
    if sys.platform != "win32":
        raise RuntimeError("不是 Windows")
    ps = shutil.which("powershell") or shutil.which("pwsh")
    if not ps:
        raise RuntimeError("找不到 PowerShell")
    script = ("$ErrorActionPreference='Stop'; $w = New-Object -ComObject Word.Application; $w.Visible = $false; "
              "$w.DisplayAlerts = 0; try { $d = $w.Documents.Open($env:ETF_DOC_IN, $false, $true); "
              "$d.ExportAsFixedFormat($env:ETF_DOC_OUT, 17); $d.Close($false) } finally { $w.Quit() }")
    env = dict(os.environ, ETF_DOC_IN=str(src.resolve()), ETF_DOC_OUT=str(out.resolve()))
    r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", script], env=env, capture_output=True,
                       timeout=config.ETF_DOC_PDF_TIMEOUT_SEC)
    if r.returncode != 0:
        raise RuntimeError("Word 轉檔失敗：" + (r.stderr or r.stdout or b"").decode("utf-8", "replace")[-300:])


def _pdf_soffice(src: Path, out: Path) -> None:
    exe = shutil.which("soffice") or shutil.which("libreoffice")
    for c in (r"C:\Program Files\LibreOffice\program\soffice.exe", r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"):
        if not exe and Path(c).exists():
            exe = c
    if not exe:
        raise RuntimeError("找不到 LibreOffice（soffice）")
    tmp = out.parent / "_pdf_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([exe, "--headless", "--convert-to", "pdf", "--outdir", str(tmp), str(src)], capture_output=True,
                       timeout=config.ETF_DOC_PDF_TIMEOUT_SEC)
    made = tmp / (src.stem + ".pdf")
    if r.returncode != 0 or not made.exists():
        raise RuntimeError("LibreOffice 轉檔失敗：" + (r.stderr or r.stdout or b"").decode("utf-8", "replace")[-300:])
    os.replace(made, out)
    shutil.rmtree(tmp, ignore_errors=True)


def _cjk_font() -> tuple[str, bool]:
    """回傳 (字型名稱, 是否含英文字母)。不含英文字母的字型（例：Droid Sans Fallback），英數字改用 Helvetica。"""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    for i, (path, idx) in enumerate(FONT_CANDIDATES):
        if Path(path).exists():
            try:
                f = TTFont(f"ETFDocCJK{i}", path, subfontIndex=idx)
                pdfmetrics.registerFont(f)
                cmap = getattr(f.face, "charToGlyph", {}) or {}
                return f.fontName, all(ord(c) in cmap for c in "AIETF0123456789")
            except Exception:
                continue
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont   # 最後手段：不內嵌字型（閱讀器需有中文字型）
    pdfmetrics.registerFont(UnicodeCIDFont("MSung-Light"))
    return "MSung-Light", True


def _markup(text: str, latin_ok: bool) -> str:
    from xml.sax.saxutils import escape
    s = escape(text)
    if latin_ok:
        return s
    return re.sub(r"[!-~]+(?: +[!-~]+)*", lambda m: f'<font face="Helvetica">{m.group(0)}</font>', s)


def _labels_from(src: Path) -> tuple[dict, str]:
    """左欄文字與頁首照 docx（官方範本）原樣；讀不到就用預設標籤、無頁首。"""
    labels, header = dict(LABELS), ""
    try:
        from docx import Document
        d = Document(str(src))
        header = "".join(p.text for p in d.sections[0].header.paragraphs).strip()
        for t in d.tables:
            for row in t.rows:
                first = row.cells[0].text.strip()
                for k, label in LABELS.items():
                    if label.replace(" ", "") in first.replace(" ", ""):
                        labels[k] = first
    except Exception:
        pass
    return labels, header


def _pdf_reportlab(src: Path, out: Path, doc: dict) -> None:
    """不靠 Office：照官方範本畫頁首與三列表格（A4、標楷體、左欄底色與字色同範本），內容與 docx 完全相同。"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle
    font, latin_ok = _cjk_font()
    st = ParagraphStyle("c", fontName=font, fontSize=11, leading=17, wordWrap="CJK")
    st_lab = ParagraphStyle("l", parent=st, fontSize=9.5, leading=14, textColor=colors.HexColor("#1F4E79"))
    labels, header = _labels_from(src)
    rows = [[Paragraph(_markup(labels[k], latin_ok), st_lab), Paragraph(_markup(doc[k], latin_ok), st)]
            for k in ("name", "theme", "philosophy")]
    width = 18.03 * cm                       # 範本表格寬 1797050＋4695190 EMU
    margin = (A4[0] - width) / 2
    t = Table(rows, colWidths=[width * 0.2768, width * 0.7232], rowHeights=[None, None, None])
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                           ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#F2F6FA")),
                           ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))

    def page(canvas, _doc):
        if header:
            canvas.setFont(font, 12)
            canvas.drawCentredString(A4[0] / 2, A4[1] - 1.5 * cm - 12, header)

    pdf = SimpleDocTemplate(str(out), pagesize=A4, leftMargin=margin, rightMargin=margin, topMargin=2.54 * cm,
                            bottomMargin=2.54 * cm, title=doc["name"], author=str(config.TEAM_ID))
    pdf.build([t], onFirstPage=page, onLaterPages=page)


def pdf_text(path: Path) -> str:
    """PDF 抽出的文字（測試與轉檔後核對用；沒有 pypdf 時回傳空字串）。"""
    try:
        from pypdf import PdfReader
    except ImportError:
        return ""
    return "".join((pg.extract_text() or "") for pg in PdfReader(str(path)).pages)


def to_pdf(src: Path, out: Path, doc: dict, engine: str = "auto") -> tuple[str, list[str]]:
    """docx → PDF，回傳 (使用的方式, 失敗紀錄)。都失敗或超過 5 MB 時 raise。"""
    order = PDF_ENGINES if engine == "auto" else (engine,)
    if engine != "auto" and engine not in PDF_ENGINES:
        raise ValueError(f"不支援的 PDF 轉檔方式：{engine}")
    notes = []
    for e in order:
        try:
            if out.exists():
                out.unlink()
            if e == "word":
                _pdf_word(src, out)
            elif e == "soffice":
                _pdf_soffice(src, out)
            else:
                _pdf_reportlab(src, out, doc)
            if not out.exists() or out.stat().st_size == 0:
                raise RuntimeError("沒有產生 PDF")
            if out.stat().st_size > config.ETF_DOC_PDF_MAX_BYTES:
                raise RuntimeError(f"PDF {out.stat().st_size:,} bytes 超過 5 MB")
            return e, notes
        except Exception as ex:
            notes.append(f"{e}：{str(ex)[:300]}")
    raise RuntimeError("PDF 轉檔全部失敗：" + "；".join(notes))


def latest_log() -> tuple[dict, str, Path]:
    """最近一次通過檢查的 logs/etf_doc_*.json → (內容, model_version, 檔案)。"""
    for p in sorted(_p("logs").glob("etf_doc_*.json"), reverse=True):
        try:
            j = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if j.get("result") and not validate(j["result"]):
            return j["result"], j.get("model_version", "unknown"), p
    raise RuntimeError("logs/ 裡沒有通過檢查的 etf_doc 紀錄，請先執行 python etf_doc.py")


def run(template: str | None = None, ask=None, model_version: str | None = None, from_log: bool = False,
        pdf: str = "auto") -> dict:
    template = template or (str(_p(config.ETF_DOC_TEMPLATE)) if _p(config.ETF_DOC_TEMPLATE).exists() else None)
    if from_log:
        doc, mv, src = latest_log()
        tries = [{"from_log": str(src)}]
    else:
        doc, tries, mv = generate(ask, model_version)
    out_dir = _p(config.OUTPUT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"ETF說明文件_{config.TEAM_ID}.docx"
    used_template = bool(template) and fill_template(Path(template), doc, out)
    if not used_template:
        build_docx(doc, out)
    pdf_out, pdf_engine, pdf_notes = out.with_suffix(".pdf"), None, []
    if pdf and pdf != "none":
        try:
            pdf_engine, pdf_notes = to_pdf(out, pdf_out, doc, pdf)
        except Exception as e:
            pdf_notes = [str(e)]
    log_dir = _p("logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    log = log_dir / f"etf_doc_{now_taipei():%Y%m%d_%H%M%S}.json"
    log.write_text(json.dumps({"generated_at": now_taipei().isoformat(), "model_version": mv, "result": doc,
                               "template": template if used_template else None, "tries": tries,
                               "pdf": {"file": str(pdf_out) if pdf_engine else None, "engine": pdf_engine,
                                       "bytes": pdf_out.stat().st_size if pdf_engine else None, "notes": pdf_notes}},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    return {"file": str(out), "log": str(log), "doc": doc, "tries": len(tries), "template_used": used_template,
            "pdf": str(pdf_out) if pdf_engine else None, "pdf_engine": pdf_engine, "pdf_notes": pdf_notes}


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="ETF 投資策略說明文件（B15）")
    ap.add_argument("--template", help="官方 .docx 範本路徑（預設 config.ETF_DOC_TEMPLATE）")
    ap.add_argument("--from-log", action="store_true", help="不呼叫 LLM，用最近一次通過檢查的紀錄重寫 docx")
    ap.add_argument("--pdf-engine", default="auto", choices=("auto", *PDF_ENGINES, "none"),
                    help="PDF 轉檔方式（預設 auto：Word → LibreOffice → reportlab；none = 不轉 PDF）")
    args = ap.parse_args(argv)
    try:
        res = run(args.template, from_log=args.from_log, pdf=args.pdf_engine)
    except Exception as e:
        print(f"失敗：{e}")
        return 1
    d = res["doc"]
    how = "沿用紀錄、未呼叫 LLM" if args.from_log else f"第 {res['tries']} 次通過"
    print(f"完成（{how}；{'已填入官方範本' if res['template_used'] else '找不到官方範本，只寫三列表格'}）→ {res['file']}")
    print(f"  名稱（{nchar(d['name'])} 字）：{d['name']}")
    print(f"  主題（{nchar(d['theme'])} 字）：{d['theme']}")
    print(f"  理念（{nchar(d['philosophy'])} 字）：{d['philosophy']}")
    print(f"  因子：{'、'.join(d['factors'])}")
    print(f"  紀錄：{res['log']}")
    if res["pdf"]:
        kb = Path(res["pdf"]).stat().st_size / 1024
        print(f"  PDF（{res['pdf_engine']}，{kb:,.0f} KB，後台上限 5 MB）→ {res['pdf']}")
        return 0
    if args.pdf_engine == "none":
        return 0
    print(f"  PDF 失敗：{'；'.join(res['pdf_notes'])}")
    print("  → 請 pip install -r requirements.txt（含 reportlab）後執行 python etf_doc.py --from-log 重轉（不花 LLM 額度）")
    return 1


if __name__ == "__main__":
    sys.exit(main())
