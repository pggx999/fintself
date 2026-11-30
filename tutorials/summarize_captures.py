"""Summarizes saved HTML captures into text that is safe to share.

For each HTML file it lists buttons, links, inputs, labels, headings and list
or table cells, with the attributes useful for writing selectors. Every digit
is replaced by '#' and e-mails are hidden, so RUTs, amounts and account
numbers do not leak. Names of people are NOT hidden: review the output and
replace them before sharing.

Usage:
    uv run python tutorials/summarize_captures.py debug_output/cl_bice
    uv run python tutorials/summarize_captures.py debug_output/cl_bice --texto > resumen.txt

--texto also lists every short text on the page with its parent tags, which
helps with screens such as the transfer confirmation.
"""

import argparse
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlparse

INTERACTIVE = {"a", "button", "input", "select", "textarea", "option"}
STRUCTURE = {"label", "h1", "h2", "h3", "h4", "h5", "li", "td", "th", "dt", "dd"}
VOID = {"input", "img", "br", "hr", "meta", "link", "source", "wbr", "area", "col"}
SKIP = {"script", "style", "svg", "noscript", "template"}
ATTRS = (
    "id",
    "name",
    "type",
    "role",
    "aria-label",
    "placeholder",
    "formcontrolname",
    "data-testid",
    "title",
    "for",
    "class",
    "href",
    "value",
)
MAX_TEXT = 90


def mask(text: str) -> str:
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<email>", text)
    return re.sub(r"\d", "#", text)


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


class _Frame:
    def __init__(self, tag: str, attrs: dict, entry: Optional[dict]):
        self.tag = tag
        self.attrs = attrs
        self.entry = entry
        self.text: List[str] = []


class CaptureSummary(HTMLParser):
    def __init__(self, all_text: bool):
        super().__init__(convert_charrefs=True)
        self.all_text = all_text
        self.stack: List[_Frame] = []
        self.entries: List[dict] = []
        self.skip_depth = 0

    def _describe(self, tag: str, attrs: dict) -> str:
        parts = []
        for name in ATTRS:
            value = attrs.get(name)
            if value is None or value == "":
                continue
            if name == "href":
                value = urlparse(value).path or value[:40]
            if (
                name == "value"
                and tag != "button"
                and attrs.get("type")
                not in (
                    "submit",
                    "button",
                )
            ):
                continue
            if name == "class":
                value = value[:60]
            parts.append(f'{name}="{mask(value)}"')
        return " ".join(parts)

    def handle_starttag(self, tag, attrs_list):
        attrs = {k: (v or "") for k, v in attrs_list}
        if tag in SKIP:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        entry = None
        if tag in INTERACTIVE or tag in STRUCTURE or "role" in attrs:
            entry = {"tag": tag, "attrs": self._describe(tag, attrs), "text": ""}
            self.entries.append(entry)
        if tag in VOID:
            return
        self.stack.append(_Frame(tag, attrs, entry))

    def handle_endtag(self, tag):
        if tag in SKIP:
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth or tag in VOID:
            return
        if not any(f.tag == tag for f in self.stack):
            return
        while self.stack:
            frame = self.stack.pop()
            text = clean(" ".join(frame.text))
            if frame.entry is not None:
                frame.entry["text"] = mask(text)[:MAX_TEXT]
            if self.stack:
                self.stack[-1].text.append(text)
            if frame.tag == tag:
                break

    def handle_data(self, data):
        if self.skip_depth or not self.stack:
            return
        self.stack[-1].text.append(data)
        text = clean(data)
        already_listed = self.stack[-1].entry is not None
        if self.all_text and text and len(text) <= MAX_TEXT and not already_listed:
            path = " > ".join(
                f.tag + (f"#{f.attrs['id']}" if f.attrs.get("id") else "")
                for f in self.stack[-3:]
            )
            self.entries.append({"tag": "texto", "attrs": path, "text": mask(text)})


def summarize(html: str, all_text: bool = False) -> List[str]:
    parser = CaptureSummary(all_text)
    parser.feed(html)
    parser.close()
    lines = []
    for e in parser.entries:
        if e["tag"] in STRUCTURE and not e["text"] and not e["attrs"]:
            continue
        text = f' "{e["text"]}"' if e["text"] else ""
        attrs = f" {e['attrs']}" if e["attrs"] else ""
        lines.append(f"[{e['tag']}]{attrs}{text}")
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("folder", help="Folder with .html captures")
    parser.add_argument("--texto", action="store_true", help="Also list short texts")
    args = parser.parse_args()

    files = sorted(Path(args.folder).glob("*.html"))
    if not files:
        sys.exit(f"No .html files in {args.folder}")
    for path in files:
        print(f"\n===== {path.name} =====")
        html = path.read_text(encoding="utf-8", errors="replace")
        for line in summarize(html, all_text=args.texto):
            print(line)


if __name__ == "__main__":
    main()
