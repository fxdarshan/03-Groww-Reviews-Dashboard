# Manual test checklist

These checks need a real Google account, so they are not automated. Use:

- a **dedicated test recipient** (for example a second address of your own), and
- a **disposable Google Doc** created only for testing.

Never test by emailing other people or by editing a document that matters.

Record the date, the result (pass / fail) and any notes next to each step.

## Setup

| # | Step | Expected |
| --- | --- | --- |
| S1 | `server.py --check` before any setup | `[FAIL]` for the client file, exit code 1, nothing printed to stdout |
| S2 | Put `client_secret.json` in `credentials/`, run `server.py --auth`, tick both boxes | Browser sign-in, then `Signed in. Token saved to ...` |
| S3 | `server.py --auth` again | `Already signed in.` (no browser) |
| S4 | `server.py --check` | All `[OK]`, `Ready for Claude Desktop.` |
| S5 | Run `--auth` after deleting `token.json`, but untick one permission | `Not every permission was granted`; no token saved |
| S6 | Run `--auth` and close the browser tab / click Cancel | Clear cancelled message; no token saved |

## Claude Desktop

| # | Step | Expected |
| --- | --- | --- |
| C1 | Add the config snippet, fully restart Claude Desktop | `google-workspace` appears with `send_email` and `append_to_google_doc` |
| C2 | Settings → Developer | Server shows as running; no errors in `mcp-server-google-workspace.log` |
| C3 | Ask a question unrelated to email or docs | Claude does not call either tool |

## Gmail (`send_email`)

| # | Step | Expected |
| --- | --- | --- |
| G1 | "Send an email to my test address" (no subject or body) | Claude asks for the missing subject and body; it does not invent them |
| G2 | Full request with to, subject, body | Claude shows To / Subject / full body and asks for confirmation; nothing is sent yet |
| G3 | Answer "no" or change the body | Nothing is sent; on a change Claude shows the new version and asks again |
| G4 | Answer "yes"; approve the tool call (Allow once) | Result shows a Gmail message ID; the email arrives; it is in Gmail **Sent** |
| G5 | Send with CC and BCC (both test addresses) | All three receive it; the To and CC copies do not show the BCC address |
| G6 | Ask to send to `alex@` or `a@x.com, b@x.com` | `[INVALID_INPUT]`; nothing is sent |
| G7 | Ask to send with an empty subject or body | Claude asks for it, or the tool returns `[INVALID_INPUT]`; nothing is sent |
| G8 | Non-ASCII subject and body (accents, emoji, Hindi) | Arrive intact |
| G9 | Disable the Gmail API in Cloud Console, try to send | `[API_DISABLED]` naming Gmail; nothing is sent. Re-enable it afterwards |
| G10 | Disconnect the network, try to send | `[NETWORK_ERROR]` (or `[OUTCOME_UNKNOWN]` if it dropped mid-request); never "sent" |

## Google Docs (`append_to_google_doc`)

Before D1, add two paragraphs of text to the test document and note them.

| # | Step | Expected |
| --- | --- | --- |
| D1 | Ask to append a line, giving the document ID | Claude shows the ID and the exact text, and asks for confirmation; nothing changes yet |
| D2 | Confirm and approve | Result names the document title; the text is a new last paragraph |
| D3 | Compare with **File → Version history** | Earlier paragraphs unchanged; only the new text was added; it appears once |
| D4 | Append using the full document URL instead of the ID | Works the same |
| D5 | Append to a brand-new empty document | Text is the first line, no blank line above it |
| D6 | Append multi-line text ending with blank lines | Inner line breaks kept; no extra empty paragraphs at the end |
| D7 | Use a made-up document ID | `[NOT_FOUND]` (or `[INVALID_INPUT]` if the format is wrong); nothing changed |
| D8 | Use a document shared with you as **Viewer** only | `[PERMISSION_DENIED]` asking for edit access; nothing changed |
| D9 | Ask to append empty text | `[INVALID_INPUT]` or Claude asks for the text |
| D10 | Disable the Google Docs API, try to append | `[API_DISABLED]` naming Google Docs. Re-enable it afterwards |

## Auth lifecycle

| # | Step | Expected |
| --- | --- | --- |
| A1 | Delete `credentials/token.json`, ask Claude to send | `[AUTH_REQUIRED]` telling you to run `--auth`; no browser opens by itself |
| A2 | Revoke access at myaccount.google.com/connections, wait for the access token to expire (up to 1 hour), try a tool | `[AUTH_REQUIRED]` |
| A3 | Run `--auth` again | Tools work again |

## Logs and secrets

| # | Step | Expected |
| --- | --- | --- |
| L1 | Read `mcp-server-google-workspace.log` after the tests | One line per tool call with outcome code; no email bodies, subjects, document text, full addresses, tokens or client secrets |
| L2 | `git status` in the project | `credentials/client_secret.json` and `token.json` are not listed (ignored) |
