"""Bounded document parsing subprocess for the index worker."""

import json
import sys
from .db import fail, uid


def parse(p):
    chunks = []
    pages = p.get("pages")
    if pages is None:
        if p.get("format") == "pdf":
            import base64
            import io
            from pypdf import PdfReader

            reader = PdfReader(
                io.BytesIO(base64.b64decode(p["content"], validate=True))
            )
            if len(reader.pages) > 200:
                fail("PAGE_LIMIT")
            pages = [page.extract_text() or "" for page in reader.pages]
        else:
            pages = [p["content"]]
    if sum(map(len, pages)) > 1_000_000:
        fail("TEXT_LIMIT")
    for page, body in enumerate(pages, 1):
        for offset in range(0, len(body), 800):
            chunks.append(
                {
                    "id": uid(),
                    "page": page,
                    "offset": offset,
                    "text": body[offset : offset + 800],
                }
            )
    return chunks


if __name__ == "__main__":
    json.dump(parse(json.load(sys.stdin.buffer)), sys.stdout, ensure_ascii=True)
