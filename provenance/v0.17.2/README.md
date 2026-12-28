# Provenance Receipts for Cli-Council `v0.17.2`

- **Publisher**: `wanglab @ Heriot-Watt` (Heriot-Watt University)
- **Canonical Repository**: `https://github.com/cwanglab/cli-council`
- **License**: `MIT + No Capture License (MITNC-1.1)` (`LicenseRef-MITNC-1.1`)
- **Tag**: `v0.17.2`
- **Commit**: `6f68c322a8cf81b57c6deea875f7f0f92cdc92e6`
- **Tree**: `0124b859190bee5d45ea755af8f595d1b2c2c11e`
- **Archive Toolchain**: `git version 2.51.1` · `Apple gzip 479` (`git -c tar.umask=0002 archive --format=tar --prefix=cli-council-0.17.2/ ... | gzip -n -9`)

## Digests (`SHA256SUMS`)

- `cli-council-0.17.2.tar.gz`: `9a038dc52bbcdc3eff8f6fed6dbb5c1eed5ecf7b5d1d6c05387d19efe0d68847` (attached to [GitHub Release `v0.17.2`](https://github.com/cwanglab/cli-council/releases/tag/v0.17.2))
- `GIT-OBJECTS`: `eaa7e2cdf950f1dbffff2c26f47158eb0019e70e9c4ff17222b984d14fe7fce9`

## Verified Independent Timestamps

| Authority / Network | Artifact | Timestamp / Receipt | Verification Status |
| :--- | :--- | :--- | :--- |
| **DigiCert TSA (RFC 3161)** | `SHA256SUMS.digicert.tsr` | `2026-12-28 16:56:25 UTC` (Serial `0xAA2CBDC4E5F3148EF9DC7894381F1998`) | Verified offline (`Verification: OK` for `-data` and `-queryfile`) |
| **FreeTSA (RFC 3161)** | `SHA256SUMS.freetsa.tsr` | `2026-12-28 16:56:27.195 UTC` (Serial `0x0B354082`) | Verified offline (`Verification: OK` for `-data` and `-queryfile`) |
| **OpenTimestamps (Bitcoin)** | `SHA256SUMS.ots` | Submitted `2026-12-28 16:56 UTC` to 4 official Bitcoin calendars | Pending block confirmation; upgrade later with `ots upgrade SHA256SUMS.ots` |
| **Software Heritage** | `software-heritage-save.json` | Save request `#2819738` accepted & scheduled | `https://archive.softwareheritage.org/api/1/origin/save/2819738/` |

## Offline Verification Commands

Download `cli-council-0.17.2.tar.gz` from [GitHub Release `v0.17.2`](https://github.com/cwanglab/cli-council/releases/tag/v0.17.2) alongside the files in this directory, then run:

```sh
shasum -a 256 -c SHA256SUMS
gzip -dc cli-council-0.17.2.tar.gz | git get-tar-commit-id
openssl ts -verify -data SHA256SUMS -in SHA256SUMS.digicert.tsr -CAfile digicert-root.pem -untrusted digicert-chain.pem
openssl ts -verify -data SHA256SUMS -in SHA256SUMS.freetsa.tsr -CAfile freetsa-root.pem -untrusted freetsa-chain.pem
```

See [`PROVENANCE.md`](../../PROVENANCE.md) for full reproducibility and Zenodo DOI / SWHID verification procedures.
