"""Validate Connect Alchemy listing fragments from the repository root."""
import argparse
import ast
from html.parser import HTMLParser
from pathlib import Path
import re
import struct

SKILL = Path(__file__).resolve().parents[1]
MODULE = re.compile(r"connect(?:_[a-z0-9]+)*")
PUBLIC_METADATA = {
    "author": "Oduist",
    "maintainer": "Oduist",
    "website": "https://oduist.com",
    "support": "support@oduist.com",
    "live_test_url": "https://connect-demo-18.oduist.com/",
    "category": "Phone",
    "license": "Other proprietary",
}

# Conservative subset observed in the HTML returned by apps.odoo.com.
# The store can strip backgrounds while preserving the original text color.
STORE_STYLES = frozenset("""
    border border-radius border-top color display font-size font-weight height
    letter-spacing line-height margin margin-bottom margin-top max-width min-width
    padding padding-left padding-top text-transform width word-wrap
""".split())
STORE_CLASSES = frozenset("""
    row align-items-center col-12 col-md-4 col-md-5 col-md-6 col-md-7 col-md-8
    mx-0 px-0 pe-md-4 ps-md-4 mb-3 mb-4 mb-md-0 mt-4 mt-md-0
""".split())


def check_store_styles(attrs):
    classes = set(attrs.get("class", "").split())
    unknown = classes - STORE_CLASSES
    if unknown:
        raise ValueError(f"unsupported store classes: {sorted(unknown)}")
    if any(c.startswith("col-md-") for c in classes) and "col-12" not in classes:
        raise ValueError("use col-12 for stacked mobile columns")
    for rule in attrs.get("style", "").split(";"):
        if not rule.strip():
            continue
        key, _, value = rule.partition(":")
        key, value = key.strip().lower(), value.strip().lower()
        if key not in STORE_STYLES or not value:
            raise ValueError(f"unsupported store style: {rule}")
        if key == "display" and value != "block":
            raise ValueError("use Bootstrap rows and columns instead of inline display layouts")
        if key == "color":
            if not re.fullmatch(r"#[0-9a-f]{6}", value):
                raise ValueError(f"use a six-digit hex text color: {value}")
            # WCAG relative luminance and contrast against the store's white page.
            channels = [component / 255 for component in bytes.fromhex(value[1:])]
            linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
            luminance = sum(c * weight for c, weight in zip(linear, (0.2126, 0.7152, 0.0722)))
            if 1.05 / (luminance + 0.05) < 4.5:
                raise ValueError(f"insufficient text contrast on white: {value}")


class Listing(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.images = []
        self.text = []
        self.features = 0

    def handle_starttag(self, tag, attrs):
        attrs = {key: value or "" for key, value in attrs}
        if tag in {"style", "link", "script", "iframe", "object", "embed"}:
            raise ValueError(f"unsupported element {tag}")
        if any(key.startswith("on") for key in attrs) or "url(" in attrs.get("style", "").lower():
            raise ValueError("use only inline styles and local images")
        check_store_styles(attrs)
        if tag == "img":
            src = attrs.get("src", "")
            if not re.fullmatch(r"[a-z0-9_-]+\.png", src) or not attrs.get("alt", "").strip():
                raise ValueError(f"check image source and alt text for {src}")
            self.images.append(src)
        elif tag not in {"br", "hr"}:
            self.tags.append(tag)
        self.features += tag == "li"

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in {"img", "br", "hr"}:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if not self.tags or self.tags.pop() != tag:
            raise ValueError(f"unexpected closing tag {tag}")

    def handle_data(self, data):
        self.text.append(data)


def check(module, manifest):
    price = manifest.get("price")
    if type(price) not in (int, float) or price != 0:
        raise ValueError("set the manifest price explicitly to 0")
    if manifest.get("currency") != "EUR":
        raise ValueError("set the manifest currency explicitly to EUR")
    for key, expected in PUBLIC_METADATA.items():
        if manifest.get(key) != expected:
            raise ValueError(f"set the manifest {key} to {expected!r}")
    folder = module / "static/description"
    if manifest.get("images") != ["static/description/banner.png"]:
        raise ValueError("set the manifest preview to banner.png")
    if (folder / "icon.png").read_bytes() != (SKILL / "icon.png").read_bytes():
        raise ValueError("restore the shared icon")
    markup = (folder / "index.html").read_text(encoding="utf-8")
    if not markup.isascii():
        raise ValueError("encode non-ASCII text and alt attributes with HTML entities for Odoo Apps")
    page = Listing()
    page.feed(markup)
    page.close()
    if page.tags or "{{" in markup or "}}" in markup:
        raise ValueError("unclosed tags or template placeholders")
    text = " ".join(" ".join(page.text).split())
    series = manifest["version"].split(".")[0]
    for part in (f"Odoo {series}", module.name, "Before you install", "BSL 1.1",
                 "Oduist Connect Alchemy", "original Oduist Connect branding"):
        if part not in text:
            raise ValueError(f"missing {part}")
    match = re.search(r"\b(\d+) features\b", text)
    if not match or not page.features or int(match[1]) != page.features:
        raise ValueError(f"expected a total of {page.features} features")
    license_text = " ".join((module / "LICENSE").read_text(encoding="utf-8").split())
    for term in ("Business Source License 1.1", "remains visible in the user interface",
                 "requires a separate commercial license"):
        if term not in license_text:
            raise ValueError("review LICENSE against the published terms")
    if page.images[:1] != ["alchemy.png"]:
        raise ValueError("expected alchemy.png in the hero")
    if (len(page.images) > 1) != ("Screenshots" in text):
        raise ValueError("check screenshot labeling")
    sizes = {"alchemy.png": (820, 753), "banner.png": (1440, 720)}
    for image in [*page.images, "banner.png"]:
        with (folder / image).open("rb") as stream:
            header = stream.read(24)
        if not header.startswith(b"\x89PNG\r\n\x1a\n") or len(header) < 24:
            raise ValueError(f"invalid PNG {image}")
        if image in sizes and struct.unpack(">II", header[16:]) != sizes[image]:
            raise ValueError(f"check dimensions of {image}")
    return len(page.images) - 1, page.features


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true")
    parser.add_argument("modules", nargs="*")
    args = parser.parse_args()
    if args.all == bool(args.modules):
        parser.error("specify --all or one or more module names")
    modules = (sorted(f.parent.name for f in Path(".").glob("connect*/__manifest__.py"))
               if args.all else args.modules)
    count = screenshots = features = illustrated = 0
    errors = []
    for name in modules:
        if not MODULE.fullmatch(name):
            parser.error(f"unexpected module name {name}")
        module = Path(name)
        try:
            manifest = ast.literal_eval((module / "__manifest__.py").read_text(encoding="utf-8"))
            if manifest.get("category") == "Hidden" or not manifest.get("installable", True):
                if args.all:
                    continue
                raise ValueError("not a public module")
            images, items = check(module, manifest)
            count += 1
            screenshots += images
            illustrated += bool(images)
            features += items
        except (OSError, ValueError, SyntaxError) as error:
            errors.append(f"{name} — {error}")
    if errors or not count:
        parser.exit(1, "\n".join(errors or ["No public modules found"]) + "\n")
    print(f"{count} listings, {features} features, {screenshots} screenshots on {illustrated} pages")


if __name__ == "__main__":
    main()
