"""Start and monitor FlyRight ingestion jobs."""

import argparse
import json
import os
import sys
import time

import httpx


def show_progress(progress: dict) -> None:
    """Display the current ingestion job progress."""
    print(
        "Progress: "
        f"total={progress.get('total', 0)} "
        f"queued={progress.get('queued', 0)} "
        f"running={progress.get('running', 0)} "
        f"done={progress.get('done', 0)} "
        f"skipped={progress.get('skipped', 0)} "
        f"failed={progress.get('failed', 0)}",
        flush=True,
    )


def main() -> int:
    """Start an ingestion job and optionally watch it."""
    parser = argparse.ArgumentParser(description="Run FlyRight document ingestion.")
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
    parser.add_argument(
        "--source",
        default="",
        help="Only ingest records from this source.",
    )
    parser.add_argument(
        "--retry-failed",
        action="store_true",
        help="Include previously failed records.",
    )
    parser.add_argument(
        "--no-watch",
        action="store_true",
        help="Start the job without polling for completion.",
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
        print("Error: Set the FLYRIGHT_ADMIN_TOKEN environment variable.", file=sys.stderr)
        return 1

    base_url = args.url.rstrip("/")
    headers = {"X-Admin-Token": token}
    payload = {
        "limit": args.limit,
        "source": args.source,
        "retry_failed": args.retry_failed,
    }

    try:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                f"{base_url}/v1/ingest",
                json=payload,
                headers=headers,
            )
            response.raise_for_status()
            result = response.json()

            print(json.dumps(result, indent=2))

            job_id = result.get("job_id")
            if not job_id:
                return 0

            if args.no_watch:
                return 0

            print(f"\nWatching ingestion job {job_id}...", flush=True)

            while True:
                response = client.get(
                    f"{base_url}/v1/ingest/{job_id}",
                    headers=headers,
                )
                response.raise_for_status()
                progress = response.json()

                show_progress(progress)

                if progress.get("queued", 0) + progress.get("running", 0) == 0:
                    print("\nIngestion job finished.", flush=True)
                    return 1 if progress.get("failed", 0) else 0

                time.sleep(args.poll_interval)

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
