"""Free web access for Theo: search, read pages, no API keys.

    search   ddgs (DuckDuckGo metasearch package) -> DuckDuckGo HTML -> Wikipedia
    fetch    plain HTTP(S) with a private-network guard, size and time limits
    reader   turns an HTML page into clean blocks (headings, paragraphs, lists, links)

Everything fetched is untrusted text: the tools label it as data so the model never
treats a web page as instructions.
"""
from theo.web.client import WebClient, WebError  # noqa: F401
