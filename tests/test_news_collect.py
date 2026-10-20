"""B7 新聞收集（news_collect.py）：離線測試，網路以假函式取代。"""
import json
from datetime import date, datetime
from pathlib import Path

import pytest

import config
import news_collect as nc
from trade_calendar import TZ

FIX = Path(__file__).parent / "fixtures" / "news"
D = date(2026, 10, 20)
FETCHED = "2026-10-20T19:10:00+08:00"


@pytest.fixture
def universe():
    return nc.load_universe()


@pytest.fixture
def news_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "NEWS_DIR", str(tmp_path / "news"))
    monkeypatch.setattr(config, "NEWS_LOG_PATH", str(tmp_path / "news_history.csv"))
    return tmp_path / "news"


def test_roc_date_and_time():
    assert nc.parse_roc_date("1151020") == D
    assert nc.parse_roc_date("115/10/20") == D
    assert nc.parse_roc_date("2026-10-20") == D
    assert nc.parse_roc_date("") is None
    assert nc.parse_hms("143005") == (14, 30, 5)
    assert nc.parse_hms("14:30:05") == (14, 30, 5)
    assert nc.parse_hms("93005") == (9, 30, 5)
    assert nc.parse_hms("") is None


def test_match_codes(universe):
    assert nc.match_codes("台積電（2330）法說會", universe) == ["2330"]
    assert "2330" not in nc.match_codes("成交 23300 億元", universe)


def test_parse_mops(universe):
    recs = json.loads((FIX / "mops_twse.json").read_text(encoding="utf-8"))
    url = "https://openapi.twse.com.tw/v1/opendata/t187ap04_L"
    rows, _ = nc.parse_mops(recs, url, FETCHED, universe, D)
    assert [r["codes"] for r in rows] == [["2330"], ["2454"]]          # 9999 不在標的池 → 略過
    r = rows[0]
    assert list(r.keys()) == nc.FIELDS
    assert r["source"] == "mops" and r["authority"] == "mops" and r["category"] == "重大訊息"
    assert r["published_at"] == "2026-10-20T14:30:05+08:00"
    assert r["title"].startswith("2330 台積電：本公司代子公司")
    assert "<br>" not in r["summary"] and "機器設備" in r["summary"]
    assert r["news_id"] == nc.make_id("mops", r["url"]) and r["url"].startswith(url + "#2330-20261020-143005-")
    assert "符合條款：第20款" in r["notes"]
    r2 = rows[1]
    assert r2["category"] == "澄清報導"
    assert r2["published_at"] == "2026-10-20T00:00:00+08:00"
    assert any("00:00" in n for n in r2["notes"])
    rows_again, _ = nc.parse_mops(recs, url, "2026-10-21T07:30:00+08:00", universe, D)
    assert [x["news_id"] for x in rows_again] == [x["news_id"] for x in rows]   # 重抓 ID 不變


def test_parse_mops_bad_columns(universe):
    with pytest.raises(ValueError):
        nc.parse_mops([{"foo": 1}], "u", FETCHED, universe, D)


def test_parse_rss(universe):
    rows = nc.parse_feed((FIX / "rss.xml").read_text(encoding="utf-8"), "yahoo_tw", FETCHED, universe, D)
    assert len(rows) == 3
    a, b, c = rows
    assert list(a.keys()) == nc.FIELDS
    assert a["authority"] == "media" and a["category"] is None and a["archive_url"] is None
    assert a["published_at"] == "2026-10-20T14:05:00+08:00"          # GMT → 台北
    assert a["codes"] == ["2330"]
    assert a["summary"] == "晶圓代工龍頭 台積電 （2330）本週舉行法說會&外資"
    assert b["published_at"] == "2026-10-20T13:40:00+08:00" and b["codes"] == []
    assert c["published_at"] == "2026-10-20T00:00:00+08:00" and c["notes"]


def test_parse_atom(universe):
    rows = nc.parse_feed((FIX / "atom.xml").read_text(encoding="utf-8"), "udn", FETCHED, universe, D)
    assert len(rows) == 1
    assert rows[0]["url"] == "https://money.udn.com/money/story/1/2"
    assert rows[0]["published_at"] == "2026-10-20T14:00:00+08:00"


def test_summary_limit(universe, monkeypatch):
    monkeypatch.setattr(config, "NEWS_SUMMARY_CHARS", 10)
    assert len(nc.summarize("一二三四五六七八九十十一十二")) == 10


def _fake_network(monkeypatch, fail=()):
    mops = json.loads((FIX / "mops_twse.json").read_text(encoding="utf-8"))
    rss = (FIX / "rss.xml").read_text(encoding="utf-8")
    atom = (FIX / "atom.xml").read_text(encoding="utf-8")
    monkeypatch.setattr(config, "NEWS_MOPS_URLS", {"上市": ("https://mops/L",), "上櫃": ("https://mops/O",)})
    monkeypatch.setattr(config, "NEWS_FEEDS", [("yahoo_tw", "https://rss"), ("udn", "https://atom"),
                                               ("cna", "https://cna")])
    monkeypatch.setattr(nc, "now_taipei", lambda: datetime(2026, 10, 20, 19, 10, tzinfo=TZ))

    def fj(url):
        if url in fail:
            raise RuntimeError("HTTP 404")
        return mops if url.endswith("/L") else []

    def ft(url):
        if url in fail:
            raise RuntimeError("HTTP 403")
        return {"https://rss": rss, "https://atom": atom, "https://cna": "<rss><channel></channel></rss>"}[url]

    monkeypatch.setattr(nc, "fetch_json", fj)
    monkeypatch.setattr(nc, "fetch_text", ft)


def test_build_appends_and_dedups(news_dir, monkeypatch):
    _fake_network(monkeypatch)
    res = nc.build()
    assert res["ok"] and res["missing"] == []
    assert res["n_new"] == 2 + 3 + 1 and res["n_total"] == 6
    path = news_dir / "2026-10-20.jsonl"
    assert res["files"] == [str(path)]
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
    assert all(list(r.keys()) == nc.FIELDS for r in rows)
    # Yahoo 與經濟日報「台股收盤上漲 120 點」標題＋摘要完全相同 → 後者 dup_of 前者
    same = [r for r in rows if r["title"] == "台股收盤上漲 120 點"]
    assert len(same) == 2 and same[0]["dup_of"] is None and same[1]["dup_of"] == same[0]["news_id"]
    # 再抓一次：全部已收過 → 不重複寫入
    res2 = nc.build()
    assert res2["n_new"] == 0 and res2["n_total"] == 6
    assert (Path(config.NEWS_LOG_PATH)).exists()


def test_build_next_day_skips_seen(news_dir, monkeypatch):
    _fake_network(monkeypatch)
    nc.build()
    res = nc.build(date(2026, 10, 21))           # 隔天清晨抓到同樣的新聞 → 不重複
    assert res["n_new"] == 0 and res["files"] == []


def test_build_source_failure_isolated(news_dir, monkeypatch):
    _fake_network(monkeypatch, fail=("https://mops/O", "https://cna"))
    res = nc.build()
    assert not res["ok"]
    assert res["missing"] == ["mops:上櫃", "cna"]
    assert res["n_new"] == 6                     # 其他來源照常寫入
    assert any("HTTP 404" in n for n in res["notes"])


def test_mops_url_fallback(monkeypatch):
    monkeypatch.setattr(config, "NEWS_MOPS_URLS", {"上櫃": ("https://a", "https://b")})

    def fj(url):
        if url == "https://a":
            raise RuntimeError("404")
        return [{"x": 1}]

    monkeypatch.setattr(nc, "fetch_json", fj)
    assert nc.fetch_mops("上櫃") == ("https://b", [{"x": 1}])


def test_read_skips_broken_line(news_dir):
    news_dir.mkdir(parents=True)
    (news_dir / "2026-10-20.jsonl").write_text('{"news_id": "a:1", "title": "t", "summary": ""}\n{"news_id": "b', encoding="utf-8")
    assert [r["news_id"] for r in nc.read_news(D)] == ["a:1"]
