"""Slack Dailyの常駐処理を起動するLaunchAgentのplistを生成する。インストールはしない。"""

from research_os.infrastructures.cloudflare import cloudflare_client
from research_os.infrastructures.cloudflare.cloudflare_client import token_file
from research_os.infrastructures.config.config_files import load_slack_daily_config
from research_os.infrastructures.launchd import launchd
from research_os.infrastructures.slack import slack_api

LABEL = "com.research-os.slack-daily"


def launchd_write(store, config_path, bridge_path, intake_token_path, output, *, codex="codex"):
    config_path, bridge_path, intake_token_path, output = launchd.absolute(
        config_path, bridge_path, intake_token_path, output
    )
    load_slack_daily_config(config_path)
    cloudflare_client.configuration(bridge_path)
    token_file(intake_token_path)
    slack_api.read_token(store, "bot")
    slack_api.read_token(store, "app")
    executable = launchd.trusted_codex(codex)
    return launchd.write_plist(
        store,
        output,
        label=LABEL,
        module="research_os.controllers.services.slack_daily_service",
        arguments=[
            "--config",
            str(config_path),
            "--bridge-config",
            str(bridge_path),
            "--intake-token-file",
            str(intake_token_path),
            "--codex",
            executable,
        ],
        codex=executable,
        log_name="slack-daily",
        schedule={"KeepAlive": True, "ThrottleInterval": 30},
    )
