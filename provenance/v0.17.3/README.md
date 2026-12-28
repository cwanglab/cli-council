# Provenance Receipts for Cli-Council `v0.17.3`

- **Publisher**: `cwanglab@HWU` (Heriot-Watt University)
- **Canonical Repository**: `https://github.com/cwanglab/cli-council`
- **License**: `MIT + No Capture License (MITNC-1.1)` (`LicenseRef-MITNC-1.1`)
- **Tag**: `v0.17.3`
- **Commit**: `34f3fc4a5a4442bc31c75d8c621222240dcb2d58`
- **Tree**: `7a60b3a32011bfde16e514b4fcdb329e9f94a9a5`
- **Archive Toolchain**: `git version 2.51.1` · `Apple gzip 479` (`git -c tar.umask=0002 archive --format=tar --prefix=cli-council-0.17.3/ ... | gzip -n -9`)

## Digests (`SHA256SUMS`)

- `cli-council-0.17.3.tar.gz`: `cc67823e80dc9c26319f6e475b90d066108acbf3c08190f106d1205447ceb7aa` (attached to [GitHub Release `v0.17.3`](https://github.com/cwanglab/cli-council/releases/tag/v0.17.3))
- `GIT-OBJECTS`: `f6059687f6dd05b9c645662f5cc29582bb86a9f9d69f65d744f4220af336dd6f`

## Verified Independent Timestamps

| Authority / Network | Artifact | Timestamp / Receipt | Verification Status |
| :--- | :--- | :--- | :--- |
| **DigiCert TSA (RFC 3161)** | `SHA256SUMS.digicert.tsr` | `2026-12-28 22:08:20 UTC` (Serial `0x93020EAAFDC44F5135E4378F2F65F2C3`) | Verified offline (`Verification: OK` for `-data` and `-queryfile`) |
| **FreeTSA (RFC 3161)** | `SHA256SUMS.freetsa.tsr` | `2026-12-28 22:08:22.268 UTC` (Serial `0x0B36AEB6`) | Verified offline (`Verification: OK` for `-data` and `-queryfile`) |
| **OpenTimestamps (Bitcoin)** | `SHA256SUMS.ots` | Submitted `2026-12-28 22:08 UTC` to 4 official Bitcoin calendars | Pending block confirmation; upgrade later with `ots upgrade SHA256SUMS.ots` |
| **Software Heritage** | `software-heritage-save.json` | Save request `#2819738` accepted & scheduled | `https://archive.softwareheritage.org/api/1/origin/save/2819738/` |

## Offline Verification Commands

Download `cli-council-0.17.3.tar.gz` from [GitHub Release `v0.17.3`](https://github.com/cwanglab/cli-council/releases/tag/v0.17.3) alongside the files in this directory, then run:

```sh
shasum -a 256 -c SHA256SUMS
gzip -dc cli-council-0.17.3.tar.gz | git get-tar-commit-id
openssl ts -verify -data SHA256SUMS -in SHA256SUMS.digicert.tsr -CAfile digicert-root.pem -untrusted digicert-chain.pem
openssl ts -verify -data SHA256SUMS -in SHA256SUMS.freetsa.tsr -CAfile freetsa-root.pem -untrusted freetsa-chain.pem
```

See [`PROVENANCE.md`](../../PROVENANCE.md) for full reproducibility and Zenodo DOI / SWHID verification procedures.
