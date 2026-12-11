
import asyncio
import socket
import time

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
    started = time.monotonic()

    def probe():
        with socket.create_connection(
            (ip, 22),
            timeout=SSH_TIMEOUT
        ) as sock:
            sock.settimeout(SSH_TIMEOUT)

            banner = bytearray()

            while len(banner) < 255:
                char = sock.recv(1)

                if not char:
                    break

                if char == b"\n":
                    break

                if char != b"\r":
                    banner.extend(char)

                if banner.startswith(b"SSH-"):
                    break

            return banner.decode("ascii", errors="replace")

    try:
        banner = await asyncio.wait_for(
            asyncio.to_thread(probe),
            timeout=SSH_TIMEOUT + 1
        )

        elapsed = round(
            (time.monotonic() - started) * 1000
        )

        if banner.startswith("SSH-"):
            return {
                "conclusion": "NOT_BLOCKED",
            }

        return {
            "status": "no_ssh_banner",
            "conclusion": "UNKNOWN",
            "banner": banner,
            "latency_ms": elapsed
        }

    except (socket.timeout, asyncio.TimeoutError):
        return {
            "status": "timeout",
            "conclusion": "BLOCKED"
        }

    except ConnectionRefusedError:
        return {
            "status": "closed",
            "conclusion": "UNKNOWN"
        }

    except OSError as e:
        return {
            "status": "error",
            "conclusion": "UNKNOWN",
            "error": str(e)
        }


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
