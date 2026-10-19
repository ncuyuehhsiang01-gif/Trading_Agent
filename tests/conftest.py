"""全部測試共用：Active Share 檢查不讀使用者電腦上的真實 ETF 持股（data/etf_holdings/），
避免測試結果因當天抓到的持股不同而改變。需要持股資料的測試自行傳入 holdings。"""
import pytest

import config


@pytest.fixture(autouse=True)
def _isolate_etf_holdings(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ETF_HOLDINGS_DIR", str(tmp_path / "_etf_holdings_empty"))
