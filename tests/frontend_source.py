"""Read the actual entrypoint script sources after the classic-script extraction."""
from html.parser import HTMLParser
from pathlib import Path


class _Scripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.sources = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "script" and attributes.get("src"):
            self.sources.append(attributes["src"].split("?", 1)[0])


def loaded_frontend_scripts(frontend: Path) -> str:
    """Return current local scripts in HTML order, never the unused historical all.js."""
    root = frontend.resolve()
    parser = _Scripts()
    parser.feed((root / "index.html").read_text(encoding="utf-8"))
    chunks = []
    for source in parser.sources:
        candidate = (root / source).resolve()
        if not candidate.is_relative_to(root):
            raise ValueError(f"Script path escapes frontend directory: {source}")
        chunks.append(candidate.read_text(encoding="utf-8"))
    return "\n".join(chunks)
