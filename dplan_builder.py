"""A2：D-Plan 組裝。

把各層內容組成一份符合官方 schema v4.3 的 D-Plan：重新編號 ID、填 agent_metadata、決定檔名並存檔。
組裝只負責「形狀」，不判斷內容是否合規；合規由 dplan_check.check_dplan() 判斷。
"""
from __future__ import annotations

import copy
import json
import os
import subprocess
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import config
from config import OUTPUT_DIR, TEAM_ID

_ROOT = Path(__file__).resolve().parent
_TZ = ZoneInfo(config.TIMEZONE)

# (層, ID 欄位, 前綴)：依這個順序編號
LAYERS = [("sources", "source_id", "S"),
          ("observations", "obs_id", "O"),
          ("inferences", "inf_id", "I"),
          ("decisions", "decision_id", "D")]

# 引用到不存在 ID 時加上的標記（見 renumber_ids）
MISSING_MARK = "#missing"

# 官方 schema 的欄位順序
FIELD_ORDER = ["schema_version", "doc_type", "team_id", "trade_date", "sources", "observations",
               "market_view", "inferences", "decisions", "no_trade_decisions", "orders", "agent_metadata"]


# ----------------------------------------------------------------------
# ID 重新編號
# ----------------------------------------------------------------------

def renumber_ids(dplan: dict) -> dict:
    """把 sources / observations / inferences / decisions 的 ID 依出現順序重新編成
    S1、O1、I1、D1 起的連號（不跳號、無前導零），並同步改寫所有引用欄位：
    source_ref、basis_refs、premise_refs、inference_refs、reason_refs、funding_for、decision_ref。

    回傳新的 dict，不修改輸入。

    引用到不存在的 ID 時保留原值，交給 dplan_check 回報；但如果原值剛好和重新編號後的
    某個新 ID 相同（例如 LLM 用暫時代號 a、b，卻引用了 I2），會加上 `#missing` 標記，
    避免它被誤認成另一筆的引用。
    """
    out = copy.deepcopy(dplan)
    maps: dict[str, dict[str, str]] = {}
    new_ids: dict[str, set] = {}
    for layer, key, prefix in LAYERS:
        mapping: dict[str, str] = {}
        for i, item in enumerate(out.get(layer) or [], start=1):
            old, new = item.get(key), f"{prefix}{i}"
            if old is not None and old not in mapping:     # 重複的舊 ID：引用一律指向第一筆
                mapping[old] = new
            item[key] = new
        maps[prefix] = mapping
        new_ids[prefix] = {f"{prefix}{i}" for i in range(1, len(out.get(layer) or []) + 1)}

    def remap(ref, prefix):
        if ref in maps[prefix]:
            return maps[prefix][ref]
        if ref in new_ids[prefix]:
            return f"{ref}{MISSING_MARK}"
        return ref

    def remap_list(obj, field, prefix):
        if isinstance(obj, dict) and isinstance(obj.get(field), list):
            obj[field] = [remap(r, prefix) for r in obj[field]]

    for o in out.get("observations") or []:
        remap_list(o, "source_ref", "S")
    remap_list(out.get("market_view"), "basis_refs", "O")
    for inf in out.get("inferences") or []:
        remap_list(inf, "premise_refs", "O")
    for d in out.get("decisions") or []:
        remap_list(d, "inference_refs", "I")
        remap_list(d, "funding_for", "D")
    for n in out.get("no_trade_decisions") or []:
        remap_list(n, "reason_refs", "I")
    for o in out.get("orders") or []:
        if "decision_ref" in o:
            o["decision_ref"] = remap(o["decision_ref"], "D")
    return out


# ----------------------------------------------------------------------
# agent_metadata
# ----------------------------------------------------------------------

def _git(*args: str) -> str | None:
    try:
        r = subprocess.run(["git", *args], cwd=_ROOT, capture_output=True, text=True,
                           encoding="utf-8", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def _head_from_files() -> str | None:
    """沒有 git 指令時（例如只裝 GitHub Desktop），直接讀 .git 取目前 commit。"""
    git_dir = _ROOT / ".git"
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head
        ref = head.split(" ", 1)[1].strip()
        ref_file = git_dir / ref
        if ref_file.exists():
            return ref_file.read_text(encoding="utf-8").strip()
        packed = git_dir / "packed-refs"
        for line in packed.read_text(encoding="utf-8").splitlines():
            if line.endswith(" " + ref):
                return line.split(" ", 1)[0]
    except OSError:
        return None
    return None


def get_code_version() -> str:
    """回傳目前程式版本，格式 `git:<commit 前 7 碼>`；已追蹤的檔案有未 commit 的修改時加上 `-dirty`
    （未追蹤的新檔不算，例如放在 repo 裡的 Excel）。

    沒有 git 指令時改讀 .git 檔案（無法判斷是否有未 commit 的修改，不加 `-dirty`）；
    完全讀不到時回傳 `unknown`（run_all 應視為警告）。
    """
    sha = _git("rev-parse", "HEAD")
    if sha:
        dirty = _git("status", "--porcelain", "--untracked-files=no")
        return f"git:{sha[:7]}" + ("-dirty" if dirty else "")
    sha = _head_from_files()
    return f"git:{sha[:7]}" if sha else "unknown"


def _ts(dt: datetime) -> str:
    """台北時間、秒為單位：2026-10-27T07:52:36+08:00。沒有時區的 datetime 視為台北時間。"""
    dt = dt.replace(tzinfo=_TZ) if dt.tzinfo is None else dt.astimezone(_TZ)
    return dt.replace(microsecond=0).isoformat()


def make_agent_metadata(model_version: str,
                        run_started_at: datetime,
                        run_completed_at: datetime | None = None,
                        input_tokens: int | None = None,
                        output_tokens: int | None = None,
                        tool_use_count: int | None = None,
                        model_provider: str | None = None) -> dict:
    """產生 agent_metadata。

    - model_provider 預設取 config.MODEL_PROVIDER（保底版傳 config.FALLBACK_MODEL_PROVIDER）；
      code_version 取 get_code_version()
    - 時間一律轉成台北時間，格式 `2026-10-27T07:52:36+08:00`
    - run_completed_at 為 None 時用現在時間
    - token 與工具次數為 None 時省略該欄位
    """
    meta = {
        "model_provider": model_provider or config.MODEL_PROVIDER,
        "model_version": model_version,
        "run_started_at": _ts(run_started_at),
        "run_completed_at": _ts(run_completed_at or datetime.now(_TZ)),
    }
    for k, v in (("input_tokens", input_tokens), ("output_tokens", output_tokens),
                 ("tool_use_count", tool_use_count)):
        if v is not None:
            meta[k] = int(v)
    meta["code_version"] = get_code_version()
    return meta


# ----------------------------------------------------------------------
# 組裝與存檔
# ----------------------------------------------------------------------

def _date_str(d: date | str) -> str:
    return d.isoformat() if isinstance(d, date) else str(d)


def dplan_filename(trade_date: date | str, team_id: str = TEAM_ID) -> str:
    """回傳 `D-Plan_<team_id>_<YYYY-MM-DD>.json`。"""
    return f"D-Plan_{team_id}_{_date_str(trade_date)}.json"


def build_dplan(trade_date: date | str,
                sources: list[dict],
                observations: list[dict],
                market_view: dict,
                inferences: list[dict],
                decisions: list[dict],
                no_trade_decisions: list[dict],
                orders: list[dict],
                agent_metadata: dict,
                team_id: str = TEAM_ID) -> dict:
    """依 schema 欄位順序組成完整 D-Plan，再呼叫 renumber_ids。

    - sources 可直接傳入介面 ② 的 *.sources.json 內容（沒有 source_id）；沒有 ID 的來源依順序補上。
      observations 要引用這種來源時，請先自行給來源一個暫時 ID。
    - SELL_ALL 決策的 target_weight 一律設為 0。
    - 不修改傳入的物件。
    """
    sources = copy.deepcopy(sources)
    for i, s in enumerate(sources, start=1):
        s.setdefault("source_id", f"S{i}")
    decisions = copy.deepcopy(decisions)
    for d in decisions:
        if d.get("action") == "SELL_ALL":
            d["target_weight"] = 0
    dplan = {
        "schema_version": config.SCHEMA_VERSION,
        "doc_type": "D-Plan",
        "team_id": team_id,
        "trade_date": _date_str(trade_date),
        "sources": sources,
        "observations": copy.deepcopy(observations),
        "market_view": copy.deepcopy(market_view),
        "inferences": copy.deepcopy(inferences),
        "decisions": decisions,
        "no_trade_decisions": copy.deepcopy(no_trade_decisions),
        "orders": copy.deepcopy(orders),
        "agent_metadata": copy.deepcopy(agent_metadata),
    }
    return renumber_ids(dplan)


def save_dplan(dplan: dict, out_dir: str = OUTPUT_DIR) -> str:
    """寫成 UTF-8 JSON（ensure_ascii=False、indent=2），檔名用 dplan_filename()；
    同日重跑覆蓋同一檔名（先寫暫存檔再取代，避免寫到一半的檔案）。回傳檔案路徑。"""
    folder = Path(out_dir)
    folder = folder if folder.is_absolute() else _ROOT / folder
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / dplan_filename(dplan["trade_date"], dplan["team_id"])
    ordered = {k: dplan[k] for k in FIELD_ORDER if k in dplan}
    ordered.update({k: v for k, v in dplan.items() if k not in ordered})
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(ordered, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)
    return str(path)
