"""B13 新聞量化（news_scoring.py）：離線測試，LLM 以假函式取代。"""
import csv
import json
import re
from datetime import date, datetime, timedelta

import pytest

import config
import news_scoring as ns
from trade_calendar import TZ

D = date(2026, 10, 20)
NOW = datetime(2026, 10, 20, 19, 15, tzinfo=TZ)
PRM = {"heat_weights": {"h1": 0.3, "h2": 0.2, "h3": 0.2, "h4": 0.3},
       "item_weights": {"impact": 0.3, "novelty": 0.2, "trust": 0.15, "heat": 0.35}, "decay_days": 3, "h2": False,
       "mode": "off"}


def _news(nid, title, source, pub, codes=(), dup_of=None, summary=None):
    return {"news_id": nid, "source": source, "authority": "mops" if source == "mops" else "media", "title": title,
            "url": f"https://x/{nid}", "archive_url": None, "published_at": pub, "fetched_at": "2026-10-20T19:10:00+08:00",
            "codes": list(codes), "summary": summary if summary is not None else title + " 內文",
            "dup_of": dup_of, "category": None, "notes": []}


NEWS = [
    _news("mops:1", "2330 台積電：董事會決議資本支出", "mops", "2026-10-20T16:00:00+08:00", ["2330"]),
    _news("cna:1", "台積電董事會通過資本支出 擴產先進製程", "cna", "2026-10-20T17:00:00+08:00", ["2330"]),
    _news("yahoo_tw:1", "台積電董事會通過資本支出 擴產先進製程", "yahoo_tw", "2026-10-20T17:05:00+08:00", ["2330"],
          dup_of="cna:1", summary="台積電董事會通過資本支出 擴產先進製程 內文"),
    _news("udn:1", "聯發科新晶片延後出貨", "udn", "2026-10-19T10:00:00+08:00", ["2454"]),
    _news("udn:2", "Fed 本月不升息機率上揚", "udn", "2026-10-20T12:00:00+08:00"),
    _news("udn:old", "很舊的新聞", "udn", "2026-10-10T12:00:00+08:00", ["2330"]),
    _news("udn:late", "cutoff 之後的新聞", "udn", "2026-10-20T19:30:00+08:00", ["2330"]),
]


class FakeLLM:
    model_version = "fake-1"

    def __init__(self, fail=False):
        self.calls, self.fail = 0, fail

    def __call__(self, prompt):
        self.calls += 1
        if self.fail:
            raise RuntimeError("API 503")
        evs = json.loads(prompt.split("## 新聞事件（JSON）")[1].split("## 輸出格式")[0])
        out = []
        for e in evs:
            imps = []
            for c in e["codes_hint"]:
                neg = "延後" in (e["title"] or "")
                imps.append({"code": c, "D": -1 if neg else 1, "I": 60, "N": 50, "T": 90, "fact_type": "confirmed",
                             "summary": (e["title"] or "") + "。" + "補充說明" * 15})
            out.append({"event_id": e["event_id"], "old_news": False, "impacts": imps})
        return "```json\n" + json.dumps({"events": out}, ensure_ascii=False) + "\n```"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "NEWS_DIR", str(tmp_path / "news"))
    monkeypatch.setattr(config, "NEWS_SCORES_DIR", str(tmp_path / "news_scores"), raising=False)
    monkeypatch.setattr(config, "NEWS_STATS_DIR", str(tmp_path / "news_stats"))
    (tmp_path / "news").mkdir()
    with open(tmp_path / "news" / "2026-10-20.jsonl", "w", encoding="utf-8") as f:
        for n in NEWS:
            f.write(json.dumps(n, ensure_ascii=False) + "\n")
    return tmp_path


def test_heat_and_item_score():
    h = ns.heat(3, 2, 2, None, PRM["heat_weights"])          # H2 關閉 → 權重依比例分給 H1、H3、H4
    assert h == {"H1": 60.0, "H2": None, "H3": 50.0, "H4": 40.0, "H": round((0.3 * 60 + 0.2 * 50 + 0.3 * 40) / 0.8, 2)}
    assert ns.item_score(-1, 60, 50, 90, 50, PRM["item_weights"]) == -(0.3 * 60 + 0.2 * 50 + 0.15 * 90 + 0.35 * 50)
    assert ns.item_score(1, 100, 100, 100, 100, PRM["item_weights"]) == 100.0


def test_decay_and_aggregate():
    cut = NOW
    assert ns.decay_weight(cut - timedelta(hours=5), cut) == 1.0
    assert ns.decay_weight(cut - timedelta(hours=30), cut) == 0.5
    assert ns.decay_weight(cut - timedelta(hours=50), cut) == 0.25
    its = [{"item_id": "a", "item_score": 40.0, "published_at": "2026-10-20T10:00:00+08:00"},
           {"item_id": "b", "item_score": -20.0, "published_at": "2026-10-19T10:00:00+08:00"}]
    score, top = ns.aggregate(its, cut)
    assert score == round((40 * 1 - 20 * 0.5) / 1.5, 2) and top == ["a", "b"]
    assert ns.aggregate([], cut) == (0.0, [])


def test_group_events(env):
    items = ns.load_items(D, NOW, 3)
    ids = [i["news_id"] for i in items]
    assert "udn:old" not in ids and "udn:late" not in ids          # 超出 3 日與 cutoff 之後的不讀
    evs = ns.group_events(items)
    tsmc = [e for e in evs if "2330" in e["codes_hint"]]
    assert len(tsmc) == 1                                          # mops＋cna＋yahoo 轉載＝同一事件
    assert tsmc[0]["primary"]["news_id"] == "mops:1" and len(tsmc[0]["members"]) == 3
    assert tsmc[0]["sources"] == ["cna", "mops", "yahoo_tw"]


def test_build_outputs_and_cache(env):
    llm = FakeLLM()
    res = ns.build(D, llm=llm, now=NOW, params=PRM)
    assert res["ok"] and res["n_total"] == 103
    out = env / "news_scores"
    with open(out / f"{D}.csv", encoding="utf-8") as f:
        rows = {r["code"]: r for r in csv.DictReader(f)}
    assert len(rows) == 103 and list(next(iter(rows.values())).keys()) == ns.CSV_COLUMNS
    assert float(rows["2330"]["news_score"]) > 0 and rows["2330"]["status"] == "ok" and rows["2330"]["n_items"] == "3"
    assert float(rows["2454"]["news_score"]) < 0
    assert rows["3661"]["news_score"] == "0.0" and rows["3661"]["status"] == "no_news"
    items = [json.loads(x) for x in (out / f"{D}_items.jsonl").read_text(encoding="utf-8").splitlines()]
    assert all(list(i.keys()) == ns.ITEM_FIELDS for i in items)
    t = [i for i in items if i["code"] == "2330"][0]
    assert t["source"] == "mops" and t["H1"] == 60.0 and t["H3"] == 75.0 and len(t["summary"]) <= 60
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+08:00", t["published_at"])
    meta = json.loads((out / f"{D}.meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "ok" and meta["model_version"] == "fake-1" and meta["h2_enabled"] is False
    assert meta["cutoff"] == "2026-10-20T19:15:00+08:00" and meta["n_llm_calls"] == 1
    first = (out / f"{D}.csv").read_text(encoding="utf-8")
    llm2 = FakeLLM()
    ns.build(D, llm=llm2, now=NOW, params=PRM)                      # 第二次：全部命中快取，結果相同
    assert llm2.calls == 0 and (out / f"{D}.csv").read_text(encoding="utf-8") == first
    stats = json.loads((env / "news_stats" / f"{D}.json").read_text(encoding="utf-8"))
    assert stats["events_by_code"]["2330"] == 1


def test_build_llm_failed_writes_meta_only(env):
    res = ns.build(D, llm=FakeLLM(fail=True), now=NOW, params=PRM)
    out = env / "news_scores"
    assert not res["ok"] and not (out / f"{D}.csv").exists()
    assert json.loads((out / f"{D}.meta.json").read_text(encoding="utf-8"))["status"] == "failed"


def test_parse_response_validates():
    batch = [{"event_id": "ev:1"}, {"event_id": "ev:2"}]
    text = json.dumps({"events": [
        {"event_id": "E1", "impacts": [{"code": "2330", "D": 1, "I": 150, "N": -5, "T": "x", "fact_type": "rumor"},
                                       {"code": "9999", "D": 1, "I": 1, "N": 1, "T": 1},
                                       {"code": "2454", "D": 0, "I": 1, "N": 1, "T": 1}]},
        {"event_id": "E9", "impacts": []}]})
    got = ns.parse_response(text, batch, {"2330", "2454"})
    assert list(got) == ["ev:1"]
    assert got["ev:1"]["impacts"] == [{"code": "2330", "D": 1, "I": 100.0, "N": 0.0, "T": None, "fact_type": None,
                                       "summary": None}]


def test_contract_samples_match_format():
    from pathlib import Path
    F = Path(__file__).parent / "fixtures" / "contracts"
    with open(F / "news_scores_sample.csv", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert list(rows[0].keys()) == ns.CSV_COLUMNS
    assert {r["status"] for r in rows} >= {"ok", "no_news"}
    items = [json.loads(x) for x in (F / "news_items_sample.jsonl").read_text(encoding="utf-8").splitlines() if x]
    assert items and all(list(i.keys()) == ns.ITEM_FIELDS for i in items)
    assert {i["code"] for i in items} <= {r["code"] for r in rows if r["status"] == "ok"}


def test_quota_stops_and_keeps_cache(env, monkeypatch):
    """429 額度用完：等一次再試，仍失敗就停；已評分的在快取，下次只評剩下的。"""
    monkeypatch.setattr(config, "NEWS_LLM_BATCH", 1)
    good = FakeLLM()
    calls = {"n": 0}

    def flaky(prompt):
        calls["n"] += 1
        if calls["n"] == 1:
            return good(prompt)
        raise RuntimeError("429 RESOURCE_EXHAUSTED. You exceeded your current quota")

    flaky.model_version = "fake-1"
    res = ns.build(D, llm=flaky, now=NOW, params=PRM)
    assert not res["ok"] and any("額度用完" in n for n in res["notes"])
    assert calls["n"] == 3                         # 第 1 批成功；第 2 批 429 → 等待後再 429 → 停止
    meta = json.loads((env / "news_scores" / f"{D}.meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "partial"
    llm2 = FakeLLM()
    ns.build(D, llm=llm2, now=NOW, params=PRM)
    assert llm2.calls >= 1 and calls["n"] == 3     # 第二次只評剩下的


def test_filter_skips_unrelated_media(env):
    items = ns.load_items(D, NOW, 3)
    evs = {e["primary"]["news_id"]: e for e in ns.group_events(items)}
    kw = tuple(config.NEWS_LLM_KEYWORDS)
    assert ns.needs_llm(evs["mops:1"], {"2330"}, kw)
    assert not ns.needs_llm(evs["udn:2"], {"2330"}, kw)          # Fed 新聞：沒有代號、沒有產業關鍵字 → 不送


def test_uses_llm_ask_with_real_tokens(env, monkeypatch):
    """A-N36：llm.ask 可用時改用它（temperature 0、逾時），meta 記實際 token 數。"""
    import sys
    import types
    calls = []
    fake = types.ModuleType("llm")
    fake.MODEL = "gemini-test"

    class Reply:
        def __init__(self, text):
            self.text, self.model, self.input_tokens, self.output_tokens = text, "gemini-test", 1000, 50

    def ask(prompt, temperature=None, seed=None, json_mode=None, timeout_sec=None):
        calls.append((temperature, timeout_sec))
        return Reply(FakeLLM()(prompt))

    fake.ask = ask
    fake.ask_llm = lambda p: (_ for _ in ()).throw(AssertionError("不應呼叫 ask_llm"))
    monkeypatch.setitem(sys.modules, "llm", fake)
    res = ns.build(D, now=NOW, params=PRM)
    assert res["ok"] and calls and calls[0] == (0.0, config.NEWS_LLM_TIMEOUT_SEC)
    meta = json.loads((env / "news_scores" / f"{D}.meta.json").read_text(encoding="utf-8"))
    assert meta["tokens_estimated"] is False and meta["input_tokens"] == 1000 * len(calls)
    assert meta["model_version"] == "gemini-test" and meta["seconds"] is not None


def test_busy_503_waits_and_retries(env):
    """503 模型忙碌：等一下再試同一批，成功就不算失敗。"""
    good = FakeLLM()
    calls = {"n": 0}

    def busy_once(prompt):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise RuntimeError("503 UNAVAILABLE. This model is currently experiencing high demand.")
        return good(prompt)

    busy_once.model_version = "fake-1"
    res = ns.build(D, llm=busy_once, now=NOW, params=PRM)
    assert res["ok"] and calls["n"] == 3


def test_failed_run_keeps_earlier_scores(env):
    """同一天先前已評分成功，之後的執行全部失敗（例：換模型 404）→ 保留先前的 csv 與 meta。"""
    ns.build(D, llm=FakeLLM(), now=NOW, params=PRM)
    out = env / "news_scores"
    before = (out / f"{D}.csv").read_text(encoding="utf-8")
    bad = FakeLLM(fail=True)
    bad.model_version = "other-model"          # 換模型 → 快取對不上 → 全部要重評 → 全部失敗
    res = ns.build(D, llm=bad, now=NOW, params=PRM)
    assert not res["ok"] and any("保留同一天先前的分數" in n for n in res["notes"])
    assert (out / f"{D}.csv").read_text(encoding="utf-8") == before
    assert json.loads((out / f"{D}.meta.json").read_text(encoding="utf-8"))["status"] == "ok"
    assert (out / f"{D}.failed.meta.json").exists()


def test_fatal_402_stops_immediately(env, monkeypatch):
    """付費金鑰預付額度用完（402）或金鑰無效：重試沒用，第一次就停止，不浪費時間。"""
    monkeypatch.setattr(config, "NEWS_LLM_BATCH", 1)
    calls = {"n": 0}

    def broke(prompt):
        calls["n"] += 1
        raise RuntimeError("402 PAYMENT_REQUIRED. Your prepayment credits are depleted.")

    broke.model_version = "fake-1"
    res = ns.build(D, llm=broke, now=NOW, params=PRM)
    assert not res["ok"] and calls["n"] == 1
    assert any("LLM 無法使用" in n for n in res["notes"])
    assert ns.is_fatal_error(RuntimeError("400 INVALID_ARGUMENT API key not valid. API_KEY_INVALID"))
    assert not ns.is_fatal_error(RuntimeError("503 UNAVAILABLE"))


def test_holiday_run_writes_t1_key(env):
    """A-N40：休市日（例：10/25 週日、10/26 補假）執行 → 分數寫到最近一個交易日（晚上版的 T-1）的檔名，
    A 讀 {T-1}.csv 拿到最新新聞；該交易日當晚的舊結果移到 history/。"""
    from datetime import date, datetime
    hol = date(2026, 10, 25)                                   # 週日
    key = ns.score_key_date(hol)
    assert key < hol and ns.score_key_date(date(2026, 10, 20)) == date(2026, 10, 20)
    out = env / "news_scores"
    out.mkdir(exist_ok=True)
    (out / f"{key}.csv").write_text("code,news_score\n2330,1\n", encoding="utf-8")
    (out / f"{key}.meta.json").write_text(json.dumps({"status": "ok", "cutoff": f"{key}T22:00:00+08:00"}), encoding="utf-8")
    with open(env / "news" / f"{hol}.jsonl", "w", encoding="utf-8") as f:
        for n in NEWS[:4]:
            f.write(json.dumps(dict(n, published_at="2026-10-25T10:00:00+08:00"), ensure_ascii=False) + "\n")
    now = datetime(2026, 10, 25, 22, 5, tzinfo=ns.TZ)
    res = ns.build(hol, llm=FakeLLM(), now=now, params=PRM)
    assert res["files"][0].endswith(f"{key}.csv") and any("不是交易日" in n for n in res["notes"])
    meta = json.loads((out / f"{key}.meta.json").read_text(encoding="utf-8"))
    assert meta["collect_date"] == str(hol) and meta["cutoff"].startswith("2026-10-25T22:00")
    assert not (out / f"{hol}.csv").exists()
    hist = sorted(p.name for p in (out / "history").iterdir())
    assert hist == [f"{key}_cutoff{str(key).replace('-', '')}_2200.csv", f"{key}_cutoff{str(key).replace('-', '')}_2200.meta.json"]
