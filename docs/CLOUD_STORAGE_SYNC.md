# Phase 2 — Channel Media Libraries and Cloud Synchronization

**Status:** Implementation in progress  
**Last reviewed:** 2026-12-06

## Design and safeguards

- Each YouTube channel receives its own local workspace and library. Media is never deduplicated across different channel profiles.
- Library folders are created under the channel's configured workspace:
  - `library/videos`
  - `library/thumbnails`
  - `library/subtitles`
  - `library/project_files`
  - `incoming`, `approved`, `uploaded`, and `archive`
- Local library registration computes SHA-256, copies files atomically, verifies the copied bytes, and deduplicates identical content within that channel.
- A video is eligible for cloud sync only when its current Monetization Guardian review is `cleared` or `approved`, and the reviewed source-file fingerprint still matches. High/unknown risk still requires the explicit approval already enforced by the review workflow.
- The desktop library can store local thumbnails, subtitles, and project files, but cloud eligibility is currently granted only to reviewed queue videos; other asset types remain local until a reviewed asset-association workflow is added.
- Automatic sync is off by default. It requires a per-channel opt-in, a supported provider, a bucket, and saved credentials. A user can also explicitly sync selected eligible items once.
- Secrets are stored through the OS credential store/keyring, never in the SQLite database or source code.
- Cloud-sync jobs persist their status, attempts, error, object key, multipart upload ID, and completed part checkpoints. Interrupted jobs are requeued on startup; failed jobs can be retried.
- The application verifies remote object size and SHA-256 metadata before marking a sync job successful.
- No cloud transfer happens merely because a provider is configured. A file must be Guardian-cleared/approved and the workspace must be opted in or the user must manually request the transfer.

## Persistent provider shortlist

| Provider | Integration path | Phase 2 assessment |
|---|---|---|
| Oracle Cloud Object Storage | S3 Compatibility API, Signature V4 | Multipart operations are documented. Endpoint must be configured for the account namespace and region. |
| Cloudflare R2 | S3 API | Multipart upload supports large files and resumption. Keep part sizes uniform; minimum part size is 5 MiB except the final part. Incomplete multipart uploads expire after 7 days. |
| Backblaze B2 | S3-Compatible API, Signature V4 | Documents the multipart operations used by this implementation. |
| Google Cloud Storage | XML API interoperability with HMAC keys | S3-compatible clients can use the XML endpoint and service-account HMAC keys. XML multipart uploads are compatible with S3 multipart; Google's documentation notes that MD5 checksums are not available for these multipart objects, so the app's independent SHA-256 metadata/size verification is used. |

### Provider references

- [Oracle S3 Compatibility API](https://docs.oracle.com/en-us/iaas/Content/Object/Tasks/s3compatibleapi.htm) and [supported API operations](https://docs.oracle.com/en-us/iaas/Content/Object/Tasks/s3compatibleapi_topic-Amazon_S3_Compatibility_API_Support.htm)
- [Cloudflare R2 S3 API compatibility](https://developers.cloudflare.com/r2/api/s3/api/), [multipart upload guidance](https://developers.cloudflare.com/r2/objects/upload-objects/), and [multipart error codes](https://developers.cloudflare.com/r2/api/error-codes/)
- [Backblaze B2 S3-Compatible API](https://www.backblaze.com/docs/cloud-storage-s3-compatible-api)
- [Google Cloud Storage interoperability](https://cloud.google.com/storage/docs/interoperability), [HMAC keys](https://cloud.google.com/storage/docs/authentication/managing-hmackeys), and [XML multipart uploads](https://cloud.google.com/storage/docs/multipart-uploads)

## Separate candidates

- **MEGA:** remains planned, not a persistent provider in this build. The official [MEGA SDK](https://github.com/meganz/sdk) is a native C++ SDK with a separate Windows build toolchain and is not S3-compatible. It needs a dedicated integration and credential/session assessment before implementation; an unofficial Python wrapper is not treated as an approved production dependency.
- **Telegram:** experimental temporary transfer/storage evaluation only. It is not a persistent channel-library provider.
- **YouTube:** prohibited as a storage backend.

## Transfer behavior

- Files smaller than the multipart threshold use a single object PUT. If interrupted, the whole small-file request must be retried.
- Larger files use S3 multipart upload. The app persists the upload ID and each completed part's ETag/size after the part completes. On retry it asks the provider for the authoritative uploaded-part list and uploads only missing parts.
- Part sizing respects the S3 5 MiB minimum, 5 GiB maximum part size, and 10,000-part ceiling. The current default part size is 8 MiB and grows for very large files to stay within the part-count limit.
- If a provider has expired or removed an upload ID, the app starts a new multipart upload rather than claiming the old transfer can resume.
- The final object is checked using a remote HEAD request for exact byte size and expected SHA-256 metadata, then streamed back through SHA-256 and compared with the local fingerprint. This is stronger than trusting metadata alone, but it reads the full object back and therefore adds transfer time and possible provider egress charges.
- Object keys are channel-scoped and deterministic. Repeating a sync for the same channel item/provider/bucket is idempotent.

## Live-provider testing still required

Automated tests use fake S3-compatible clients and do not send data to any real provider. Before enabling a real account, configure a dedicated test bucket and low-privilege credentials, test connection, upload a small harmless test file, interrupt/resume a multipart test, verify download and SHA-256, then delete the test objects. No provider credentials or real media should be added to GitHub or test fixtures.

Provider pricing, egress, request charges, regional availability, retention, and lifecycle cleanup of abandoned multipart uploads must be checked in the provider account before selecting a default provider.
