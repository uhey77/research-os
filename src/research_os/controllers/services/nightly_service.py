"""夜間の定期取得の常駐処理（launchd から起動する）。"""

import argparse
import signal
from pathlib import Path

from research_os.controllers.container import build_container
from research_os.domain.models.clock import now
from research_os.domain.models.validation import canonical
from research_os.infrastructures.cloudflare import cloudflare_client
from research_os.infrastructures.cloudflare.cloudflare_client import token_file
from research_os.infrastructures.files import atomic_write
from research_os.infrastructures.sqlite.store import Store
from research_os.usecase.nightly.cloud_poll import PollCloudJobs


def main(argv=None):
    parser = argparse.ArgumentParser(description="launchd用の1回分の取得処理")
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--subscription-only-confirmed", action="store_true")
    parser.add_argument("--run-experiments", action="store_true")
    parser.add_argument("--publish-daily", action="store_true")
    args = parser.parse_args(argv)

    def terminate(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    try:
        config = cloudflare_client.configuration(args.config)
        client = cloudflare_client.Client(config.base_url, token_file(args.token_file))
        result = (
            build_container(Store(args.state_dir))
            .get(PollCloudJobs)
            .execute(
                args.config,
                executable=args.codex,
                subscription_only_confirmed=args.subscription_only_confirmed,
                run_experiments=args.run_experiments,
                publish=args.publish_daily,
                client=client,
            )
        )
        # Idle polling does not grow logs; persist only the latest non-secret status.
        result["observed_at"] = now()
        atomic_write(args.state_dir / "service-status.json", canonical(result).encode())
        return (
            2
            if (
                result["status"] in {"UNKNOWN", "FINISH_PENDING", "BLOCKED"}
                or result.get("local_outcome") in {"FAILED", "HELD", "CANCELLED", "UNKNOWN"}
            )
            else 0
        )
    except KeyboardInterrupt:
        return 130
    except Exception:
        # Avoid logging authentication, local paths or untrusted provider diagnostics repeatedly.
        atomic_write(
            args.state_dir / "service-status.json",
            canonical(
                {
                    "status": "ERROR",
                    "observed_at": now(),
                    "detail": "check configuration or connectivity; no automatic execution retry",
                }
            ).encode(),
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
