
import os
import secrets
import asyncio
import ipaddress
import socket
import re

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from app.checker import check_ip, check_ssh

API_KEY_ENABLED = os.getenv(
    "API_KEY_ENABLED", "true"
).lower() in ("true", "1", "yes")

API_KEY = os.getenv("API_KEY", "")

app = FastAPI(
    title="Russian IP Check API",
    version="2.2.0"
    # docs_url=None,
    # redoc_url=None,
    # openapi_url=None
)


class CheckRequest(BaseModel):
    ip: str
    ports: list[int] = Field(default=[80, 443])


class BatchRequest(BaseModel):
    ips: list[str]
    ports: list[int] = Field(default=[80, 443])


class SSHRequest(BaseModel):
    ip: str


async def resolve_target(value: str):
    value = value.strip()

    # Сначала проверяем, является ли значение IP
    try:
        address = ipaddress.ip_address(value)

        if not address.is_global:
            raise HTTPException(400, "Non-public IP")

        return str(address), str(address)

    except ValueError:
        pass

    # Если это не IP — проверяем доменное имя
    try:
        domain = value.rstrip(".").encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise HTTPException(400, "Invalid domain")

    if len(domain) > 253:
        raise HTTPException(400, "Invalid domain")

    labels = domain.split(".")

    if any(
        not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in labels
    ):
        raise HTTPException(400, "Invalid domain")

    # Получаем IP-адреса домена
    try:
        records = await asyncio.to_thread(
            socket.getaddrinfo,
            domain,
            None,
            0,
            socket.SOCK_STREAM
        )
    except socket.gaierror:
        raise HTTPException(400, "Domain could not be resolved")

    addresses = list(dict.fromkeys(
        ipaddress.ip_address(record[4][0].split("%")[0])
        for record in records
    ))

    if not addresses:
        raise HTTPException(400, "Domain has no IP addresses")

    # Не разрешаем проверять домены, указывающие на приватные IP
    if any(not address.is_global for address in addresses):
        raise HTTPException(400, "Domain resolves to non-public IP")

    return domain, str(addresses[0])

def authorize(key):
    if not API_KEY_ENABLED:
        return

    if not API_KEY:
        raise HTTPException(
            500,
            "API_KEY is enabled but not configured"
        )

    if not key or not secrets.compare_digest(key, API_KEY):
        raise HTTPException(401, "Invalid API key")


def validate_ip(value):
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        raise HTTPException(400, f"Invalid IP: {value}")

    if not address.is_global:
        raise HTTPException(400, "Non-public IP")

    return str(address)


def validate_ports(ports):
    allowed = {22, 80, 443, 8080, 8443}

    if not ports or len(ports) > 4:
        raise HTTPException(400, "Invalid ports count")

    if len(set(ports)) != len(ports):
        raise HTTPException(400, "Duplicate ports")

    if any(p not in allowed for p in ports):
        raise HTTPException(400, "Port not allowed")


@app.get("/")
async def root():
    return {
        "service": "Russian IP Check API",
        "version": "2.2.0",
        "ssh_probe": "handshake",
        "status": "online"
    }


@app.get("/health")
async def health():
    return {"status": "ok"}


# Обычная проверка TCP
@app.post("/api/v1/check")
async def single_check(
    data: CheckRequest,
    x_api_key: str | None = Header(default=None)
):
    authorize(x_api_key)

    target, ip = await resolve_target(data.ip)

    validate_ports(data.ports)

    result = await check_ip(ip, data.ports)

    return {
        "target": target,
        **result
    }


# ОТДЕЛЬНАЯ SSH ПРОВЕРКА
@app.post("/api/v1/check/ssh")
async def ssh_check(
    data: SSHRequest,
    x_api_key: str | None = Header(default=None)
):
    authorize(x_api_key)

    target, ip = await resolve_target(data.ip)

    result = await check_ssh(ip)

    return {
        "target": target,
        "ip": ip,
        "type": "ssh",
        "port": 22,
        **result
    }


# Массовая TCP проверка
@app.post("/api/v1/batch")
async def batch_check(
    data: BatchRequest,
    x_api_key: str | None = Header(default=None)
):
    authorize(x_api_key)

    if not data.ips or len(data.ips) > 100:
        raise HTTPException(400, "Maximum 100 targets")

    validate_ports(data.ports)

    resolved = await asyncio.gather(
        *(resolve_target(value) for value in data.ips)
    )

    targets = [target for target, ip in resolved]

    if len(set(targets)) != len(targets):
        raise HTTPException(400, "Duplicate targets")

    semaphore = asyncio.Semaphore(20)

    async def run(target, ip):
        async with semaphore:
            try:
                result = await check_ip(ip, data.ports)
                return {
                    "target": target,
                    **result
                }
            except Exception:
                return {
                    "target": target,
                    "ip": ip,
                    "conclusion": "error"
                }

    results = await asyncio.gather(
        *(run(target, ip) for target, ip in resolved)
    )

    return {
        "total": len(results),
        "results": results
    }
