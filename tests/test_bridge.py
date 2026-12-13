"""Exercise the CLI against a memory-only mailbox. No user profile is opened."""

import base64
import io
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import tb_draft as cli
from host import agent_drafts_host as host
from scripts import install_host


class BridgeTests(unittest.TestCase):
    def test_no_send_or_delete_permission(self):
        extension = Path(__file__).parents[1] / "extension"
        manifest = json.loads((extension / "manifest.json").read_text())
        self.assertEqual(
            set(manifest["permissions"]),
            {
                "accountsRead",
                "messagesRead",
                "nativeMessaging",
                "messagesImport",
                "compose",
                "compose.save",
            },
        )
        self.assertEqual(manifest["browser_specific_settings"]["gecko"]["id"], install_host.EXTENSION_ID)

    def test_no_arbitrary_message_edit(self):
        with patch.object(cli, "call", return_value={"messages": []}), self.assertRaises(cli.BridgeError):
            cli.resolve_draft("21", type("Args", (), {"identity": None})())

    def test_new_and_edit_create_separate_drafts(self):
        messages = []

        def fake_call(action, **args):
            if action == "ping":
                return {"identity": {"email": "owner@example.com", "id": "demo"}}
            if action == "drafts":
                return {"messages": [{"id": 1}]}
            if action == "raw":
                return {"header": {}, "raw": messages[0]}
            if action == "import":
                messages.append(args["raw"])
                return {"id": len(messages), "subject": "Sample", "headerMessageId": "demo"}
            self.fail(action)

        with (
            TemporaryDirectory() as directory,
            patch.object(cli, "call", fake_call),
            patch.dict(os.environ, {"AGENT_DRAFTS_SIGNATURES": ""}),
            patch("sys.stdout", new=io.StringIO()),
        ):
            body = Path(directory) / "message.html"
            body.write_text("<p>Sample</p>", encoding="utf-8")
            cli.main(
                [
                    "new",
                    "--to",
                    "reader@example.com",
                    "--subject",
                    "Sample",
                    "--body",
                    str(body),
                    "--sig",
                    "none",
                ]
            )
            cli.main(["edit", "1", "--subject", "Second version"])
        self.assertEqual(
            [str(cli.dm.parse(base64.b64decode(m))["Subject"]) for m in messages],
            ["Sample", "Second version"],
        )

    def test_installer_writes_only_expected_files(self):
        with TemporaryDirectory() as directory, patch("sys.stdout", new=io.StringIO()):
            folder = Path(directory) / "demo folder"
            metadata = Path(directory) / "native" / "host.json"
            with patch.multiple(install_host, STATE=folder, MANIFEST=metadata, LAUNCHER=folder / "host"):
                install_host.install()
                self.assertEqual(
                    json.loads(metadata.read_text())["allowed_extensions"], [install_host.EXTENSION_ID]
                )
                self.assertEqual((folder / "host").stat().st_mode & 0o777, 0o700)
                install_host.remove()
                self.assertFalse(metadata.exists())
                self.assertFalse((folder / "host").exists())

    def test_custom_socket_cannot_overwrite_regular_file(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "test.sock"
            path.write_text("keep")
            with patch.object(host, "SOCKET_PATH", str(path)), self.assertRaises(FileExistsError):
                host.open_socket()
            self.assertEqual(path.read_text(), "keep")
