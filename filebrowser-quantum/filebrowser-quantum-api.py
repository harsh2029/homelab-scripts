#!/usr/bin/env python3
"""Copy a completed qBittorrent download to its category folder in FileBrowser."""
import argparse
import configparser
import subprocess
import sys
from pathlib import Path
from pathlib import PurePosixPath
from urllib.parse import urlsplit

import requests

DEFAULT_CONFIG = Path(__file__).with_name("filebrowser.ini")
EMAIL_SCRIPT = Path(__file__).parent.parent / "notify-email" / "send-email.py"


def read_config(config_path):
    config = configparser.ConfigParser(interpolation=None)
    config.optionxform = str
    with open(config_path, encoding="utf-8") as config_file:
        config.read_file(config_file)

    base_url = config.get("filebrowser", "url").rstrip("/")
    token = config.get("filebrowser", "token")
    categories = {
        category: destination.strip()
        for category, destination in config.items("categories", raw=True)
    }

    parsed_url = urlsplit(base_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise ValueError("filebrowser.url must be an absolute HTTP or HTTPS URL")
    if not token.strip():
        raise ValueError("filebrowser.token must not be empty")
    if not categories or any(not category.strip() or not destination for category, destination in categories.items()):
        raise ValueError("categories must contain non-empty names and destinations")
    for destination in categories.values():
        split_destination(destination)

    return base_url, token, categories


def split_source_path(value):
    """Split a qBittorrent path into a FileBrowser source and source-relative path."""
    path = PurePosixPath(value)
    parts = [part for part in path.parts if part not in ("/", "")]
    if not parts or any(part == ".." for part in parts):
        raise ValueError(f"Invalid content path: {value}")

    source, *source_path = parts
    if not source_path:
        raise ValueError(f"Content path must be inside a FileBrowser source: {value}")
    return source, str(PurePosixPath("/", *source_path))


def split_destination(value):
    parts = value.split("/")
    if (
        len(parts) < 2
        or not all(parts)
        or any(part in {".", ".."} for part in parts)
    ):
        raise ValueError(f"Invalid category destination: {value}")
    return parts[0], "/" + "/".join(parts[1:])


def copy_item(source, from_path, to_path, base_url, token,
              to_source=None, overwrite=False, rename=False):
    payload = {
        "action": "copy",
        "items": [{
            "fromSource": source,
            "fromPath": from_path,
            "toSource": to_source or source,
            "toPath": to_path,
        }],
        "overwrite": overwrite,
        "rename": rename,
    }
    resp = requests.patch(
        f"{base_url}/api/resources",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
        timeout=300,
    )
    if resp.status_code == 409:
        raise RuntimeError("Conflict: destination exists; no files were overwritten.")
    resp.raise_for_status()
    return resp


def send_copy_report(email_script, subject, body):
    email_script = Path(email_script).expanduser()
    email_config = email_script.with_name("smtp.ini")
    result = subprocess.run(
        [
            sys.executable,
            str(email_script),
            "--config",
            str(email_config),
            "--subject",
            subject,
        ],
        input=body,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        detail = result.stderr.strip() or f"mailer exited with status {result.returncode}"
        raise RuntimeError(detail)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            'Configure qBittorrent to run: python3 filebrowser-quantum-api.py "%F" "%C" '
            "[--notify-email [--email-script SCRIPT]]"
        ),
    )
    parser.add_argument("content_path", help="qBittorrent %%F content path")
    parser.add_argument("category", help="qBittorrent %%C category")
    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG),
        help="FileBrowser INI file (default: filebrowser.ini beside this script)",
    )
    parser.add_argument(
        "--notify-email",
        action="store_true",
        help="send a result email after the copy attempt",
    )
    parser.add_argument(
        "--email-script",
        metavar="SCRIPT",
        help="mailer script to use with --notify-email (smtp.ini is read beside it)",
    )
    args = parser.parse_args(argv)
    if args.email_script and not args.notify_email:
        parser.error("--email-script requires --notify-email")

    response = None
    copy_error = None
    destination = None
    try:
        base_url, token, category_destinations = read_config(args.config)
        destination = category_destinations.get(args.category)
        source, from_path = split_source_path(args.content_path)
        if destination is None:
            valid_categories = ", ".join(category_destinations)
            raise ValueError(
                f"Unknown category {args.category!r}; expected one of: {valid_categories}"
            )
        to_source, to_path = split_destination(destination)
        response = copy_item(
            source,
            from_path,
            to_path,
            base_url,
            token,
            to_source=to_source,
        )
    except (
        configparser.Error,
        OSError,
        ValueError,
        RuntimeError,
        requests.RequestException,
    ) as error:
        print(f"Copy failed: {error}", file=sys.stderr)
        copy_error = error

    if copy_error is None:
        print(response.status_code, response.text)
        report = (
            "Copy completed successfully.\n"
            f"Content path: {args.content_path}\n"
            f"Category: {args.category}\n"
            f"Destination: {destination}\n"
            f"HTTP status: {response.status_code}\n"
            f"Response: {response.text or '(empty response)'}\n"
        )
        subject = "FileBrowser copy succeeded"
    else:
        report = (
            "Copy failed.\n"
            f"Content path: {args.content_path}\n"
            f"Category: {args.category}\n"
            f"Destination: {destination or '(unavailable)'}\n"
            f"Error: {copy_error}\n"
        )
        subject = "FileBrowser copy failed"

    if args.notify_email:
        try:
            send_copy_report(args.email_script or EMAIL_SCRIPT, subject, report)
        except (OSError, RuntimeError) as error:
            print(f"Email notification failed: {error}", file=sys.stderr)
            return 1

    return 1 if copy_error is not None else 0


if __name__ == "__main__":
    raise SystemExit(main())