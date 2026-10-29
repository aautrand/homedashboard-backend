import base64
import binascii
import hashlib
import os
import tempfile
import textwrap
import unicodedata
from datetime import datetime
from typing import Dict, List, Optional

from dashboard.src.prints.receipts.section import Section
from dashboard.src.storage import get_storage_client
from dashboard.src.utils.helpers import get_hash, latex_to_png

# Characters per line on the receipt paper. Anything we lay out by hand -
# wrapping, centring - has to agree with this or it lands off-centre. Common
# values: 32 (58mm paper), 42, 48 (80mm paper, Font A). Override per printer
# with the RECEIPT_WIDTH environment variable.
RECEIPT_WIDTH = int(os.getenv("RECEIPT_WIDTH", "48"))


class ReceiptFormatter:
    def __init__(self, dt: datetime = None):
        self.dt = dt or datetime.now()
        self.sections: List[Section] = []

    def add_section(self, section: Section) -> None:
        self.sections.append(section)

    def build(self, title=None) -> Dict:
        # format like "__Oct 2, 2025__"
        if title is None:
            task_print = {
                "title": f"  {self.dt.strftime('%b')} {self.dt.day}, {self.dt.year}  ",
            }
        else:
            task_print = {"title": title}

        for section in self.sections:
            task_print[section.title] = section.render()

        return task_print


class PrinterFormatter:

    def __init__(self):
        self.instructions = {"instructions": []}

    def _process_latex(
        self,
        img_source,
        high_density_vertical=True,
        high_density_horizontal=True,
        impl="bitImageRaster",
        fragment_height=960,
        center=False,
    ):
        latex_hash = get_hash(img_source)
        out_dir = tempfile.gettempdir()
        fname = os.path.join(out_dir, f"{latex_hash}.png")
        latex_to_png(img_source, fname, fontsize=9, dpi=300, pad_inches=0.05)

        # Upload to MinIO
        storage_client = get_storage_client("minio")
        file_location = storage_client.upload_file(fname)

        self.instructions["instructions"].append(
            {
                "image": {
                    "img_source": file_location,
                    "high_density_vertical": high_density_vertical,
                    "high_density_horizontal": high_density_horizontal,
                    "impl": impl,
                    "fragment_height": fragment_height,
                    "center": center,
                }
            }
        )

    def _process_image(
        self,
        img_source,
        high_density_vertical=True,
        high_density_horizontal=True,
        impl="bitImageRaster",
        fragment_height=960,
        center=False,
    ):
        self.instructions["instructions"].append(
            {
                "image": {
                    "img_source": img_source,
                    "high_density_vertical": high_density_vertical,
                    "high_density_horizontal": high_density_horizontal,
                    "impl": impl,
                    "fragment_height": fragment_height,
                    "center": center,
                }
            }
        )

    def _process_qr(
        self,
        content,
        ec=0,
        size=3,
        model=2,
        native=False,
        center=False,
        impl=None,
        image_arguments=None,
    ):
        self.instructions["instructions"].append(
            {
                "qr": {
                    "content": content,
                    "ec": ec,
                    "size": size,
                    "model": model,
                    "native": native,
                    "center": center,
                    "impl": impl,
                    "image_arguments": image_arguments,
                }
            }
        )

    def _process_barcode(
        self,
        code,
        bc="EAN13",
        height=64,
        width=3,
        pos="BELOW",
        font="A",
        align_ct=True,
        function_type=None,
        check=True,
        force_software=False,
    ):
        self.instructions["instructions"].append(
            {
                "barcode": {
                    "code": code,
                    "bc": bc,
                    "height": height,
                    "width": width,
                    "pos": pos,
                    "font": font,
                    "align_ct": align_ct,
                    "function_type": function_type,
                    "check": check,
                    "force_software": force_software,
                }
            }
        )

    def _process_text(self, text):
        self.instructions["instructions"].append({"text": text})

    def _process_textln(self, text):
        max_width = RECEIPT_WIDTH
        # wrap on word boundaries, never cutting words
        lines = textwrap.wrap(
            text, width=max_width, break_long_words=False, replace_whitespace=False
        )
        for line in lines:
            self.instructions["instructions"].append({"textln": line})

    def _process_ln(self, count=1):
        self.instructions["instructions"].append({"ln": count})

    def _process_set(
        self,
        align=None,
        font=None,
        bold=None,
        underline=None,
        width=None,
        height=None,
        density=None,
        invert=None,
        smooth=None,
        flip=None,
        normal_textsize=None,
        double_width=None,
        double_height=None,
        custom_size=None,
    ):
        self.instructions["instructions"].append(
            {
                "set": {
                    "align": align,
                    "font": font,
                    "bold": bold,
                    "underline": underline,
                    "width": width,
                    "height": height,
                    "density": density,
                    "invert": invert,
                    "smooth": smooth,
                    "flip": flip,
                    "normal_textsize": normal_textsize,
                    "double_width": double_width,
                    "double_height": double_height,
                    "custom_size": custom_size,
                },
            }
        )

    def _process_block_text(self, txt, font="0", columns=None):
        self.instructions["instructions"].append(
            {
                "block_text": txt,
                "font": font,
                "columns": columns,
            }
        )


class MathPrinterFormatter(PrinterFormatter):

    def add_title(self, title):
        self._process_set(invert=True)
        self._process_textln(title)
        self._process_set(invert=False)
        self._process_ln(2)

    def add_problems(self, problems):
        for idx, problem in enumerate(problems, start=1):

            self._process_textln(f"-----------Problem {str(idx)} ------------")
            for element in problem["elements"]:
                if element["kind"] == "text":
                    self._process_textln(element["content"])
                if element["kind"] == "latex":
                    self._process_latex(element["content"])
                if element["kind"] == "image":
                    self._process_textln(element["content"])
                if element["kind"] == "barcode":
                    self._process_barcode(element["content"])
                if element["kind"] == "qr":
                    self._process_qr(element["content"])
            self._process_ln(2)

    def add_problem_hash(self, problem_hash):
        self_host = os.getenv("SELF_HOST", "localhost")
        self._process_qr(f"http://{self_host}:8050/learning/score/{problem_hash}")

    def add_score(self, problem_count):
        self._process_ln(5)
        self._process_textln(f"______ / {problem_count}")

    def process(self, raw_problems):
        self.add_title(raw_problems["topic"])
        self.add_problems(raw_problems["problems"])
        self.add_score(len(raw_problems["problems"]))
        self.add_problem_hash(raw_problems["problem_hash"])

        return self.instructions


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

# Characters the printer's code page can't be relied on for. Anything not
# listed here falls back to its NFKD form (₁ -> 1), then to "?".
TRANSLITERATIONS = {
    "Ø": "dia",
    "ø": "dia",
    "⌀": "dia",
    "°": " deg",
    "×": "x",
    "⚠": "!",
    "–": "-",
    "—": "-",
    "−": "-",
    "·": "-",
    "•": "*",
    "±": "+/-",
    "≈": "~",
    "≤": "<=",
    "≥": ">=",
    "µ": "u",
    "π": "pi",
    "…": "...",
    "‘": "'",
    "’": "'",
    "“": '"',
    "”": '"',
}


def to_printable(text) -> str:
    """Reduce `text` to plain ASCII the receipt printer can print."""
    out = []
    for char in str(text):
        if char.isascii():
            out.append(char)
        elif char in TRANSLITERATIONS:
            out.append(TRANSLITERATIONS[char])
        else:
            folded = unicodedata.normalize("NFKD", char)
            folded = folded.encode("ascii", "ignore").decode()
            out.append(folded or "?")
    return "".join(out)


class DocumentPrintError(ValueError):
    """The document can't be printed as sent; the message says why."""


class DocumentPrinterFormatter(PrinterFormatter):
    """Lays out a structured document (`POST /prints/document`).

    The client sends ready-made display strings, so nothing here knows what
    the document is about: title, subtitle, then each section's rows as
    "label ....... value", then the picture. New features that need printing
    send this shape rather than adding a format of their own.
    """

    def __init__(self, width: int = RECEIPT_WIDTH):
        super().__init__()
        self.width = width

    def _process_lines(self, lines):
        # Already laid out to the paper width; _process_textln would re-wrap
        # and strip the padding that right-aligns values.
        for line in lines:
            self.instructions["instructions"].append({"textln": line})

    def _wrap(self, text) -> List[str]:
        return textwrap.wrap(text, width=self.width) or [""]

    def layout_row(self, label: str, value: str) -> List[str]:
        """Label on the left, value right-aligned; the value drops to its own
        line(s) when both don't fit on one."""
        label, value = to_printable(label).strip(), to_printable(value).strip()
        if not label:
            return self._wrap(value)
        if len(label) + 1 + len(value) <= self.width:
            return [label + value.rjust(self.width - len(label))]
        return self._wrap(label) + [
            line.rjust(self.width) for line in self._wrap(value)
        ]

    def add_header(self, title, subtitle):
        self._process_set(align="center", bold=True, double_height=True)
        self._process_lines(self._wrap(to_printable(title)))
        self._process_set(align="center", bold=False, normal_textsize=True)
        if subtitle:
            self._process_lines(self._wrap(to_printable(subtitle)))
        self._process_set(align="left")
        self._process_ln()

    def add_section(self, section: dict):
        heading = section.get("heading")
        if heading:
            self._process_set(bold=True)
            self._process_lines(self._wrap(to_printable(heading)))
            self._process_set(bold=False)
        for row in section.get("rows") or []:
            self._process_lines(
                self.layout_row(row.get("label") or "", row.get("value") or "")
            )
        self._process_ln()

    def add_png(self, png: bytes):
        """Upload the picture to MinIO and print it 1:1, centred."""
        name = f"print-{hashlib.sha256(png).hexdigest()}.png"
        fname = os.path.join(tempfile.gettempdir(), name)
        with open(fname, "wb") as f:
            f.write(png)
        try:
            file_location = get_storage_client("minio").upload_file(fname)
        finally:
            os.remove(fname)
        self._process_image(file_location, center=True)

    @staticmethod
    def decode_image(image) -> Optional[bytes]:
        """The PNG bytes of a document's `image`, or None when it has none."""
        if image is None:
            return None
        if not isinstance(image, dict) or image.get("format") != "png":
            raise DocumentPrintError("image.format must be 'png'")
        try:
            png = base64.b64decode(image.get("data_base64") or "", validate=True)
        except (binascii.Error, TypeError):
            raise DocumentPrintError("image.data_base64 is not valid base64")
        if not png.startswith(PNG_SIGNATURE):
            raise DocumentPrintError("image.data_base64 is not a PNG")
        return png

    @staticmethod
    def validate(document) -> None:
        if not isinstance(document, dict):
            raise DocumentPrintError("Body must be a JSON object")
        if document.get("schema_version") != 1:
            raise DocumentPrintError(
                f"Unsupported schema_version {document.get('schema_version')!r}; expected 1"
            )
        receipt = document.get("receipt")
        if not isinstance(receipt, dict):
            raise DocumentPrintError("receipt is required")
        sections = receipt.get("sections") or []
        if not isinstance(sections, list) or not all(
            isinstance(s, dict)
            and isinstance(s.get("rows") or [], list)
            and all(isinstance(r, dict) for r in s.get("rows") or [])
            for s in sections
        ):
            raise DocumentPrintError(
                "receipt.sections must be a list of {heading, rows}"
            )

    def process(self, document: dict) -> Dict:
        """Validate `document` and return its print instructions.

        Raises DocumentPrintError for a document that can't be printed. The image
        is checked before anything is uploaded.
        """
        self.validate(document)
        png = self.decode_image(document.get("image"))
        receipt = document["receipt"]

        self.add_header(receipt.get("title") or "", receipt.get("subtitle"))
        for section in receipt.get("sections") or []:
            self.add_section(section)
        if png is not None:
            self.add_png(png)
        self._process_ln(3)

        return self.instructions
