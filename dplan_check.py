"""A2：D-Plan 檢查。

分工（contracts.md ④）：
- A（本檔）：官方 schema、ID 連號、引用存在、委託對應決策、持股覆蓋、續抱標的、檔名與內容一致
- B（derive_orders.check_numbers）：股數與官方公式一致、action 與持股相符、150 檔內、不超賣、
  檔數、個股上限、現金、posture、現金區間、funding_for、Active Share

所有檢查都回傳「錯誤訊息清單」，空清單代表通過。訊息寫成 LLM 看得懂的完整句子，
並帶出 ID 或股票代號，A6 會直接把訊息交給 LLM 重寫。
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

import jsonschema

from config import DPLAN_SCHEMA_PATH
from dplan_builder import LAYERS, MISSING_MARK

_ROOT = Path(__file__).resolve().parent
_FILENAME = re.compile(r"^D-Plan_(?P<team>.+)_(?P<date>\d{4}-\d{2}-\d{2})\.json$")


# ----------------------------------------------------------------------
# 1. schema
# ----------------------------------------------------------------------

@lru_cache(maxsize=None)
def _validator(schema_path: str) -> jsonschema.protocols.Validator:
    p = Path(schema_path)
    p = p if p.is_absolute() else _ROOT / p
    schema = json.loads(p.read_text(encoding="utf-8"))
    cls = jsonschema.validators.validator_for(schema)
    cls.check_schema(schema)
    return cls(schema)


def check_schema(dplan: dict, schema_path: str = DPLAN_SCHEMA_PATH) -> list[str]:
    """用官方 D-Plan.schema.json（draft 2020-12）做結構驗證。"""
    errs = sorted(_validator(schema_path).iter_errors(dplan), key=lambda e: list(map(str, e.absolute_path)))
    out = []
    for e in errs:
        where = "/".join(str(p) for p in e.absolute_path) or "（最上層）"
        out.append(f"格式錯誤（schema）：{where}：{e.message}")
    return out


# ----------------------------------------------------------------------
# 2. 結構與引用
# ----------------------------------------------------------------------

def _show(ref) -> str:
    """把 renumber_ids 加的標記轉成看得懂的說明。"""
    if isinstance(ref, str) and ref.endswith(MISSING_MARK):
        return f"{ref[:-len(MISSING_MARK)]}（重新編號前的這個 ID 對應不到任何項目）"
    return str(ref)


def _check_ids(dplan: dict) -> list[str]:
    errs = []
    for layer, key, prefix in LAYERS:
        items = dplan.get(layer) or []
        ids = [it.get(key) for it in items]
        dup = sorted({i for i in ids if i is not None and ids.count(i) > 1}, key=str)
        if dup:
            errs.append(f"{layer} 的 ID 重複：{', '.join(map(str, dup))}；同一層內每個 ID 只能出現一次")
        expected = [f"{prefix}{n}" for n in range(1, len(items) + 1)]
        if not dup and ids != expected:
            first = next(n for n, (a, b) in enumerate(zip(ids, expected)) if a != b)
            errs.append(f"{layer} 的 ID 必須從 {prefix}1 開始連號、不跳號、不加前導零："
                        f"第 {first + 1} 筆應為 {expected[first]}，實際為 {ids[first]}")
    return errs


def _check_refs(dplan: dict) -> list[str]:
    errs = []
    ids = {prefix: {it.get(key) for it in dplan.get(layer) or []} for layer, key, prefix in LAYERS}

    def check(owner: str, field: str, refs, prefix: str, target: str, note: str = ""):
        for r in refs or []:
            if r not in ids[prefix]:
                sep = "" if str(owner).endswith("）") else " "
                errs.append(f"{owner}{sep}的 {field} 引用了不存在的 {_show(r)}；{target} 中沒有這個 ID{note}")

    for o in dplan.get("observations") or []:
        check(o.get("obs_id"), "source_ref", o.get("source_ref"), "S", "sources")
    mv = dplan.get("market_view") or {}
    check("market_view", "basis_refs", mv.get("basis_refs"), "O", "observations")
    for inf in dplan.get("inferences") or []:
        check(inf.get("inf_id"), "premise_refs", inf.get("premise_refs"), "O", "observations")
    for d in dplan.get("decisions") or []:
        check(f"{d.get('decision_id')}（{d.get('ticker')}）", "inference_refs", d.get("inference_refs"),
              "I", "inferences", "（沒有推論支撐的孤兒決策會整份拒收）")
    for n in dplan.get("no_trade_decisions") or []:
        check(f"no_trade_decisions 的 {n.get('ticker')}", "reason_refs", n.get("reason_refs"), "I", "inferences")
    for o in dplan.get("orders") or []:
        ref = o.get("decision_ref")
        if ref not in ids["D"]:
            errs.append(f"委託 {o.get('ticker')} {o.get('side')} {o.get('shares')} 股的 decision_ref "
                        f"引用了不存在的 {_show(ref)}；每筆委託都必須對應一筆 decisions")
    return errs


def _check_coverage(dplan: dict, state: dict) -> list[str]:
    errs = []
    held = {str(k) for k, v in (state.get("holdings") or {}).items() if int(v) > 0}
    dec = [str(d.get("ticker")) for d in dplan.get("decisions") or []]
    keep = [str(n.get("ticker")) for n in dplan.get("no_trade_decisions") or []]

    for name, lst in (("decisions", dec), ("no_trade_decisions", keep)):
        dup = sorted({t for t in lst if lst.count(t) > 1})
        if dup:
            errs.append(f"{name} 中同一檔股票出現多次：{', '.join(dup)}；每檔只能寫一筆")
    both = sorted(set(dec) & set(keep))
    if both:
        errs.append(f"{', '.join(both)} 同時出現在 decisions 與 no_trade_decisions；每檔持股只能擇一")
    missing = sorted(held - set(dec) - set(keep))
    if missing:
        errs.append(f"昨日持股中有 {len(missing)} 檔沒有出現在 decisions 或 no_trade_decisions："
                    f"{', '.join(missing)}；每檔持股都必須交代（要調整寫 decisions，不動寫 no_trade_decisions）")
    not_held = sorted(set(keep) - held)
    if not_held:
        errs.append(f"no_trade_decisions 中的 {', '.join(not_held)} 目前沒有持股；"
                    "續抱只能用在現有持股，新買進請寫在 decisions（action=BUY）")
    return errs


def _check_filename(dplan: dict, filename: str) -> list[str]:
    name = Path(filename).name
    m = _FILENAME.match(name)
    if not m:
        return [f"檔名 {name} 不符合 D-Plan_<team_id>_<YYYY-MM-DD>.json"]
    errs = []
    if m["team"] != dplan.get("team_id"):
        errs.append(f"檔名中的隊伍代號 {m['team']} 與內容的 team_id {dplan.get('team_id')} 不一致")
    if m["date"] != dplan.get("trade_date"):
        errs.append(f"檔名中的日期 {m['date']} 與內容的 trade_date {dplan.get('trade_date')} 不一致")
    return errs


def _check_metadata(dplan: dict) -> list[str]:
    meta = dplan.get("agent_metadata") or {}
    start, end = meta.get("run_started_at"), meta.get("run_completed_at")
    if isinstance(start, str) and isinstance(end, str) and end < start:   # 同為 +08:00，可直接比字串
        return [f"agent_metadata 的 run_completed_at（{end}）早於 run_started_at（{start}）"]
    return []


def check_structure(dplan: dict, state: dict, filename: str | None = None) -> list[str]:
    """結構與引用類檢查（不含 B 的 check_numbers 已涵蓋的項目）：

    - ID 從 1 開始連號、不跳號、無前導零、同層不重複
    - 引用存在：source_ref → sources、basis_refs / premise_refs → observations、
      inference_refs / reason_refs → inferences、decision_ref → decisions
      （例：官方反例 D3 引用不存在的 I9 → 孤兒決策）
    - 持股覆蓋：state["holdings"] 的每一檔都出現在 decisions 或 no_trade_decisions（擇一、不重複）
    - no_trade_decisions 只能用在現有持股
    - 有傳 filename 時，檔名中的 team_id、trade_date 須與內容一致
    - run_completed_at 不早於 run_started_at
    """
    return (_check_ids(dplan) + _check_refs(dplan) + _check_coverage(dplan, state)
            + (_check_filename(dplan, filename) if filename else []) + _check_metadata(dplan))


# ----------------------------------------------------------------------
# 3. 完整檢查
# ----------------------------------------------------------------------

def check_dplan(dplan: dict, state: dict, prev_close: dict[str, float],
                filename: str | None = None) -> list[str]:
    """完整檢查 = check_schema + check_structure + derive_orders.check_numbers（重複訊息只留一則）。"""
    errs = check_schema(dplan) + check_structure(dplan, state, filename)
    try:
        import derive_orders
        errs += derive_orders.check_numbers(dplan, state, prev_close)
    except Exception as e:     # 格式壞到無法換算時，仍回報前面的錯誤
        errs.append(f"數字類檢查無法執行（{type(e).__name__}: {e}）；請先修正上面的格式錯誤")
    return list(dict.fromkeys(errs))
