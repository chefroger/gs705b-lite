"""TLS, robot authentication and signed release delivery for the cloud relay."""
import asyncio
import hmac
import os
import re
import ssl
from http import HTTPStatus
from pathlib import Path

from websockets.datastructures import Headers
from websockets.http11 import Response

from cloud_limits import CloudLimits

MAX_RELEASE_BYTES = 16 * 1024 * 1024
RELEASE_NAME = re.compile(r"[0-9a-f]{64}\.bin")


class CloudRelay:
    def __init__(self, data_dir: Path):
        self.limits = CloudLimits(data_dir)
        self.token = os.environ["GS705B_ROBOT_TOKEN"].encode("ascii")
        if len(self.token) < 32:
            raise ValueError("GS705B_ROBOT_TOKEN must contain at least 32 characters")
        self.release_dir = Path(os.environ["GS705B_RELEASE_DIR"])
        self.ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.ssl_context.load_cert_chain(
            os.environ["GS705B_TLS_CERT"], os.environ["GS705B_TLS_KEY"]
        )

    async def process_request(self, connection, request):
        connection.request_received()
        local_health = connection.ip in {"127.0.0.1", "::1"} and request.path == "/healthz"
        values = request.headers.get_all("Authorization")
        authenticated = len(values) == 1 and hmac.compare_digest(
            values[0].encode("utf-8"), b"Bearer " + self.token
        )
        if not (authenticated and local_health) and not self.limits.admit_request(
            connection.ip, authenticated
        ):
            return connection.respond(HTTPStatus.TOO_MANY_REQUESTS, "Try again later\n")
        if not authenticated:
            return connection.respond(HTTPStatus.UNAUTHORIZED, "Robot token required\n")

        if request.path == "/":
            return None
        if request.path == "/healthz":
            return connection.respond(HTTPStatus.OK, "ok\n")

        filename = request.path.removeprefix("/ota/")
        if not request.path.startswith("/ota/") or (
            filename != "manifest.json" and not RELEASE_NAME.fullmatch(filename)
        ):
            return connection.respond(HTTPStatus.NOT_FOUND, "Not found\n")

        binary = filename != "manifest.json"
        if binary:
            if self.limits.downloads >= 2:
                return connection.respond(HTTPStatus.TOO_MANY_REQUESTS, "OTA download busy\n")
            self.limits.downloads += 1
            connection.download_reserved = True

        limit = MAX_RELEASE_BYTES if binary else 4096
        try:
            data = await asyncio.to_thread(self.read_release, filename, limit)
        except (OSError, ValueError):
            return connection.respond(HTTPStatus.NOT_FOUND, "Release unavailable\n")

        if binary and not self.limits.download_allowed(len(data)):
            return connection.respond(HTTPStatus.TOO_MANY_REQUESTS, "OTA transfer allowance used\n")

        headers = Headers({
            "Content-Type": "application/json" if filename == "manifest.json"
            else "application/octet-stream",
            "Content-Length": str(len(data)),
            "Cache-Control": "no-store",
            "Connection": "close",
        })
        return Response(HTTPStatus.OK, "OK", headers, data)

    def read_release(self, filename, limit):
        with (self.release_dir / filename).open("rb") as release:
            data = release.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Release exceeds size limit")
        return data
