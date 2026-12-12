"""Автоустановка агента T-800 (check-ip) на сервер в России по SSH.

Что делает (пароль используется только на время установки и нигде не сохраняется):
  1. подключается к серверу по SSH (root + пароль);
     если там уже работает агент (контейнер ipcheck-api) и он отвечает по HTTPS с его ключом —
     просто сохраняет локацию, ничего не переустанавливая (кроме «Переустановить»);
  2. проверяет, что порты 80 и 443 свободны (их займёт Caddy агента);
  3. ставит Docker и Docker Compose, если их нет (get.docker.com, при неудаче — пакеты apt/dnf/yum);
  4. сам создаёт файлы агента в /opt/cheker-t800 — из копии внутри Cheker (app/t800_agent/files),
     с GitHub ничего не скачивается; .env с доменом <ip>.nip.io и новым API-ключом;
  5. открывает 80/443 в ufw/firewalld, если они включены;
  6. запускает docker compose up -d --build (если Docker Hub не отвечает — пробует зеркало mirror.gcr.io);
  7. ждёт, пока Caddy получит сертификат на https://<ip>.nip.io, и проверяет API-ключ.
"""
import asyncio
import ipaddress
import logging
import re
import secrets
import time
from pathlib import Path

import asyncssh
import httpx

from app.core import t800_store
from app.core.database import SessionLocal
from app.core.http import get_http

log = logging.getLogger(__name__)

AGENT_DIR = Path(__file__).resolve().parent.parent / "t800_agent" / "files"
REMOTE_DIR = "/opt/cheker-t800"
# имя на сервере ← имя в копии агента (dot-файлы в копии хранятся без точки)
RENAMES = {"dockerignore.txt": ".dockerignore"}

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\r")
_running: dict[str, asyncio.Task] = {}


class InstallError(Exception):
    pass


def validate_host(host: str) -> str:
    try:
        addr = ipaddress.IPv4Address(host.strip())
    except ValueError as e:
        raise ValueError("Укажите IPv4-адрес сервера, например 77.105.144.89") from e
    if not addr.is_global:
        raise ValueError("Адрес должен быть публичным (не локальным)")
    return str(addr)


def nip_domain(ip: str) -> str:
    return f"{ip}.nip.io"


def is_running(loc_id: str) -> bool:
    task = _running.get(loc_id)
    return bool(task and not task.done())


def agent_files() -> dict[str, str]:
    """Файлы агента: путь на сервере (относительно REMOTE_DIR) → содержимое (всегда LF)."""
    files = {}
    for path in sorted(AGENT_DIR.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            rel = path.relative_to(AGENT_DIR).as_posix()
            rel = RENAMES.get(rel, rel)
            files[rel] = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    return files


# ------------------------------------------------------------------ скрипты на сервере

PRECHECK = r"""
set -e
[ "$(id -u)" = "0" ] || { echo "НУЖЕН_ROOT"; exit 10; }
. /etc/os-release 2>/dev/null && echo "Система: ${PRETTY_NAME:-неизвестно}"
# слушающие сокеты (state 0A) на портах 80 (0050) и 443 (01BB) — без ss/netstat, через /proc
busy=$(awk 'FNR>1 && $4=="0A" {print $2}' /proc/net/tcp /proc/net/tcp6 2>/dev/null | grep -Ei ':(0050|01BB)$' || true)
if [ -n "$busy" ]; then
  if command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' 2>/dev/null | grep -q '^ipcheck-caddy$'; then
    echo "Порты 80/443 заняты прежней установкой агента — обновлю её"
  else
    echo "ПОРТЫ_ЗАНЯТЫ"
    (ss -ltnp 2>/dev/null || netstat -ltnp 2>/dev/null) | grep -E '[:.](80|443)[[:space:]]' || true
    exit 11
  fi
fi
echo "Порты 80 и 443 свободны"
"""

INSTALL_DOCKER = r"""
export DEBIAN_FRONTEND=noninteractive
if command -v docker >/dev/null 2>&1; then
  echo "Docker уже установлен: $(docker --version)"
else
  echo "Устанавливаю Docker…"
  if command -v apt-get >/dev/null 2>&1; then
    apt-get update -qq || true
    apt-get install -y -qq curl ca-certificates >/dev/null 2>&1 || true
  fi
  if command -v curl >/dev/null 2>&1 && curl -fsSL --max-time 60 https://get.docker.com -o /tmp/get-docker.sh \
     && sh /tmp/get-docker.sh; then
    echo "Docker установлен через get.docker.com"
  else
    echo "get.docker.com недоступен — ставлю Docker из пакетов системы"
    if command -v apt-get >/dev/null 2>&1; then
      apt-get install -y docker.io
    elif command -v dnf >/dev/null 2>&1; then
      dnf install -y docker || dnf install -y moby-engine
    elif command -v yum >/dev/null 2>&1; then
      yum install -y docker
    else
      echo "Не знаю, как поставить Docker на эту систему"; exit 20
    fi
  fi
fi
systemctl enable --now docker >/dev/null 2>&1 || service docker start >/dev/null 2>&1 || true
docker info >/dev/null 2>&1 || { echo "Docker не запустился"; exit 21; }

if docker compose version >/dev/null 2>&1; then
  echo "Docker Compose: $(docker compose version --short 2>/dev/null || echo есть)"
elif command -v docker-compose >/dev/null 2>&1; then
  echo "Docker Compose: $(docker-compose version --short 2>/dev/null || echo есть)"
else
  echo "Устанавливаю Docker Compose…"
  if command -v apt-get >/dev/null 2>&1; then
    apt-get install -y docker-compose-v2 || apt-get install -y docker-compose-plugin || apt-get install -y docker-compose
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y docker-compose-plugin || dnf install -y docker-compose
  elif command -v yum >/dev/null 2>&1; then
    yum install -y docker-compose-plugin || yum install -y docker-compose
  fi
  docker compose version >/dev/null 2>&1 || command -v docker-compose >/dev/null 2>&1 \
    || { echo "Не удалось установить Docker Compose"; exit 22; }
fi
"""

FIREWALL = r"""
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -qi 'status: active'; then
  ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null; ufw allow 443/udp >/dev/null
  echo "ufw: открыты порты 80 и 443"
fi
if command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
  firewall-cmd --permanent --add-service=http --add-service=https >/dev/null && firewall-cmd --reload >/dev/null
  echo "firewalld: открыты порты 80 и 443"
fi
true
"""

# уже работающий агент: контейнер ipcheck-api (из этой панели или поставленный вручную с GitHub).
# Его DOMAIN и API_KEY берём из окружения контейнера — вывод в журнал не пишется (там ключ).
DETECT = r"""
command -v docker >/dev/null 2>&1 || exit 0
docker ps --format '{{.Names}}' 2>/dev/null | grep -qx 'ipcheck-api' || exit 0
echo "AGENT_FOUND"
docker inspect ipcheck-api --format '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null \
  | grep -E '^(DOMAIN|API_KEY|API_KEY_ENABLED)='
docker inspect ipcheck-api --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' 2>/dev/null \
  | sed 's/^/DIR=/'
"""

# контейнеры агента из другой папки (ставили вручную) мешают запуску: те же имена — убираем их
REMOVE_FOREIGN = f"""
for c in ipcheck-api ipcheck-caddy; do
  dir=$(docker inspect -f '{{{{index .Config.Labels "com.docker.compose.project.working_dir"}}}}' $c 2>/dev/null) || continue
  if [ "$dir" != "{REMOTE_DIR}" ]; then docker rm -f $c >/dev/null && echo "Убран старый контейнер $c (из ${{dir:-?}})"; fi
done
true
"""

COMPOSE = "if docker compose version >/dev/null 2>&1; then C='docker compose'; else C='docker-compose'; fi; "

UP = f"cd {REMOTE_DIR} && " + COMPOSE + "$C up -d --build --remove-orphans 2>&1 && $C ps 2>&1"

MIRROR = r"""
if [ -s /etc/docker/daemon.json ]; then
  echo "/etc/docker/daemon.json уже есть — зеркало не добавляю"; exit 30
fi
mkdir -p /etc/docker
printf '{\n  "registry-mirrors": ["https://mirror.gcr.io"]\n}\n' > /etc/docker/daemon.json
systemctl restart docker 2>/dev/null || service docker restart
sleep 3
echo "Добавлено зеркало Docker Hub: mirror.gcr.io"
"""


# ------------------------------------------------------------------ установка

class _Installer:
    def __init__(self, loc_id: str, host: str, password: str, port: int, username: str, force: bool = False):
        self.loc_id, self.host, self.password = loc_id, host, password
        self.port, self.username, self.force = port, username, force
        self.domain = nip_domain(host)
        self.url = f"https://{self.domain}"
        self.token = secrets.token_hex(32)

    async def log(self, *lines: str) -> None:
        async with SessionLocal() as db:
            await t800_store.append_log(db, self.loc_id, [f"{time.strftime('%H:%M:%S')} {ln}" for ln in lines])

    async def step(self, message: str) -> None:
        async with SessionLocal() as db:
            await t800_store.patch(db, self.loc_id, message=message)
        await self.log(f"▶ {message}")

    async def run(
        self, conn: asyncssh.SSHClientConnection, script: str, timeout: float, quiet: bool = False
    ) -> tuple[int, str]:
        """Выполнить скрипт bash на сервере; вывод построчно — в журнал (quiet — не писать).

        Возвращает (код, весь вывод).
        """
        proc = await conn.create_process("bash -s", stderr=asyncssh.STDOUT)
        proc.stdin.write(script)
        proc.stdin.write_eof()
        output: list[str] = []
        pending: list[str] = []
        last_flush = time.monotonic()

        async def reader() -> None:
            nonlocal last_flush
            async for line in proc.stdout:
                line = _ANSI.sub("", line).rstrip()
                if not line:
                    continue
                output.append(line)
                if quiet:
                    continue
                pending.append(line[:300])
                if time.monotonic() - last_flush > 2:
                    batch = pending[:]
                    pending.clear()
                    last_flush = time.monotonic()
                    await self.log(*batch)

        try:
            await asyncio.wait_for(reader(), timeout=timeout)
            await asyncio.wait_for(proc.wait(), timeout=30)
        except asyncio.TimeoutError:
            proc.kill()
            if pending:
                await self.log(*pending)
            raise InstallError(f"команда не завершилась за {int(timeout // 60)} мин") from None
        if pending:
            await self.log(*pending)
        return proc.exit_status or 0, "\n".join(output)

    async def upload(self, conn: asyncssh.SSHClientConnection) -> None:
        env = "\n".join([
            f"DOMAIN={self.domain}",
            "API_KEY_ENABLED=true",
            f"API_KEY={self.token}",
            "",
        ])
        files = {**agent_files(), ".env": env}
        dirs = sorted({str(Path(REMOTE_DIR, rel).parent.as_posix()) for rel in files})
        code, out = await self.run(conn, "set -e\n" + "\n".join(f"mkdir -p '{d}'" for d in dirs) + "\n", 60)
        if code:
            raise InstallError(f"не удалось создать {REMOTE_DIR}: {out[-300:]}")
        async with conn.start_sftp_client() as sftp:
            for rel, content in files.items():
                async with sftp.open(f"{REMOTE_DIR}/{rel}", "w") as f:
                    await f.write(content)
        await self.run(conn, f"chmod 600 {REMOTE_DIR}/.env", 30)
        await self.log(f"Созданы файлы: {', '.join(sorted(files))}")

    @staticmethod
    async def probe(url: str, token: str) -> str | None:
        """Отвечает ли агент по HTTPS и принимает ли ключ. None — всё хорошо, иначе причина."""
        client = get_http()
        try:
            resp = await client.get(f"{url}/health", timeout=10)
            if resp.status_code != 200:
                return f"{url}/health — HTTP {resp.status_code}"
            headers = {"X-Api-Key": token} if token else {}
            resp = await client.post(f"{url}/api/v1/check/ssh", headers=headers, json={"ip": ""}, timeout=15)
        except httpx.HTTPError as e:
            return f"{url} не отвечает ({e.__class__.__name__})"
        if resp.status_code == 401:
            return "агент не принимает свой API-ключ"
        if resp.status_code not in (200, 400, 422):
            return f"API ответил HTTP {resp.status_code}"
        return None

    @staticmethod
    async def is_current(url: str) -> bool:
        """Агент новой версии — проверяет SSH полным рукопожатием."""
        try:
            info = (await get_http().get(f"{url}/", timeout=10)).json()
        except (httpx.HTTPError, ValueError):
            return False
        return isinstance(info, dict) and info.get("ssh_probe") == "handshake"

    async def use_existing(self, conn: asyncssh.SSHClientConnection) -> bool:
        """Агент уже стоит и работает — сохранить его в панели без переустановки. True — сохранили."""
        code, out = await self.run(conn, DETECT, 60, quiet=True)
        if code or "AGENT_FOUND" not in out:
            await self.log("Агент на сервере не найден — ставлю")
            return False
        env = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        domain = (env.get("DOMAIN") or "").strip() or self.domain
        key_on = (env.get("API_KEY_ENABLED") or "true").strip().lower() in ("true", "1", "yes")
        token = (env.get("API_KEY") or "").strip() if key_on else ""
        url = f"https://{domain}"
        where = env.get("DIR") or "?"
        await self.log(f"Найден работающий агент ({where}), адрес {url} — проверяю")
        reason = await self.probe(url, token)
        if reason:
            await self.log(f"Агент есть, но не отвечает как надо: {reason} — переустанавливаю")
            return False
        if not await self.is_current(url):
            await self.log("Агент старой версии (проверяет только приветствие SSH) — обновляю")
            return False
        async with SessionLocal() as db:
            await t800_store.patch(
                db, self.loc_id, status="ready", url=url, token=token,
                message=f"найден уже работающий агент — сохранён без переустановки "
                        f"({time.strftime('%d.%m.%Y %H:%M')})",
            )
        await self.log("✓ Агент уже работает — сохранён в панели, ничего не переустанавливалось")
        return True

    async def wait_ready(self) -> None:
        """Ждём HTTPS (Caddy получает сертификат) и проверяем API-ключ."""
        client = get_http()
        deadline = time.monotonic() + 300
        last = ""
        while time.monotonic() < deadline:
            try:
                resp = await client.get(f"{self.url}/health", timeout=10)
                if resp.status_code == 200:
                    break
                last = f"HTTP {resp.status_code}"
            except httpx.HTTPError as e:
                last = e.__class__.__name__
            await asyncio.sleep(10)
        else:
            raise InstallError(
                f"агент не ответил по {self.url} за 5 минут ({last}). Проверьте, что порты 80 и 443 "
                "открыты у хостера и что Caddy получил сертификат: docker logs ipcheck-caddy"
            )
        resp = await client.post(
            f"{self.url}/api/v1/check/ssh", headers={"X-Api-Key": self.token}, json={"ip": ""}, timeout=15,
        )
        if resp.status_code == 401:
            raise InstallError("агент отвечает, но не принимает API-ключ")
        await self.log(f"Агент отвечает: {self.url}")

    async def __call__(self) -> None:
        try:
            await self.step(f"Подключаюсь к {self.username}@{self.host}:{self.port}")
            try:
                conn = await asyncio.wait_for(asyncssh.connect(
                    self.host, port=self.port, username=self.username, password=self.password,
                    known_hosts=None, client_keys=None, preferred_auth=("password", "keyboard-interactive"),
                ), timeout=30)
            except asyncssh.PermissionDenied:
                raise InstallError("неверный логин или пароль") from None
            except (OSError, asyncssh.Error, asyncio.TimeoutError) as e:
                raise InstallError(f"не удалось подключиться по SSH: {e or e.__class__.__name__}") from None
            self.password = ""  # больше не нужен
            async with conn:
                if not self.force:
                    await self.step("Ищу уже установленный агент")
                    if await self.use_existing(conn):
                        return
                await self.step("Проверяю сервер")
                code, out = await self.run(conn, PRECHECK, 60)
                if code == 10 or "НУЖЕН_ROOT" in out:
                    raise InstallError("нужен пользователь root")
                if code == 11 or "ПОРТЫ_ЗАНЯТЫ" in out:
                    raise InstallError("порты 80/443 на сервере уже заняты другой программой — агенту нужен "
                                       "чистый сервер (или освободите эти порты)")
                if code:
                    raise InstallError(f"проверка сервера не прошла: {out[-300:]}")

                await self.step("Устанавливаю Docker и Docker Compose")
                code, out = await self.run(conn, INSTALL_DOCKER, 900)
                if code:
                    raise InstallError(f"не удалось установить Docker: {out.splitlines()[-1] if out else code}")

                await self.step(f"Создаю файлы агента в {REMOTE_DIR}")
                await self.upload(conn)
                await self.run(conn, FIREWALL, 60)

                await self.step("Собираю и запускаю контейнеры")
                await self.run(conn, REMOVE_FOREIGN, 120)
                code, out = await self.run(conn, UP, 1200)
                if code:
                    await self.log("Сборка не прошла — пробую зеркало Docker Hub")
                    mcode, _ = await self.run(conn, MIRROR, 120)
                    if mcode == 0:
                        code, out = await self.run(conn, UP, 1200)
                if code:
                    raise InstallError(f"docker compose не запустился: {out.splitlines()[-1] if out else code}")

            await self.step(f"Жду сертификат и ответ API ({self.domain})")
            await self.wait_ready()

            async with SessionLocal() as db:
                await t800_store.patch(
                    db, self.loc_id, status="ready", url=self.url, token=self.token,
                    message=f"установлена {time.strftime('%d.%m.%Y %H:%M')}",
                )
            await self.log("✓ Готово — локация участвует в проверках")
        except InstallError as e:
            await self._fail(str(e))
        except asyncio.CancelledError:
            await self._fail("установка отменена")
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("Ошибка установки T-800 на %s", self.host)
            await self._fail(f"неожиданная ошибка: {e.__class__.__name__}: {e}")

    async def _fail(self, message: str) -> None:
        async with SessionLocal() as db:
            await t800_store.patch(db, self.loc_id, status="error", message=message)
        await self.log(f"✗ {message}")


def start_install(
    loc_id: str, host: str, password: str, port: int = 22, username: str = "root", force: bool = False
) -> None:
    """force — переустановить, даже если на сервере уже работает агент."""
    from app.core.tasks import spawn

    task = spawn(_Installer(loc_id, host, password, port, username, force)())
    _running[loc_id] = task
    task.add_done_callback(lambda _t: _running.pop(loc_id, None))


def cancel_install(loc_id: str) -> bool:
    task = _running.get(loc_id)
    if task and not task.done():
        task.cancel()
        return True
    return False
