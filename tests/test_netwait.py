"""netwait：等網路（不需真的網路）。"""
import socket

import netwait


def test_wait_succeeds_after_retries(monkeypatch):
    calls = {"n": 0}

    def fake(host, port):
        calls["n"] += 1
        if calls["n"] < 7:                      # 前 2 輪（每輪 3 個網域）都失敗
            raise socket.gaierror("no dns")
        return []
    monkeypatch.setattr(netwait.socket, "getaddrinfo", fake)
    slept, msgs = [], []
    ok, waited = netwait.wait(60, 15, sleep=slept.append, log=msgs.append)
    assert ok and waited == 30 and slept == [15, 15] and len(msgs) == 2


def test_wait_gives_up(monkeypatch):
    monkeypatch.setattr(netwait, "online", lambda hosts=netwait.HOSTS: False)
    slept = []
    ok, waited = netwait.wait(40, 15, sleep=slept.append)
    assert not ok and waited == 40 and slept == [15, 15, 10]


def test_zero_wait_checks_once(monkeypatch):
    monkeypatch.setattr(netwait, "online", lambda hosts=netwait.HOSTS: True)
    assert netwait.wait(0, 15, sleep=lambda s: 1 / 0) == (True, 0.0)
