import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
REQUIRED_DOCUMENTS = (
    "AGENTS.md",
    "README.md",
    "README.ru.md",
    "docs/architecture.md",
    "docs/installation.md",
    "docs/networking.md",
    "docs/remnawave.md",
    "docs/roadmap.md",
    "docs/security.md",
    "docs/testing.md",
    "docs/adr/README.md",
)
INLINE_LINK = re.compile(r"\[[^\]\n]+\]\(([^\s()]+)\)")


@pytest.mark.parametrize("filename", REQUIRED_DOCUMENTS)
def test_required_document_is_utf8(filename: str) -> None:
    content = (ROOT / filename).read_bytes()

    assert content.decode("utf-8").lstrip().startswith("# ")
    assert b"\r" not in content


def test_relative_documentation_links_resolve() -> None:
    documents = [*ROOT.glob("*.md"), *ROOT.glob("docs/**/*.md")]
    broken = []
    for document in documents:
        for line_number, line in enumerate(
            document.read_text(encoding="utf-8").splitlines(), start=1
        ):
            for link in INLINE_LINK.findall(line):
                target = urlsplit(link)
                if target.scheme or target.netloc or not target.path:
                    continue
                path = (document.parent / unquote(target.path)).resolve()
                if not path.is_relative_to(ROOT) or not path.exists():
                    broken.append(f"{document.relative_to(ROOT)}:{line_number}: {link}")
    assert not broken, "\n".join(broken)
