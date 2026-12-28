# Verifying a Cli-Council release

## Attribution and authority

[cwanglab](https://cwanglab.github.io) publishes Cli-Council at
[the canonical repository](https://github.com/cwanglab/cli-council). The tagged
[NOTICE](NOTICE), [LICENSE](LICENSE) and [citation record](CITATION.cff) identify
the project and its terms.

All positions, licensing choices, statements, and rights of interpretation
concerning Cli-Council represent solely cwanglab (https://cwanglab.github.io)
and do not represent or imply the endorsement, sponsorship, or official
position of any university, employer, or other third-party institution.

## Release evidence

Starting with `v0.17.1`, use the following four checks
to connect that attribution to archived source and independent evidence of when
the release existed. Timestamps alone cannot establish authorship or ownership.

Get the release tarball and verification files from
[GitHub Releases](https://github.com/cwanglab/cli-council/releases).
For `v0.17.4`, the publisher archived the RFC 3161
timestamps, OpenTimestamps proof and Software Heritage save receipt under
[provenance/v0.17.4/](https://github.com/cwanglab/cli-council/tree/main/provenance/v0.17.4)
on `main` immediately **after tagging**. This keeps the
tag independent of its own checksums. Treat pending receipts as unverified.
Keep the originals when adding a confirmed Bitcoin anchor or an archive ID.

For earlier releases, use the original evidence and publisher details recorded in
[provenance/v0.17.3/](https://github.com/cwanglab/cli-council/tree/main/provenance/v0.17.3),
[provenance/v0.17.2/](https://github.com/cwanglab/cli-council/tree/main/provenance/v0.17.2),
and [provenance/v0.17.1/](https://github.com/cwanglab/cli-council/tree/main/provenance/v0.17.1).
Use the matching tag and archive name in the examples below.

## 1. Reproduce the archive and check SHA256SUMS

Use the named release asset `cli-council-0.17.4.tar.gz`. GitHub's automatic
source downloads can have different compression and prefixes. Put the release
files together in a directory outside the checkout and run the following
commands there. Compare the manifest across independent copies before trusting it.

```sh
shasum -a 256 -c SHA256SUMS
gzip -dc cli-council-0.17.4.tar.gz | git get-tar-commit-id
cat GIT-OBJECTS
```

The embedded commit must match the commit in `GIT-OBJECTS`. To reproduce the
manifest, run this Bash block from a clean clone with the release tag. Use the
same Git and gzip versions as the publisher and a clean Git attributes setup.
[Git archive](https://git-scm.com/docs/git-archive) takes the commit timestamp.
The fixed prefix, permission mask and `gzip -n` keep local paths and wall-clock
timestamps out of the archive.

```bash
set -euo pipefail
tag=v0.17.4
name=cli-council-${tag#v}
commit=$(git rev-parse --verify "$tag^{commit}")
tree=$(git rev-parse --verify "$commit^{tree}")
out=$(mktemp -d)
printf 'tag %s\ncommit %s\ntree %s\n' "$tag" "$commit" "$tree" > "$out/GIT-OBJECTS"
git -c tar.umask=0002 archive --format=tar --prefix="$name/" "$commit" |
  gzip -n -9 > "$out/$name.tar.gz"
(cd "$out" && shasum -a 256 "$name.tar.gz" GIT-OBJECTS > SHA256SUMS)
printf 'Rebuilt release in %s\n' "$out"
```

Compare both `GIT-OBJECTS` and `SHA256SUMS` byte for byte with the published
files. Record Git and gzip versions in the release notes.

## 2. Verify both RFC 3161 trusted timestamps offline

The publisher creates a request over the **exact bytes of SHA256SUMS** with
`openssl ts -query -data SHA256SUMS -sha256 -cert -out SHA256SUMS.tsq`.
Submit that request to [FreeTSA](https://www.freetsa.org/index_en.php) and
[DigiCert TSA](https://knowledge.digicert.com/general-information/rfc3161-compliant-time-stamp-authority-server).
Keep the DER replies (`.tsr`), request, signer and intermediate certificates
(`*-chain.pem`) and each trust anchor (`*-root.pem`) with the release evidence.

Independently authenticate the root certificates against the authorities' own
published certificates before going offline. From the directory containing the
verified manifest and certificates, use [OpenSSL](https://docs.openssl.org/3.5/man1/openssl-ts/).

```sh
openssl ts -verify -data SHA256SUMS -in SHA256SUMS.freetsa.tsr \
  -CAfile freetsa-root.pem -untrusted freetsa-chain.pem
openssl ts -verify -data SHA256SUMS -in SHA256SUMS.digicert.tsr \
  -CAfile digicert-root.pem -untrusted digicert-chain.pem
openssl ts -reply -in SHA256SUMS.freetsa.tsr -text
openssl ts -reply -in SHA256SUMS.digicert.tsr -text
```

Require `Verification: OK` from each verification command. Inspect the UTC times,
policies and message imprints. To check the original nonce as well, repeat both
verification commands with `-queryfile SHA256SUMS.tsq` in place of
`-data SHA256SUMS`. Offline verification requires a valid certificate chain and
does not fetch current revocation information.

## 3. Check the OpenTimestamps Bitcoin anchor

The publisher runs `ots stamp SHA256SUMS`, then `ots upgrade SHA256SUMS.ots`
once the calendars have anchored their Merkle commitments in Bitcoin. Keep
`SHA256SUMS.ots` beside `SHA256SUMS`. With the
[OpenTimestamps client](https://github.com/opentimestamps/opentimestamps-client)
and a synchronized Bitcoin Core node, run

```sh
ots verify SHA256SUMS.ots
```

Look for a verified Bitcoin block height and timestamp. A pending calendar
attestation still needs an upgrade. This proof establishes existence by the
block's inclusion and does not give an exact creation time.

## 4. Cross-check independent archives

- Request a [Software Heritage save](https://archive.softwareheritage.org/save/)
  of the canonical repository after tagging. Record the archived revision and
  directory [SWHIDs](https://docs.softwareheritage.org/devel/swh-web/uri-scheme-api-swhids.html)
  with the release. Resolve both IDs, check the origin and compare the revision
  and directory with the Git commit and tree in `GIT-OBJECTS`.
- Enable [Zenodo's GitHub integration](https://help.zenodo.org/docs/vcs/enable-repository/)
  before publishing the GitHub release. Verify the archived software version,
  lab attribution, license text and source contents on Zenodo (CERN). Record the
  **version DOI** and landing page alongside the SWHIDs. An archive repacked by
  a service can be checked by comparing the extracted files with the tagged tree.

Use the registered identifiers only after the deposits resolve. If a check
fails, keep the conflicting copies and report which tag, digest or receipt
differed to the maintainers at the canonical repository.
