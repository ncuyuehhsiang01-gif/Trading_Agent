from dotenv import load_dotenv
import os

load_dotenv()
key = os.getenv("GEMINI_API_KEY")
print("1. Gemini key：", "OK " + key[:8] + "..." if key else "讀不到 key")

import pandas as pd
import yfinance as yf
print("2. 套件匯入 OK，pandas", pd.__version__)

px = yf.download("2330.TW", period="5d", auto_adjust=True, progress=False)
print("3. yfinance 抓台積電：", "OK" if not px.empty else "抓不到資料")
print(px["Close"].tail(2))

from google import genai
client = genai.Client()   # 自動讀取 GEMINI_API_KEY
resp = client.models.generate_content(
    model="gemini-3.5-flash",
    contents="只回覆兩個字：成功",
)
print("4. Gemini API：", resp.text)