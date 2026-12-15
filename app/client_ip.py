import os
from ipaddress import ip_address

from fastapi import Request


def client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    if os.getenv("RAILWAY_ENVIRONMENT_ID") and request.headers.get("x-railway-edge"):
        try:
            if ip_address(peer).is_private:
                address = ip_address(request.headers.get("x-real-ip", "").strip())
                return str(getattr(address, "ipv4_mapped", None) or address)
        except ValueError:
            pass
    return peer
