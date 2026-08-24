from __future__ import annotations

import argparse
from pathlib import Path

from event_recorder import EventRecorder


def main() -> None:
    parser = argparse.ArgumentParser(description="Add a human test marker to the XianYu probe timeline.")
    parser.add_argument("name", help="Marker name, for example STEP_3_ORDER_PAID.")
    parser.add_argument("--output-dir", default=".runtime/xianyu-probe")
    args = parser.parse_args()
    record = EventRecorder(Path(args.output_dir), print_events=False).record_marker(args.name)
    print(f"marker written: {record['name']} @ {record['timestamp']}")


if __name__ == "__main__":
    main()
