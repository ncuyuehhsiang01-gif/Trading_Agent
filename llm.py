"""所有 LLM 供應商相關程式碼只放在這裡；其他檔案只呼叫 ask_llm()。

之後換成 Anthropic，只要改寫這個檔案，其他檔案都不用動。
"""
import os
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


def ask_llm(prompt: str) -> str:
    """送出 prompt，回傳模型的原始文字。"""
    global _client
    if _client is None:
        _client = genai.Client()  # 自動讀取 GEMINI_API_KEY
    resp = _client.models.generate_content(model=MODEL, contents=prompt, config=_config)
    return resp.text or ""