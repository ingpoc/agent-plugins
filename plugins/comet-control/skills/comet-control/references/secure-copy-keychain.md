# Secure credential capture from a dashboard

Load only for an explicit, authorized credential transfer. A masked secret and the presence of a Copy control are not permission to retrieve, reveal, or send it.

Use the ACU secure user-entry form (`bin/island-credential`, metadata-only locator receipt as documented in macos-cua’s `references/dynamic-island.md`) or the connected owner-approved credential store. Show service/account and purpose; leave the secret entry and confirmation to the operator. Do not read clipboard data, type a secret into chat, include it in screenshots/logs, export it to a separate host, or use shell/Keychain commands as a bypass. Verify only the non-secret locator and stored receipt.

If the dashboard requires a privileged secret export, stop for authorization and a supported secure route. Store no credential values in shared memory or Context Ledger.
