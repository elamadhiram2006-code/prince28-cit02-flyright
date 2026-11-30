"""Generate a read-only ingestion report from the FlyRight database."""

import argparse
import asyncio
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select

from flyright.config import get_settings
from flyright.db.models import Document, IngestItem, IngestJob, Page, ParseFailure
from flyright.db.session import make_engine, make_sessionmaker

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = ROOT / "docs" / "INGEST_REPORT.md"

CAPACITY_BASELINE_DATE = "2026-11-25"
CAPACITY_BASELINE_PAGES = 1288
CAPACITY_BASELINE_TOKENS = 28084

PERSONAL_NOTES_START = "<!-- BEGIN PERSONAL NOTES -->"
PERSONAL_NOTES_END = "<!-- END PERSONAL NOTES -->"


def safe(value: object) -> str:
    """Make database values safe for Markdown tables."""
    return str(value or "").replace("|", "\\|").replace("\n", " ").strip()


def extract_personal_notes(existing_report: str) -> str:
    """Preserve user-authored learning notes across report regeneration."""
    if PERSONAL_NOTES_START not in existing_report:
        return (
            "\nAdd your three personal learning observations here. "
            "This section is preserved when the report is regenerated.\n"
        )

    try:
        start = existing_report.index(PERSONAL_NOTES_START)
        start += len(PERSONAL_NOTES_START)
        end = existing_report.index(PERSONAL_NOTES_END, start)
    except ValueError:
        return (
            "\nAdd your three personal learning observations here. "
            "This section is preserved when the report is regenerated.\n"
        )

    return existing_report[start:end]


async def collect_report_data() -> dict:
    """Read ingestion statistics without modifying the database."""
    settings = get_settings()
    engine = make_engine(settings)
    sessions = make_sessionmaker(engine)

    try:
        async with sessions() as session:
            job_count = await session.scalar(select(func.count(IngestJob.id))) or 0

            requested = (
                await session.scalar(select(func.coalesce(func.sum(IngestJob.requested), 0))) or 0
            )

            item_count = await session.scalar(select(func.count(IngestItem.id))) or 0

            status_rows = await session.execute(
                select(
                    IngestItem.status,
                    func.count(IngestItem.id),
                ).group_by(IngestItem.status)
            )
            statuses = dict(status_rows.all())

            attempts = (
                await session.scalar(select(func.coalesce(func.sum(IngestItem.attempts), 0))) or 0
            )

            max_attempts = (
                await session.scalar(select(func.coalesce(func.max(IngestItem.attempts), 0))) or 0
            )

            item_pages = (
                await session.scalar(select(func.coalesce(func.sum(IngestItem.pages), 0))) or 0
            )

            document_count = await session.scalar(select(func.count(Document.id))) or 0

            page_count = await session.scalar(select(func.count(Page.id))) or 0

            # Count whitespace-separated words inside PostgreSQL.
            word_count_expression = func.coalesce(
                func.sum(
                    func.cardinality(
                        func.regexp_split_to_array(
                            func.trim(Page.text),
                            r"\s+",
                        )
                    )
                ),
                0,
            )

            text_word_count = await session.scalar(select(word_count_expression)) or 0

            parse_failure_count = await session.scalar(select(func.count(ParseFailure.id))) or 0

            failed_items = await session.scalars(
                select(IngestItem)
                .where(IngestItem.status == "failed")
                .order_by(IngestItem.updated_at.desc())
                .limit(50)
            )

            failures = []
            for item in failed_items:
                record = item.record or {}
                location = (
                    record.get("path")
                    or record.get("url")
                    or record.get("title")
                    or "Unknown document"
                )
                failures.append(
                    {
                        "job_id": item.job_id,
                        "location": location,
                        "attempts": item.attempts,
                        "error": item.error,
                    }
                )

            recent_jobs = await session.scalars(
                select(IngestJob).order_by(IngestJob.created_at.desc()).limit(10)
            )

            jobs = [
                {
                    "id": job.id,
                    "requested": job.requested,
                    "created_at": job.created_at,
                }
                for job in recent_jobs
            ]

            return {
                "job_count": job_count,
                "requested": requested,
                "item_count": item_count,
                "statuses": statuses,
                "attempts": attempts,
                "max_attempts": max_attempts,
                "item_pages": item_pages,
                "document_count": document_count,
                "page_count": page_count,
                "text_word_count": text_word_count,
                "parse_failure_count": parse_failure_count,
                "failures": failures,
                "jobs": jobs,
            }
    finally:
        await engine.dispose()


def build_report(data: dict, personal_notes: str) -> str:
    """Build the Markdown ingestion report."""
    today = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    statuses = data["statuses"]

    page_difference = data["page_count"] - CAPACITY_BASELINE_PAGES
    token_difference = data["text_word_count"] - CAPACITY_BASELINE_TOKENS

    lines = [
        "# FlyRight Ingestion Report",
        "",
        f"**Generated:** {today}",
        "",
        "## Ingestion overview",
        "",
        "| Metric | Count |",
        "|---|---:|",
        f"| Ingestion jobs | {data['job_count']:,} |",
        f"| Items requested across jobs | {data['requested']:,} |",
        f"| Total ingestion items | {data['item_count']:,} |",
        f"| Queued | {statuses.get('queued', 0):,} |",
        f"| Running | {statuses.get('running', 0):,} |",
        f"| Done | {statuses.get('done', 0):,} |",
        f"| Skipped | {statuses.get('skipped', 0):,} |",
        f"| Failed | {statuses.get('failed', 0):,} |",
        "",
        "## Processing statistics",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Total recorded attempts | {data['attempts']:,} |",
        f"| Maximum attempts for one item | {data['max_attempts']:,} |",
        f"| Pages recorded on ingestion items | {data['item_pages']:,} |",
        "",
        "## Database corpus",
        "",
        "| Metric | Count |",
        "|---|---:|",
        f"| Stored documents | {data['document_count']:,} |",
        f"| Stored pages | {data['page_count']:,} |",
        (f"| Estimated text words (whitespace count) | {data['text_word_count']:,} |"),
        f"| Parse failure records | {data['parse_failure_count']:,} |",
        "",
        "## Comparison with CAPACITY.md",
        "",
        f"Baseline snapshot date: {CAPACITY_BASELINE_DATE}",
        "",
        "| Metric | CAPACITY.md baseline | Current database | Difference |",
        "|---|---:|---:|---:|",
        (
            f"| Pages | {CAPACITY_BASELINE_PAGES:,} | "
            f"{data['page_count']:,} | {page_difference:+,} |"
        ),
        (
            f"| Estimated tokens / words | {CAPACITY_BASELINE_TOKENS:,} | "
            f"{data['text_word_count']:,} | {token_difference:+,} |"
        ),
        "",
        "- CAPACITY.md uses an original character-based token approximation.",
        "- Current database words are counted by whitespace, not a model tokenizer.",
        "- These two text measurements are approximate and not directly equivalent.",
        "",
        "## Recent ingestion jobs",
        "",
        "| Job ID | Requested | Created (UTC) |",
        "|---|---:|---|",
    ]

    if data["jobs"]:
        for job in data["jobs"]:
            created = job["created_at"]
            created_text = created.strftime("%Y-%m-%d %H:%M:%S") if created else "Unknown"
            lines.append(f"| {safe(job['id'])} | {job['requested']:,} | {created_text} |")
    else:
        lines.append("| No ingestion jobs found | 0 | - |")

    lines.extend(
        [
            "",
            "## Failed ingestion items",
            "",
        ]
    )

    if data["failures"]:
        lines.extend(
            [
                "| Job ID | Document | Attempts | Error |",
                "|---|---|---:|---|",
            ]
        )
        for failure in data["failures"]:
            lines.append(
                f"| {safe(failure['job_id'])} "
                f"| {safe(failure['location'])} "
                f"| {failure['attempts']} "
                f"| {safe(failure['error'])} |"
            )
    else:
        lines.append("No failed ingestion items were found.")

    lines.extend(
        [
            "",
            "## What I learnt",
            "",
            PERSONAL_NOTES_START,
            personal_notes.rstrip(),
            PERSONAL_NOTES_END,
            "",
            "## Measurement notes",
            "",
            "- Counts are read directly from the configured PostgreSQL database.",
            "- The report does not modify database records.",
            "- Text words are estimated by splitting stored page text on whitespace.",
            "- This is not a true tokenizer count.",
            "- CAPACITY.md and the current word count use different methods.",
            (
                "- Processing duration cannot be calculated reliably because "
                "the models do not store dedicated start and completion timestamps."
            ),
            "- Item page counts and stored database page counts are reported separately.",
            "- Failed ingestion items and parse failure records are separate measurements.",
            "- This report describes the database at generation time.",
            "",
        ]
    )

    return "\n".join(lines)


async def generate_report(output: Path) -> None:
    """Collect database statistics and write the Markdown report."""
    existing_report = output.read_text(encoding="utf-8") if output.exists() else ""
    personal_notes = extract_personal_notes(existing_report)

    data = await collect_report_data()
    report = build_report(data, personal_notes)

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(report, encoding="utf-8")

    print("Ingestion report generated successfully.")
    print(f"Jobs: {data['job_count']}")
    print(f"Items: {data['item_count']}")
    print(f"Done: {data['statuses'].get('done', 0)}")
    print(f"Failed: {data['statuses'].get('failed', 0)}")
    print(f"Stored pages: {data['page_count']}")
    print(f"Estimated text words: {data['text_word_count']}")
    print(f"Report: {output}")


def main() -> int:
    """Run the ingestion report generator."""
    parser = argparse.ArgumentParser(description="Generate a read-only FlyRight ingestion report.")
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Output Markdown file.",
    )
    args = parser.parse_args()

    try:
        asyncio.run(generate_report(args.output))
    except Exception as exc:
        parser.exit(1, f"Report generation failed: {exc}\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
