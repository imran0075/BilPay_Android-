# BPay KYC implementation foundation (Bangladesh)

## Scope agreed
BPay registration will require:
- Bangladesh NID front image
- Bangladesh NID back image
- Live selfie captured in-app (camera only; no gallery picker)
- NID number and date of birth only where required by the authorized verification flow
- Explicit, informed consent and a clear privacy notice

## Regulatory boundary
Bangladesh Bank's BRPD-1 Circular No. 08 (11 March 2026) issued updated e-KYC Guidelines, effective 1 September 2026. The guideline applies to banks, finance companies, MFS providers, PSPs, PSOs and other regulated payment services. BPay must not represent itself as an authorized e-KYC verifier unless it is operating under the required license/regulated institution arrangement. A regulated partner must own/approve the customer due-diligence process and access to NID/biometric verification.

Official source: https://www.bb.org.bd/mediaroom/circulars/brpd/mar112026brpd-108e.pdf
Guideline PDF: https://www.bb.org.bd/aboutus/regulationguideline/brpd/ekyc2026.pdf

## Applicant flow
1. Show purpose, data use, retention, sharing, rights, and consent before collection.
2. Capture NID front, then back. Validate file type, dimensions, size, and image integrity.
3. Collect only provider-required identity fields.
4. Capture a live selfie in the app. Do not expose a gallery picker. Use provider-approved liveness/face-match SDK or flow; a normal camera photo alone is not proof of liveness.
5. Send the case to the regulated partner/authorized KYC provider through authenticated server-to-server APIs.
6. Server verifies provider callback/status, case ID, applicant binding, and all required check outcomes.
7. Status mapping:
   - NOT_SUBMITTED
   - SUBMITTED / PENDING
   - VERIFIED (only after trusted server-side provider result says all required checks passed)
   - REJECTED / NEEDS_REVIEW
   - EXPIRED
8. Provide assisted or paper-based fallback as required by the regulated partner and applicable guidance.

## Security requirements (blocking)
- No raw NID/selfie data in Git, public URLs, app logs, analytics, crash reports, or support tickets.
- Use private storage and short-lived signed upload URLs or an authenticated upload gateway; never public buckets.
- TLS in transit; encryption at rest with managed keys; strict least-privilege access and audited access.
- Server-side MIME sniffing, file-size limits, malware/content checks, and image validation.
- Redact identifiers from logs. Avoid retaining biometric templates; retain only what the regulated partner legally requires.
- Define data residency, retention, deletion, breach response, processor/subprocessor terms, and customer notices with the regulated partner before production.
- Idempotent submissions, replay protection, webhook signature validation, and audit trails.
- Do not let the Android client set its own KYC status or submit a "success" flag.

## Provider onboarding checklist
Before implementing uploads or enabling verification, obtain:
- Written authorization/contract and confirmation of the regulated institution responsible for KYC.
- Provider name, official API documentation, sandbox endpoint, credentials, SDK (if any), webhook signing method, and support contact.
- Permitted data fields, image formats/limits, liveness and face-match assurance, response codes, retry/session limits.
- Hosting/data residency and retention/deletion terms.
- Production approval and test evidence.

## Current implementation status
This document is planning groundwork only. The current main branch had no KYC API, database model, or KYC UI when inspected. No identity images are collected or uploaded by this change. Until a compliant provider/regulated partner is contracted and integrated, users must remain NOT_VERIFIED/PENDING; never show "Verification Successful" based on local checks or a demo response.

## Acceptance criteria for the implementation PR
- Both NID sides required; missing either side blocks submission.
- Selfie is captured live in-app; gallery selection is unavailable.
- Client cannot set KYC status.
- Only a verified, signed, server-validated provider result can set VERIFIED.
- Pending, rejected, timeout, mismatch, and unverifiable callbacks never set VERIFIED.
- Sensitive values are redacted and protected; access is audited.
- Tests cover missing files, invalid uploads, spoofed callbacks, replay, mismatched applicant/case IDs, pending and rejected results.
