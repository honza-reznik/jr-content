"""Enqueue the one-off media-metadata backfill (#124).

Usage (inside the api container):
    docker exec freeframe-api-1 python -m apps.api.scripts.backfill_media_metadata
Then watch the worker: docker logs -f freeframe-worker-1
"""
import argparse
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

from apps.api.tasks.transcode_tasks import backfill_media_metadata

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Enqueue a media metadata backfill.")
    parser.add_argument(
        "--video-dimensions", action="store_true",
        help="Correct the displayed dimensions of existing videos using the source rotation.",
    )
    options = parser.parse_args()
    res = backfill_media_metadata.delay(refresh_video_dimensions=options.video_dimensions)
    print(f"Backfill enqueued on the 'transcoding' queue (task id {res.id}).")
