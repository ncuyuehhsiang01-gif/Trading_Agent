"""全部測試共用：Active Share 檢查不讀使用者電腦上的真實 ETF 持股（data/etf_holdings/），
避免測試結果因當天抓到的持股不同而改變。需要持股資料的測試自行傳入 holdings。"""
import pytest

import config


@pytest.fixture(autouse=True)
def _isolate_etf_holdings(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ETF_HOLDINGS_DIR", str(tmp_path / "_etf_holdings_empty"))


@pytest.fixture(autouse=True)
def _no_real_llm(tmp_path, monkeypatch):
    """A6：測試一律不呼叫真的 LLM（不花額度、結果固定）；LLM 快取與紀錄寫到暫存資料夾。
    需要 LLM 回覆的測試自行 monkeypatch agent_llm.call_llm。"""
    monkeypatch.setattr(config, "LLM_CACHE_DIR", str(tmp_path / "_llm_cache"))
    monkeypatch.setattr(config, "LLM_LOG_DIR", str(tmp_path / "_llm_logs"))
    try:
        import agent_llm
    except ImportError:
        return

    def _blocked(prompt):
        raise RuntimeError("測試中不呼叫真的 LLM（請 monkeypatch agent_llm.call_llm）")
    monkeypatch.setattr(agent_llm, "call_llm", _blocked)
    monkeypatch.setattr(agent_llm, "model_name", lambda: "test-model")
