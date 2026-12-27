# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Create or verify a consistent Caldrexa execution-database backup."""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.queue.job_store import DEFAULT_DB_PATH, JobStore


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", default=DEFAULT_DB_PATH)
    parser.add_argument("--output", help="Backup destination")
    parser.add_argument("--verify", help="Verify an existing backup")
    parser.add_argument("--restore", nargs=2, metavar=("BACKUP", "TARGET"), help="Restore backup into a new database")
    args = parser.parse_args()
    if args.restore:
        result = JobStore.restore_backup(*args.restore)
    elif args.verify:
        result = JobStore.verify_backup(args.verify)
    else:
        output = args.output or f"{args.database}.backup"
        result = JobStore(args.database).backup_to(output)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
