# FlyRight Ingestion Report

**Generated:** 2026-11-30 10:05 UTC

## Ingestion overview

| Metric | Count |
|---|---:|
| Ingestion jobs | 6 |
| Items requested across jobs | 43 |
| Total ingestion items | 43 |
| Queued | 0 |
| Running | 0 |
| Done | 34 |
| Skipped | 0 |
| Failed | 9 |

## Processing statistics

| Metric | Value |
|---|---:|
| Total recorded attempts | 47 |
| Maximum attempts for one item | 2 |
| Pages recorded on ingestion items | 4,183 |

## Database corpus

| Metric | Count |
|---|---:|
| Stored documents | 25 |
| Stored pages | 573 |
| Estimated text words (whitespace count) | 169,990 |
| Parse failure records | 2 |

## Comparison with CAPACITY.md

Baseline snapshot date: 2026-11-25

| Metric | CAPACITY.md baseline | Current database | Difference |
|---|---:|---:|---:|
| Pages | 1,288 | 573 | -715 |
| Estimated tokens / words | 28,084 | 169,990 | +141,906 |

- CAPACITY.md uses an original character-based token approximation.
- Current database words are counted by whitespace, not a model tokenizer.
- These two text measurements are approximate and not directly equivalent.

## Recent ingestion jobs

| Job ID | Requested | Created (UTC) |
|---|---:|---|
| 2ec37cda84c4427a96c0198191fa77db | 5 | 2026-11-30 09:17:32 |
| 2a0e1654a2c944f5b0335f6baead0b96 | 4 | 2026-11-30 05:24:55 |
| 6b4beb8c3f4a4960939a990b324a4e92 | 2 | 2026-11-30 05:22:29 |
| d1adb6a4d134463e82a4c86be106af18 | 12 | 2026-11-30 04:57:55 |
| dd8fa1e09f1f4891a93f4d69429d2b8b | 10 | 2026-11-30 04:41:16 |
| 7b06c27a44e84296864c925090bd4117 | 10 | 2026-11-30 04:09:10 |

## Failed ingestion items

| Job ID | Document | Attempts | Error |
|---|---|---:|---|
| 2ec37cda84c4427a96c0198191fa77db | data/raw/moca/annual-report-2019-20.pdf | 1 | Manual file is missing: data/raw/moca/annual-report-2019-20.pdf |
| 2ec37cda84c4427a96c0198191fa77db | data/raw/moca/annual-report-2020-21.pdf | 1 | Manual file is missing: data/raw/moca/annual-report-2020-21.pdf |
| 2ec37cda84c4427a96c0198191fa77db | data/raw/moca/annual-report-2022-23.pdf | 1 | Manual file is missing: data/raw/moca/annual-report-2022-23.pdf |
| 2ec37cda84c4427a96c0198191fa77db | data/raw/moca/annual-report-2024-25.pdf | 1 | Manual file is missing: data/raw/moca/annual-report-2024-25.pdf |
| 2ec37cda84c4427a96c0198191fa77db | data/raw/moca/annual-report-2023-24.pdf | 1 | Manual file is missing: data/raw/moca/annual-report-2023-24.pdf |
| 2a0e1654a2c944f5b0335f6baead0b96 | data/raw/dgca/upload-2b704f8c.pdf | 1 | Parsing failed: no_text_layer |
| 2a0e1654a2c944f5b0335f6baead0b96 | data/raw/dgca/upload-f576f41e.pdf | 1 | Parsing failed: no_text_layer |
| d1adb6a4d134463e82a4c86be106af18 | data/raw/dgca/upload-2b704f8c.pdf | 1 | Parsing failed: no_text_layer |
| d1adb6a4d134463e82a4c86be106af18 | data/raw/dgca/upload-f576f41e.pdf | 1 | Parsing failed: no_text_layer |

## What I learnt

<!-- BEGIN PERSONAL NOTES -->


1. I learned how a worker can recover unfinished tasks after an interruption.
2. I learned how duplicate checks prevent the same documents from being stored multiple times.
3. I learned that scanned PDFs without a text layer need OCR before processing.
<!-- END PERSONAL NOTES -->

## Measurement notes

- Counts are read directly from the configured PostgreSQL database.
- The report does not modify database records.
- Text words are estimated by splitting stored page text on whitespace.
- This is not a true tokenizer count.
- CAPACITY.md and the current word count use different methods.
- Processing duration cannot be calculated reliably because the models do not store dedicated start and completion timestamps.
- Item page counts and stored database page counts are reported separately.
- Failed ingestion items and parse failure records are separate measurements.
- This report describes the database at generation time.

## Day 10 — Queue and worker recovery

- Added `POST /v1/ingest` and `GET /v1/ingest/{job_id}`.
- Added the ARQ worker service using Redis.
- Full test suite: 135 passed.
- Ingestion integration tests: 4 passed before the merge.
- Ruff lint and formatting checks passed.
- Docker API, database, Redis, and worker services started successfully.
- Added an integration test that verifies worker startup re-queues 20 unfinished items (10 queued and 10 running).
- Restarted the Docker worker against a 20-item test job. All 20 items were subsequently marked failed because the source returned a robots.txt restriction.
- Live Gemini extraction was not validated because the configured API key was invalid.

The recovery test verifies re-queuing; successful external document ingestion remains blocked by source-site access and valid Gemini credentials.
