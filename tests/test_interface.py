import asyncio
import unittest
from unittest import mock
from urllib.parse import unquote

import server


def get(path: str, headers: dict = {}) -> tuple:
    """(status, headers, body) of a request, as the web server passes it on."""
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(server.app({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
        "scheme": "http", "path": unquote(path), "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80),
    }, receive, send))
    return (sent[0]["status"], {k.decode(): v.decode() for k, v in sent[0]["headers"]},
            b"".join(m.get("body", b"") for m in sent[1:]))


class InterfaceTest(unittest.TestCase):
    def test_every_screen_and_its_files(self):
        for screen in ("file-input", "queue-setup", "option1", "processing", "results"):
            for path, kind in ((f"/{screen}/", "text/html"), (f"/{screen}/js/app.js", "javascript")):
                with self.subTest(path):
                    status, headers, body = get(path)
                    self.assertEqual(status, 200)
                    self.assertIn(kind, headers["content-type"])
                    # An update of the software must not leave old pages in the browser.
                    self.assertEqual(headers["cache-control"], "no-cache")
                    self.assertTrue(body)
        self.assertEqual(get("/shared/css/base.css")[0], 200)
        self.assertEqual(get("/file-input/none.js")[0], 404)

    def test_nothing_outside_the_interface_is_served(self):
        for path in ("/shared/../../server.py", "/shared/..%2f..%2fserver.py", "/option1/..%2f..%2fserver.py",
                     "/shared/%2e%2e/%2e%2e/server.py", "/shared/..%5c..%5cserver.py", "/shared//etc/hosts",
                     "/option1/" + "..%2f" * 12 + "etc%2fhosts", "/shared/../option1/index.html"):
            with self.subTest(path):
                self.assertEqual(get(path)[0], 404)

    def test_other_websites_cannot_read_the_answers(self):
        headers = get("/api/queue", {"host": "localhost:8080", "origin": "http://example.com"})[1]
        self.assertNotIn("access-control-allow-origin", headers)

    def connect(self, origin):
        websocket = mock.AsyncMock()
        websocket.headers = {"host": "localhost:8080", **({"origin": origin} if origin else {})}
        websocket.receive_text.side_effect = server.WebSocketDisconnect
        asyncio.run(server.websocket_endpoint(websocket))
        return websocket.accept.called

    def test_only_the_app_itself_gets_the_live_view(self):
        self.assertTrue(self.connect("http://localhost:8080"))
        self.assertTrue(self.connect(None))   # not a browser
        self.assertFalse(self.connect("http://example.com"))
        self.assertFalse(self.connect("null"))


if __name__ == "__main__":
    unittest.main()
