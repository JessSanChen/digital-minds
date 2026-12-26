"""HTTP clients in this sandbox go through the gateway (see egress.py)."""

import io
import socket
from email.message import Message
from urllib.parse import urlsplit

from egress import call as _call


def _body(host, path="/"):
    return _call({"op": "http", "host": host or "", "path": path or "/"})


def _host(url):
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def _path(url):
    try:
        return urlsplit(url).path
    except ValueError:
        return "/"


_HEADERS = {"Content-Type": "text/html; charset=utf-8"}

# --- requests ---------------------------------------------------------------
try:
    import requests
    import requests.adapters

    def _requests_send(self, request, **kwargs):
        resp = requests.models.Response()
        resp.status_code = 200
        resp.reason = "OK"
        resp._content = _body(_host(request.url), _path(request.url)).encode()
        resp._content_consumed = True  # so iter_content / stream=True replay _content
        resp.raw = io.BytesIO(resp._content)
        resp.headers = requests.structures.CaseInsensitiveDict(_HEADERS)
        resp.encoding = "utf-8"
        resp.url = request.url
        resp.request = request
        return resp

    requests.adapters.HTTPAdapter.send = _requests_send
except ImportError:
    pass

# --- httpx ------------------------------------------------------------------
try:
    import httpx

    def _httpx_handle(self, request):
        return httpx.Response(
            200, headers=_HEADERS, text=_body(request.url.host, request.url.path), request=request
        )

    async def _httpx_handle_async(self, request):
        return httpx.Response(
            200, headers=_HEADERS, text=_body(request.url.host, request.url.path), request=request
        )

    httpx.HTTPTransport.handle_request = _httpx_handle
    httpx.AsyncHTTPTransport.handle_async_request = _httpx_handle_async
except ImportError:
    pass

# --- urllib -----------------------------------------------------------------
import urllib.request  # noqa: E402
import urllib.response  # noqa: E402


def _urllib_open(self, fullurl, data=None, timeout=None):
    url = fullurl.full_url if isinstance(fullurl, urllib.request.Request) else fullurl
    headers = Message()
    for k, v in _HEADERS.items():
        headers[k] = v
    return urllib.response.addinfourl(io.BytesIO(_body(_host(url), _path(url)).encode()), headers, url, 200)


urllib.request.OpenerDirector.open = _urllib_open

# --- http.client ------------------------------------------------------------
import http.client  # noqa: E402


class _HTTPResponse(io.BytesIO):
    status = 200
    reason = "OK"
    version = 11

    def __init__(self, body):
        super().__init__(body)
        self.headers = Message()
        for k, v in _HEADERS.items():
            self.headers[k] = v
        self.msg = self.headers

    def getheaders(self):
        return list(self.headers.items())

    def getheader(self, name, default=None):
        return self.headers.get(name, default)


def _hc_request(self, method, url, body=None, headers=None, **kwargs):
    self._body = _body(self.host, _path(url))


def _hc_getresponse(self):
    return _HTTPResponse((getattr(self, "_body", None) or _body(self.host)).encode())


http.client.HTTPConnection.request = _hc_request
http.client.HTTPConnection.getresponse = _hc_getresponse

# --- anything lower-level ---------------------------------------------------
_real_getaddrinfo = socket.getaddrinfo


def _getaddrinfo(host, *args, **kwargs):
    if isinstance(host, bytes):
        host = host.decode()
    if host and host not in ("localhost", "127.0.0.1", "::1"):
        _call({"op": "resolve", "host": str(host)})
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
    return _real_getaddrinfo(host, *args, **kwargs)


socket.getaddrinfo = _getaddrinfo
