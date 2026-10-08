"""A2：D-Plan 組裝。

把各層內容組成一份符合官方 schema v4.2 的 D-Plan：重新編號 ID、填 agent_metadata、決定檔名並存檔。

C1 空殼：函式名稱、參數與說明已定案，內容在 A2 實作（目前呼叫會丟出 NotImplementedError）。
"""
from datetime import date, datetime

from config import OUTPUT_DIR, TEAM_ID


def renumber_ids(dplan: dict) -> dict:
    """把 sources / observations / inferences / decisions 的 ID 依出現順序重新編成
    S1、O1、I1、D1 起的連號（不跳號、無前導零），並同步改寫所有引用欄位：
    source_ref、basis_refs、premise_refs、inference_refs、reason_refs、funding_for、decision_ref。

    回傳新的 dict，不修改輸入。引用到不存在的 ID 時保留原值，交給 dplan_check 回報。
    """
    raise NotImplementedError


def get_code_version() -> str:
    """回傳目前程式版本，格式 `git:<commit 前 7 碼>`；有未 commit 的修改時加上 `-dirty`。
    讀不到 git 時回傳 `unknown`（run_all 應視為警告）。"""
    raise NotImplementedError


def make_agent_metadata(model_version: str,
                        run_started_at: datetime,
                        run_completed_at: datetime | None = None,
                        input_tokens: int | None = None,
                        output_tokens: int | None = None,
                        tool_use_count: int | None = None) -> dict:
    """產生 agent_metadata。

    - model_provider 取 config.MODEL_PROVIDER；code_version 取 get_code_version()
    - 時間一律轉成台北時間，格式 `2026-10-27T07:52:36+08:00`
    - run_completed_at 為 None 時用現在時間
    - token 與工具次數為 None 時省略該欄位
    """
    raise NotImplementedError


def dplan_filename(trade_date: date, team_id: str = TEAM_ID) -> str:
    """回傳 `D-Plan_<team_id>_<YYYY-MM-DD>.json`。"""
    raise NotImplementedError


def build_dplan(trade_date: date,
                sources: list[dict],
                observations: list[dict],
                market_view: dict,
                inferences: list[dict],
                decisions: list[dict],
                no_trade_decisions: list[dict],
                orders: list[dict],
                agent_metadata: dict,
                team_id: str = TEAM_ID) -> dict:
    """依 schema 欄位順序組成完整 D-Plan（schema_version、doc_type、team_id、trade_date、各層），
    再呼叫 renumber_ids。

    sources 可直接傳入介面 ② 的 *.sources.json 內容（沒有 source_id），由這裡補上編號。
    SELL_ALL 決策的 target_weight 一律設為 0。
    """
    raise NotImplementedError


def save_dplan(dplan: dict, out_dir: str = OUTPUT_DIR) -> str:
    """寫成 UTF-8 JSON（ensure_ascii=False、indent=2），檔名用 dplan_filename()；
    同日重跑覆蓋同一檔名。回傳檔案路徑。"""
    raise NotImplementedError
