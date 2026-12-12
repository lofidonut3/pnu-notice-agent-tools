"""Verify the configured SMTP envelope and reset it before any message data."""

import os
import smtplib
import ssl
from email.message import EmailMessage

from .delivery import SMTPConfig


def check_envelope(config: SMTPConfig, recipient: str) -> dict[str, int]:
    if not config.starttls or not config.username or not config.password:
        raise ValueError("This check requires STARTTLS and authenticated SMTP.")

    # Parse the same From/To headers as send_email and check a single recipient.
    envelope = EmailMessage()
    envelope["From"] = config.sender
    envelope["To"] = recipient
    sender_addresses = envelope["From"].addresses
    recipients = envelope["To"].addresses
    if len(sender_addresses) != 1 or len(recipients) != 1:
        raise ValueError("This check requires one sender and one recipient.")

    codes = {}

    def check(command: str, reply: tuple[int, bytes], expected: tuple[int, ...]) -> None:
        code, _ = reply
        if code not in expected:
            raise smtplib.SMTPResponseException(code, b"")
        codes[command] = code

    with smtplib.SMTP(config.host, config.port, timeout=30) as smtp:
        check("EHLO", smtp.ehlo(), (250,))
        check("STARTTLS", smtp.starttls(context=ssl.create_default_context()), (220,))
        check("EHLO_TLS", smtp.ehlo(), (250,))
        check("AUTH", smtp.login(config.username, config.password), (235,))
        check("MAIL", smtp.mail(sender_addresses[0].addr_spec), (250,))
        try:
            check("RCPT", smtp.rcpt(recipients[0].addr_spec), (250, 251))
        finally:
            check("RSET", smtp.rset(), (250,))
    return codes


def main() -> int:
    try:
        codes = check_envelope(SMTPConfig.from_env(), os.environ["PNU_EMAIL_TO"])
    except smtplib.SMTPResponseException as error:
        # SMTP reply text may contain the account, recipient or server name.
        print(f"SMTP check failed (reply {error.smtp_code}).")
        return 1
    except Exception:
        print("SMTP check failed without a protocol reply.")
        return 1
    print(" ".join(f"{command}={code}" for command, code in codes.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
