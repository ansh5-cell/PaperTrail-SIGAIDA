"""The log-record redactor: keys never reach a log line, and log lines still work."""

import logging

import pytest

from papertrail import config, logsafe

KEY = "sk-proj-LOGGEDkey0123456789abcdefghijklmnopqrstuvwxyz"


@pytest.fixture(autouse=True)
def installed():
    logsafe.install()


def test_install_is_idempotent():
    factory = logging.getLogRecordFactory()
    logsafe.install()
    assert logging.getLogRecordFactory() is factory


def test_a_key_in_a_log_argument_is_blanked_and_the_arguments_keep_their_shape():
    """uvicorn's access formatter unpacks record.args, so redaction must not replace them with None.

    Found on a running server: GET /search?q=sk-proj-... made the access log print a
    "--- Logging error ---" traceback instead of the request line.
    """
    from uvicorn.logging import AccessFormatter

    record = logging.getLogger("uvicorn.access").makeRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", f"/search?q={KEY}&api_key=oa-123", "1.1", 200), None,
    )
    assert isinstance(record.args, tuple) and len(record.args) == 5 and record.args[4] == 200
    line = AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False).format(record)
    assert line == '127.0.0.1:5000 - "GET /search?q=sk-***&api_key=*** HTTP/1.1" 200 OK'


def test_keys_are_blanked_wherever_they_sit_in_a_record(caplog, monkeypatch):
    monkeypatch.setattr(config, "OWNER_PASSCODE", "the-owner-passcode-value")
    log = logging.getLogger("some.library")

    class Holder:  # an object whose text holds the key, like an SDK's request or URL object
        def __str__(self):
            return f"<Request Authorization: Bearer {KEY}>"

    with caplog.at_level(logging.DEBUG):
        log.debug("plain %s", "text")
        log.info("message with the key inline: " + KEY)
        log.info("as an argument: %s and a number %d", KEY, 7)
        log.info("in a mapping: %(headers)s", {"headers": {"authorization": f"Bearer {KEY}"}})
        log.info("as an object: %s", Holder())
        log.info("passcode %s", "the-owner-passcode-value")
        try:
            raise RuntimeError(f"could not send header Bearer {KEY}")
        except RuntimeError:
            log.exception("with a traceback")

    assert KEY not in caplog.text and KEY[-8:] not in caplog.text and "the-owner-passcode" not in caplog.text
    assert "plain text" in caplog.text and "a number 7" in caplog.text
    assert "Traceback" in caplog.text and "RuntimeError: could not send header Bearer ***" in caplog.text
