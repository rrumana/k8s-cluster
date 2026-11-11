# Kagent personal-account setup (not enabled)

The owner chose to leave account connections disabled on 2026-11-11. The live
assistant, SRE and researcher have no Gmail, Calendar or Nextcloud credentials.
Authentik controls the admin UI; it does not grant access to these accounts.
No account tool service or OAuth callback is deployed yet.

## Google: owner preparation

1. In a dedicated Google Cloud project, enable the Gmail API and Google Calendar
   API. Configure the OAuth consent screen for the intended personal account,
   `ryan.rumana@gmail.com`. This is separate from the Authentik owner's admin
   email alias.
2. For an operator-assisted initial authorization, create an OAuth **Desktop app**
   client. Download its client JSON into a private local directory, set mode 0600,
   and give the operator its path; do not paste the JSON into chat or commit it.
   A later browser flow can use PKCE, state validation and a loopback callback on
   this PC. No public cluster callback is required for that installed-app flow.
   [Google desktop OAuth flow](https://developers.google.com/identity/protocols/oauth2/native-app).
3. Begin with `gmail.readonly`, `calendar.events.readonly` and
   `calendar.calendarlist.readonly`, plus identity scopes needed to confirm the
   expected account. Draft preparation initially means text in the conversation.
   Do not add `gmail.compose`: it also permits sending. Add broader scopes only
   when a separate exact-action approval service is implemented and tested.
   [Gmail scopes](https://developers.google.com/workspace/gmail/api/auth/scopes),
   [Calendar authorization](https://developers.google.com/workspace/calendar/api/auth).
4. Record the consent screen's publishing status. External applications in
   **Testing** generally receive refresh tokens that expire after seven days
   for these scopes. Treat testing as a short-lived qualification step; review
   Google's applicable verification requirements before sustained use.
   [Refresh-token behavior](https://developers.google.com/identity/protocols/oauth2).

Do not reuse browser cookies, a ChatGPT connector's tokens, an Authentik client,
SMTP passwords, a Google account password, or a service-account credential to
impersonate this personal Gmail account.

## Nextcloud: owner preparation

Sign into Nextcloud and open **Personal settings → Security → Devices & sessions**.
Create a dedicated app password named `kagent-read-service`; save its username,
base URL and password in a private local file or a dedicated Vault record, and
provide only that location. This token can be revoked independently in the same
screen. [Nextcloud app passwords](https://docs.nextcloud.com/server/latest/user_manual/en/session_management.html).

An app password is not inherently a read-only file credential. Prefer a dedicated
Nextcloud user with read-only shares of the folders the assistant should see.
If the owner's account must be used, a service must enforce a fixed origin,
approved paths and read-only WebDAV methods; never expose a generic authenticated
HTTP client or arbitrary URL tool. Existing Nextcloud admin/database/SMTP secrets
are not substitutes for an owner-scoped account token.

## Operator activation gates

Before enabling any account tool, implement the integration service through
GitOps and pin its artifact/source/license. Store Google refresh state and stable
encryption material in dedicated Vault records (proposed paths:
`kv/apps/ai/kagent-accounts-google` and `kv/apps/ai/kagent-accounts-nextcloud`).
Do not populate Secrets, runtime environment or agent bindings until the service
has been reviewed. The paths are proposals, not existing configured contracts.

Prove account identity, bounded reads, refresh after restart, revocation, private
content isolation from public research, and credential-redacted logging. Use
read/draft preparation bindings only. Sending, deleting, invitations, rescheduling
and file changes stay unavailable until a separate service validates the exact
owner-approved payload, expiry and replay prevention. Test rejection and direct
endpoint bypass, then add account capabilities to a dedicated personal specialist.
