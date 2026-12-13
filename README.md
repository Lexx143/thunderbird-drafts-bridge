# Thunderbird Drafts Bridge

[English](README.md) · [Русский](README.ru.md) · [MIT](LICENSE)

Read mail and prepare a draft from a macOS terminal while Thunderbird is open. A Python client talks over a local Unix socket to a native host, which forwards requests to a Thunderbird MailExtension. Use Thunderbird to review recipients, attachments and the final text before sending.

The bridge has no send command. Editing a stored HTML draft creates a new draft and keeps the previous version. The `window` command can change an open compose window directly.

## Try it without a mailbox

Use Python 3.11+ and Node.js 20+ for the JavaScript tests. Python uses the standard library. Run these commands from the repository root.

```sh
python3 -m unittest discover -s tests
node --test tests/bridge.test.js
python3 scripts/build.py
```

This runs MIME, command and extension tests against synthetic data, then builds `dist/agent-drafts-bridge-0.3.0.xpi`. The tests mock Thunderbird and register the native host only under a temporary test directory.

## Install on macOS

1. Start with a separate test profile in Thunderbird 153 or later. This extension has broad mailbox access and uses a privileged folder refresh experiment. Inspect [the manifest](extension/manifest.json), [background code](extension/background.js) and [native host](host/agent_drafts_host.py) first.
2. Keep the checkout and Python interpreter in stable, private locations. Run `python3 scripts/install_host.py`. It registers a per-user launcher and manifest. It does not install the extension or change an account.
3. Open the Thunderbird add-ons manager and use the gear menu to install the XPI from a file. Review the permissions. If your build or policy blocks a local experimental extension, stop there. Keep security settings intact.
4. Open the main Thunderbird window, then run `python3 tb_draft.py status`. Check the identity and Drafts folder before creating a draft.

## Prepare a message

```sh
python3 tb_draft.py new --to reader@example.com --subject Sample --body examples/message.html --sig none
python3 tb_draft.py drafts 5
```

This writes to Drafts and may sync to your mail server. The recipient is fictional. The following commands show the syntax for working with your own IDs.

| Task | Command |
| --- | --- |
| Read recent headers without a forced refresh | `python3 tb_draft.py recent 24 --no-refresh` |
| Read one message | `python3 tb_draft.py mail "$MESSAGE_ID"` |
| Prepare a reply to the sender | `python3 tb_draft.py reply "$MESSAGE_ID" --body examples/message.html --sender-only --sig none` |
| Make a revised copy | `python3 tb_draft.py edit "$DRAFT_ID" --subject Revised` |
| Inspect a saved draft | `python3 tb_draft.py show "$DRAFT_ID"` |

Use the Message-ID header for replies. Take the numeric draft ID from `drafts`. Without `--sender-only`, replies include other recipients. Put `--identity ADDRESS` before the subcommand to choose an account. For a signature, set `AGENT_DRAFTS_SIGNATURES` to a private JSON file based on [the sample](tests/fixtures/seed.json). Without it, the bridge adds no signature.

## Access and limitations

Any process running as your macOS user may use the socket to read mail and change drafts. Only run trusted programs under that user. The private socket directory is not a barrier between programs with the same user ID. Avoid untrusted HTML, open attachments cautiously and keep CLI output out of public logs. Folder refresh can contact your mail server.

If the socket is missing, check the extension, open the main window and rerun the installer after moving the checkout or interpreter. Only one profile should use a socket. For `DRAFTS_FOLDER_NOT_FOUND`, check the account's special folders. Draft lookup searches the most recent 500 drafts. Plain text drafts cannot be rebuilt as HTML. The release tests do not exercise a live profile, real IMAP sync, add-on signing or delivery.

## Uninstall

Close compose windows after saving any work. Remove the add-on in Thunderbird, close Thunderbird and run `python3 scripts/install_host.py --remove`. This removes the registered manifest and launcher. If no longer needed, remove the remaining logs in `~/Library/Application Support/agent-drafts-bridge` and the checkout. Your drafts remain in the mailbox.

## License and services

[MIT](LICENSE) covers personal and commercial use. Keep the license notice with copies. For paid setup or support, open a [GitHub issue](https://github.com/Lexx143/thunderbird-drafts-bridge/issues) with a general description. Keep private details out of public issues. See [Contributing](CONTRIBUTING.md) and [Security](SECURITY.md).
