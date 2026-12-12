import smtplib
import ssl
from dataclasses import replace

import pytest

from pnu_event_gate import smtp_connectivity
from pnu_event_gate.delivery import SMTPConfig


CONFIG = SMTPConfig("smtp.example.test", 587, "user", "test-password", "Notice <from@example.test>")
RECIPIENT = "Student <to@example.test>"


@pytest.fixture
def session(monkeypatch):
    calls = []
    replies = {}

    def reply(command, code):
        calls.append(command)
        return replies.get(command, code), b"account details must stay private"

    class SMTP:
        def __init__(self, host, port, timeout):
            assert (host, port, timeout) == (CONFIG.host, CONFIG.port, 30)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            calls.append("QUIT")

        def ehlo(self):
            return reply("EHLO", 250)

        def starttls(self, *, context):
            assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
            return reply("STARTTLS", 220)

        def login(self, username, password):
            assert (username, password) == (CONFIG.username, CONFIG.password)
            return reply("AUTH", 235)

        def mail(self, sender):
            assert sender == "from@example.test"
            return reply("MAIL", 250)

        def rcpt(self, recipient):
            assert recipient == "to@example.test"
            return reply("RCPT", 250)

        def rset(self):
            return reply("RSET", 250)

    monkeypatch.setattr(smtp_connectivity.smtplib, "SMTP", SMTP)
    return calls, replies


def test_connectivity_accepts_forwarding_and_resets_without_data(session):
    calls, replies = session
    replies["RCPT"] = 251
    result = smtp_connectivity.check_envelope(CONFIG, RECIPIENT)
    assert calls == ["EHLO", "STARTTLS", "EHLO", "AUTH", "MAIL", "RCPT", "RSET", "QUIT"]
    assert result == {"EHLO": 250, "STARTTLS": 220, "EHLO_TLS": 250, "AUTH": 235,
                      "MAIL": 250, "RCPT": 251, "RSET": 250}


@pytest.mark.parametrize(("failed_command", "code", "final_commands"), [
    ("STARTTLS", 454, ["STARTTLS", "QUIT"]),
    ("AUTH", 535, ["AUTH", "QUIT"]),
    ("MAIL", 550, ["MAIL", "QUIT"]),
    ("RCPT", 550, ["RCPT", "RSET", "QUIT"]),
    ("RSET", 451, ["RSET", "QUIT"]),
])
def test_connectivity_rejects_unexpected_replies(session, failed_command, code, final_commands):
    calls, replies = session
    replies[failed_command] = code
    with pytest.raises(smtplib.SMTPResponseException) as error:
        smtp_connectivity.check_envelope(CONFIG, RECIPIENT)
    assert error.value.smtp_code == code
    assert calls[-len(final_commands):] == final_commands


def test_connectivity_rejects_cleartext_before_connecting(session):
    with pytest.raises(ValueError):
        smtp_connectivity.check_envelope(replace(CONFIG, starttls=False), RECIPIENT)
    assert session[0] == []


@pytest.mark.parametrize(("error", "expected"), [
    (smtplib.SMTPAuthenticationError(535, b"user: confidential"), "SMTP check failed (reply 535)."),
    (OSError("confidential hostname"), "SMTP check failed without a protocol reply."),
])
def test_workflow_failure_output_discards_private_text(monkeypatch, capsys, error, expected):
    def fail(*args):
        raise error
    monkeypatch.setattr(SMTPConfig, "from_env", lambda: CONFIG)
    monkeypatch.setenv("PNU_EMAIL_TO", RECIPIENT)
    monkeypatch.setattr(smtp_connectivity, "check_envelope", fail)
    assert smtp_connectivity.main() == 1
    assert capsys.readouterr().out.strip() == expected
