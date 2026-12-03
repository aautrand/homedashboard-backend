import json
import time
from logging import getLogger

from flask import Blueprint, current_app, request

from dashboard.src.prints.print_manager import PrintManager
from dashboard.src.prints.receipts.formatter import (
    DocumentPrinterFormatter,
    DocumentPrintError,
)

logger = getLogger(__name__)

prints = Blueprint("print", __name__, url_prefix="/prints")


@prints.route("/", methods=["POST"])
def print_text():
    data = request.get_json()
    text = data.get("text", [])

    print_manager = PrintManager()
    text = print_manager.print_text(text)
    rabbit_client = current_app.config["message_broker_client"]
    rabbit_client.send_message(
        exchange="", routing_key="text_print", body=json.dumps(text)
    )
    return {"status": "complete"}


@prints.route("/document", methods=["POST"])
def print_document():
    """Print a structured document: title, sections of label/value rows and
    an optional picture. Any client can print through this without the
    backend knowing what the document is about.

    Body (schema_version 1):
        {
          "schema_version": 1,
          "receipt": {
            "title": "...", "subtitle": "...",
            "sections": [{"heading": "...", "rows": [{"label": "", "value": ""}]}]
          },
          "image": {"format": "png", "data_base64": "..."} | null
        }

    Other top-level fields (e.g. EngChef's tool, inputs, results) are ignored.
    Every POST is a new print job.
    """
    document = request.get_json(silent=True)
    try:
        instructions = DocumentPrinterFormatter().process(document)
    except DocumentPrintError as e:
        return {"message": str(e)}, 400
    except Exception:
        logger.exception("Could not upload document image")
        return {"message": "Could not store the image for printing"}, 502

    logger.info("Printing document %r", document["receipt"].get("title"))
    try:
        rabbit_client = current_app.config["message_broker_client"]
        rabbit_client.send_message(
            exchange="", routing_key="image_print", body=json.dumps(instructions)
        )
    except Exception:
        logger.exception("Could not queue document print")
        return {"message": "Could not reach the printer queue"}, 502

    return {"message": "Sent to printer"}


@prints.route("/stream", methods=["POST"])
def stream_print():
    """
    Stream text to printer line-by-line without auto-cutting.

    Single message:
        POST { "text": "Hello world" } - prints a line
        POST { "cut": true } - cuts the paper

    Batch with delay:
        POST {
            "messages": [
                { "text": "Line 1" },
                { "text": "Line 2" },
                { "cut": true }
            ],
            "delay": 2
        }
    """
    data = request.get_json()
    rabbit_client = current_app.config["message_broker_client"]
    time.sleep(10)
    # Batch mode: send each message individually with delay between
    if "messages" in data:
        messages = data.get("messages", [])
        delay = data.get("delay", 0)
        count = 0

        for i, msg in enumerate(messages):
            if msg.get("cut"):
                message = {"type": "cut"}
            else:
                text = msg.get("text", "")
                message = {"type": "line", "text": text + "\n\n\n\n\n\n\n\n"}

            print(message)
            rabbit_client.send_message(
                exchange="", routing_key="stream_print", body=json.dumps(message)
            )
            count += 1

            # Delay between messages (but not after the last one)
            if delay > 0 and i < len(messages) - 1:
                time.sleep(delay)

        return {"status": "sent", "count": count}

    # Single message mode (original behavior)
    if data.get("cut"):
        message = {"type": "cut"}
    else:
        text = data.get("text", "")
        message = {"type": "line", "text": text + "\n\n\n\n\n\n\n\n"}
    print(message)
    rabbit_client.send_message(
        exchange="", routing_key="stream_print", body=json.dumps(message)
    )
    return {"status": "sent"}
