"""夜間の定期取得を起動するLaunchAgentのplistを生成する。インストールはしない。"""

from research_os.domain.models.errors import ResearchError
from research_os.infrastructures.cloudflare import cloudflare_client
from research_os.infrastructures.cloudflare.cloudflare_client import token_file
from research_os.infrastructures.launchd import launchd

LABEL = "com.research-os.nightly"


def launchd_write(
    store,
    config_path,
    token_path,
    output,
    *,
    executable="codex",
    subscription_only_confirmed=False,
    run_experiments=False,
    publish=False,
):
    if not subscription_only_confirmed:
        raise ResearchError("--subscription-only-confirmedが必要です")
    config_path, token_path, output = launchd.absolute(config_path, token_path, output)
    cloudflare_client.configuration(config_path)
    token_file(token_path)
    codex = launchd.trusted_codex(executable)
    arguments = [
        "--config",
        str(config_path),
        "--token-file",
        str(token_path),
        "--codex",
        codex,
        "--subscription-only-confirmed",
    ]
    if run_experiments:
        arguments.append("--run-experiments")
    if publish:
        arguments.append("--publish-daily")
    return launchd.write_plist(
        store,
        output,
        label=LABEL,
        module="research_os.controllers.services.nightly_service",
        arguments=arguments,
        codex=codex,
        log_name="launchd",
        schedule={"StartInterval": 60},
    )
