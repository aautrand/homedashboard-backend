import base64
from datetime import datetime
from unittest.mock import patch

import pytest

from dashboard.src.prints.receipts.formatter import (
    PNG_SIGNATURE,
    DocumentPrinterFormatter,
    DocumentPrintError,
    MathPrinterFormatter,
    PrinterFormatter,
    ReceiptFormatter,
    to_printable,
)
from dashboard.src.prints.receipts.section import (
    MultiElementSection,
    SingleElementSection,
)


class TestReceiptFormatter:

    def test_build_default_title(self):
        dt = datetime(2025, 10, 2)
        rf = ReceiptFormatter(dt=dt)
        result = rf.build()
        assert result["title"] == "  Oct 2, 2025  "

    def test_build_custom_title(self):
        rf = ReceiptFormatter()
        result = rf.build(title="Custom Title")
        assert result["title"] == "Custom Title"

    def test_build_empty_title(self):
        rf = ReceiptFormatter()
        result = rf.build(title="")
        assert result["title"] == ""

    def test_add_section(self):
        rf = ReceiptFormatter()
        section = MultiElementSection(title="Weather", items=["Sunny", "Warm"])
        rf.add_section(section)
        result = rf.build()
        assert "Weather" in result
        assert result["Weather"] == ["Sunny", "Warm"]

    def test_multiple_sections(self):
        rf = ReceiptFormatter()
        rf.add_section(MultiElementSection(title="A", items=["1"]))
        rf.add_section(MultiElementSection(title="B", items=["2"]))
        result = rf.build()
        assert result["A"] == ["1"]
        assert result["B"] == ["2"]

    def test_single_element_section(self):
        rf = ReceiptFormatter()
        rf.add_section(SingleElementSection(title="Note", item="Remember"))
        result = rf.build()
        assert result["Note"] == ["Remember"]


class TestPrinterFormatter:

    def test_init(self):
        pf = PrinterFormatter()
        assert pf.instructions == {"instructions": []}

    def test_process_text(self):
        pf = PrinterFormatter()
        pf._process_text("hello")
        assert pf.instructions["instructions"] == [{"text": "hello"}]

    def test_process_textln_short(self):
        pf = PrinterFormatter()
        pf._process_textln("short line")
        assert pf.instructions["instructions"] == [{"textln": "short line"}]

    def test_process_textln_wraps_long(self):
        pf = PrinterFormatter()
        long_text = "word " * 20  # ~100 chars
        pf._process_textln(long_text.strip())
        assert len(pf.instructions["instructions"]) >= 2
        for instr in pf.instructions["instructions"]:
            assert "textln" in instr

    def test_process_ln(self):
        pf = PrinterFormatter()
        pf._process_ln(3)
        assert pf.instructions["instructions"] == [{"ln": 3}]

    def test_process_image(self):
        pf = PrinterFormatter()
        pf._process_image("http://img.png")
        instr = pf.instructions["instructions"][0]
        assert "image" in instr
        assert instr["image"]["img_source"] == "http://img.png"

    def test_process_qr(self):
        pf = PrinterFormatter()
        pf._process_qr("https://example.com")
        instr = pf.instructions["instructions"][0]
        assert "qr" in instr
        assert instr["qr"]["content"] == "https://example.com"

    def test_process_barcode(self):
        pf = PrinterFormatter()
        pf._process_barcode("1234567890123")
        instr = pf.instructions["instructions"][0]
        assert "barcode" in instr
        assert instr["barcode"]["code"] == "1234567890123"

    def test_process_set(self):
        pf = PrinterFormatter()
        pf._process_set(bold=True, align="center")
        instr = pf.instructions["instructions"][0]
        assert instr["set"]["bold"] is True
        assert instr["set"]["align"] == "center"

    def test_process_block_text(self):
        pf = PrinterFormatter()
        pf._process_block_text("block content", font="1", columns=20)
        instr = pf.instructions["instructions"][0]
        assert instr["block_text"] == "block content"
        assert instr["font"] == "1"
        assert instr["columns"] == 20


class TestMathPrinterFormatter:

    def test_add_title(self):
        mpf = MathPrinterFormatter()
        mpf.add_title("Algebra")
        instrs = mpf.instructions["instructions"]
        # Should be: set(invert=True), textln, set(invert=False), ln(2)
        assert len(instrs) == 4
        assert instrs[0]["set"]["invert"] is True
        assert "textln" in instrs[1]
        assert instrs[2]["set"]["invert"] is False
        assert instrs[3]["ln"] == 2

    @patch("dashboard.src.prints.receipts.formatter.get_storage_client")
    @patch("dashboard.src.prints.receipts.formatter.latex_to_png")
    def test_add_problems_text_element(self, mock_latex, mock_storage):
        mpf = MathPrinterFormatter()
        problems = [{"elements": [{"kind": "text", "content": "Solve for x"}]}]
        mpf.add_problems(problems)
        # Should have: textln(divider), textln(content), ln(2)
        instrs = mpf.instructions["instructions"]
        assert any("textln" in i and "Problem 1" in i.get("textln", "") for i in instrs)

    def test_add_score(self):
        mpf = MathPrinterFormatter()
        mpf.add_score(5)
        instrs = mpf.instructions["instructions"]
        assert instrs[0]["ln"] == 5
        assert "______ / 5" in instrs[1].get("textln", "")

    @patch.dict("os.environ", {"SELF_HOST": "10.0.0.1"})
    def test_add_problem_hash(self):
        mpf = MathPrinterFormatter()
        mpf.add_problem_hash("abc123")
        instrs = mpf.instructions["instructions"]
        assert (
            instrs[0]["qr"]["content"] == "http://10.0.0.1:8050/learning/score/abc123"
        )

    @patch("dashboard.src.prints.receipts.formatter.get_storage_client")
    @patch("dashboard.src.prints.receipts.formatter.latex_to_png")
    def test_process(self, mock_latex, mock_storage):
        mpf = MathPrinterFormatter()
        raw = {
            "topic": "Math",
            "problems": [{"elements": [{"kind": "text", "content": "2+2"}]}],
            "problem_hash": "hash123",
        }
        result = mpf.process(raw)
        assert "instructions" in result
        assert len(result["instructions"]) > 0


def sample_document(**overrides):
    document = {
        "schema_version": 1,
        "tool": "spur-gear",
        "receipt": {
            "title": "SPUR GEAR GENERATOR",
            "subtitle": "Big gear · 2026-10-21 14:05",
            "sections": [
                {
                    "heading": "Design",
                    "rows": [{"label": "Module m", "value": "2.00 mm"}],
                },
                {
                    "heading": "Warnings",
                    "rows": [{"label": "", "value": "Contact ratio 1.12 is low"}],
                },
            ],
        },
        "image": None,
    }
    document.update(overrides)
    return document


def png_image(data=PNG_SIGNATURE + b"rest"):
    return {"format": "png", "data_base64": base64.b64encode(data).decode()}


def textlns(instructions):
    return [i["textln"] for i in instructions["instructions"] if "textln" in i]


class TestToPrintable:

    def test_ascii_unchanged(self):
        assert to_printable("Module m 2.00 mm") == "Module m 2.00 mm"

    def test_transliterations(self):
        assert to_printable("Ø6 × 20° ⚠ a–b") == "dia6 x 20 deg ! a-b"

    def test_subscript_folds_to_digit(self):
        assert to_printable("z₁") == "z1"

    def test_unknown_becomes_question_mark(self):
        assert to_printable("☃") == "?"


class TestDocumentPrinterFormatter:

    def test_row_fits_on_one_line(self):
        ppf = DocumentPrinterFormatter(width=20)
        assert ppf.layout_row("Module m", "2.00 mm") == ["Module m     2.00 mm"]

    def test_row_value_drops_to_next_line(self):
        ppf = DocumentPrinterFormatter(width=20)
        lines = ppf.layout_row("Pitch diameter d1", "40.000 mm")
        assert lines == ["Pitch diameter d1", "           40.000 mm"]

    def test_row_without_label_wraps_value(self):
        ppf = DocumentPrinterFormatter(width=20)
        lines = ppf.layout_row("", "Contact ratio 1.12 is low")
        assert lines == ["Contact ratio 1.12", "is low"]

    def test_row_transliterates(self):
        ppf = DocumentPrinterFormatter(width=20)
        assert ppf.layout_row("Bore", "Ø6") == ["Bore            dia6"]

    def test_process_lays_out_receipt(self):
        result = DocumentPrinterFormatter(width=32).process(sample_document())
        assert textlns(result) == [
            "SPUR GEAR GENERATOR",
            "Big gear - 2026-10-21 14:05",
            "Design",
            "Module m                 2.00 mm",
            "Warnings",
            "Contact ratio 1.12 is low",
        ]
        assert result["instructions"][0]["set"]["bold"] is True
        assert result["instructions"][-1] == {"ln": 3}

    def test_process_without_image_has_no_image_instruction(self):
        result = DocumentPrinterFormatter().process(sample_document())
        assert not any("image" in i for i in result["instructions"])

    @patch("dashboard.src.prints.receipts.formatter.get_storage_client")
    def test_process_uploads_and_prints_image(self, mock_storage):
        mock_storage.return_value.upload_file.return_value = "http://minio/b/x.png"
        result = DocumentPrinterFormatter().process(sample_document(image=png_image()))
        images = [i["image"] for i in result["instructions"] if "image" in i]
        assert len(images) == 1
        assert images[0]["img_source"] == "http://minio/b/x.png"
        assert images[0]["center"] is True
        mock_storage.return_value.upload_file.assert_called_once()

    @pytest.mark.parametrize(
        "document",
        [
            [],
            {"receipt": {}},
            {"schema_version": 2, "receipt": {}},
            {"schema_version": 1},
            {"schema_version": 1, "receipt": {"sections": "Design"}},
            {"schema_version": 1, "receipt": {"sections": [{"rows": ["x"]}]}},
        ],
    )
    def test_rejects_bad_document(self, document):
        with pytest.raises(DocumentPrintError):
            DocumentPrinterFormatter().process(document)

    @pytest.mark.parametrize(
        "image",
        [
            {"format": "jpeg", "data_base64": ""},
            {"format": "png", "data_base64": "not base64!"},
            png_image(b"GIF89a"),
        ],
    )
    @patch("dashboard.src.prints.receipts.formatter.get_storage_client")
    def test_rejects_bad_image_before_upload(self, mock_storage, image):
        with pytest.raises(DocumentPrintError):
            DocumentPrinterFormatter().process(sample_document(image=image))
        mock_storage.assert_not_called()

    def test_ignores_unknown_fields(self):
        document = sample_document(future_field={"x": 1})
        document["receipt"]["sections"][0]["rows"][0]["extra"] = True
        assert DocumentPrinterFormatter().process(document)["instructions"]
