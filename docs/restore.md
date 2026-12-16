# Restore
`palace restore <backup-folder> <empty-target>` extracts the newest backup and merges the pushed forget ledger first. Start a daemon on the target (`palace serve --home <target>/..`) or run `palace rebuild` then `palace verify`. Drill monthly: `palace drill <backup-folder> <scratch>`; the result shows on the dashboard (Restore drill).
