"""Start, watch, and inspect FlyRight ingestion jobs."""

import argparse
import json
import os
import sys
import time

import httpx


def show_progress(progress: dict) -> None:
    """Display current ingestion progress."""
    counts = progress.get("counts", progress)
    print(
        "Progress: "
        f"total={counts.get('total', 0)} "
        f"queued={counts.get('queued', 0)} "
        f"running={counts.get('running', 0)} "
        f"done={counts.get('done', 0)} "
        f"skipped={counts.get('skipped', 0)} "
        f"failed={counts.get('failed', 0)}",
        flush=True,
    )


def show_dead_letters(client: httpx.Client, job_id: str) -> int:
    """Display failed items for a completed ingestion job."""
    response = client.get(
        "/v1/ingest/dead-letter",
        params={"job_id": job_id},
    )
    response.raise_for_status()
    items = response.json().get("items", [])

    if not items:
        print("\nNo failed items.")
        return 0

    print(f"\nDead-letter items: {len(items)}")

    for item in items:
        record = item.get("record") or {}
        location = record.get("path") or record.get("url") or "Unknown document"
        print(
            f"\nFAILED: {location}\n"
            f"Attempts: {item.get('attempts', 0)}\n"
            f"Error: {item.get('error', 'Unknown error')}"
        )

    return len(items)


def watch_job(client: httpx.Client, job_id: str, interval: float) -> int:
    """Watch an existing ingestion job until it finishes."""
    print(f"Watching ingestion job {job_id}...", flush=True)

    while True:
        response = client.get(f"/v1/ingest/{job_id}")
        response.raise_for_status()
        progress = response.json()

        show_progress(progress)

        counts = progress.get("counts", progress)
        if counts.get("queued", 0) + counts.get("running", 0) == 0:
            print("\nIngestion job finished.", flush=True)
            failed = show_dead_letters(client, job_id)
            return 1 if failed else 0

        time.sleep(interval)


def main() -> int:
    """Start an ingestion job or watch an existing one."""
    parser = argparse.ArgumentParser(description="Run and monitor FlyRight document ingestion.")
    parser.add_argument(
        "--url",
        default=os.getenv("FLYRIGHT_API_URL", "http://localhost:8000"),
        help="FlyRight API base URL.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Maximum number of documents to ingest (1-2000).",
    )
    parser.add_argument("--source", default="", help="Only ingest this source.")
    parser.add_argument(
        "--retry-failed",
        action="store_true",
        help="Queue previously failed records again.",
    )
    parser.add_argument(
        "--no-watch",
        action="store_true",
        help="Start the job without monitoring it.",
    )
    parser.add_argument(
        "--watch",
        metavar="JOB_ID",
        help="Watch an existing job without starting a new one.",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=2.0,
        help="Seconds between progress checks.",
    )
    args = parser.parse_args()

    if not 1 <= args.limit <= 2000:
        parser.error("--limit must be between 1 and 2000")

    if args.poll_interval <= 0:
        parser.error("--poll-interval must be greater than zero")

    token = os.getenv("FLYRIGHT_ADMIN_TOKEN", "")
    if not token:
        print(
            "Error: Set the FLYRIGHT_ADMIN_TOKEN environment variable.",
            file=sys.stderr,
        )
        return 1

    base_url = args.url.rstrip("/")
    headers = {"X-Admin-Token": token}

    try:
        with httpx.Client(
            base_url=base_url,
            headers=headers,
            timeout=30.0,
        ) as client:
            if args.watch:
                return watch_job(client, args.watch, args.poll_interval)

            payload = {
                "limit": args.limit,
                "source": args.source,
                "retry_failed": args.retry_failed,
            }

            response = client.post("/v1/ingest", json=payload)
            response.raise_for_status()
            result = response.json()

            print(json.dumps(result, indent=2))

            job_id = result.get("job_id")
            if not job_id:
                return 0

            if args.no_watch:
                return 0

            return watch_job(client, job_id, args.poll_interval)

    except httpx.HTTPStatusError as exc:
        print(
            f"API error ({exc.response.status_code}): {exc.response.text}",
            file=sys.stderr,
        )
        return 1
    except httpx.RequestError as exc:
        print(f"Could not connect to the FlyRight API: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
