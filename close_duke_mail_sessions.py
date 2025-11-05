#!/usr/bin/env python3
"""Safe helper to list and optionally kill Chrome/chromedriver processes.

This script is intentionally conservative: by default it only lists matching
processes and does not kill anything. Use the --confirm flag to actually kill
the processes shown.

Typical usage:
  python close_duke_mail_sessions.py           # list matches (dry-run)
  python close_duke_mail_sessions.py --match chromedriver --confirm

Note: This is macOS-friendly (uses pgrep -fl). It will also work on many
Unix-like systems. Use with care: killing Chrome may close unrelated browser
windows.
"""
import argparse
import subprocess
import os
import signal
import sys


def find_processes(pattern: str):
    """Return a list of (pid, cmdline) tuples that match the given pattern.

    Uses `pgrep -fl` which searches the full command line. If nothing is found,
    returns an empty list.
    """
    try:
        out = subprocess.check_output(["pgrep", "-fl", pattern], text=True)
    except subprocess.CalledProcessError:
        return []
    procs = []
    for line in out.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        try:
            pid = int(parts[0])
        except Exception:
            continue
        cmd = parts[1] if len(parts) > 1 else ""
        procs.append((pid, cmd))
    return procs


def kill_pids(pids, sig=signal.SIGTERM):
    results = {}
    for pid in pids:
        try:
            os.kill(pid, sig)
            results[pid] = "killed"
        except ProcessLookupError:
            results[pid] = "not found"
        except PermissionError:
            results[pid] = "permission denied"
        except Exception as ex:
            results[pid] = f"error: {ex}"
    return results


def main():
    parser = argparse.ArgumentParser(description="List or kill Chrome/chromedriver processes (safe by default)")
    parser.add_argument("--match", "-m", default=r"chromedriver|Google Chrome|Google-chrome|chrome",
                        help="Regex pattern to match against the full command line (pgrep -fl)."
                        )
    parser.add_argument("--confirm", action="store_true",
                        help="If set, actually kill the matched processes. Otherwise just list them.")
    parser.add_argument("--signal", choices=["TERM", "KILL"], default="TERM",
                        help="Signal to use when killing processes (default TERM).")
    args = parser.parse_args()

    procs = find_processes(args.match)
    if not procs:
        print(f"No processes found matching pattern: {args.match}")
        return 0

    print("Matching processes:")
    for pid, cmd in procs:
        print(f"  {pid}: {cmd}")

    if not args.confirm:
        print("\nDry-run: no processes will be killed. Re-run with --confirm to terminate the listed pids.")
        return 0

    sig = signal.SIGTERM if args.signal == "TERM" else signal.SIGKILL
    pids = [pid for pid, _cmd in procs]
    print(f"Killing {len(pids)} processes with signal {args.signal}...")
    results = kill_pids(pids, sig=sig)
    for pid, status in results.items():
        print(f"  {pid}: {status}")

    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
