# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Run bounded Caldrexa observability maintenance."""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.cice import CICE


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", help="Job database path")
    parser.add_argument("--retention-days", type=int, default=30)
    parser.add_argument("--max-rows", type=int, default=1_000_000)
    args = parser.parse_args()
    engine = CICE(db_path=args.database) if args.database else CICE()
    print(json.dumps(engine.prune_records(args.retention_days, args.max_rows), indent=2))


if __name__ == "__main__":
    main()
