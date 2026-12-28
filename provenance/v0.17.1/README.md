# Provenance Receipts for Cli-Council `v0.17.1`

- **Publisher**: `wanglab @ Heriot-Watt` (Heriot-Watt University)
- **Canonical Repository**: `https://github.com/cwanglab/cli-council`
- **License**: `MIT + No Capture License (MITNC-1.1)` (`LicenseRef-MITNC-1.1`)
- **Tag**: `v0.17.1`
- **Commit**: `374b5cd3cf83ff10bdd7779b0e63c514335ca7ea`
- **Tree**: `5267c6e0f325e9b72f08cd4743f2ea7f6a00e299`
- **Archive Toolchain**: `git version 2.51.1` · `Apple gzip 479` (`git -c tar.umask=0002 archive --format=tar --prefix=cli-council-0.17.1/ ... | gzip -n -9`)

## Digests (`SHA256SUMS`)

- `cli-council-0.17.1.tar.gz`: `d5c2063a0503c147f7ca2815b75bf53da925e97eff8ff5e6dc5aa72ca94f960b` (attached to [GitHub Release `v0.17.1`](https://github.com/cwanglab/cli-council/releases/tag/v0.17.1))
- `GIT-OBJECTS`: `fccc6c98298c57ed745956c9b59ec4c8690d714288b2678417b81d7d6ad178b7`

## Verified Independent Timestamps

| Authority / Network | Artifact | Timestamp / Receipt | Verification Status |
| :--- | :--- | :--- | :--- |
| **FreeTSA (RFC 3161)** | `SHA256SUMS.freetsa.tsr` | `2026-12-28 15:35:16.538 UTC` (Serial `0x0B34DC5F`) | Verified offline (`Verification: OK` for `-data` and `-queryfile`) |
| **DigiCert TSA (RFC 3161)** | `SHA256SUMS.digicert.tsr` | `2026-12-28 15:35:22 UTC` (Serial `0x537F198D57439DAB000613149CB34CE3`) | Verified offline (`Verification: OK` for `-data` and `-queryfile`) |
| **OpenTimestamps (Bitcoin)** | `SHA256SUMS.ots` | Submitted `2026-12-28 15:35 UTC` to 4 official Bitcoin calendars | Pending block confirmation; upgrade later with `ots upgrade SHA256SUMS.ots` |
| **Software Heritage** | `software-heritage-save.json` | Save request `#2819738` accepted `2026-12-28T15:35:34Z` | Scheduled (`https://archive.softwareheritage.org/api/1/origin/save/2819738/`) |

## Offline Verification Commands

Download `cli-council-0.17.1.tar.gz` from [GitHub Release `v0.17.1`](https://github.com/cwanglab/cli-council/releases/tag/v0.17.1) alongside the files in this directory, then run:

```sh
shasum -a 256 -c SHA256SUMS
gzip -dc cli-council-0.17.1.tar.gz | git get-tar-commit-id
openssl ts -verify -data SHA256SUMS -in SHA256SUMS.freetsa.tsr -CAfile freetsa-root.pem -untrusted freetsa-chain.pem
openssl ts -verify -data SHA256SUMS -in SHA256SUMS.digicert.tsr -CAfile digicert-root.pem -untrusted digicert-chain.pem
```

See [`PROVENANCE.md`](../../PROVENANCE.md) for full reproducibility and Zenodo DOI / SWHID verification procedures.
