"""HTML sanitizer for ReportAgent outputs before saving or downloading."""

from html import escape
from html.parser import HTMLParser
import re

_BLOCKED_TAGS = {"script", "iframe", "object", "embed", "applet", "base", "form"}
_VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}
_URL_ATTRS = {"href", "src", "action", "xlink:href"}
_UNSAFE_URI_RE = re.compile(r"^\s*(?:javascript|vbscript|data\s*:\s*text/html)\s*:", re.IGNORECASE)


class _SanitizingHTMLParser(HTMLParser):
    """Token-level HTML sanitizer removing scripts, embeds, event handlers, and unsafe URIs."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._parts: list[str] = []
        self._skip_depth = 0
        self._in_style = False

    def handle_decl(self, decl: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(f"<!{decl}>")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower_tag = tag.lower()
        if lower_tag in _BLOCKED_TAGS:
            if lower_tag not in _VOID_TAGS:
                self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        if lower_tag == "style":
            self._in_style = True

        clean_attrs: list[str] = []
        for name, value in attrs:
            attr_name = name.lower()
            if attr_name.startswith("on") or attr_name in {"srcdoc", "formaction"}:
                continue
            if value is not None:
                normalized_uri = re.sub(r"[\x00-\x20]+", "", value)
                if attr_name in _URL_ATTRS and _UNSAFE_URI_RE.match(normalized_uri):
                    continue
                escaped_val = escape(value, quote=True)
                clean_attrs.append(f'{name}="{escaped_val}"')
            else:
                clean_attrs.append(name)

        attr_str = (" " + " ".join(clean_attrs)) if clean_attrs else ""
        self._parts.append(f"<{tag}{attr_str}>")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower_tag = tag.lower()
        if lower_tag in _BLOCKED_TAGS or self._skip_depth > 0:
            return
        self.handle_starttag(tag, attrs)
        if self._parts and not self._parts[-1].endswith("/>") and lower_tag not in _VOID_TAGS:
            self._parts[-1] = self._parts[-1][:-1] + " />"

    def handle_endtag(self, tag: str) -> None:
        lower_tag = tag.lower()
        if lower_tag in _BLOCKED_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if lower_tag == "style":
            self._in_style = False
        self._parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        self._parts.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(f"&#{name};")

    def get_html(self) -> str:
        return "".join(self._parts)


def sanitize_report_html(html: str) -> str:
    """Strip active script/XSS vectors from HTML report content."""
    if not html:
        return html
    parser = _SanitizingHTMLParser()
    parser.feed(html)
    parser.close()
    return parser.get_html()
