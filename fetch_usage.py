#!/usr/bin/env python3
"""Export only official Codex account token counts and daily dates."""

import json
import os
import selectors
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from check_output import validate_usage


TIMEOUT = 45
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
ERROR = "Official account usage could not be safely fetched."
APP_BUNDLES = tuple(
    root / name
    for root in (Path("/Applications"), Path.home() / "Applications")
    for name in ("ChatGPT.app", "Codex.app")
)


class UsageError(Exception):
    """Fixed diagnostics only; never include server output or credentials."""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise UsageError(ERROR)
        result[key] = value
    return result


def _reject_constant(_value):
    raise UsageError(ERROR)


def project_usage(result):
    """Discard every server field except the approved dates and counts."""
    try:
        if (type(result) is not dict or type(result.get("summary")) is not dict
                or type(result.get("dailyUsageBuckets")) is not list):
            raise UsageError(ERROR)
        summary = result["summary"]
        data = {
            "lifetimeTokens": summary["lifetimeTokens"],
            "peakDailyTokens": summary["peakDailyTokens"],
            "dailyUsageBuckets": [
                {"startDate": row["startDate"], "tokens": row["tokens"]}
                for row in result["dailyUsageBuckets"]
            ],
        }
        validate_usage(data)
        data["dailyUsageBuckets"].sort(key=lambda row: row["startDate"])
        return data
    except Exception:
        raise UsageError(ERROR) from None


def find_codex():
    """Normal terminals may not inherit the desktop app's private CLI PATH."""
    binary = shutil.which("codex")
    if binary:
        return binary
    for bundle in APP_BUNDLES:
        for candidate in sorted((bundle / "Contents/Resources").rglob("codex")):
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    return None


def fetch_usage():
    """Read one account snapshot; no thread or inference request is created."""
    process = None
    selector = None
    try:
        binary = find_codex()
        if binary is None:
            raise UsageError(ERROR)
        environment = os.environ.copy()
        environment["RUST_LOG"] = "off"
        process = subprocess.Popen(
            [binary, "app-server", "--listen", "stdio://"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=environment,
        )
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ)
        buffer = bytearray()
        received = 0
        deadline = time.monotonic() + TIMEOUT

        def send(message):
            process.stdin.write(json.dumps(message).encode("utf-8") + b"\n")
            process.stdin.flush()

        def receive(request_id):
            nonlocal received
            while time.monotonic() < deadline:
                while b"\n" in buffer:
                    line, _, rest = buffer.partition(b"\n")
                    buffer[:] = rest
                    if not line:
                        continue
                    message = json.loads(
                        line, object_pairs_hook=_unique_object,
                        parse_constant=_reject_constant,
                    )
                    if (type(message) is dict
                            and type(message.get("id")) is int
                            and message["id"] == request_id):
                        if "error" in message or "result" not in message:
                            raise UsageError(ERROR)
                        return message["result"]
                if not selector.select(min(1, max(0, deadline - time.monotonic()))):
                    continue
                chunk = os.read(process.stdout.fileno(), 65536)
                received += len(chunk)
                if not chunk or received > MAX_RESPONSE_BYTES:
                    raise UsageError(ERROR)
                buffer.extend(chunk)
            raise UsageError(ERROR)

        send({
            "id": 1, "method": "initialize",
            "params": {
                "clientInfo": {"name": "token_stats", "version": "0.1.0"},
                "capabilities": {"experimentalApi": True},
            },
        })
        receive(1)
        send({"method": "initialized", "params": {}})
        send({"id": 2, "method": "account/usage/read"})
        return project_usage(receive(2))
    except Exception:
        raise UsageError(ERROR) from None
    finally:
        if selector is not None:
            selector.close()
        if process is not None:
            try:
                process.stdin.close()
            except Exception:
                pass
            try:
                process.wait(timeout=2)
            except Exception:
                try:
                    process.terminate()
                    process.wait(timeout=2)
                except Exception:
                    try:
                        process.kill()
                        process.wait(timeout=2)
                    except Exception:
                        pass
            finally:
                try:
                    process.stdout.close()
                except Exception:
                    pass


def write_usage(data, path):
    """Validate before atomically replacing the public aggregate file."""
    temporary = None
    try:
        validate_usage(data)
        encoded = json.dumps(data, indent=2, allow_nan=False) + "\n"
        path = Path(path)
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent,
                prefix=".usage-", suffix=".tmp", delete=False) as destination:
            temporary = Path(destination.name)
            destination.write(encoded)
        os.replace(temporary, path)
    except Exception:
        raise UsageError(ERROR) from None
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        print("ERROR: No command arguments are expected.", file=sys.stderr)
        return 1
    try:
        data = fetch_usage()
        write_usage(data, Path(__file__).resolve().parent / "codex_usage.json")
    except Exception:
        print("ERROR: Official usage fetch failed; existing data was not replaced.",
              file=sys.stderr)
        return 1
    print(json.dumps({key: data[key] for key in ("lifetimeTokens", "peakDailyTokens")}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("Usage fetch interrupted; no private details displayed.", file=sys.stderr)
        sys.exit(130)
    except Exception:
        print("ERROR: Official usage fetch failed; private details suppressed.", file=sys.stderr)
        sys.exit(1)
