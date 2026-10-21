"""所有 LLM 供應商相關程式碼只放在這裡；其他檔案只呼叫 ask_llm() 或 ask()。

- ask_llm(prompt) -> str：原本的介面（B13 新聞評分、B15 ETF 說明文件使用），行為不變
- ask(prompt, temperature=0.0) -> LLMReply：A6 使用；固定 temperature 與 seed，回傳文字、模型與 token 數
換供應商或模型只改這個檔案（或 .env 的 LLM_MODEL）；改了要通知 B。
"""
import os
from dataclasses import dataclass

from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()

MODEL = os.getenv("LLM_MODEL", "gemini-3.6-flash")

_client = None   # 第一次呼叫時才建立（key 缺少時不會讓整個程式在 import 階段就崩潰）

_config = types.GenerateContentConfig(
    response_mime_type="application/json",  # 要求只輸出 JSON
    automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),  # 關掉 AFC 警告
)


def _get_client():
    global _client
    if _client is None:
        _client = genai.Client()  # 自動讀取 GEMINI_API_KEY
    return _client


def ask_llm(prompt: str) -> str:
    """送出 prompt，回傳模型的原始文字。"""
    resp = _get_client().models.generate_content(model=MODEL, contents=prompt, config=_config)
    return resp.text or ""


@dataclass
class LLMReply:
    text: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None


def ask(prompt: str, *, temperature: float = 0.0, seed: int | None = 0, json_mode: bool = True,
        timeout_sec: float | None = 180) -> LLMReply:
    """送出 prompt（固定 temperature 與 seed，方便抽檢重跑），回傳文字、模型名稱與 token 數。

    timeout_sec：單次呼叫的時間上限（逾時丟例外，A6 改走評分引擎，不會拖過收件時間）。
    """
    cfg = types.GenerateContentConfig(
        temperature=temperature, seed=seed,
        http_options=types.HttpOptions(timeout=int(timeout_sec * 1000)) if timeout_sec else None,
        response_mime_type="application/json" if json_mode else None,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    resp = _get_client().models.generate_content(model=MODEL, contents=prompt, config=cfg)
    um = getattr(resp, "usage_metadata", None)
    return LLMReply(text=resp.text or "", model=MODEL,
                    input_tokens=getattr(um, "prompt_token_count", None),
                    output_tokens=getattr(um, "candidates_token_count", None))