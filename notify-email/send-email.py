#!/usr/bin/env python3
"""Send a plain-text email using settings from an INI file."""
import argparse
import configparser
import os
import smtplib
import ssl
import sys
from email.message import EmailMessage
from pathlib import Path


DEFAULT_CONFIG = Path(__file__).with_name("smtp.ini")
TEST_SUBJECT = "SMTP configuration test"
TEST_BODY = (
    "This is a test email from send_email.py.\n"
    "The SMTP settings were accepted for delivery."
)


def read_settings(config_path):
    config = configparser.ConfigParser(interpolation=None)
    with open(config_path, encoding="utf-8") as config_file:
        config.read_file(config_file)

    host = config.get("smtp", "host")
    port = config.getint("smtp", "port", fallback=587)
    security = config.get("smtp", "security", fallback="starttls").lower()
    username = config.get("smtp", "username")
    password = config.get("smtp", "password")
    sender = config.get("email", "sender")
    recipients = [
        address.strip()
        for address in config.get("email", "recipients").split(",")
        if address.strip()
    ]

    if not host or not username or not password or not sender or not recipients:
        raise ValueError("SMTP host, credentials, sender, and recipients must be configured")
    if not 1 <= port <= 65535:
        raise ValueError(f"Invalid SMTP port: {port}")
    if security not in {"starttls", "ssl", "none"}:
        raise ValueError("SMTP security must be one of: starttls, ssl, none")
    return host, port, security, username, password, sender, recipients


def send_email(config_path, subject, body):
    host, port, security, username, password, sender, recipients = read_settings(
        config_path
    )
    message = EmailMessage()
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    message["Subject"] = subject
    message.set_content(body)

    if security == "ssl":
        with smtplib.SMTP_SSL(
            host, port, timeout=30, context=ssl.create_default_context()
        ) as server:
            server.login(username, password)
            refused = server.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=30) as server:
            if security == "starttls":
                server.ehlo()
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
            server.login(username, password)
            refused = server.send_message(message)
    if refused:
        raise smtplib.SMTPRecipientsRefused(refused)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        default=os.environ.get("SMTP_CONFIG", str(DEFAULT_CONFIG)),
        help="INI settings file (default: SMTP_CONFIG or smtp.ini beside this script)",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--subject", help="Email subject; the body is read from stdin")
    mode.add_argument(
        "--test",
        action="store_true",
        help="send a test email to the recipients configured in the INI file",
    )
    args = parser.parse_args(argv)

    subject = TEST_SUBJECT if args.test else args.subject
    body = TEST_BODY if args.test else sys.stdin.read()
    try:
        send_email(args.config, subject, body)
    except (configparser.Error, OSError, smtplib.SMTPException, ValueError) as error:
        print(f"Email failed: {error}", file=sys.stderr)
        return 1

    if args.test:
        print("Test email sent successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
