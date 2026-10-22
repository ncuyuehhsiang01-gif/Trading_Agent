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
    logs/etf_doc_<時間>.json              每次的 prompt、回覆、檢查結果、宣告的因子與 model_version（審查證據）

用法：python etf_doc.py                  呼叫 LLM 產生內容並寫 docx
      python etf_doc.py --from-log       不呼叫 LLM：用最近一次通過檢查的 logs/etf_doc_*.json 重新寫 docx
      python etf_doc.py --template 其他範本.docx
字數計算：去掉空白後的字元數（中英文、數字、標點都算 1 字）。
"""
from __future__ import annotations

import argparse
import json
import re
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


def run(template: str | None = None, ask=None, model_version: str | None = None, from_log: bool = False) -> dict:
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
    log_dir = _p("logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    log = log_dir / f"etf_doc_{now_taipei():%Y%m%d_%H%M%S}.json"
    log.write_text(json.dumps({"generated_at": now_taipei().isoformat(), "model_version": mv, "result": doc,
                               "template": template if used_template else None, "tries": tries},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    return {"file": str(out), "log": str(log), "doc": doc, "tries": len(tries), "template_used": used_template}


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="ETF 投資策略說明文件（B15）")
    ap.add_argument("--template", help="官方 .docx 範本路徑（預設 config.ETF_DOC_TEMPLATE）")
    ap.add_argument("--from-log", action="store_true", help="不呼叫 LLM，用最近一次通過檢查的紀錄重寫 docx")
    args = ap.parse_args(argv)
    try:
        res = run(args.template, from_log=args.from_log)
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
