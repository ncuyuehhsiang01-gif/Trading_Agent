"""B7：新聞收集（介面 ② 新聞；P-A10）。

只負責「收到了哪些新聞」，不打分數（評分在 A 的 data/news_scores/）。

輸出 data/news/YYYY-MM-DD.jsonl：檔名日期 = 抓取當天的日曆日（台北時間），一行一則 JSON，
同一天多次抓取往後附加；讀取端依 published_at 篩選時間範圍。欄位見 FIELDS（與 contracts.md ② 相同）。

來源（網址都在 config.py [B]）：
    mops      公開資訊觀測站 重大訊息（TWSE OpenAPI 上市、TPEx OpenAPI 上櫃；只保留標的池 150 檔）
    cna       中央社 財經 RSS
    udn       經濟日報 證券 RSS
    yahoo_tw  Yahoo 股市 台股動態 RSS
任何一個來源失敗只記錄在 missing／notes，其他來源照常收集。

去重：
    最近 config.NEWS_DEDUP_DAYS 天的檔案裡已經有的 news_id 不再寫入（同一則重抓 ID 不變）；
    不同 news_id 但「標題＋摘要」完全相同 → dup_of 指向第一則（同事件不同報導的分群由 A 做）。

用法：python news_collect.py                  收集一次（排程 19:10、07:30 由 scripts/collect_daily.bat 執行）
      python news_collect.py --probe          逐一測試每個來源，印出筆數、欄位與第一則標題（網址失效時給 Claude 看）
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

import config
from trade_calendar import TZ, now_taipei

ROOT = Path(__file__).resolve().parent
FIELDS = ["news_id", "source", "authority", "title", "url", "archive_url", "published_at", "fetched_at",
          "codes", "summary", "dup_of", "category", "notes"]
LOG_COLUMNS = ["fetched_at", "file_date", "source", "ok", "n_items", "n_new", "note"]


def _p(rel) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p


def iso(dt: datetime) -> str:
    """台北時間 ISO 字串（2026-10-23T14:05:00+08:00）。"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def make_id(source: str, url: str) -> str:
    return f"{source}:{hashlib.sha1(url.encode('utf-8')).hexdigest()[:12]}"


def clean_text(s: str | None) -> str:
    """去掉 HTML 標籤與多餘空白。"""
    if not s:
        return ""
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def summarize(s: str | None) -> str:
    return clean_text(s)[: config.NEWS_SUMMARY_CHARS]


def content_key(title: str, summary: str) -> str:
    return hashlib.sha1(f"{title.strip()}\n{summary.strip()}".encode("utf-8")).hexdigest()


# ----------------------------------------------------------------------
# 代號比對
# ----------------------------------------------------------------------

def load_universe() -> list[dict]:
    with open(_p(config.UNIVERSE_PATH), encoding="utf-8-sig", newline="") as f:
        return [{"code": r["code"].strip(), "name": r["name"].strip()} for r in csv.DictReader(f)]


def match_codes(text: str, universe: list[dict]) -> list[str]:
    """標題＋內文中出現代號或公司簡稱的股票（只限標的池；依標的池順序）。"""
    out = []
    for u in universe:
        code, name = u["code"], u["name"]
        if re.search(rf"(?<![0-9]){re.escape(code)}(?![0-9])", text) or (len(name) >= 2 and name in text):
            out.append(code)
    return out


# ----------------------------------------------------------------------
# 解析（純函式）
# ----------------------------------------------------------------------

def parse_roc_date(s) -> date | None:
    """1151020、115/10/20、2026-10-20、20261020 → date。"""
    s = re.sub(r"\D", "", str(s or ""))
    if len(s) == 8 and s.startswith("20"):
        y, m, d = int(s[:4]), int(s[4:6]), int(s[6:])
    elif len(s) in (6, 7):
        y, m, d = int(s[:-4]) + 1911, int(s[-4:-2]), int(s[-2:])
    else:
        return None
    try:
        return date(y, m, d)
    except ValueError:
        return None


def parse_hms(s) -> tuple[int, int, int] | None:
    """143005、14:30:05、1430 → (14, 30, 5)。"""
    s = re.sub(r"\D", "", str(s or ""))
    if len(s) in (5, 6):
        s = s.zfill(6)
        h, m, sec = int(s[:2]), int(s[2:4]), int(s[4:])
    elif len(s) in (3, 4):
        s = s.zfill(4)
        h, m, sec = int(s[:2]), int(s[2:]), 0
    else:
        return None
    if h > 23 or m > 59 or sec > 59:
        return None
    return h, m, sec


def _find_key(keys: list[str], words: tuple[str, ...]) -> str | None:
    for w in words:
        for k in keys:
            if w.lower() in k.lower().replace(" ", ""):
                return k
    return None


MOPS_KEYS = {
    "code": ("公司代號", "SecuritiesCompanyCode", "CompanyCode"),
    "name": ("公司名稱", "CompanyName", "CompanyAbbreviation"),
    "date": ("發言日期", "SpokesmanDate", "AnnouncementDate"),
    "time": ("發言時間", "SpokesmanTime", "AnnouncementTime"),
    "subject": ("主旨", "Subject"),
    "clause": ("符合條款", "Clause"),
    "fact_date": ("事實發生日", "FactDate"),
    "body": ("說明", "Description", "Explanation"),
}


def mops_keys(records: list[dict]) -> dict[str, str | None]:
    keys = list(records[0].keys()) if records else []
    return {k: _find_key(keys, words) for k, words in MOPS_KEYS.items()}


def parse_mops(records: list[dict], api_url: str, fetched_at: str, universe: list[dict],
               fallback_day: date) -> tuple[list[dict], list[str]]:
    """TWSE／TPEx「每日重大訊息」OpenAPI → 新聞列（只保留標的池）。回傳 (rows, notes)。"""
    notes: list[str] = []
    if not records:
        return [], notes
    k = mops_keys(records)
    if not k["code"] or not k["subject"]:
        raise ValueError(f"重大訊息欄位對不上（找不到公司代號或主旨）：{list(records[0].keys())}")
    names = {u["code"]: u["name"] for u in universe}
    only_pool = config.NEWS_MOPS_UNIVERSE_ONLY
    rows = []
    for r in records:
        code = str(r.get(k["code"], "")).strip()
        if only_pool and code not in names:
            continue
        subject = clean_text(r.get(k["subject"]))
        if not subject:
            continue
        name = (clean_text(r.get(k["name"])) if k["name"] else "") or names.get(code, "")
        row_notes = []
        d = parse_roc_date(r.get(k["date"])) if k["date"] else None
        hms = parse_hms(r.get(k["time"])) if k["time"] else None
        if d is None:
            d = fallback_day
            row_notes.append("來源沒有發言日期，以抓取當天代替")
        if hms is None:
            hms = (0, 0, 0)
            row_notes.append("來源沒有發言時間，published_at 填當天 00:00")
        pub = datetime(d.year, d.month, d.day, *hms, tzinfo=TZ)
        clause = clean_text(r.get(k["clause"])) if k["clause"] else ""
        if clause:
            row_notes.append(f"符合條款：{clause}")
        fact = parse_roc_date(r.get(k["fact_date"])) if k["fact_date"] else None
        if fact:
            row_notes.append(f"事實發生日：{fact.isoformat()}")
        # OpenAPI 沒有單則網址：在 API 網址後加 #代號-日期-時間-主旨雜湊，讓每則網址（與 news_id）唯一且重抓不變
        tag = hashlib.sha1(subject.encode("utf-8")).hexdigest()[:6]
        url = f"{api_url}#{code}-{d.strftime('%Y%m%d')}-{'%02d%02d%02d' % hms}-{tag}"
        rows.append({
            "news_id": make_id("mops", url), "source": "mops", "authority": "mops",
            "title": f"{code} {name}：{subject}" if name else f"{code}：{subject}",
            "url": url, "archive_url": None, "published_at": iso(pub), "fetched_at": fetched_at,
            "codes": [code] if code in names else [],
            "summary": summarize(r.get(k["body"])) if k["body"] else "",
            "dup_of": None, "category": "澄清報導" if "澄清" in subject else "重大訊息", "notes": row_notes,
        })
    return rows, notes


def _strip_ns(root: ET.Element) -> ET.Element:
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def _parse_feed_time(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    try:
        dt = parsedate_to_datetime(s)          # RSS：Tue, 20 Oct 2026 06:05:00 GMT
    except (TypeError, ValueError, IndexError):
        dt = None
    if dt is None:
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))   # Atom：2026-10-20T14:05:00+08:00
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt


def parse_feed(xml_text: str, source: str, fetched_at: str, universe: list[dict],
               fallback_day: date) -> list[dict]:
    """RSS 2.0 或 Atom → 新聞列。"""
    root = _strip_ns(ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text))
    items = root.findall(".//item") or root.findall(".//entry")
    rows = []
    for it in items:
        title = clean_text(it.findtext("title"))
        link = (it.findtext("link") or "").strip()
        if not link:
            el = it.find("link")
            link = (el.get("href") if el is not None else "") or ""
        if not link:
            link = (it.findtext("guid") or it.findtext("id") or "").strip()
        if not title or not link:
            continue
        body = it.findtext("description") or it.findtext("summary") or it.findtext("content") or it.findtext("encoded")
        summary = summarize(body)
        row_notes = []
        pub = _parse_feed_time(it.findtext("pubDate") or it.findtext("published") or it.findtext("updated")
                               or it.findtext("date"))
        if pub is None:
            pub = datetime(fallback_day.year, fallback_day.month, fallback_day.day, tzinfo=TZ)
            row_notes.append("來源沒有發布時間，published_at 填當天 00:00")
        rows.append({
            "news_id": make_id(source, link), "source": source, "authority": "media",
            "title": title, "url": link, "archive_url": None, "published_at": iso(pub), "fetched_at": fetched_at,
            "codes": match_codes(f"{title} {summary}", universe), "summary": summary,
            "dup_of": None, "category": None, "notes": row_notes,
        })
    return rows


def dedup(new_rows: list[dict], seen_ids: set[str], first_by_content: dict[str, str]) -> list[dict]:
    """去掉已收過的 news_id；標題＋摘要完全相同的標 dup_of。會更新 seen_ids 與 first_by_content。"""
    out = []
    for r in new_rows:
        if r["news_id"] in seen_ids:
            continue
        seen_ids.add(r["news_id"])
        key = content_key(r["title"], r["summary"])
        if key in first_by_content:
            r = {**r, "dup_of": first_by_content[key]}
        else:
            first_by_content[key] = r["news_id"]
        out.append(r)
    return out


# ----------------------------------------------------------------------
# 檔案
# ----------------------------------------------------------------------

def news_path(d: date) -> Path:
    return _p(config.NEWS_DIR) / f"{d.isoformat()}.jsonl"


def read_news(d: date) -> list[dict]:
    p = news_path(d)
    if not p.exists():
        return []
    rows = []
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue            # 寫到一半中斷的行略過
    return rows


def load_seen(d: date) -> tuple[set[str], dict[str, str]]:
    seen, first = set(), {}
    for i in range(config.NEWS_DEDUP_DAYS - 1, -1, -1):
        for r in read_news(d - timedelta(days=i)):
            seen.add(r["news_id"])
            first.setdefault(content_key(r.get("title", ""), r.get("summary", "")), r.get("dup_of") or r["news_id"])
    return seen, first


def append_news(d: date, rows: list[dict]) -> Path:
    p = news_path(d)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps({k: r.get(k) for k in FIELDS}, ensure_ascii=False) + "\n")
    return p


def _log(rows: list[dict]) -> None:
    p = _p(config.NEWS_LOG_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists()
    with open(p, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=LOG_COLUMNS)
        if new:
            w.writeheader()
        for r in rows:
            w.writerow(r)


# ----------------------------------------------------------------------
# 抓取（需要網路）
# ----------------------------------------------------------------------

def _get(url: str):
    import requests

    last = None
    for i in range(config.FETCH_RETRIES):
        try:
            r = requests.get(url, timeout=config.FETCH_TIMEOUT, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            return r
        except Exception as e:
            last = e
            time.sleep(config.FETCH_BACKOFF_SEC * (i + 1))
    raise RuntimeError(f"抓取失敗（已重試 {config.FETCH_RETRIES} 次）：{url}：{last}")


def fetch_text(url: str) -> str:
    r = _get(url)
    r.encoding = r.encoding if r.encoding and r.encoding.lower() != "iso-8859-1" else "utf-8"
    return r.text


def fetch_json(url: str) -> list[dict]:
    data = _get(url).json()
    if not isinstance(data, list):
        raise ValueError(f"回傳內容不是清單：{str(data)[:200]}")
    return data


def fetch_mops(market: str) -> tuple[str, list[dict]]:
    """依序試 config.NEWS_MOPS_URLS[market] 的網址，回傳 (實際網址, 資料)。"""
    errs = []
    for url in config.NEWS_MOPS_URLS[market]:
        try:
            return url, fetch_json(url)
        except Exception as e:
            errs.append(f"{url}：{e}")
    raise RuntimeError("；".join(errs))


# ----------------------------------------------------------------------
# 流程（⑥）
# ----------------------------------------------------------------------

def build(d: date | None = None, fetch: bool = True) -> dict:
    """收集一次新聞，附加到 data/news/<d>.jsonl（d = 抓取當天的日曆日，預設今天）。

    回傳 ⑥ 格式：ok = 全部來源都成功；missing = 失敗的來源（例：["mops:上櫃", "cna"]）；
    另有 n_new（這次新增幾則）、n_total（檔案總則數）。fetch=False 時不抓網路，只回報現有檔案。
    """
    now = now_taipei()
    d = d or now.date()
    fetched_at = iso(now)
    universe = load_universe()
    notes: list[str] = []
    missing: list[str] = []
    collected: list[tuple[str, list[dict]]] = []

    if fetch:
        for market in config.NEWS_MOPS_URLS:
            label = f"mops:{market}"
            try:
                url, recs = fetch_mops(market)
                rows, n = parse_mops(recs, url, fetched_at, universe, d)
                notes += n
                collected.append((label, rows))
                if not recs:
                    notes.append(f"{label} 目前沒有任何重大訊息（非交易日或尚未發布屬正常）")
            except Exception as e:
                missing.append(label)
                notes.append(f"{label} 失敗：{e}")
        for source, url in config.NEWS_FEEDS:
            label = source
            try:
                rows = parse_feed(fetch_text(url), source, fetched_at, universe, d)
                collected.append((label, rows))
                if not rows:
                    notes.append(f"{label}（{url}）沒有任何新聞，請用 --probe 檢查網址")
            except Exception as e:
                if label not in missing:
                    missing.append(label)
                notes.append(f"{label}（{url}）失敗：{e}")

    seen, first = load_seen(d)
    log_rows, all_new = [], []
    for label, rows in collected:
        rows = sorted(rows, key=lambda r: r["published_at"])
        new = dedup(rows, seen, first)
        all_new += new
        log_rows.append({"fetched_at": fetched_at, "file_date": d.isoformat(), "source": label, "ok": True,
                         "n_items": len(rows), "n_new": len(new), "note": ""})
    for label in missing:
        log_rows.append({"fetched_at": fetched_at, "file_date": d.isoformat(), "source": label, "ok": False,
                         "n_items": 0, "n_new": 0, "note": "失敗"})
    path = append_news(d, all_new) if all_new else news_path(d)
    if log_rows:
        _log(log_rows)
    n_total = len(read_news(d))
    by_src: dict[str, int] = {}
    for r in all_new:
        by_src[r["source"]] = by_src.get(r["source"], 0) + 1
    if fetch:
        notes.append("本次新增：" + ("、".join(f"{s} {n} 則" for s, n in by_src.items()) or "0 則"))
    return {"ok": not missing, "missing": missing, "files": [str(path)] if path.exists() else [],
            "notes": notes, "n_new": len(all_new), "n_total": n_total}


def probe() -> int:
    """逐一測試每個來源。"""
    universe = load_universe()
    today = now_taipei().date()
    fetched_at = iso(now_taipei())
    for market, urls in config.NEWS_MOPS_URLS.items():
        for url in urls:
            print(f"\n[mops:{market}] {url}")
            try:
                recs = fetch_json(url)
                print(f"  OK：{len(recs)} 筆；欄位：{list(recs[0].keys()) if recs else '（空）'}")
                if recs:
                    print(f"  欄位對應：{mops_keys(recs)}")
                    rows, _ = parse_mops(recs, url, fetched_at, universe, today)
                    print(f"  標的池內 {len(rows)} 則" + (f"；第一則：{rows[0]['title']}（{rows[0]['published_at']}）" if rows else ""))
                break
            except Exception as e:
                print(f"  失敗：{e}")
    for source, url in config.NEWS_FEEDS:
        print(f"\n[{source}] {url}")
        try:
            rows = parse_feed(fetch_text(url), source, fetched_at, universe, today)
            print(f"  OK：{len(rows)} 則" + (f"；第一則：{rows[0]['title']}（{rows[0]['published_at']}）" if rows else ""))
        except Exception as e:
            print(f"  失敗：{e}")
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")   # 排程把輸出導到記錄檔（cp950）時，罕見字不讓程式中斷
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="新聞收集（B7）")
    ap.add_argument("--date", help="寫入哪一天的檔案 YYYY-MM-DD；預設今天（台北時間）")
    ap.add_argument("--probe", action="store_true", help="逐一測試每個來源，不寫檔")
    args = ap.parse_args(argv)
    if args.probe:
        return probe()
    d = date.fromisoformat(args.date) if args.date else None
    try:
        res = build(d)
    except Exception as e:
        print(f"失敗：{e}")
        return 1
    print(f"完成：新增 {res['n_new']} 則，檔案共 {res['n_total']} 則 → {res['files'][0] if res['files'] else '（無）'}")
    for n in res["notes"]:
        print("  -", n)
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
