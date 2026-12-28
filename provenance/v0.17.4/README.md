# Provenance Receipts for Cli-Council `v0.17.4`

- **Publisher**: [`cwanglab`](https://cwanglab.github.io) (`https://cwanglab.github.io`)
- **Stance & Interpretation**: All positions, licensing choices, statements, and rights of interpretation concerning Cli-Council represent solely `cwanglab` (`https://cwanglab.github.io`) and do not represent or imply the endorsement, sponsorship, or official position of any university, employer, or other third-party institution.
- **Canonical Repository**: `https://github.com/cwanglab/cli-council`
- **License**: `MIT + No Capture License (MITNC-1.1)` (`LicenseRef-MITNC-1.1`)
- **Tag**: `v0.17.4`
- **Commit**: `91f715acbb3cc3bc33bbacb770c83d5437994caf`
- **Tree**: `92b6bfa4851c7546765cc970495e1a16e4368af2`
- **Archive Toolchain**: `git version 2.51.1` · `Apple gzip 479` (`git -c tar.umask=0002 archive --format=tar --prefix=cli-council-0.17.4/ ... | gzip -n -9`)

## Digests (`SHA256SUMS`)

- `cli-council-0.17.4.tar.gz`: `baca36df765415bb353b362a339ced9c6f4a496e608392443d63c2dfbdb253a4` (attached to [GitHub Release `v0.17.4`](https://github.com/cwanglab/cli-council/releases/tag/v0.17.4))
- `GIT-OBJECTS`: `d0f9843a13b133b2e59ed857d69403bf74496bdfbde7d0410e27047fb5afc8e0`

## Verified Independent Timestamps

| Authority / Network | Artifact | Timestamp / Receipt | Verification Status |
| :--- | :--- | :--- | :--- |
| **DigiCert TSA (RFC 3161)** | `SHA256SUMS.digicert.tsr` | `2026-12-28 23:04:07 UTC` (Serial `0x10AFBB31EAA6A9D8410E69658DE3E6ED`) | Verified offline (`Verification: OK` for `-data` and `-queryfile`) |
| **FreeTSA (RFC 3161)** | `SHA256SUMS.freetsa.tsr` | `2026-12-28 23:04:09.214 UTC` (Serial `0x0B36F3B9`) | Verified offline (`Verification: OK` for `-data` and `-queryfile`) |
| **OpenTimestamps (Bitcoin)** | `SHA256SUMS.ots` | Submitted `2026-12-28 23:04 UTC` to 4 official Bitcoin calendars | Pending block confirmation; upgrade later with `ots upgrade SHA256SUMS.ots` |
| **Software Heritage** | `software-heritage-save.json` | Save request `#2819738` accepted & scheduled | `https://archive.softwareheritage.org/api/1/origin/save/2819738/` |

## Offline Verification Commands

Download `cli-council-0.17.4.tar.gz` from [GitHub Release `v0.17.4`](https://github.com/cwanglab/cli-council/releases/tag/v0.17.4) alongside the files in this directory, then run:

```sh
shasum -a 256 -c SHA256SUMS
gzip -dc cli-council-0.17.4.tar.gz | git get-tar-commit-id
openssl ts -verify -data SHA256SUMS -in SHA256SUMS.digicert.tsr -CAfile digicert-root.pem -untrusted digicert-chain.pem
openssl ts -verify -data SHA256SUMS -in SHA256SUMS.freetsa.tsr -CAfile freetsa-root.pem -untrusted freetsa-chain.pem
```

See [`PROVENANCE.md`](../../PROVENANCE.md) for full reproducibility and Zenodo DOI / SWHID verification procedures.
