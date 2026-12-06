"""Keep keys out of the server log, whoever writes to it.

The app's own log lines are redacted where they are written. This covers everything else: the
provider SDKs and the HTTP library log request details and exception tracebacks when their debug
logging is on (ANTHROPIC_LOG=debug, OPENAI_LOG=debug, or a root logger at DEBUG), and an
exception's message can quote the header it failed to send.

install() wraps the factory that creates every log record, so the text is cleaned before any
handler sees it: the console, a file, or a hosted log drain.
"""

import logging
import traceback

from papertrail.collectors.common import without_secrets


def install() -> None:
    """Redact every log record made from now on. Safe to call more than once."""
    previous = logging.getLogRecordFactory()
    if getattr(previous, "redacts_secrets", False):
        return

    def factory(*args, **kwargs) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        try:
            message = record.getMessage()
            if without_secrets(message) != message:
                # Clean the text arguments in place first. Some formatters read record.args
                # themselves (uvicorn's access log unpacks them), so their shape has to survive.
                if isinstance(record.msg, str):
                    record.msg = without_secrets(record.msg)
                if isinstance(record.args, tuple):
                    record.args = tuple(without_secrets(arg) if isinstance(arg, str) else arg for arg in record.args)
                message = record.getMessage()
                cleaned = without_secrets(message)
                if cleaned != message:
                    # The secret is inside an object's text (a request, a URL, a dict of headers)
                    record.msg, record.args = cleaned, None
            if record.exc_info and record.exc_info[0] is not None:
                trace = "".join(traceback.format_exception(*record.exc_info)).rstrip("\n")
                cleaned = without_secrets(trace)
                if cleaned != trace:
                    # Handlers print exc_text when it is set, and would format exc_info again if it were kept
                    record.exc_text, record.exc_info = cleaned, None
        except Exception:  # a log line must never be the thing that breaks a request
            pass
        return record

    factory.redacts_secrets = True
    logging.setLogRecordFactory(factory)
