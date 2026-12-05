# Problem Statement: Build a Basic Google Workspace MCP Server for Claude

## 1. Project Overview

Build a small, beginner-friendly **Model Context Protocol (MCP) server** that can be connected to **Claude Desktop** and allows Claude to perform two actions using the user's own Google account:

1. Send an email through Gmail.
2. Append text to an existing Google Doc.

This is a focused proof of concept (POC). Keep the implementation simple, secure, well documented, and easy to run locally. Do not build a general-purpose Google Workspace integration.

## 2. Recommended Technology Stack

Use the following stack unless there is a strong technical reason to choose otherwise:

- **Language:** Python 3.11 or newer.
- **MCP implementation:** Official Python MCP SDK, using its `FastMCP` interface.
- **Google integration:** Google Gmail API and Google Docs API.
- **Authentication:** Google OAuth 2.0 for a desktop application.
- **Local connection to Claude Desktop:** MCP over standard input/output (`stdio`).
- **Dependencies:** Use a `requirements.txt` or `pyproject.toml` with pinned or bounded dependency versions.

Use the official Google APIs. Do not use browser automation, scraping, or Gmail SMTP.

## 3. Goals and Success Criteria

The project is complete when:

- Claude Desktop can start the local MCP server.
- Claude can discover both MCP tools.
- Claude can send an email from the Google account authorised by the user.
- Claude can append text to an existing Google Doc without replacing or deleting its existing content.
- OAuth credentials and tokens are stored locally and are never exposed in tool responses or logs.
- The user must explicitly confirm an email before it is sent.
- Tool responses clearly distinguish success from failure.
- Setup, authentication, configuration, and troubleshooting steps are documented for a beginner.

## 4. Functional Requirements

### Feature A — Send an email through Gmail

Expose an MCP tool with this exact name:

`send_email`

#### Inputs

| Field | Type | Required | Description |
|---|---|---:|---|
| `to` | string | Yes | Email address of the primary recipient. |
| `subject` | string | Yes | Email subject. |
| `body` | string | Yes | Plain-text email body. |
| `cc` | string | No | Optional CC email address. |
| `bcc` | string | No | Optional BCC email address. |

For the first version, support one address in each recipient field. Multiple recipients, attachments, HTML formatting, drafts, replies, and forwarding are out of scope.

#### Expected behaviour

1. Claude collects the required information from the user. It must ask for any missing required information rather than inventing it.
2. Before calling the tool, Claude displays a clear preview containing the recipient, subject, and complete message body.
3. Claude asks the user for explicit confirmation to send that exact email. Do not send based on an ambiguous instruction or implied consent.
4. After confirmation, the MCP tool validates the inputs, constructs a MIME plain-text message, encodes it as required by the Gmail API, and calls `users.messages.send` for the authenticated user (`userId="me"`).
5. On success, return a confirmation and the Gmail message ID, when available.
6. On failure, return a clear error. Never report success unless the Gmail API confirms that the send operation succeeded.

#### Implementation notes

- Use the Gmail API `users.messages.send` endpoint.
- Use the minimum required OAuth scope: `https://www.googleapis.com/auth/gmail.send`.
- Validate the recipient address and reject blank recipient, subject, or body values.
- Do not print or log message bodies, OAuth access tokens, refresh tokens, or client secrets.
- The authenticated Google account is the sender. Do not add a tool input that lets a caller impersonate another sender.

### Feature B — Append content to a Google Doc

Expose an MCP tool with this exact name:

`append_to_google_doc`

#### Inputs

| Field | Type | Required | Description |
|---|---|---:|---|
| `document_id` | string | Yes | ID of the existing Google Doc. |
| `content` | string | Yes | Plain text to append to the document. |

The document ID is the part of a Google Docs URL between `/d/` and `/edit`. For example, in `https://docs.google.com/document/d/DOCUMENT_ID/edit`, the document ID is `DOCUMENT_ID`.

#### Expected behaviour

1. Claude obtains the document ID and the exact content to append. It must not guess a document ID or invent content.
2. Before calling the tool, Claude shows the user the target document (or its ID) and the exact text that will be appended.
3. Claude asks the user to confirm the append operation.
4. The MCP tool validates the document ID and rejects empty content.
5. The tool uses the Google Docs API to append the supplied text at the end of the document. Use `documents.batchUpdate` with an `insertText` request and `endOfSegmentLocation`; do not calculate and hard-code an insertion index unless the API requires it.
6. Preserve all existing document content. Do not clear, replace, or reformat existing text.
7. Return a clear success message identifying the document ID and confirming that the text was appended.
8. On failure, return a useful error and do not claim that content was appended.

#### Implementation notes

- Use the Google Docs API `documents.batchUpdate` endpoint.
- Use the minimum practical OAuth scope for editing documents: `https://www.googleapis.com/auth/documents`.
- Add a newline before or after the appended text only when that is needed to keep the new content readable. Make this behaviour predictable and document it.
- The initial implementation only needs to append plain text. Rich-text formatting, tables, images, creating documents, searching Drive, and editing or deleting existing content are out of scope.
- The user must already have access to the target Google Doc.

## 5. OAuth 2.0 Authentication

Implement Google OAuth 2.0 using the **Desktop app** client type.

### One-time Google Cloud setup

Document the steps to:

1. Create or select a project in Google Cloud Console.
2. Enable the Gmail API and Google Docs API.
3. Configure the OAuth consent screen and add the user's Google account as a test user when the app is in testing mode.
4. Create an OAuth client ID of type **Desktop app**.
5. Download the OAuth client JSON file and place it in the project in the location specified by the README.

### Runtime authentication

- On first run, launch the Google OAuth consent flow so the user can sign in and grant the required permissions.
- Request only these scopes:
  - `https://www.googleapis.com/auth/gmail.send`
  - `https://www.googleapis.com/auth/documents`
- Save the authorised credentials locally so the user does not need to sign in every time.
- Refresh expired access tokens securely when possible.
- Store the token file in a local, user-only configuration location or a clearly documented local project location.
- Add OAuth client JSON and token files to `.gitignore`.
- Never commit credentials to source control.
- Never return credentials or tokens to Claude.
- Explain how to revoke access in the user's Google Account and how to delete the local token file to trigger authentication again.

Do not request broad Gmail read, inbox, or Google Drive permissions because they are not needed for these two features.

## 6. MCP Server Design

Implement two clearly described MCP tools:

| Tool | Purpose |
|---|---|
| `send_email` | Send a plain-text email through the authenticated Gmail account. |
| `append_to_google_doc` | Append plain text to an existing Google Doc. |

Each tool must have:

- A clear description that Claude can use to understand when the tool is appropriate.
- A typed input schema with required and optional fields.
- Input validation.
- Predictable success and error responses.
- No hidden side effects beyond the action described by the tool.

Use `stdio` transport for local Claude Desktop integration. Keep standard output reserved for MCP protocol messages. Send diagnostic logs to standard error, not standard output.

## 7. Claude Desktop Integration

Provide step-by-step instructions to:

1. Install the required Python version.
2. Create and activate a virtual environment.
3. Install the dependencies.
4. Complete Google OAuth setup.
5. Run the MCP server manually once to verify startup and authentication.
6. Add the server to the Claude Desktop MCP configuration file.
7. Restart Claude Desktop and verify that the two tools appear.

Provide a configuration example appropriate for the user's operating system. Prefer absolute paths to the Python executable and server entry-point file. Explain how to adjust those paths.

The MCP server must not depend on a terminal window remaining open separately when Claude Desktop launches it.

## 8. Suggested Project Structure

Keep the project small and understandable. A suggested structure is:

```text
google-workspace-mcp/
├── server.py                 # MCP server and tool definitions
├── google_auth.py            # OAuth flow and Google API service clients
├── gmail_service.py          # Gmail send implementation
├── docs_service.py           # Google Docs append implementation
├── requirements.txt
├── .gitignore
├── .env.example              # Only non-secret configuration, if needed
├── README.md                 # Full setup and usage instructions
└── credentials/
    └── .gitkeep              # Never commit actual credentials or tokens
```

It is acceptable to use fewer files if that makes the first version easier to understand. Avoid unnecessary abstraction, databases, web servers, Docker, cloud hosting, or a frontend.

## 9. Error Handling and Validation

Handle these cases gracefully:

- OAuth consent is cancelled or fails.
- The token file is missing, invalid, or cannot be refreshed.
- Gmail API or Docs API is disabled in the Google Cloud project.
- The recipient email address is invalid.
- Required email fields or document content are empty.
- The Google Doc ID is invalid or the document does not exist.
- The authenticated user does not have permission to edit the document.
- Google API quota, network, or service errors occur.
- The MCP server cannot initialise a Google API client.

Return concise, human-readable messages that explain what the user can do next. Do not expose stack traces, secrets, or raw credential data in normal tool responses. Detailed diagnostic information may be written to standard error after sensitive values have been removed.

## 10. Security and User-Control Requirements

- Require explicit user confirmation in the Claude interaction before sending an email or appending content.
- Show the exact email and exact document text before the action is performed.
- Do not silently infer recipients, document IDs, or content.
- Use least-privilege OAuth scopes.
- Keep credentials and tokens out of Git, logs, tool results, and chat responses.
- Do not add tools for reading inbox messages, deleting emails, deleting documents, or modifying existing document content.
- Do not implement autonomous or scheduled sending.
- Do not retry a send operation automatically after an ambiguous timeout, because that could send duplicate emails. Return the uncertainty to the user and explain how to verify the result in Gmail.
- For document append failures with an ambiguous outcome, tell the user to inspect the document before retrying, to avoid duplicate appended text.

## 11. Testing Requirements

Include basic tests or a practical test checklist for the following:

### Gmail

- Valid email is sent successfully to a test recipient.
- Missing recipient, subject, or body is rejected.
- Invalid recipient address is rejected.
- Optional CC and BCC values are handled correctly.
- API errors are returned as failures.
- A failed or ambiguous send is never reported as successful.

### Google Docs

- Text is appended to the end of a test document.
- Existing document content remains unchanged.
- Empty content and missing document ID are rejected.
- A non-existent document and an inaccessible document produce understandable errors.
- Appending content does not unexpectedly duplicate text.
- API errors are returned as failures.

### MCP and Claude Desktop

- The server starts through Claude Desktop.
- Both tools are discoverable.
- Claude can provide valid arguments to each tool.
- Claude asks for confirmation before each external action.
- Tool errors are shown clearly in Claude.

Use a dedicated test email recipient and a disposable Google Doc during development. Do not test by sending messages to an unintended recipient or modifying an important document.

## 12. Deliverables

Produce:

1. Complete, runnable Python source code.
2. Dependency file (`requirements.txt` or `pyproject.toml`).
3. `.gitignore` that excludes OAuth credentials, token files, virtual environments, and local secrets.
4. A detailed `README.md` with Google Cloud setup, OAuth, installation, Claude Desktop configuration, usage examples, and troubleshooting.
5. Basic automated tests where practical, plus any manual test steps that cannot safely be automated.
6. Example Claude prompts for both tools.

### Example prompts

**Send an email**

> Send an email to alex@example.com with the subject "Project update" and the body "The prototype is ready for review." Show me the complete email and ask me to confirm before sending it.

**Append to a Google Doc**

> Append the following note to my Google Doc with ID `YOUR_DOCUMENT_ID`: "Prototype review completed on 30 November 2026." Show me the document ID and exact text, then ask me to confirm before appending it.

## 13. Out of Scope for Version 1

Do not implement these features in the initial POC:

- Reading, searching, or managing the Gmail inbox.
- Replying to or forwarding email threads.
- Email attachments or HTML email.
- Creating, searching, or deleting Google Docs.
- Replacing, deleting, or formatting existing document content.
- Google Drive file browsing.
- Multiple Google accounts or account switching.
- A web interface, database, hosted deployment, or multi-user authentication.
- Autonomous sending or appending without user confirmation.

## 14. Final Instruction to the Builder

Build the smallest complete implementation that satisfies this specification. Prioritise correctness, security, transparent behaviour, and beginner-friendly documentation over adding features.

Do not leave placeholder functions, pseudocode, or TODOs in the final implementation. Do not claim that an action succeeded unless the corresponding Google API call returned a successful result.

When finished, provide:

- The project file tree.
- Exact installation and run commands.
- The Google Cloud OAuth setup steps.
- The exact Claude Desktop configuration snippet and where to put it.
- Example prompts to test both tools.
- A short explanation of how to troubleshoot the most common setup and authentication errors.
