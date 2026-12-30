import configparser
import importlib.util
import json
import smtplib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

MAILER_SCRIPT = Path(__file__).with_name("send-email.py")
MAILER_SPEC = importlib.util.spec_from_file_location("send_email", MAILER_SCRIPT)
send_email = importlib.util.module_from_spec(MAILER_SPEC)
MAILER_SPEC.loader.exec_module(send_email)

SCRIPT = (
    Path(__file__).parent.parent
    / "filebrowser-quantum"
    / "filebrowser-quantum-api.py"
)
SPEC = importlib.util.spec_from_file_location("filebrowser_quantum_api", SCRIPT)
filebrowser = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(filebrowser)


def qbt_args(content_path, save_path, category="Movies"):
    return [
        "--content-path",
        content_path,
        "--save-path",
        save_path,
        "--category",
        category,
    ]


class ReadSettingsTests(unittest.TestCase):
    def test_missing_config_is_reported(self):
        with self.assertRaises(FileNotFoundError):
            send_email.read_settings("missing-smtp.ini")

    def test_reads_smtp_settings_and_multiple_recipients(self):
        contents = (
            "[smtp]\nhost = mail.example.com\nusername = user\npassword = p%ss\n"
            "[email]\nsender = from@example.com\n"
            "recipients = one@example.com, two@example.com\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "smtp.ini"
            config_path.write_text(contents)

            settings = send_email.read_settings(config_path)

        self.assertEqual(
            settings,
            (
                "mail.example.com",
                587,
                "starttls",
                "user",
                "p%ss",
                "from@example.com",
                ["one@example.com", "two@example.com"],
            ),
        )

    def test_rejects_unknown_transport_security(self):
        contents = (
            "[smtp]\nhost = mail.example.com\nusername = user\npassword = pass\n"
            "security = broken\n"
            "[email]\nsender = from@example.com\nrecipients = to@example.com\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "smtp.ini"
            config_path.write_text(contents)

            with self.assertRaisesRegex(ValueError, "SMTP security"):
                send_email.read_settings(config_path)


class SendEmailTests(unittest.TestCase):
    def test_sends_plain_text_over_starttls(self):
        server = MagicMock()
        server_context = server.__enter__.return_value
        server_context.send_message.return_value = {}
        with patch.object(
            send_email,
            "read_settings",
            return_value=(
                "mail.example.com",
                587,
                "starttls",
                "user",
                "pass",
                "from@example.com",
                ["to@example.com"],
            ),
        ), patch.object(send_email.smtplib, "SMTP", return_value=server):
            send_email.send_email("smtp.ini", "Copy result", "Copied successfully.")

        server_context.starttls.assert_called_once()
        server_context.login.assert_called_once_with("user", "pass")
        sent_message = server_context.send_message.call_args.args[0]
        self.assertEqual(sent_message.get_content_type(), "text/plain")
        self.assertEqual(sent_message.get_content().strip(), "Copied successfully.")

    def test_reports_refused_recipients_as_delivery_failure(self):
        server = MagicMock()
        server_context = server.__enter__.return_value
        server_context.send_message.return_value = {"to@example.com": (550, b"rejected")}
        with patch.object(
            send_email,
            "read_settings",
            return_value=(
                "mail.example.com",
                587,
                "none",
                "user",
                "pass",
                "from@example.com",
                ["to@example.com"],
            ),
        ), patch.object(send_email.smtplib, "SMTP", return_value=server):
            with self.assertRaises(smtplib.SMTPRecipientsRefused):
                send_email.send_email("smtp.ini", "Copy result", "Copied successfully.")

    def test_mailer_reports_configuration_errors(self):
        with patch.object(
            send_email, "send_email", side_effect=configparser.Error("bad config")
        ), patch("sys.stdin.read", return_value="body"), patch(
            "sys.stderr"
        ) as stderr:
            status = send_email.main(["--config", "smtp.ini", "--subject", "Test"])

        self.assertEqual(status, 1)
        stderr.write.assert_called()

    def test_test_flag_sends_a_test_message_without_reading_stdin(self):
        with patch.object(send_email, "send_email") as send, patch(
            "sys.stdin.read", side_effect=AssertionError("stdin should not be read")
        ), patch("sys.stdout") as stdout:
            status = send_email.main(["--config", "smtp.ini", "--test"])

        self.assertEqual(status, 0)
        send.assert_called_once_with(
            "smtp.ini", send_email.TEST_SUBJECT, send_email.TEST_BODY
        )
        stdout.write.assert_called()


class FileBrowserConfigTests(unittest.TestCase):
    def write_config(self, directory, contents):
        config_path = Path(directory) / "filebrowser.ini"
        config_path.write_text(contents)
        return config_path

    def test_reads_url_token_and_case_sensitive_category_mappings(self):
        contents = (
            "[filebrowser]\nurl = https://files.example.test/\ntoken = test-token\n"
            "[source]\n/data = nas\n"
            "[categories]\nMovies = nas/video/Movies\nVRP = nas/data/vrp\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            config_path = self.write_config(directory, contents)

            base_url, token, categories, sources = filebrowser.read_config(config_path)

        self.assertEqual(base_url, "https://files.example.test")
        self.assertEqual(token, "test-token")
        self.assertEqual(
            categories,
            {"Movies": "nas/video/Movies", "VRP": "nas/data/vrp"},
        )
        self.assertEqual(
            sources,
            {
                filebrowser.PurePosixPath("/data"): (
                    "nas",
                    filebrowser.PurePosixPath("/"),
                )
            },
        )

    def test_rejects_invalid_url_and_empty_token(self):
        invalid_url = (
            "[filebrowser]\nurl = not-a-url\ntoken = test-token\n"
            "[source]\n/data = nas\n"
            "[categories]\nMovies = nas/video/Movies\n"
        )
        empty_token = (
            "[filebrowser]\nurl = https://files.example.test\ntoken =  \n"
            "[source]\n/data = nas\n"
            "[categories]\nMovies = nas/video/Movies\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            config_path = self.write_config(directory, invalid_url)
            with self.assertRaisesRegex(ValueError, "absolute HTTP or HTTPS URL"):
                filebrowser.read_config(config_path)

            config_path.write_text(empty_token)
            with self.assertRaisesRegex(ValueError, "token must not be empty"):
                filebrowser.read_config(config_path)

    def test_rejects_invalid_category_destinations(self):
        contents = (
            "[filebrowser]\nurl = https://files.example.test\ntoken = test-token\n"
            "[source]\n/data = nas\n"
            "[categories]\nMovies = nas/../video\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            config_path = self.write_config(directory, contents)

            with self.assertRaisesRegex(ValueError, "Invalid category destination"):
                filebrowser.read_config(config_path)

    def test_rejects_invalid_source_mappings(self):
        contents = (
            "[filebrowser]\nurl = https://files.example.test\ntoken = test-token\n"
            "[source]\ndata = nas/../downloads\n"
            "[categories]\nMovies = nas/video/Movies\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            config_path = self.write_config(directory, contents)

            with self.assertRaisesRegex(ValueError, "Invalid container source path"):
                filebrowser.read_config(config_path)

        contents = (
            "[filebrowser]\nurl = https://files.example.test\ntoken = test-token\n"
            "[source]\n/data = nas/../downloads\n"
            "[categories]\nMovies = nas/video/Movies\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            config_path = self.write_config(directory, contents)

            with self.assertRaisesRegex(ValueError, "Invalid FileBrowser source mapping"):
                filebrowser.read_config(config_path)

    @patch.object(filebrowser.urllib.request, "urlopen")
    def test_copy_uses_configured_url_and_token(self, urlopen):
        response = MagicMock()
        response.status = 200
        response.headers.get_content_charset.return_value = "utf-8"
        response.read.return_value = b"copied"
        response.__enter__.return_value = response
        urlopen.return_value = response

        result = filebrowser.copy_item(
            "downloads",
            "/movie.mkv",
            "/video/Movies",
            "https://files.example.test",
            "test-token",
            to_source="nas",
        )

        self.assertEqual(result, (200, "copied"))
        request = urlopen.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "https://files.example.test/api/resources",
        )
        self.assertEqual(request.get_method(), "PATCH")
        self.assertEqual(
            request.get_header("Authorization"),
            "Bearer test-token",
        )
        self.assertEqual(
            request.get_header("Content-type"),
            "application/json",
        )
        self.assertEqual(
            json.loads(request.data),
            {
                "action": "copy",
                "items": [{
                    "fromSource": "downloads",
                    "fromPath": "/movie.mkv",
                    "toSource": "nas",
                    "toPath": "/video/Movies",
                }],
                "overwrite": False,
                "rename": False,
            },
        )
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 300)

    @patch.object(filebrowser.urllib.request, "urlopen")
    def test_copy_reports_conflicting_destination(self, urlopen):
        urlopen.side_effect = filebrowser.urllib.error.HTTPError(
            "https://files.example.test/api/resources",
            409,
            "Conflict",
            None,
            None,
        )
        with self.assertRaisesRegex(RuntimeError, "destination exists"):
            filebrowser.copy_item(
                "downloads",
                "/movie.mkv",
                "/video/Movies",
                "https://files.example.test",
                "test-token",
            )


class CopyNotificationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.config_path = Path(self.temp_dir.name) / "filebrowser.ini"
        self.config_path.write_text(
            "[filebrowser]\n"
            "url = https://files.example.test\n"
            "token = test-token\n"
            "[source]\n"
            "/data = nas\n"
            "[categories]\n"
            "Movies = nas/video/Movies\n"
            "Series = nas/video/Series\n"
            "Music = nas/music/Downloaded\n"
            "VRP = nas/data/vrp\n"
        )
        self.default_config = patch.object(
            filebrowser, "DEFAULT_CONFIG", self.config_path
        )
        self.default_config.start()

    def tearDown(self):
        self.default_config.stop()
        self.temp_dir.cleanup()

    @patch.object(filebrowser, "copy_item", return_value=(200, "ok"))
    def test_uses_config_path_override(self, copy_item):
        config_path = Path(self.temp_dir.name) / "custom.ini"
        config_path.write_text(
            "[filebrowser]\n"
            "url = https://alternate.example.test\n"
            "token = alternate-token\n"
            "[source]\n"
            "/data = alternate\n"
            "[categories]\n"
            "Movies = alternate/video/Movies\n"
        )

        with patch("sys.stdout"):
            status = filebrowser.main(
                [
                    "--config",
                    str(config_path),
                    *qbt_args("/data/movie.mkv", "/data"),
                ]
            )

        self.assertEqual(status, 0)
        self.assertEqual(copy_item.call_args.args[0], "alternate")
        self.assertEqual(copy_item.call_args.args[1], "/movie.mkv")
        self.assertEqual(copy_item.call_args.args[2], "/video/Movies/movie.mkv")
        self.assertEqual(copy_item.call_args.args[3], "https://alternate.example.test")
        self.assertEqual(copy_item.call_args.args[4], "alternate-token")
        self.assertEqual(copy_item.call_args.kwargs["to_source"], "alternate")

    @patch.object(filebrowser, "copy_item", return_value=(200, "ok"))
    def test_copies_source_directory_into_named_destination(self, copy_item):
        content_path = "/data/Big Buck Bunny"
        with patch("sys.stdout"):
            status = filebrowser.main(
                qbt_args(content_path, "/data")
            )

        self.assertEqual(status, 0)
        self.assertEqual(copy_item.call_args.args[0], "nas")
        self.assertEqual(copy_item.call_args.args[1], "/Big Buck Bunny")
        self.assertEqual(
            copy_item.call_args.args[2], "/video/Movies/Big Buck Bunny"
        )

    @patch.object(filebrowser, "copy_item", return_value=(200, "ok"))
    def test_copies_single_file_into_category(self, copy_item):
        filename = "ubuntu-26.04.1-live-server-amd64.iso"
        with patch("sys.stdout"):
            status = filebrowser.main(
                qbt_args(f"/data/{filename}", "/data")
            )

        self.assertEqual(status, 0)
        self.assertEqual(copy_item.call_args.args[0], "nas")
        self.assertEqual(copy_item.call_args.args[1], f"/{filename}")
        self.assertEqual(
            copy_item.call_args.args[2], f"/video/Movies/{filename}"
        )

    @patch.object(filebrowser, "copy_item", return_value=(200, "ok"))
    def test_preserves_nested_paths_beneath_save_path(self, copy_item):
        content_path = "/data/subfolder/path1"
        with patch("sys.stdout"):
            status = filebrowser.main(
                qbt_args(content_path, "/data")
            )

        self.assertEqual(status, 0)
        self.assertEqual(copy_item.call_args.args[1], "/subfolder/path1")
        self.assertEqual(copy_item.call_args.args[2], "/video/Movies/subfolder/path1")

    @patch.object(filebrowser, "copy_item", return_value=(200, "ok"))
    def test_source_path_includes_save_path_relative_to_mapped_root(self, copy_item):
        content_path = "/data/Season/Show"
        with patch("sys.stdout"):
            status = filebrowser.main(
                qbt_args(content_path, "/data/Season")
            )

        self.assertEqual(status, 0)
        self.assertEqual(copy_item.call_args.args[1], "/Season/Show")
        self.assertEqual(copy_item.call_args.args[2], "/video/Movies/Show")

    @patch.object(filebrowser, "copy_item")
    def test_rejects_content_path_outside_save_path(self, copy_item):
        with patch("sys.stderr"):
            status = filebrowser.main(
                qbt_args("/data/file.iso", "/other")
            )

        self.assertEqual(status, 1)
        copy_item.assert_not_called()

    @patch.object(filebrowser, "copy_item")
    def test_rejects_save_path_without_source_mapping(self, copy_item):
        with patch("sys.stderr"):
            status = filebrowser.main(
                qbt_args("/unmapped/file.iso", "/unmapped")
            )

        self.assertEqual(status, 1)
        copy_item.assert_not_called()

    def test_requires_all_named_qbittorrent_paths(self):
        with patch("sys.stderr"), self.assertRaises(SystemExit) as error:
            filebrowser.main([])

        self.assertEqual(error.exception.code, 2)

    @patch.object(filebrowser, "send_copy_report")
    @patch.object(filebrowser, "copy_item")
    def test_emails_copy_response_after_success(self, copy_item, send_report):
        copy_item.return_value = (200, "copied")

        with patch("sys.stdout"):
            status = filebrowser.main(
                ["--notify-email", *qbt_args("/data/movie.mkv", "/data")]
            )

        self.assertEqual(status, 0)
        email_script, subject, body = send_report.call_args.args
        self.assertEqual(email_script, filebrowser.EMAIL_SCRIPT)
        self.assertEqual(subject, "FileBrowser copy succeeded")
        self.assertIn("HTTP status: 200", body)
        self.assertIn("Response: copied", body)

    @patch.object(filebrowser, "send_copy_report")
    @patch.object(filebrowser, "copy_item", return_value=(200, "ok"))
    def test_does_not_send_email_without_flag(self, copy_item, send_report):
        with patch("sys.stdout"):
            status = filebrowser.main(qbt_args("/data/movie.mkv", "/data"))

        self.assertEqual(status, 0)
        send_report.assert_not_called()

    @patch.object(filebrowser, "send_copy_report")
    @patch.object(filebrowser, "copy_item", return_value=(200, "ok"))
    def test_accepts_custom_email_script_path(self, copy_item, send_report):
        custom_script = "/opt/tools/send_email.py"
        with patch("sys.stdout"):
            status = filebrowser.main(
                [
                    "--notify-email",
                    "--email-script",
                    custom_script,
                    *qbt_args("/data/movie.mkv", "/data"),
                ]
            )

        self.assertEqual(status, 0)
        self.assertEqual(send_report.call_args.args[0], custom_script)

    def test_rejects_custom_email_script_without_notification_flag(self):
        with patch("sys.stderr"), self.assertRaises(SystemExit) as error:
            filebrowser.main(
                [
                    "--email-script",
                    "/opt/tools/send_email.py",
                    *qbt_args("/data/movie.mkv", "/data"),
                ]
            )

        self.assertEqual(error.exception.code, 2)

    @patch.object(filebrowser, "send_copy_report")
    @patch.object(filebrowser, "copy_item", side_effect=RuntimeError("copy rejected"))
    def test_emails_copy_error_after_failure(self, copy_item, send_report):
        with patch("sys.stderr"):
            status = filebrowser.main(
                ["--notify-email", *qbt_args("/data/movie.mkv", "/data")]
            )

        self.assertEqual(status, 1)
        _, subject, body = send_report.call_args.args
        self.assertEqual(subject, "FileBrowser copy failed")
        self.assertIn("Error: copy rejected", body)

    @patch.object(
        filebrowser.urllib.request,
        "urlopen",
        side_effect=filebrowser.urllib.error.URLError("offline"),
    )
    def test_reports_url_errors_as_copy_failures(self, urlopen):
        with patch("sys.stderr") as stderr:
            status = filebrowser.main(qbt_args("/data/movie.mkv", "/data"))

        self.assertEqual(status, 1)
        error_output = "".join(call.args[0] for call in stderr.write.call_args_list)
        self.assertIn("Copy failed:", error_output)

    @patch.object(filebrowser, "send_copy_report", side_effect=RuntimeError("SMTP down"))
    @patch.object(filebrowser, "copy_item", return_value=(200, "ok"))
    def test_returns_failure_when_success_notification_cannot_be_sent(
        self, copy_item, send_report
    ):
        with patch("sys.stdout"), patch("sys.stderr"):
            status = filebrowser.main(
                ["--notify-email", *qbt_args("/data/movie.mkv", "/data")]
            )

        self.assertEqual(status, 1)


class SendCopyReportTests(unittest.TestCase):
    @patch.object(filebrowser.subprocess, "run")
    def test_invokes_sibling_mailer_with_plain_text_input(self, run):
        run.return_value = Mock(returncode=0, stderr="")

        filebrowser.send_copy_report(
            filebrowser.EMAIL_SCRIPT,
            "Copy succeeded",
            "Copy report\nHTTP status: 200\n",
        )

        command = run.call_args.args[0]
        self.assertEqual(Path(command[1]), filebrowser.EMAIL_SCRIPT)
        self.assertEqual(
            command[2:],
            [
                "--config",
                str(filebrowser.EMAIL_SCRIPT.with_name("smtp.ini")),
                "--subject",
                "Copy succeeded",
            ],
        )
        self.assertEqual(run.call_args.kwargs["input"], "Copy report\nHTTP status: 200\n")
        self.assertTrue(run.call_args.kwargs["text"])

    @patch.object(filebrowser.subprocess, "run")
    def test_uses_smtp_ini_beside_custom_script(self, run):
        run.return_value = Mock(returncode=0, stderr="")
        email_script = Path("/opt/tools/send_email.py")

        filebrowser.send_copy_report(email_script, "Copy succeeded", "Report")

        command = run.call_args.args[0]
        self.assertEqual(Path(command[1]), email_script)
        self.assertEqual(command[3], "/opt/tools/smtp.ini")

    @patch.object(filebrowser.subprocess, "run")
    def test_surfaces_mailer_failure(self, run):
        run.return_value = Mock(returncode=1, stderr="Email failed: SMTP down\n")

        with self.assertRaisesRegex(RuntimeError, "SMTP down"):
            filebrowser.send_copy_report(
                filebrowser.EMAIL_SCRIPT, "Copy failed", "Copy report"
            )


if __name__ == "__main__":
    unittest.main()
