"""A2：D-Plan 檢查。

A 負責結構與引用類檢查；數字類檢查（股數、檔數、權重上限、現金區間、posture、funding_for、
Active Share）呼叫 B 的 derive_orders.check_numbers()。

所有檢查都回傳「錯誤訊息清單」，空清單代表通過。訊息寫成 LLM 看得懂的完整句子，
並帶出 ID 或股票代號，例如「D3（2454）的 inference_refs 引用了不存在的 I9」，
A6 會直接把訊息交給 LLM 重寫。

C1 空殼：函式名稱、參數與說明已定案，內容在 A2 實作（目前呼叫會丟出 NotImplementedError）。
"""
from config import DPLAN_SCHEMA_PATH


def check_schema(dplan: dict, schema_path: str = DPLAN_SCHEMA_PATH) -> list[str]:
    """用官方 D-Plan.schema.json（draft 2020-12）做結構驗證。"""
    raise NotImplementedError


def check_structure(dplan: dict, state: dict, filename: str | None = None) -> list[str]:
    """結構與引用類檢查：

    - ID 從 1 開始連號、不跳號、無前導零、同層不重複
    - 引用鏈完整：source_ref → sources、basis_refs / premise_refs → observations、
      inference_refs / reason_refs → inferences、decision_ref / funding_for → decisions
      （例：官方反例 D3 引用不存在的 I9 → 孤兒決策）
    - 每筆 decision 至多一筆 order；每筆 order 都對應一筆 decision
    - 持股覆蓋：state["holdings"] 的每一檔都出現在 decisions 或 no_trade_decisions（擇一、不重複）
    - BUY 只能用在未持有的股票；ADD / TRIM / SELL_ALL 只能用在已持有的股票
    - SELL_ALL 的 target_weight 必須為 0；ticker 必須在 universe.csv 內
    - funding_for 只能出現在 TRIM / SELL_ALL，且指向同一天的 BUY / ADD
    - 有傳 filename 時，檔名中的 team_id、trade_date 須與內容一致
    """
    raise NotImplementedError


def check_dplan(dplan: dict, state: dict, prev_close: dict[str, float],
                filename: str | None = None) -> list[str]:
    """完整檢查 = check_schema + check_structure + derive_orders.check_numbers。"""
    raise NotImplementedError
