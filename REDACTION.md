# Redaction and translation

This artifact differs from the working tree it was extracted from in three ways. Raw measurement values (every number in `results/`) are never modified.

1. **Translation.** Italian comments, documentation, and human-facing messages (echo/log text, UI text) were translated to English. Code, identifiers, JSON keys, status values, revert reasons, and anything a program compares or parses are unchanged; this was checked mechanically (AST or token comparison with comments and string contents masked). Raw records and frozen diffs are kept as recorded, so a few Italian labels remain in campaign records (for example the description column of `first-review/m27-final/**/*.csv`) and in `freeze/20261115T170808Z/main-worktree.diff`.
2. **Redaction.** Three host addresses became `TESTBED-IOTRONIC-HOST` (IoTronic domain A and the chains the Raspberry Pi reached), `TESTBED-BOARD-HOST` (the Raspberry Pi 4) and `TESTBED-VM-HOST` (the KVM virtual machine that ran the campaigns). The name of the host that ran several campaigns became `TESTBED-HOST`. Absolute paths of that machine, `/root/Desktop/offloading_s4t`, became `/path/to/workspace`.
3. **Hash update.** Stored SHA-256 values (freeze manifests, campaign manifests, truncated 16-hex values) that named a changed file were updated to the new content, repeatedly until stable. Comment translation in Solidity sources changes only the compiler's metadata hash, not the runtime logic.

`redaction-ledger.tsv` gives, for each of the 907 changed files, its original SHA-256 (as extracted), its new SHA-256, and the reason (79 translated, 819 redacted, 19 with updated hashes; a file can have several). Original hashes are those of the freezes, so the link to the original attestations stays checkable.
