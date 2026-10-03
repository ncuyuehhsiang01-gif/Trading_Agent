"""所有 LLM 供應商相關程式碼只放在這裡；其他檔案只呼叫 ask_llm()。"""
import os
from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()

MODEL = os.getenv("LLM_MODEL", "gemini-3.5-flash")
_client = genai.Client()  # 自動讀取 GEMINI_API_KEY

_config = types.GenerateContentConfig(
    response_mime_type="application/json",  # 要求只輸出 JSON
    automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),  # 關掉 AFC 警告
)

def ask_llm(prompt: str) -> str:
    """送出 prompt，回傳模型的原始文字。"""
    resp = _client.models.generate_content(model=MODEL, contents=prompt, config=_config)
    return resp.text or ""