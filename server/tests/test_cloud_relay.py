import unittest
from http import HTTPStatus
from types import SimpleNamespace

from websockets.datastructures import Headers

from cloud_relay import CloudRelay


class CloudRelayTests(unittest.IsolatedAsyncioTestCase):
    async def test_health_requires_robot_token(self):
        relay = CloudRelay.__new__(CloudRelay)
        relay.token = bytes([65] * 64)
        relay.limits = SimpleNamespace(admit_request=lambda ip, authorized: True)
        connection = SimpleNamespace(
            ip="127.0.0.1",
            request_received=lambda: None,
            respond=lambda status, body: (status, body),
        )
        request = SimpleNamespace(path="/healthz", headers=Headers())
        self.assertEqual((await relay.process_request(connection, request))[0], HTTPStatus.UNAUTHORIZED)
        request.headers["Authorization"] = "Bearer " + relay.token.decode("ascii")
        self.assertEqual(await relay.process_request(connection, request), (HTTPStatus.OK, "ok\n"))
