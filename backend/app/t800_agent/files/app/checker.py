
import asyncio
import socket
import time

from app.ssh_probe import probe

TCP_TIMEOUT = 4
SSH_TIMEOUT = 5


async def check_port(ip: str, port: int):
    started = time.monotonic()

    def probe():
        with socket.create_connection(
            (ip, port),
            timeout=TCP_TIMEOUT
        ):
            return True

    try:
        await asyncio.to_thread(probe)

        return {
            "port": port,
            "status": "open",
            "latency_ms": round(
                (time.monotonic() - started) * 1000
            )
        }

    except ConnectionRefusedError:
        return {"port": port, "status": "closed"}

    except (socket.timeout, asyncio.TimeoutError):
        return {"port": port, "status": "timeout"}

    except OSError as e:
        return {"port": port, "status": "error", "error": str(e)}


async def check_ssh(ip: str):
    """SSH-проверка полным рукопожатием (до ответа сервера с host-ключом), см. ssh_probe.py.

    Только приветствие сервера — мало: ТСПУ пропускает его, а режет трафик дальше.
    """
    try:
        r = await asyncio.wait_for(asyncio.to_thread(probe, ip, 22, SSH_TIMEOUT, 12.0), timeout=20)
    except asyncio.TimeoutError:
        r = {"result": "blocked", "stage": "connect", "reason": "timeout", "text": "таймаут"}

    result = r["result"]
    if result == "ok":
        conclusion, status = "NOT_BLOCKED", "open"
    elif result == "blocked":
        conclusion = "BLOCKED"
        status = "timeout" if r["stage"] == "connect" else f"{r['stage']}_{r.get('reason', 'timeout')}"
    else:
        conclusion = "UNKNOWN"
        status = {"closed": "closed", "no_ssh": "no_ssh_banner"}.get(result, "error")
    out = {
        "conclusion": conclusion,
        "status": status,
        "stage": r.get("stage"),
        "text": r.get("text"),
        "probe": "handshake",
    }
    for key in ("banner", "latency_ms", "note"):
        if r.get(key) is not None:
            out[key] = r[key]
    if result == "error":
        out["error"] = r.get("text")
    return out


async def check_ip(ip: str, ports: list[int]):
    results = await asyncio.gather(
        *(check_port(ip, port) for port in ports)
    )

    statuses = [r["status"] for r in results]

    if "open" in statuses:
        conclusion = "REACHABLE"
    elif all(s == "closed" for s in statuses):
        conclusion = "CLOSED"
    elif "timeout" in statuses:
        conclusion = "FILTERED_OR_UNREACHABLE"
    else:
        conclusion = "UNKNOWN"

    return {
        "ip": ip,
        "conclusion": conclusion,
        "ports": results
    }
