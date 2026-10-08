"""A3：規則型保底 Agent（不使用 LLM）。

LLM 失敗、驗證重寫 2 次仍不通過，或資料步驟失敗時，用這個 Agent 交出一份一定合規的 D-Plan：
- 第一天（state["holdings"] 為空）：依 universe.csv 順序取前 N 檔（20 ≤ N ≤ 30）等權重 BUY，
  每檔權重 = (1 − 現金目標) ÷ N，並確認換算後股數不為 0、檔數仍在 20–30
- 之後：全數續抱，decisions 為空，每檔持股各寫一筆 no_trade_decisions

C1 空殼：函式名稱、參數與說明已定案，內容在 A3 實作（目前呼叫會丟出 NotImplementedError）。
"""
from datetime import date


def build_fallback(trade_date: date,
                   state: dict,
                   prev_close: dict[str, float],
                   official_sources: list[dict]) -> dict:
    """回傳 dplan_builder.build_dplan 需要的各層：

        {"sources": [...], "observations": [...], "market_view": {...},
         "inferences": [...], "decisions": [...], "no_trade_decisions": [...]}

    - state：介面 ③ 的帳務狀態；prev_close：{代號: 前日收盤價}（介面 ②）
    - official_sources：介面 ② 的 *.sources.json 內容（尚未編號）
    - observations 由程式依官方收盤價產生，事實與來源一定一致
    - orders 不在這裡產生，由 derive_orders.derive_orders() 換算
    """
    raise NotImplementedError
