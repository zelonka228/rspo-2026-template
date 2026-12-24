"""Рамка повідомлення: як відділити одне повідомлення від наступного в потоці TCP.

Формат: 4 байти довжини (big-endian) + JSON у UTF-8.

    nadislaty(sock, {"dia": "stan"})
    vidpovid = otrymaty(sock)

`nadislaty` написано правильно. `otrymaty` — **наївно**, як пишуть у першому
прикладі з інтернету, і саме її ви виправляєте на кроці 1.
Перевірка: `python perevirka_ramky.py`.

Цей файл імпортують `koordynator.py`, `pratsivnyk.py` і `sposterigach.py`.
Брокер має власну рамку й від цього файлу не залежить.
"""

import json
import os
import socket
import struct
import time

HOST = os.environ.get("BROKER_HOST", "127.0.0.1")   # у контейнерах — ім'я служби брокера


def nadislaty(sock, obj):
    """Повідомлення = довжина (4 байти) + сам JSON. sendall, а не send: send може
    відправити лише частину й повернути, скільки встиг."""
    dani = json.dumps(obj, ensure_ascii=False).encode()
    sock.sendall(struct.pack(">I", len(dani)) + dani)


def otrymaty_rivno(sock, n):
    """Прочитати з сокета рівно n байтів. recv повертає стільки, скільки вже прийшло,
    а не скільки просили, тому читаємо в циклі, доки не набереться n."""
    chastyny = []
    zalyshylos = n
    while zalyshylos:
        shmat = sock.recv(zalyshylos)
        if not shmat:
            raise ConnectionError("з'єднання закрито посеред повідомлення")
        chastyny.append(shmat)
        zalyshylos -= len(shmat)
    return b"".join(chastyny)


def otrymaty(sock):
    """Одне повідомлення: спершу 4 байти довжини, потім рівно стільки байтів JSON."""
    dlyna = struct.unpack(">I", otrymaty_rivno(sock, 4))[0]
    return json.loads(otrymaty_rivno(sock, dlyna).decode())


# --------------------------------------------------------- зручні обгортки

def pidkliuchytys(port, taimaut=None):
    sock = socket.create_connection((HOST, port), timeout=taimaut)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return sock


def pidkliuchytys_chekaty(port, krok=0.2):
    """Під'єднатись до брокера; якщо його ще нема (перезапускається), пробувати знову."""
    while True:
        try:
            return pidkliuchytys(port)
        except OSError:
            time.sleep(krok)


def zapyt(sock, obj):
    """Надіслати запит і дочекатись відповіді — синхронно, як RPC."""
    nadislaty(sock, obj)
    return otrymaty(sock)
