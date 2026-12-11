from __future__ import annotations

import ipaddress

from fastapi import Request

from app.config import get_settings


def resolve_client_ip(remote_address: str | None, forwarded_for: str | None) -> str:
    if not remote_address:
        return "unknown"
    try:
        remote_ip = ipaddress.ip_address(remote_address)
    except ValueError:
        return remote_address
    trusted_networks = [
        ipaddress.ip_network(network, strict=False)
        for network in get_settings().trusted_proxy_networks
    ]
    if not any(remote_ip in network for network in trusted_networks):
        return str(remote_ip)
    for candidate in reversed((forwarded_for or "").split(",")):
        try:
            candidate_ip = ipaddress.ip_address(candidate.strip())
        except ValueError:
            continue
        if any(candidate_ip in network for network in trusted_networks):
            continue
        return str(candidate_ip)
    return str(remote_ip)


def get_client_ip(request: Request) -> str:
    if request.client is None:
        return "unknown"
    return resolve_client_ip(request.client.host, request.headers.get("x-forwarded-for"))
