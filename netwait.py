"""等網路連上再開始抓資料（B，11/2 A 提出）。

排程把電腦從睡眠喚醒的那一刻，Wi-Fi 常常還沒連上，程式就開始抓資料而全部失敗：
10/30 22:00 晚上收集、10/25 20:48 與 11/01 20:15 的 ETF 持股（etf_weekly）、11/02 08:05 清晨收集（DNS 錯誤）。

用法：
    import netwait
    ok, waited = netwait.wait(300, 15)        # 每 15 秒試一次 DNS，最多等 300 秒
等不到時回傳 ok = False，由呼叫端照原本方式繼續（並在通知寫明），不會 raise。
"""
from __future__ import annotations

import socket
import time

HOSTS = ("openapi.twse.com.tw", "www.tpex.org.tw", "query1.finance.yahoo.com")


def online(hosts=HOSTS) -> bool:
    """任何一個網域查得到 DNS 就算連上。"""
    for h in hosts:
        try:
            socket.getaddrinfo(h, 443)
            return True
        except OSError:
            continue
    return False


def wait(max_sec: float = 300, interval: float = 15, hosts=HOSTS, sleep=None, log=None) -> tuple[bool, float]:
    """最多等 max_sec 秒；回傳（是否連上, 大約等了幾秒）。max_sec ≤ 0 時只檢查一次。"""
    sleep = sleep or time.sleep
    waited = 0.0
    while True:
        if online(hosts):
            return True, waited
        if waited >= max_sec:
            return False, waited
        step = min(interval, max_sec - waited)
        if log:
            log(f"網路還沒連上（已等 {waited:.0f} 秒），{step:.0f} 秒後再試")
        sleep(step)
        waited += step


if __name__ == "__main__":
    ok, sec = wait(log=print)
    print("網路 OK" if ok else f"等 {sec:.0f} 秒仍連不上")
