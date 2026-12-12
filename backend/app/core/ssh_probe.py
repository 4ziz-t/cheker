"""Проверка SSH так, как подключается обычный клиент OpenSSH, — без входа на сервер.

Раньше проверка читала только приветствие сервера «SSH-2.0-…». Но ТСПУ часто пропускает
TCP-соединение и это приветствие, а режет трафик дальше: на версии клиента или на обмене
ключами. Тогда настоящий `ssh` молча висит, а проверка показывала «доступно».

Здесь проходим рукопожатие до ответа сервера с его ключом:
  1. TCP-подключение к порту 22;
  2. приветствие сервера (SSH-…);
  3. отправляем свою версию (как у OpenSSH);
  4. ждём KEXINIT сервера;
  5. отправляем свой KEXINIT и ключ curve25519 (KEX_ECDH_INIT);
  6. ждём KEX_ECDH_REPLY — ответ сервера с host-ключом.
Если трафик встаёт или соединение сбрасывается на любом шаге после подключения — это бан.
Если сервер сам вежливо закрыл соединение (нет общих алгоритмов) — данные прошли в обе
стороны, значит доступен.

Модуль без зависимостей; одна и та же копия лежит в Cheker и в агенте T-800.
"""
import os
import socket
import struct
import time

CLIENT_VERSION = b"SSH-2.0-OpenSSH_9.6p1 Ubuntu-3ubuntu13.5\r\n"

MSG_DISCONNECT = 1
MSG_KEXINIT = 20
MSG_KEX_ECDH_INIT = 30
MSG_KEX_ECDH_REPLY = 31

# шаг → как назвать зависание на нём / сброс соединения на нём
RESET_TEXT = {
    "banner": "соединение закрыто до приветствия SSH",
    "version": "соединение сброшено после версии клиента",
    "kex_reply": "соединение сброшено на обмене ключами",
}
STAGE_TEXT = {
    "connect": "TCP не подключается",
    "banner": "нет приветствия SSH",
    "version": "сервер не ответил на версию клиента",
    "kex_reply": "завис на обмене ключами",
}

_KEX = b"curve25519-sha256,curve25519-sha256@libssh.org,ext-info-c,kex-strict-c-v00@openssh.com"
_HOSTKEY = (b"ssh-ed25519,ecdsa-sha2-nistp256,ecdsa-sha2-nistp384,ecdsa-sha2-nistp521,"
            b"rsa-sha2-512,rsa-sha2-256,ssh-rsa")
_CIPHER = b"chacha20-poly1305@openssh.com,aes128-ctr,aes192-ctr,aes256-ctr,aes128-gcm@openssh.com,aes256-gcm@openssh.com"
_MAC = (b"umac-64-etm@openssh.com,umac-128-etm@openssh.com,hmac-sha2-256-etm@openssh.com,"
        b"hmac-sha2-512-etm@openssh.com,hmac-sha1-etm@openssh.com,hmac-sha2-256,hmac-sha2-512,hmac-sha1")
_COMP = b"none,zlib@openssh.com"


class ProbeError(Exception):
    def __init__(self, kind: str, stage: str, detail: str = ""):
        super().__init__(detail or kind)
        self.kind, self.stage, self.detail = kind, stage, detail


def _string(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def _packet(payload: bytes) -> bytes:
    pad = 8 - ((5 + len(payload)) % 8)
    if pad < 4:
        pad += 8
    return struct.pack(">IB", 1 + len(payload) + pad, pad) + payload + os.urandom(pad)


def _kexinit() -> bytes:
    lists = [_KEX, _HOSTKEY, _CIPHER, _CIPHER, _MAC, _MAC, _COMP, _COMP, b"", b""]
    return bytes([MSG_KEXINIT]) + os.urandom(16) + b"".join(_string(x) for x in lists) + b"\x00" + b"\x00" * 4


class _Conn:
    def __init__(self, sock: socket.socket, deadline: float):
        self.sock, self.deadline, self.buf = sock, deadline, b""
        self.stage = "banner"

    def _recv(self) -> bytes:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise ProbeError("timeout", self.stage)
        self.sock.settimeout(left)
        try:
            chunk = self.sock.recv(4096)
        except (socket.timeout, TimeoutError):
            raise ProbeError("timeout", self.stage) from None
        except ConnectionResetError:
            raise ProbeError("reset", self.stage) from None
        except OSError as e:
            raise ProbeError("error", self.stage, e.strerror or str(e)) from None
        if not chunk:
            raise ProbeError("eof", self.stage)
        return chunk

    def send(self, data: bytes) -> None:
        try:
            self.sock.sendall(data)
        except (socket.timeout, TimeoutError):
            raise ProbeError("timeout", self.stage) from None
        except (ConnectionResetError, BrokenPipeError):
            raise ProbeError("reset", self.stage) from None
        except OSError as e:
            raise ProbeError("error", self.stage, e.strerror or str(e)) from None

    def line(self) -> bytes:
        while b"\n" not in self.buf:
            if len(self.buf) > 8192:
                raise ProbeError("no_ssh", self.stage)
            self.buf += self._recv()
        line, self.buf = self.buf.split(b"\n", 1)
        return line.rstrip(b"\r")

    def exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            self.buf += self._recv()
        data, self.buf = self.buf[:n], self.buf[n:]
        return data

    def packet(self) -> bytes:
        length = struct.unpack(">I", self.exact(4))[0]
        if not 5 <= length <= 35000:
            raise ProbeError("bad_packet", self.stage, f"длина пакета {length}")
        data = self.exact(length)
        pad = data[0]
        if pad >= length:
            raise ProbeError("bad_packet", self.stage, "неверное выравнивание")
        return data[1:length - pad]


def probe(ip: str, port: int = 22, timeout: float = 5.0, total: float = 15.0) -> dict:
    """Блокирующая проверка. Возвращает словарь:

    result:  ok | blocked | closed | no_ssh | error
    stage:   на каком шаге остановились (connect, banner, version, kexinit, kex_reply, done)
    text:    по-русски, что случилось
    banner, latency_ms (время TCP-подключения), note.
    """
    started = time.monotonic()
    try:
        sock = socket.create_connection((ip, port), timeout=timeout)
    except (socket.timeout, TimeoutError):
        return {"result": "blocked", "stage": "connect", "reason": "timeout", "text": "таймаут подключения"}
    except ConnectionRefusedError:
        return {"result": "closed", "stage": "connect", "text": "порт закрыт"}
    except OSError as e:
        return {"result": "error", "stage": "connect", "text": f"ошибка сети: {e.strerror or e}"}

    latency = round((time.monotonic() - started) * 1000)
    out: dict = {"latency_ms": latency}
    conn = _Conn(sock, time.monotonic() + total)
    try:
        with sock:
            # 2. приветствие сервера (перед ним сервер может прислать другие строки)
            conn.deadline = min(conn.deadline, time.monotonic() + timeout)
            other = False  # пришло что-то, но не SSH
            for _ in range(20):
                try:
                    line = conn.line()
                except ProbeError as e:
                    if other and e.kind in ("eof", "reset", "timeout"):
                        raise ProbeError("no_ssh", "banner") from None
                    raise
                if line.startswith(b"SSH-"):
                    break
                other = other or bool(line.strip())
            else:
                raise ProbeError("no_ssh", "banner")
            banner = line.decode("ascii", errors="replace")[:120]
            out["banner"] = banner
            if not (banner.startswith("SSH-2.0-") or banner.startswith("SSH-1.99-")):
                return {**out, "result": "ok", "stage": "banner", "text": "SSH отвечает (старая версия протокола)"}

            # 3–4. своя версия → KEXINIT сервера
            conn.deadline = started + total
            conn.stage = "version"
            conn.send(CLIENT_VERSION)
            while True:
                payload = conn.packet()
                if payload and payload[0] == MSG_KEXINIT:
                    break
                if payload and payload[0] == MSG_DISCONNECT:
                    return {**out, "result": "ok", "stage": "version", "text": "SSH отвечает",
                            "note": "сервер закрыл соединение после версии"}
            conn.stage = "kex_reply"

            # 5–6. свой KEXINIT + ключ curve25519 → ответ сервера с host-ключом
            conn.send(_packet(_kexinit()) + _packet(bytes([MSG_KEX_ECDH_INIT]) + _string(os.urandom(32))))
            while True:
                payload = conn.packet()
                if not payload:
                    continue
                if payload[0] == MSG_KEX_ECDH_REPLY:
                    return {**out, "result": "ok", "stage": "done", "text": "SSH отвечает"}
                if payload[0] == MSG_DISCONNECT:
                    # нет общих алгоритмов и т.п. — но данные прошли в обе стороны
                    return {**out, "result": "ok", "stage": "kex_reply", "text": "SSH отвечает",
                            "note": "сервер не принял алгоритмы обмена ключами"}
    except ProbeError as e:
        stage = e.stage
        if e.kind == "no_ssh":
            return {**out, "result": "no_ssh", "stage": stage, "text": "не SSH"}
        if e.kind == "timeout":
            return {**out, "result": "blocked", "stage": stage, "reason": "timeout",
                    "text": STAGE_TEXT.get(stage, "таймаут")}
        if e.kind in ("reset", "eof"):
            # закрыто до приветствия бывает и у самого sshd (MaxStartups, fail2ban) — это отличит
            # контрольная точка в Европе: если и там так же, T-800 считает сервер неработающим, а не баном
            return {**out, "result": "blocked", "stage": stage, "reason": e.kind,
                    "text": RESET_TEXT.get(stage, "соединение сброшено")}
        return {**out, "result": "error", "stage": stage, "text": e.detail or e.kind}
    return {**out, "result": "error", "stage": conn.stage, "text": "неожиданный конец проверки"}
