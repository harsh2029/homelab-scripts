#!/usr/bin/env python3
"""Copy a completed qBittorrent download to its category folder in FileBrowser."""
import argparse
import configparser
import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from pathlib import PurePosixPath
from urllib.parse import urlsplit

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
    sources = {
        container_path.strip(): mapping.strip()
        for container_path, mapping in config.items("source", raw=True)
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
    if not sources or any(not path or not mapping for path, mapping in sources.items()):
        raise ValueError("source must contain non-empty path mappings")
    normalized_sources = {}
    for container_path, mapping in sources.items():
        container_parts = container_path.split("/")
        prefix = PurePosixPath(container_path)
        if (
            not prefix.is_absolute()
            or len(container_parts) < 2
            or any(part in {"", ".", ".."} for part in container_parts[1:])
        ):
            raise ValueError(f"Invalid container source path: {container_path}")
        if prefix in normalized_sources:
            raise ValueError(f"Duplicate container source path: {container_path}")
        source, source_path = split_source_mapping(mapping)
        normalized_sources[prefix] = (source, source_path)

    return base_url, token, categories, normalized_sources


def split_source_mapping(value):
    """Split a FileBrowser source mapping into its source and relative path."""
    parts = value.split("/")
    if not parts[0] or any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"Invalid FileBrowser source mapping: {value}")
    source, *source_path = parts
    return source, PurePosixPath("/", *source_path)


def parse_qbittorrent_path(value, name):
    path = PurePosixPath(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Invalid {name}: {value}")
    return path


def split_destination(value):
    parts = value.split("/")
    if (
        len(parts) < 2
        or not all(parts)
        or any(part in {".", ".."} for part in parts)
    ):
        raise ValueError(f"Invalid category destination: {value}")
    return parts[0], "/" + "/".join(parts[1:])


def map_source_path(item_path, save_path, source_mappings):
    matching_prefixes = []
    for prefix in source_mappings:
        try:
            save_path.relative_to(prefix)
        except ValueError:
            continue
        matching_prefixes.append(prefix)
    prefix = max(matching_prefixes, key=lambda path: len(path.parts), default=None)
    if prefix is None:
        raise ValueError(f"No FileBrowser source mapping for save path: {save_path}")

    source, source_path = source_mappings[prefix]
    relative_save_path = save_path.relative_to(prefix)
    relative_item_path = item_path.relative_to(save_path)
    relative_path = relative_save_path / relative_item_path
    if not relative_path.parts:
        raise ValueError(f"Content path must be inside a mapped source: {item_path}")
    return source, str(source_path / relative_path)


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
    request = urllib.request.Request(
        f"{base_url}/api/resources",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="PATCH",
    )
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            response_text = response.read().decode(charset, errors="replace")
            return response.status, response_text
    except urllib.error.HTTPError as error:
        if error.code == 409:
            error.close()
            raise RuntimeError(
                "Conflict: destination exists; no files were overwritten."
            ) from error
        raise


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
            'Configure qBittorrent to run: python3 filebrowser-quantum-api.py '
            '--content-path "%F" --save-path "%D" --category "%L" '
            "[--notify-email [--email-script SCRIPT]]"
        ),
    )
    parser.add_argument(
        "-f", "--content-path", required=True, help="qBittorrent %%F content path"
    )
    parser.add_argument(
        "-d", "--save-path", required=True, help="qBittorrent %%D save path"
    )
    parser.add_argument(
        "-l", "--category", required=True, help="qBittorrent %%L category"
    )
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

    copy_error = None
    destination = None
    try:
        base_url, token, category_destinations, source_mappings = read_config(
            args.config
        )
        destination = category_destinations.get(args.category)
        if destination is None:
            valid_categories = ", ".join(category_destinations)
            raise ValueError(
                f"Unknown category {args.category!r}; expected one of: {valid_categories}"
            )
        content_path = parse_qbittorrent_path(args.content_path, "content path")
        save_path = parse_qbittorrent_path(args.save_path, "save path")
        try:
            destination_suffix = content_path.relative_to(save_path)
        except ValueError as error:
            raise ValueError(
                f"Content path {content_path} is outside save path {save_path}"
            ) from error
        if not destination_suffix.parts:
            raise ValueError("Content path must identify an item inside the save path")
        source, from_path = map_source_path(
            content_path, save_path, source_mappings
        )
        to_source, to_path = split_destination(destination)
        to_path = str(PurePosixPath(to_path) / destination_suffix)
        destination = f"{to_source}{to_path}"
        response_status, response_text = copy_item(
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
        urllib.error.URLError,
        ValueError,
        RuntimeError,
    ) as error:
        print(f"Copy failed: {error}", file=sys.stderr)
        copy_error = error

    if copy_error is None:
        print(response_status, response_text)
        report = (
            "Copy completed successfully.\n"
            f"Content path: {args.content_path}\n"
            f"Category: {args.category}\n"
            f"Destination: {destination}\n"
            f"HTTP status: {response_status}\n"
            f"Response: {response_text or '(empty response)'}\n"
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