# Restore
`palace restore <backup-folder> <empty-target>` extracts the newest backup and merges the pushed forget ledger first. Start a daemon on the target (`palace serve --home <target>/..`) or run `palace rebuild` then `palace verify`. Drill monthly: `palace drill <backup-folder> <scratch>`; the result shows on the dashboard (Restore drill).

## Encrypted backups
1. `palace backup-key` makes the key. Put the `backup_recipient` line at the top of `config.toml` (before the first `[table]`).
2. Save the content of `~/.palace-owner/backup-identity.txt` in your password manager, make sure that you can read it there, then delete the file. **If the key is lost, nobody can open the backups.**
3. `palace backup <folder>` now writes `vault-seqN.tar.gz.age`. The folder can be a synced one: the plain archive never goes there. The backup has the vault and the settings, not the agent tokens; make those again after a restore.
4. `palace restore <folder> <empty-target>` asks for the key. The drill does not need it: it adds a second key for that one backup and throws it away.
