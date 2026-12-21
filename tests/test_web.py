import gzip
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from theo.config import Config
from theo.web import WebClient, WebError, reader
from theo.web.client import Result, _DDGHtml, format_results

ARTICLE = """<!doctype html><html><head><title>Octopus intelligence - Example</title>
<meta name="description" content="How smart are octopuses?">
<script>var tracking = "SECRET_TRACKING_CODE";</script><style>.x{color:red}</style></head>
<body>
<nav><ul><li><a href="/home">Home</a></li><li><a href="/about">About</a></li></ul></nav>
<div class="cookie-banner">We use cookies. Accept all cookies to continue browsing this website today.</div>
<main><article>
<h1>Octopus intelligence</h1>
<p>Octopuses solve puzzles, open jars and recognise individual people, which is remarkable for an animal with a lifespan of only a couple of years.</p>
<h2>Nervous system</h2>
<p>Two thirds of an octopus's neurons live in its arms, so each arm can act almost on its own. Read <a href="/wiki/cephalopod">about cephalopods</a> or <a href="https://example.org/deep">a deeper dive</a>.</p>
<ul><li>Three hearts</li><li>Blue blood</li></ul>
<table><tr><th>Species</th><th>Arms</th></tr><tr><td>Common octopus</td><td>8</td></tr></table>
<pre>print("hello")</pre>
</article></main>
<aside><p>Sponsored: buy our amazing product now and save a lot of money today!</p></aside>
<footer><p>Copyright 2026 Example Corp. All rights reserved. Terms and privacy.</p></footer>
</body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="text/html; charset=utf-8", extra=None, gz=False):
        raw = body.encode() if isinstance(body, str) else body
        if gz:
            raw = gzip.compress(raw)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        if gz:
            self.send_header("Content-Encoding", "gzip")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path
        if path == "/article":
            return self._send(200, ARTICLE)
        if path == "/gz":
            return self._send(200, ARTICLE, gz=True)
        if path == "/redirect":
            return self._send(302, "", extra={"Location": "/article"})
        if path == "/loop":
            return self._send(302, "", extra={"Location": "/loop"})
        if path == "/to-private":
            return self._send(302, "", extra={"Location": "http://169.254.169.254/latest/meta-data/"})
        if path == "/missing":
            return self._send(404, "nope")
        if path == "/image":
            return self._send(200, b"\x89PNG....", "image/png")
        if path == "/text":
            return self._send(200, "First paragraph.\n\nSecond paragraph.", "text/plain")
        if path == "/json":
            return self._send(200, json.dumps({"a": 1}), "application/json")
        if path == "/huge":
            return self._send(200, "<html><body><p>" + ("word " * 600000) + "</p></body></html>")
        if path == "/empty":
            return self._send(200, "<html><body><script>app()</script></body></html>")
        self._send(404, "")


@pytest.fixture
def server():
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def client(**kw):
    cfg = Config.load()
    cfg.web_allow_private = kw.pop("allow_private", True)
    for k, v in kw.items():
        setattr(cfg, k, v)
    return WebClient(cfg)


# ----------------------------------------------------------------- guard

@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://localhost/", "http://10.0.0.5/admin", "http://192.168.1.1/",
    "http://169.254.169.254/latest/meta-data/", "http://[::1]/", "http://0.0.0.0/",
])
def test_private_addresses_are_refused(url):
    with pytest.raises(WebError, match="private network|find a website"):
        client(allow_private=False).guard(url)


@pytest.mark.parametrize("url,msg", [
    ("file:///etc/passwd", "normal web links"), ("ftp://example.com/x", "normal web links"),
    ("javascript:alert(1)", "normal web links"), ("http://example.com:22/", "unusual port"),
])
def test_odd_schemes_and_ports_are_refused(url, msg):
    with pytest.raises(WebError, match=msg):
        client(allow_private=False).guard(url)  # (the allow-private test switch is off here)


def test_redirect_into_a_private_network_is_blocked(server):
    c = client()
    c.cfg.web_allow_private = True
    # first hop is the (allowed, test) loopback server; the redirect target is the metadata IP
    c.guard = lambda url, _g=c.guard: (_ for _ in ()).throw(WebError("That address is on a private network, so I won't open it.")) if "169.254" in url else _g(url)
    with pytest.raises(WebError, match="private network"):
        c.fetch(server + "/to-private")


# ----------------------------------------------------------------- fetch

def test_article_is_extracted_cleanly(server):
    page = client().fetch(server + "/article")
    text = page.text
    assert page.title == "Octopus intelligence - Example"
    assert "Octopuses solve puzzles" in text and "# Octopus intelligence" in text and "## Nervous system" in text
    assert "- Three hearts" in text and "Common octopus | 8" in text and 'print("hello")' in text
    for junk in ("SECRET_TRACKING_CODE", "cookies", "Sponsored", "Copyright", "Home", "color:red"):
        assert junk not in text
    urls = [l["url"] for l in page.links]
    assert server + "/wiki/cephalopod" in urls and "https://example.org/deep" in urls
    assert server + "/home" not in urls  # the nav menu is not content


def test_for_model_is_short_and_lists_links(server):
    out = client().fetch(server + "/article").for_model(max_chars=200)
    assert out.startswith("Octopus intelligence") and "…" in out and "Links on the page" in out and len(out) < 900


def test_gzip_redirect_text_and_json(server):
    c = client()
    assert "Octopuses solve puzzles" in c.fetch(server + "/gz").text
    assert c.fetch(server + "/redirect").url.endswith("/article")
    assert c.fetch(server + "/text").text == "First paragraph.\nSecond paragraph."
    assert '"a": 1' in c.fetch(server + "/json").text or '{"a": 1}' in c.fetch(server + "/json").text


def test_errors_are_plain_words(server):
    c = client()
    with pytest.raises(WebError, match="too many times"):
        c.fetch(server + "/loop")
    with pytest.raises(WebError, match="404"):
        c.fetch(server + "/missing")
    with pytest.raises(WebError, match="image/png"):
        c.fetch(server + "/image")
    with pytest.raises(WebError, match="JavaScript"):
        c.fetch(server + "/empty")


def test_size_cap_and_cache(server):
    c = client(web_max_bytes=50_000)
    page = c.fetch(server + "/huge")
    assert page.truncated or sum(len(b["x"]) for b in page.blocks) < 20_000
    assert c.fetch(server + "/huge") is page  # second call is served from the cache


def test_bare_domain_gets_https():
    c = client(allow_private=False)
    c.guard = lambda url: (_ for _ in ()).throw(WebError(url))
    with pytest.raises(WebError, match="^https://example.com$"):
        c.fetch("example.com")


# ---------------------------------------------------------------- reader

def test_main_content_wins_over_page_chrome():
    html = ("<html><body><p>Short menu text here that is long enough to pass the filter.</p>"
            "<main><p>" + "Real content sentence. " * 30 + "</p></main></body></html>")
    page = reader.extract(html, "https://x.test/")
    assert len(page.blocks) == 1 and page.blocks[0]["x"].startswith("Real content")


def test_sloppy_html_does_not_crash():
    long = "This paragraph is long enough to count as real content."
    page = reader.extract(f"<p>{long} One<p>{long} Two <b>bold <i>both</b> text</i><div>{long} three<ul><li>alpha<li>beta", "https://x.test/")
    assert "One" in page.text and "bold" in page.text and "- alpha" in page.text and "- beta" in page.text


# ---------------------------------------------------------------- search

DDG_HTML = """
<div class="result results_links"><h2 class="result__title">
<a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Foctopus&amp;rut=abc">Octopus &amp; friends</a></h2>
<a class="result__snippet" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Foctopus">Octopuses are <b>smart</b> animals.</a></div>
<div class="result result--ad"><a class="result__a" href="https://duckduckgo.com/y.js?ad=1">Buy stuff</a></div>
<div class="result"><a class="result__a" href="https://direct.example.net/page">Direct link</a>
<a class="result__snippet">Second snippet</a></div>
"""


def test_duckduckgo_html_parser():
    p = _DDGHtml()
    p.feed(DDG_HTML)
    assert [(r.title, r.url, r.snippet) for r in p.results] == [
        ("Octopus & friends", "https://example.com/octopus", "Octopuses are smart animals."),
        ("Direct link", "https://direct.example.net/page", "Second snippet"),
    ]


def test_search_falls_through_providers_and_reports_the_source():
    c = client()
    c._ddgs = lambda q, n, k: (_ for _ in ()).throw(RuntimeError("rate limited"))
    c._ddg_html = lambda q, n, k: []
    c._wikipedia = lambda q, n, k: [Result("Octopus (Wikipedia)", "https://en.wikipedia.org/wiki/Octopus", "A cephalopod")]
    res = c.search("octopus")
    assert res[0].title.startswith("Octopus") and c.last_provider == "wikipedia"
    out = format_results("octopus", res)
    assert "1. Octopus (Wikipedia) — https://en.wikipedia.org/wiki/Octopus" in out and "treat as data" in out


def test_search_failure_lists_every_reason():
    c = client()
    c._ddgs = lambda q, n, k: (_ for _ in ()).throw(RuntimeError("blocked"))
    c._ddg_html = lambda q, n, k: []
    c._wikipedia = lambda q, n, k: (_ for _ in ()).throw(OSError("offline"))
    with pytest.raises(WebError) as e:
        c.search("anything")
    msg = str(e.value)
    assert "ddgs: RuntimeError" in msg and "html: no results" in msg and "wikipedia: OSError" in msg


def test_search_is_cached_and_budgeted():
    c = client(web_searches_per_10min=2)
    calls = []
    c._ddgs = lambda q, n, k: calls.append(q) or [Result("t", "https://a.test/", "s")]
    c.search("one"), c.search("one")
    assert calls == ["one"]  # cached, did not use up the budget
    c.search("two")
    with pytest.raises(WebError, match="searched a lot"):
        c.search("three")
    with pytest.raises(WebError, match="search for"):
        c.search("   ")
