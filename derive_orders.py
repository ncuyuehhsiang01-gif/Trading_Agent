"""B3：決策 → 委託換算與數字檢查（介面 ④，A 呼叫、B 提供）。

格式與檢查項目以 contracts.md ④ 為準。目前為 C1 空殼，B3 實作。
"""
from __future__ import annotations


def derive_orders(decisions: list[dict], state: dict, prev_close: dict[str, float]) -> list[dict]:
    """依官方公式把決策換算成委託。

    目標股數 = floor(target_weight × nav ÷ prev_close ÷ 1000) × 1000
    委託股數 = 目標股數 − 現有股數（正 = BUY、負 = SELL）

    decisions：可直接傳 D-Plan 的 decisions，只讀 decision_id、ticker、action、target_weight。
    state：介面 ③ 帳務狀態；prev_close：{代號: T-1 收盤價}。
    回傳 [{"ticker", "side", "shares", "decision_ref"}]，順序同 decisions；換算為 0 股者不產生委託。
    """
    raise NotImplementedError("B3 實作")


def project(state: dict, orders: list[dict], prev_close: dict[str, float]) -> dict:
    """委託後試算（T-1 收盤價、不含費用，與官方 C12 口徑相同）。

    回傳 {"cash_pct", "n_holdings", "weights", "net_flow"}；net_flow = 買進金額 − 賣出金額。
    """
    raise NotImplementedError("B3 實作")


def check_numbers(dplan: dict, state: dict, prev_close: dict[str, float]) -> list[str]:
    """數字類檢查，回傳 LLM 看得懂的錯誤訊息清單；空清單代表通過。

    股數與官方公式一致、不超賣、0 股決策、20–30 檔、個股上限、現金 0–25%、
    posture、target_cash_pct_range、funding_for、Active Share（B6 後加入）。
    """
    raise NotImplementedError("B3 實作")
