"""A6：LLM 決策來源（run_all 的 "llm"；方案 b'，10/21 規格）。

流程（一次呼叫版 single）：
1. 底稿：scoring_engine.build(save=False)（選股、權重、股數、posture、現金區間全部由程式決定）
2. 組 prompt（prompts/dplan_narrative.md）：事實、市場判斷、要改寫的推論、當日新買進
   改寫範圍依 params/strategy.yaml 的 llm.rewrite：market_view、industry（子產業推論）、trade（當天買賣減碼的個股）；
   續抱共用推論維持程式敘述
3. 呼叫 llm.ask（temperature 0、seed 0）；依「模型＋提示詞全文」雜湊快取，抽檢重跑得到同一份輸出
4. 檢查回覆：只改文字、引用的事實編號要存在、數字只能照抄（不在原文或引用事實中的數字 → 該段不採用）、
   否決 ≤ llm.veto_max 檔且只限當日新買進（BUY）
5. 有否決 → scoring_engine.build(exclude=否決, save=False) 重跑配置遞補；重跑失敗就不否決
6. 存分數與持股紀錄（採用的版本），回傳共同格式；model_provider = config.MODEL_PROVIDER、model_version = 實際模型

失敗處理：llm.mode = off、LLM 呼叫失敗、回覆不是 JSON → raise SourceUnavailable，run_all 改走 scoring（保底 1）。
每次呼叫的 prompt、回覆、模型、token 數存 config.LLM_LOG_DIR（審查證據）。
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

import config
import scoring
import scoring_engine

AGENT_NAME = "llm"
_ROOT = Path(__file__).resolve().parent
DEFAULTS = {"mode": "off", "shadow": "off", "veto_max": 3, "rewrite": ["market_view", "industry", "trade"]}
LOGIC_MAX = 1000
LOGIC_MIN = 20           # 官方 schema：inference 與 market_view 的 logic 至少 20 字
EXTRA_MAX = 200
TRIAL_MARK = "以 T-1 收盤價試算"
FREE_INT_MAX = 30          # 30 以下、不帶 % 的整數（天數、檔數、名次）不檢查


def _unavailable(msg: str):
    """回傳 run_all 實際在用的 SourceUnavailable。直接執行 `python run_all.py` 時 run_all 是 __main__，
    `import run_all` 會載入第二份模組、例外類別不同，run_all 抓不到 → 印 Traceback 並顯示「失敗」（10/23 前的外觀問題）。"""
    import sys
    cls = getattr(sys.modules.get("__main__"), "SourceUnavailable", None)
    if not (isinstance(cls, type) and issubclass(cls, Exception)):
        import run_all
        cls = run_all.SourceUnavailable
    return cls(msg)


def _p(rel) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else _ROOT / p


def llm_config(P) -> dict:
    cfg = dict(DEFAULTS)
    cfg.update(P.strategy.get("llm") or {})
    for k in ("mode", "shadow"):          # YAML 的 off 會讀成 False
        if cfg[k] is False or cfg[k] is None:
            cfg[k] = "off"
    return cfg


# ----------------------------------------------------------------------
# LLM 呼叫（測試會替換 call_llm 與 model_name）
# ----------------------------------------------------------------------

def model_name() -> str:
    import llm
    return llm.MODEL


def call_llm(prompt: str) -> dict:
    import llm
    r = llm.ask(prompt, timeout_sec=config.LLM_TIMEOUT_SEC)
    return {"text": r.text, "model": r.model, "input_tokens": r.input_tokens, "output_tokens": r.output_tokens}


def prompt_template() -> str:
    return _p(config.LLM_PROMPT_PATH).read_text(encoding="utf-8")


def prompt_version(template: str) -> str:
    return "sha256:" + hashlib.sha256(template.encode("utf-8")).hexdigest()[:12]


def cache_path(prompt: str, model: str) -> Path:
    key = hashlib.sha256(f"{model}\n{prompt}".encode("utf-8")).hexdigest()
    return _p(config.LLM_CACHE_DIR) / f"{key}.json"


def cached_call(prompt: str, model: str) -> tuple[dict, bool]:
    p = cache_path(prompt, model)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8")), True
        except (OSError, json.JSONDecodeError):
            pass
    reply = call_llm(prompt)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(reply, ensure_ascii=False), encoding="utf-8")
    return reply, False


def write_log(run, record: dict) -> str | None:
    try:
        d = _p(config.LLM_LOG_DIR)
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{run.trade_date.isoformat()}_{datetime.now():%H%M%S}_{record.get('attempt', 0)}.json"
        p.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        return str(p)
    except OSError:
        return None


# ----------------------------------------------------------------------
# 組 prompt
# ----------------------------------------------------------------------

def rewrite_targets(plan: dict, cfg: dict) -> list[dict]:
    scope = set(cfg.get("rewrite") or [])
    pref = ()
    if "industry" in scope:
        pref += ("I_ind_",)
    if "trade" in scope:
        pref += ("I_buy_", "I_sell_", "I_trim_")
    return [i for i in plan["inferences"] if pref and str(i["inf_id"]).startswith(pref)]


def _mv_split(logic: str) -> tuple[str, str]:
    """程式版市場判斷 → (前段敘述, 試算段)；試算段一律由程式接在 LLM 文字後面。"""
    k = logic.find(TRIAL_MARK)
    return (logic, "") if k < 0 else (logic[:k].rstrip("；，。 "), logic[k:])


def prompt_fact_ids(plan: dict, targets: list[dict]) -> set[str]:
    """只送有被引用的事實（省 token）：要改寫的推論、市場判斷、當日新買進的推論所引用的事實。"""
    ids = set(plan["market_view"].get("basis_refs") or [])
    for t in targets:
        ids |= set(t.get("premise_refs") or [])
    inf_refs = {i["inf_id"]: i.get("premise_refs") or [] for i in plan["inferences"]}
    for d in plan["decisions"]:
        if d["action"] == "BUY":
            for iid in d.get("inference_refs") or []:
                ids |= set(inf_refs.get(iid, []))
    return ids


def build_prompt(plan: dict, cfg: dict, targets: list[dict], feedback: dict | None, template: str) -> str:
    keep = prompt_fact_ids(plan, targets)
    facts = "\n".join(f"{o['obs_id']}｜{o['topic']}｜{o['statement']}" for o in plan["observations"]
                      if o["obs_id"] in keep)
    head, tail = _mv_split(plan["market_view"]["logic"])
    mv = (f"regime = {plan['market_view'].get('regime')}；stance = {plan['market_view'].get('stance')}；"
          f"引用 {', '.join(plan['market_view'].get('basis_refs') or [])}\n{head}")
    infs = json.dumps([{"inf_id": i["inf_id"], "conclusion": i["conclusion"], "premise_refs": i["premise_refs"],
                        "logic": i["logic"]} for i in targets], ensure_ascii=False, indent=1)
    buys = [d for d in plan["decisions"] if d["action"] == "BUY"]
    buy_txt = "\n".join(f"- {d['ticker']}（推論 {', '.join(d['inference_refs'])}）" for d in buys) or "（今天沒有新買進）"
    fb = ""
    if feedback and feedback.get("errors"):
        fb = ("\n## 上一版未通過檢查（請修正後重寫；錯誤訊息中的 S／O／I 編號是重新編號後的，請對照內容）\n\n"
              + "\n".join(f"- {e}" for e in feedback["errors"][:10]) + "\n")
    mv_max = max(100, LOGIC_MAX - len(tail) - 1)
    out = template
    for k, v in {"{facts}": facts, "{market_view}": mv, "{inferences}": infs, "{buys}": buy_txt,
                 "{feedback}": fb, "{veto_max}": str(cfg["veto_max"]), "{logic_max}": str(LOGIC_MAX),
                 "{mv_max}": str(mv_max)}.items():
        out = out.replace(k, v)
    return out


# ----------------------------------------------------------------------
# 檢查回覆
# ----------------------------------------------------------------------

_NUM = re.compile(r"[-+−]?\d[\d,]*(?:\.\d+)?%?")


def _norm(tok: str) -> str:
    t = tok.replace(",", "").replace("−", "-").lstrip("+")
    if t.startswith("-"):
        t = t[1:]
    return t


def numbers_ok(text: str, source: str) -> list[str]:
    """text 中不在 source 裡的數字（忽略千分位、正負號；30 以下的整數不檢查）。"""
    have = {_norm(t) for t in _NUM.findall(source)}
    have |= {h.rstrip("%") for h in have}
    bad = []
    for t in _NUM.findall(text):
        n = _norm(t)
        if not n.endswith("%") and "." not in n and n.isdigit() and int(n) <= FREE_INT_MAX:
            continue
        if n not in have and n.rstrip("%") not in have:
            bad.append(t)
    return bad


def parse_reply(text: str) -> dict:
    s = (text or "").strip()
    if s.startswith("```"):
        s = s.strip("`")
        s = s[s.find("{"):]
    try:
        obj = json.loads(s)
    except json.JSONDecodeError:
        a, b = s.find("{"), s.rfind("}")
        if a < 0 or b <= a:
            raise ValueError("回覆不是 JSON")
        obj = json.loads(s[a:b + 1])
    if not isinstance(obj, dict):
        raise ValueError("回覆不是 JSON 物件")
    return obj


def _obs_text(plan: dict, refs) -> str:
    st = {o["obs_id"]: o["statement"] for o in plan["observations"]}
    return " ".join(st.get(r, "") for r in refs)


def _str(x) -> str | None:
    return x.strip() if isinstance(x, str) and x.strip() else None


def check_vetoes(reply: dict, base: dict, cfg: dict, notes: list[str]) -> dict[str, dict]:
    buys = {d["ticker"] for d in base["decisions"] if d["action"] == "BUY"}
    obs_ids = {o["obs_id"] for o in base["observations"]}
    out: dict[str, dict] = {}
    for v in reply.get("vetoes") or []:
        if not isinstance(v, dict):
            continue
        c, reason = str(v.get("ticker") or ""), _str(v.get("reason"))
        refs = [r for r in (v.get("refs") or []) if r in obs_ids]
        if c not in buys:
            notes.append(f"LLM 否決 {c} 不採用：不是當日新買進（只能否決 BUY）")
        elif not reason or len(reason) > EXTRA_MAX:
            notes.append(f"LLM 否決 {c} 不採用：理由空白或超過 {EXTRA_MAX} 字")
        elif not refs:
            notes.append(f"LLM 否決 {c} 不採用：沒有引用存在的事實編號")
        elif bad := numbers_ok(reason, _obs_text(base, refs) + " " + _logic_of(base, c)):
            notes.append(f"LLM 否決 {c} 不採用：理由中的數字 {', '.join(bad[:3])} 不在引用事實中")
        elif len(out) >= int(cfg["veto_max"]):
            notes.append(f"LLM 否決 {c} 不採用：超過每日上限 {cfg['veto_max']} 檔")
        else:
            out[c] = {"reason": reason, "refs": refs}
    return out


def _logic_of(plan: dict, code: str) -> str:
    return " ".join(i["logic"] for i in plan["inferences"] if str(i["inf_id"]).endswith(f"_{code}"))


def apply_rewrites(plan: dict, reply: dict, targets_base: dict[str, dict], cfg: dict, notes: list[str]) -> int:
    """把通過檢查的改寫套用到 plan（就地修改）；回傳採用的推論段數。"""
    obs_ids = {o["obs_id"] for o in plan["observations"]}
    by_id = {i["inf_id"]: i for i in plan["inferences"]}
    n = 0
    for r in reply.get("inferences") or []:
        if not isinstance(r, dict):
            continue
        iid, logic = r.get("inf_id"), _str(r.get("logic"))
        inf, base = by_id.get(iid), targets_base.get(iid)
        if inf is None or base is None:
            notes.append(f"LLM 改寫 {iid} 不採用：不在可改寫的推論中")
            continue
        if inf["conclusion"] != base["conclusion"]:
            notes.append(f"LLM 改寫 {iid} 不採用：否決遞補後結論已改變")
            continue
        if not logic or not LOGIC_MIN <= len(logic) <= LOGIC_MAX:
            notes.append(f"LLM 改寫 {iid} 不採用：長度須在 {LOGIC_MIN}–{LOGIC_MAX} 字")
            continue
        add = [x for x in (r.get("add_refs") or []) if isinstance(x, str) and x in obs_ids]
        refs = list(dict.fromkeys(list(inf["premise_refs"]) + add))[:10]
        ce = _str(r.get("counter_evidence"))
        source = " ".join([inf["logic"], inf["conclusion"], _obs_text(plan, refs)])
        bad = numbers_ok(logic + " " + (ce or ""), source)
        if bad:
            notes.append(f"LLM 改寫 {iid} 不採用：數字 {', '.join(bad[:3])} 不在程式推論或引用事實中")
            continue
        inf["logic"], inf["premise_refs"] = logic, refs
        if ce and len(ce) <= EXTRA_MAX:
            inf["counter_evidence"] = ce
        n += 1
    return n


def apply_market_view(plan: dict, reply: dict, cfg: dict, notes: list[str]) -> bool:
    if "market_view" not in set(cfg.get("rewrite") or []):
        return False
    text = _str(reply.get("market_view_logic"))
    if not text:
        return False
    if len(text) < LOGIC_MIN:
        notes.append(f"LLM 市場判斷不採用：少於 {LOGIC_MIN} 字")
        return False
    mv = plan["market_view"]
    head, tail = _mv_split(mv["logic"])
    new = text.rstrip("；，。 ") + ("。" + tail if tail else "")
    if len(new) > LOGIC_MAX:
        notes.append("LLM 市場判斷不採用：加上試算段後超過 1000 字")
        return False
    if bad := numbers_ok(text, mv["logic"] + " " + _obs_text(plan, mv.get("basis_refs") or [])):
        notes.append(f"LLM 市場判斷不採用：數字 {', '.join(bad[:3])} 不在程式版本或引用事實中")
        return False
    mv["logic"] = new
    return True


# ----------------------------------------------------------------------
# 決策來源
# ----------------------------------------------------------------------

def build(run, feedback: dict | None = None, *, P=None, base_kwargs: dict | None = None) -> dict:
    """run_all 的 llm 來源本體；測試可傳入 P 與 base_kwargs（scores、etf_holdings 等給 scoring_engine.build）。"""
    P = P or scoring.load_params()
    cfg = llm_config(P)
    if cfg["mode"] == "off":
        raise _unavailable("params/strategy.yaml 的 llm.mode = off（不用 LLM，改走評分引擎）")
    notes: list[str] = []
    if cfg["mode"] == "tools":
        notes.append("llm.mode = tools：工具版尚未實作，改用一次呼叫版")
    kw = dict(base_kwargs or {})
    base = scoring_engine.build(run, P=P, save=False, **kw)
    targets = rewrite_targets(base, cfg)
    template = prompt_template()
    pv = prompt_version(template)
    prompt = build_prompt(base, cfg, targets, feedback, template)
    model = model_name()
    record = {"trade_date": run.trade_date.isoformat(), "attempt": (feedback or {}).get("attempt", 0),
              "model": model, "prompt_version": pv, "prompt": prompt}
    try:
        reply, hit = cached_call(prompt, model)
    except Exception as e:  # noqa: BLE001  任何呼叫錯誤（額度、網路、逾時）都改走 scoring
        record["error"] = f"{type(e).__name__}: {str(e)[:300]}"
        write_log(run, record)
        raise _unavailable(f"LLM 呼叫失敗（{type(e).__name__}）：{str(e)[:200]}")
    record.update({"reply": reply.get("text"), "cache_hit": hit, "input_tokens": reply.get("input_tokens"),
                   "output_tokens": reply.get("output_tokens")})
    try:
        parsed = parse_reply(reply.get("text") or "")
    except ValueError as e:
        record["error"] = str(e)
        write_log(run, record)
        cache_path(prompt, model).unlink(missing_ok=True)     # 壞掉的回覆不留在快取
        raise _unavailable(f"LLM 回覆無法解析：{e}")

    vetoes = check_vetoes(parsed, base, cfg, notes)
    plan = base
    if vetoes:
        try:
            plan = scoring_engine.build(run, P=P, save=False, **dict(kw, scores=copy.deepcopy(base["_scores"])),
                                        exclude=set(vetoes))
        except Exception as e:  # noqa: BLE001  遞補失敗（例如候選不足）→ 不否決
            notes.append(f"LLM 否決 {'、'.join(vetoes)} 後重跑配置失敗（{str(e)[:120]}），改為不否決")
            vetoes, plan = {}, base
        else:
            plan["_scores_computed"] = base.get("_scores_computed")
    targets_base = {i["inf_id"]: i for i in copy.deepcopy(targets)}
    n_inf = apply_rewrites(plan, parsed, targets_base, cfg, notes)
    mv_ok = apply_market_view(plan, parsed, cfg, notes)
    obs_ids = {o["obs_id"] for o in plan["observations"]}
    for c, v in vetoes.items():
        refs = [r for r in v["refs"] if r in obs_ids] or list(plan["market_view"]["basis_refs"])
        plan["inferences"].append({
            "inf_id": f"I_veto_{c}", "premise_refs": refs[:10],
            "logic": (f"審視當日新買進後否決 {c}：{v['reason']}。否決只限當日新買進、不新增標的，"
                      f"名額依配置規則由同子產業下一順位或其他主力子產業遞補")[:LOGIC_MAX],
            "conclusion": f"{c} 今日不買進", "counter_evidence": None})
    record.update({"vetoes": vetoes, "n_rewritten": n_inf, "market_view_rewritten": mv_ok, "notes": notes})
    log = write_log(run, record)
    scoring_engine.save_artifacts(plan)
    notes.insert(0, f"LLM（{model}，prompt {pv}{'，快取' if hit else ''}）：改寫推論 {n_inf}／{len(targets)} 段、"
                    f"市場判斷{'已改寫' if mv_ok else '維持程式版本'}、否決 {len(vetoes)} 檔"
                    + (f"（{'、'.join(vetoes)}）" if vetoes else "") + (f"；紀錄 {log}" if log else ""))
    plan["notes"] = notes + list(plan.get("notes") or [])
    plan.update({"agent": AGENT_NAME, "model_provider": config.MODEL_PROVIDER, "model_version": model,
                 "input_tokens": None if hit else reply.get("input_tokens"),
                 "output_tokens": None if hit else reply.get("output_tokens")})
    return plan


def decide(run, feedback: dict | None = None) -> dict:
    """run_all 的決策來源介面。"""
    return build(run, feedback)
