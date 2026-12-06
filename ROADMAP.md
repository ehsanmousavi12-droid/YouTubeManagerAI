# YouTube Manager AI — Official Development Roadmap

**Branch:** `feature/multi-channel-workspaces`  
**Status:** Requirements baseline for development through the final Windows acceptance test  
**Policy:** This roadmap is the agreed baseline. Do not expand or change scope during implementation unless a blocker requires clarification. User-requested changes and refinements will be considered after the final acceptance test.

**Implementation status (2026-12-06):** Phase 1 automated implementation and Windows packaging CI passed. Phase 2 is active; final Windows-PC acceptance remains reserved for Phase 7.

## Product objective

Build a Windows desktop application that manages a multi-channel YouTube content operation with as little routine manual work as practical. The application must keep channel workspaces, intake, media validation, monetization-risk review, cloud storage, scheduling, uploads, and operational reporting organized and auditable.

## Agreed channel categories

1. Funny Animals
2. Meme Channel
3. Funny Kids
4. Soccer — Funny Moments or Goals
5. Gym Motivation Edits
6. Stand-up Comedy Shorts
7. Movie Scenes
8. Breaking News
9. Reaction Videos from Famous YouTubers
10. Talk Show Videos

Each channel/category should have independent routing and workspace configuration. Multiple channels may use the same category, and channel selection must remain explicit and traceable.

## Existing foundations

The following capabilities are already present in the development branch; preserve and build upon them rather than reimplementing them:

- PySide6 desktop shell and SQLite-backed upload queue/history.
- Multi-channel OAuth profiles and channel-associated upload records.
- Channel registry, category snapshots, and persistent channel rules.
- Media resolution policy: reject below 480p; accept 480p through 1440p; downscale above 1440p preserving aspect ratio; never upscale below-minimum sources to pass validation.
- Duplicate check against completed local upload history.
- Monetization Guardian review and persisted approvals bound to source-file fingerprints; high/unknown risk requires explicit manual approval.
- SRT/VTT sidecar validation and MP4 soft-subtitle embedding workflow.
- Resumable upload and cancellation support.
- Manual scheduling and random-hour windows, with due-job dispatch while the app is running.
- SQLite backup/restore-to-new-file, verified S3-compatible backup upload, JSON import/export, and private GitHub operational-data sync.
- S3-compatible storage configuration/test for Oracle Cloud, Cloudflare R2, Google Cloud Storage interoperability, and Backblaze B2.
- Cloud-AI consent gate. No AI provider may be invoked without explicit user consent.
- Automated unit tests, GitHub Core CI, and Windows packaging CI.

## Implementation phases

### Phase 1 — Automated media intake and routing — IMPLEMENTED; core CI and Windows packaging passed
- Implement a controlled intake pipeline for media sources, including Instagram-link intake/download where technically and policy-compliantly supported.
- Validate source URLs and downloads, record provenance and intake status, and prevent duplicate processing.
- Route items to the appropriate channel/category workspace using configured rules, with manual override where ambiguous.
- Integrate the existing media preflight, subtitle handling, duplicate check, and Monetization Guardian review into the pipeline.
- Keep source acquisition separate from upload; never bypass review or YouTube policy checks.
- Add automated tests for routing, failure recovery, duplicate intake, and invalid media.

### Phase 2 — Channel media libraries and cloud synchronization — IN PROGRESS
- Establish managed, per-channel media libraries and their local folder structure.
- Add automatic synchronization of eligible channel media to configured object storage, including retry, resumability where supported, integrity verification, and clear sync status.
- Support the existing S3-compatible shortlist: Oracle Cloud, Cloudflare R2, Google Cloud Storage interoperability, and Backblaze B2.
- Evaluate MEGA as a separate planned provider before integration.
- Keep Telegram limited to experimental temporary transfer/storage evaluation; it is not an approved persistent cloud-library provider until tested.
- Never use YouTube channels as storage.
- Preserve explicit provider configuration and credential storage in the OS credential store; avoid uploading private data without explicit configuration/authorization.

### Phase 3 — AI-assisted content tools
- Integrate AI-assisted title, description, and tag suggestions.
- Add AI thumbnail generation/assistance.
- Add AI-assisted editing/processing workflows appropriate to the content category.
- Enforce the cloud-AI consent gate before every cloud-provider use; clearly identify provider, purpose, and data sent.
- Prefer local processing where feasible; make cloud usage opt-in and disclose potential costs.
- AI output must remain reviewable and editable; it must not autonomously publish or bypass the risk-review gate.
- Select and document providers, models, and cost controls before live integration.

### Phase 4 — End-to-end scheduling and background automation
- Connect intake, routing, media checks, risk review, cloud sync, scheduling, and upload into a reliable job pipeline.
- Support per-channel schedules, randomized permitted hour windows, queue controls, retries, and recovery after interruption.
- Implement background dispatch while the desktop app is closed, using a supported Windows background mechanism.
- “Runs while the PC is off” requires an external/cloud worker or always-on host; do not imply a local Windows task can operate while the PC is powered off. This capability must be evaluated and explicitly configured.
- Maintain audit records and never silently bypass manual approvals, channel rules, or upload safeguards.

### Phase 5 — Analytics, monitoring, and notifications
- Build a channel-aware performance dashboard using available authorized YouTube analytics data.
- Track pipeline and operational statuses: intake, validation, review, cloud sync, scheduled, upload, and failure.
- Add actionable error reporting and notification options.
- Evaluate cost/quota monitoring for cloud storage, AI providers, and YouTube API usage; display limits and warnings where provider data is available.
- Ensure analytics and notifications are based on authorized integrations and avoid exposing credentials or sensitive operational data.

### Phase 6 — Release hardening
- Review security, secret handling, data backup/restore, error handling, logging, UI consistency, and packaging.
- Verify automated unit/integration tests, Core CI, Windows build CI, and packaged artifact generation.
- Prepare clear installation, configuration, backup/recovery, and troubleshooting documentation.
- Do not ask for routine local Windows testing during feature development; use CI and automated tests.

### Phase 7 — Final Windows acceptance test
- Only after the preceding phases are complete, test the packaged application on the user's Windows PC.
- Validate launch, configuration, channel OAuth, workspace/routing, intake, media preflight, review gates, storage sync, scheduling, upload, analytics, backup/restore, and recovery using safe test content and private/test settings as applicable.
- Fix defects found during this final test and rerun the relevant CI/build checks.
- User-requested scope changes and refinements are deferred until after this final test, except where a blocker requires a decision.

## Non-negotiable safeguards

- Explicit user permission is required before cloud AI use.
- Do not use YouTube channels as storage.
- Treat Telegram as experimental temporary transfer/storage only pending technical and policy evaluation.
- Reject source media below 480p; do not upscale to satisfy the minimum.
- Downscale media above 1440p while preserving aspect ratio.
- Enforce Monetization Guardian review gates; high/unknown risk requires explicit user approval.
- Do not publish, upload, transfer, or enable cloud services/data flows without appropriate user authorization and configured safeguards.
- Keep secrets, OAuth tokens, private videos, live database exports, and resumable session URLs out of source control.
- Preserve traceability: channel association, category, source provenance, decisions, queue/schedule state, and operational outcomes.

## Definition of done

The project is ready for final Windows acceptance testing when all roadmap phases are implemented to the extent supported by selected integrations, automated tests and CI pass, Windows packaging CI succeeds, and documentation describes known provider/API limitations. Release completion requires the final Windows acceptance test and resolution or explicit disposition of its findings.

## Change control

This is the approved baseline for the build. Per the user's instruction, defer changes and refinements until after the final Windows acceptance test. If a necessary implementation decision or blocker cannot be resolved within this baseline, stop and ask before expanding scope.
