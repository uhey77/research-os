import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from injector import inject

from research_os import research
from research_os.domain.models.clock import JST
from research_os.domain.models.daily.commands import (
    CANCEL,
    FORCE_REGISTER,
    MERGE,
    REGISTER,
    is_command,
)
from research_os.domain.models.daily.repository import IDailyQueryRepository
from research_os.domain.models.errors import HTTPStatusError, ResearchError, SlackError
from research_os.domain.models.nightly_job.repository import INightlyJobQueryRepository
from research_os.domain.models.nightly_job.spec import night_window
from research_os.domain.models.nightly_job.status import ACTIVE, STATUS_LABELS
from research_os.domain.models.settings import DailySettings, SlackDailyConfig
from research_os.domain.models.state_store import IStateStore
from research_os.domain.models.task_refs import TASK_FIELDS
from research_os.domain.models.text import shorten
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory
from research_os.domain.models.validation import canonical
from research_os.domain.services.codex_process import ICodexProcess
from research_os.domain.services.file_writer import IFileWriter
from research_os.domain.services.intake_api import IIntakeApi
from research_os.domain.services.nightly_branch import INightlyBranch
from research_os.domain.services.research_repository import IResearchRepository
from research_os.domain.services.slack_message import markdown_blocks, split_text
from research_os.usecase.daily.daily_chat import (
    CHAT_TIMEOUT,
    LOADING_LIMIT,
    REPLY_SCHEMA,
    STATUS_REFRESH,
    STATUS_TRANSIENT,
    THINKING,
    activity,
    daily_prompt,
    read_reply,
)
from research_os.usecase.daily.morning_report import MORNING_GIVE_UP, local_note, morning_text
from research_os.usecase.nightly import intake
from research_os.usecase.nightly.intake import EnqueueCloudJob, ManageCloudJob

# GitHub上でマージした変更を、手元のmainへ取り込む間隔。
SYNC_INTERVAL = 10 * 60


class AdoptLegacyDaily:
    """1研究だった頃の受信箱・朝の報告（チャンネル・projectが空）を先頭の研究に引き継ぐ。"""

    @inject
    def __init__(self, uow: IUnitOfWorkFactory):
        self.uow = uow

    def execute(self, config: SlackDailyConfig):
        first = config.studies[0]
        with self.uow() as uow:
            uow.daily.adopt_legacy(first.channel_id, first.project_id)
            uow.commit()


class DailyFactory:
    """研究ごとの Daily を作る。Slackの接続・研究の設定など、起動時に決まる値だけを受け取る。"""

    @inject
    def __init__(
        self,
        store: IStateStore,
        uow: IUnitOfWorkFactory,
        ledger: IDailyQueryRepository,
        jobs: INightlyJobQueryRepository,
        files: IFileWriter,
        intake_api: IIntakeApi,
        research_repository: IResearchRepository,
        codex_process: ICodexProcess,
        branch: INightlyBranch,
        enqueue: EnqueueCloudJob,
        manage: ManageCloudJob,
    ):
        self.store = store
        self.uow = uow
        self.ledger = ledger
        self.jobs = jobs
        self.files = files
        self.intake_api = intake_api
        self.research_repository = research_repository
        self.codex_process = codex_process
        self.branch = branch
        self.enqueue = enqueue
        self.manage = manage

    def create(
        self,
        config: DailySettings,
        bridge_path,
        slack,
        *,
        codex="codex",
        intake_client=None,
        chat=None,
        clock=None,
    ):
        """slack は投稿・更新・添付（任意で「考え中」表示の set_status）を持つSlackの接続。"""
        return Daily(
            self,
            config,
            bridge_path,
            slack,
            codex=codex,
            intake_client=intake_client,
            chat=chat,
            clock=clock,
        )


class Daily:
    """1研究のSlack上のDaily：朝の報告、本人との壁打ち、Taskの確定と今夜の枠への登録。

    - 朝（既定08:00 JST）に昨夜の結果をBot名義で投稿し、そのスレッドをDailyの場にする。
    - 許可した本人の投稿にだけ、読み取り専用のCodexが研究リポジトリを読んで応答する。
    - Task案は本人が「登録」と返信したときだけ、研究リポジトリのmainへcommit・pushし、
      今夜の枠へ登録する。登録の判断はCodexに任せず、決まった語句でのみ行う。
    - 夜間の実装はmainへ入れず、朝の報告時に `research-os/<job_id>` ブランチへpushしてPRを作る。
      Codexが作った実装レポートHTMLはPRに含め、朝の報告のスレッドにも添付する。
    - 本人が「マージ」と返信したらPRをマージする。未マージのまま「登録」すると、今夜の実装が
      昨夜の変更を含まないため確認を返す（「このまま登録」で昨夜の変更なしに登録する）。
    - 手元の研究リポジトリの `main` は、壁打ちの前・マージ後・登録後と定期的に `origin/main` へ
      早送りする。本人のcommit・未commitの変更がある場合は触らない。
    """

    def __init__(
        self,
        ports: DailyFactory,
        config: DailySettings,
        bridge_path,
        slack,
        *,
        codex="codex",
        intake_client=None,
        chat=None,
        clock=None,
    ):
        self.store = ports.store
        self.uow = ports.uow
        self.ledger = ports.ledger
        self.jobs = ports.jobs
        self.files = ports.files
        self.intake_api = ports.intake_api
        self.research = ports.research_repository
        self.codex_process = ports.codex_process
        self.branch = ports.branch
        self.enqueue = ports.enqueue
        self.manage = ports.manage
        self.config = config
        self.bridge_path = Path(bridge_path)
        self.slack = slack
        self.codex = codex
        self.intake_client = intake_client
        self.chat = chat or self._codex_chat
        self.clock = clock or (lambda: datetime.now(JST))
        self.status_supported = True
        self.synced_at: float | None = None

    # ---- 受信 -------------------------------------------------------------

    def accept(self, event):
        """許可した本人の、許可チャンネルでの通常投稿だけを受け付ける。"""
        if not isinstance(event, dict) or event.get("type") != "message":
            return False
        if event.get("subtype") or event.get("bot_id") or event.get("hidden"):
            return False
        if event.get("channel") != self.config.channel_id:
            return False
        if event.get("user") != self.config.user_id:
            return False
        text, ts = event.get("text"), event.get("ts")
        if not isinstance(text, str) or not text.strip() or len(text) > 8000:
            return False
        if not isinstance(ts, str) or not re.fullmatch(r"\d+\.\d+", ts):
            return False
        thread = event.get("thread_ts") or ts
        if not isinstance(thread, str) or not re.fullmatch(r"\d+\.\d+", thread):
            return False
        with self.uow() as uow:
            added = uow.daily.add_message(ts, thread, event["user"], text, self.config.channel_id)
            uow.commit()
        return added

    def pending(self):
        return self.ledger.pending(self.config.channel_id)

    def _finish(self, ts, status, detail=""):
        with self.uow() as uow:
            uow.daily.finish_message(ts, status, detail[:1000])
            uow.commit()

    def _remember(self, ts, thread, role, text):
        with self.uow() as uow:
            uow.daily.remember(ts, thread, role, text)
            uow.commit()

    def _mention(self, text):
        """本人へのメンションを先頭に付ける。会話履歴（Codexへの入力）には付けずに残す。"""
        return f"<@{self.config.user_id}> {text}"

    def _post(self, text, *, thread=None, mention=False):
        """Markdownの本文を投稿する。代替文（通知用）にもメンションを付ける。"""
        return self.slack.post(
            self.config.channel_id,
            self._mention(text) if mention else text,
            thread_ts=thread,
            blocks=markdown_blocks(text, self.config.user_id if mention else None),
        )

    def _say(self, thread, text, *, mention=True):
        """スレッドに投稿する。分割しても通知が重ならないよう、メンションは最初の1件だけ。"""
        last = None
        for i, chunk in enumerate(split_text(text)):
            last = self._post(chunk, thread=thread, mention=mention and i == 0)
            self._remember(last, thread, "assistant", chunk)
        return last

    def process(self, row):
        """受信した1件を処理する。失敗してもスレッドに理由を返し、次の投稿を止めない。"""
        thread, text = row["thread_ts"], row["text"]
        self._remember(row["ts"], thread, "user", text)
        try:
            if is_command(REGISTER, text) or is_command(FORCE_REGISTER, text):
                self.thinking(
                    thread, ["研究リポジトリにTaskをpushしています…", "今夜の枠に登録しています…"]
                )
                self._say(thread, self.register(thread, force=is_command(FORCE_REGISTER, text)))
            elif is_command(MERGE, text):
                self.thinking(thread, ["昨夜のPRをマージしています…"])
                self._say(thread, self.merge())
            elif is_command(CANCEL, text):
                self._say(thread, self.cancel())
            else:
                self.converse(thread)
            self._finish(row["ts"], "DONE")
        except Exception as exc:
            detail = str(exc) if isinstance(exc, ResearchError) else type(exc).__name__
            self._finish(row["ts"], "FAILED", detail)
            try:
                self._say(thread, f"⚠️ 処理できませんでした：{detail[:500]}")
            except Exception:
                pass

    # ---- 壁打ち -----------------------------------------------------------

    def history(self, thread):
        return self.ledger.history(thread)

    def thinking(self, thread, messages):
        """スレッドにSlackの「考え中」表示を出す。使えなければFalseを返す。

        表示は返信を投稿すると自動で消える（2分で自動的に消えるため、長い処理では更新する）。
        """
        if not self.status_supported or not hasattr(self.slack, "set_status"):
            return False
        try:
            self.slack.set_status(
                self.config.channel_id,
                thread,
                THINKING,
                [shorten(m, LOADING_LIMIT) for m in messages[-10:]],
            )
            return True
        except ResearchError as exc:
            code = getattr(exc, "code", None)
            print(f"「考え中」表示に失敗しました：{code or exc}", file=sys.stderr, flush=True)
            # 権限・会話の種類で使えない場合だけ、以後は投稿での表示に切り替える。
            if isinstance(exc, SlackError) and (
                code is None or code in STATUS_TRANSIENT or code.startswith("http_")
            ):
                return False
            self.status_supported = False
            return False

    def converse(self, thread):
        channel = self.config.channel_id
        placeholder = None
        if not self.thinking(thread, ["研究リポジトリと昨夜の結果を読んでいます…"]):
            placeholder = self.slack.post(channel, "考えています…", thread_ts=thread)
        git_state = self.refresh_local(force=True)
        answer = self.chat(self.prompt(thread, git_state), thread)
        chunks = split_text(answer["reply"])
        if placeholder:
            # 編集ではSlackは通知しない（「考え中」表示が使えない場合だけの経路）。
            self.slack.update(
                channel,
                placeholder,
                self._mention(chunks[0]),
                blocks=markdown_blocks(chunks[0], self.config.user_id),
            )
            self._remember(placeholder, thread, "assistant", chunks[0])
            chunks = chunks[1:]
        for i, chunk in enumerate(chunks):
            ts = self._post(chunk, thread=thread, mention=i == 0 and not placeholder)
            self._remember(ts, thread, "assistant", chunk)
        if answer["task"]:
            # 直前の応答でメンション済みなので、Task案では通知を重ねない。
            self.propose(thread, answer["task"], mention=False)

    def propose(self, thread, task, *, mention=True):
        with self.uow() as uow:
            uow.daily.propose(thread, canonical({k: task[k] for k in TASK_FIELDS}))
            uow.commit()
        start, _ = self.window()
        self._say(
            thread,
            "📝 **Task案**\n\n"
            f"**目的**\n{task['objective']}\n\n"
            f"**経緯**\n{task['rationale']}\n\n"
            f"**完了条件**\n{task['acceptance_criteria']}\n\n"
            f"この内容で今夜（{start:%m/%d %H:%M}開始）に実行するなら「登録」と返信してください。"
            "直したい点があれば、そのまま返信してください。",
            mention=mention,
        )

    def window(self):
        return night_window(self.config.night_start, self.config.night_deadline, self.clock())

    def prompt(self, thread, git_state=None):
        project = self.config.project_id
        repository = self.repository()
        jobs = [j.to_dict() for j in self.jobs.find_all() if j.project_id == project]
        latest = jobs[-1] if jobs else None
        night = "なし"
        if latest:
            night = canonical(
                {
                    "job_id": latest["job_id"],
                    "status": latest["status"],
                    "task": latest["spec"],
                    "brief": latest["result"].get("brief"),
                    "analysis": latest["result"].get("analysis"),
                    "tests": latest["result"].get("tests"),
                    "artifacts": latest["result"].get("directory"),
                    "pull_request": self.pull_context(latest),
                }
            )
        start, deadline = self.window()
        return daily_prompt(
            project=project,
            repository=repository,
            references=research.daily_references(project),
            night=night,
            start=start,
            deadline=deadline,
            git_state=git_state,
            history=self.history(thread),
        )

    def repository(self):
        config = self.intake_api.configuration(self.bridge_path)
        local = config.projects.get(self.config.project_id)
        if not local:
            raise ResearchError("接続設定に対象projectがありません")
        return local.repository

    def refresh_local(self, *, force=False):
        """手元の研究リポジトリのmainをorigin/mainへ早送りする。失敗しても処理は止めない。

        force=Falseなら前回からSYNC_INTERVAL以上経ったときだけ行う（常駐処理の定期実行用）。
        """
        if not force and self.synced_at and time.monotonic() - self.synced_at < SYNC_INTERVAL:
            return None
        self.synced_at = time.monotonic()
        try:
            result = self.research.sync_local_main(self.repository())
        except ResearchError as exc:
            result = {"state": "failed", "detail": str(exc)}
        if result["state"] in {"skipped", "failed"}:
            print(
                f"手元のmainを更新しませんでした：{result['detail']}", file=sys.stderr, flush=True
            )
        return result

    def _codex_chat(self, prompt, thread):
        directory = self.store.root / "slack-daily" / "turns" / (thread + "-" + str(time.time_ns()))
        directory.mkdir(parents=True, mode=0o700)
        self.files.write(directory / "prompt.txt", prompt.encode())
        self.files.write(directory / "output-schema.json", canonical(REPLY_SCHEMA).encode())
        with (
            (directory / "prompt.txt").open("rb") as stdin,
            (directory / "events.jsonl").open("wb") as stdout,
            (directory / "stderr.log").open("wb") as stderr,
        ):
            process = self.codex_process.start_chat(
                self.codex,
                self.repository(),
                directory,
                self.config.chat_codex,
                stdin=stdin,
                stdout=stdout,
                stderr=stderr,
            )
            self.follow(process, directory / "events.jsonl", thread)
        if process.returncode:
            raise ResearchError("Codexの応答に失敗しました。認証・利用枠を確認してください")
        return read_reply(directory / "final.json")

    def follow(self, process, events, thread):
        """Codexの途中経過を読み、「考え中」表示に今やっていることを出す。"""
        started, offset, shown, activities, last = time.monotonic(), 0, None, [], 0.0
        while process.poll() is None:
            if time.monotonic() - started > CHAT_TIMEOUT:
                self.codex_process.stop(process)
                raise ResearchError("Codexの応答が時間内に終わりませんでした")
            with events.open("rb") as stream:
                stream.seek(offset)
                data = stream.read()
            complete = data.rfind(b"\n") + 1
            offset += complete
            for line in data[:complete].splitlines():
                text = activity(line)
                if text and (not activities or activities[-1] != text):
                    activities.append(text)
            current = activities[-3:]
            if current and (current != shown or time.monotonic() - last > STATUS_REFRESH):
                if self.thinking(thread, current):
                    shown, last = current, time.monotonic()
            time.sleep(1)

    # ---- 登録・取消 ---------------------------------------------------------

    def _intake(self):
        if self.intake_client is None:
            raise ResearchError("受付APIのトークンが未設定です")
        return self.intake_client

    def tonight(self):
        """今夜の枠のjob IDと、受付APIに登録済みならその状態を返す。"""
        start, _ = self.window()
        job_id = f"{self.config.project_id}-{start:%Y%m%d}"
        config = self.intake_api.configuration(self.bridge_path)
        try:
            response = self._intake().request("jobs/" + job_id)
        except HTTPStatusError as exc:
            if exc.code == 404:
                return job_id, None
            raise
        return job_id, intake.checked_job(response, config, job_id)

    def latest_pull(self, job_id=None):
        """記録したPRのうち、指定ジョブ（省略時は最新）のものを返す。"""
        return self.ledger.find_pull_request(job_id)

    def pull_context(self, job):
        pull = self.latest_pull(job["job_id"])
        if pull is None:
            return None
        html = self.branch.saved_report(job["result"].get("directory"))
        return {
            "url": pull["url"],
            "branch": pull["branch"],
            "state": self.research.pull_request_state(self.repository(), pull["url"]) or "不明",
            "html_report": str(html) if html else None,
        }

    def merge(self):
        """昨夜のPRをマージする。今夜のTaskをその変更の上で実装できるようにする。"""
        pull = self.latest_pull()
        if pull is None:
            return "マージできるPRがありません。"
        repository = self.repository()
        state = self.research.pull_request_state(repository, pull["url"])
        if state == "MERGED":
            return f"PRはマージ済みです：{pull['url']}"
        if state == "CLOSED":
            return f"PRは閉じられています：{pull['url']}"
        self.research.merge_pull_request(repository, pull["url"])
        return (
            f"✅ 昨夜のPRをmainへマージしました：{pull['url']}\n"
            "今夜のTaskを「登録」すると、この変更を含むmainの上で実装します。\n"
            + local_note(self.refresh_local(force=True))
        )

    def register(self, thread, *, force=False):
        proposal = self.ledger.latest_proposal(thread)
        if proposal is None:
            return "登録できるTask案がまだありません。先にこのスレッドで内容を相談してください。"
        if proposal["status"] == "REGISTERED":
            return (
                f"このTask案は登録済みです（{proposal['task_id']} rev {proposal['task_revision']}、"
                f"{proposal['job_id']}）。"
            )
        project = self.config.project_id
        repository = self.repository()
        if proposal["status"] == "PROPOSED" and not force:
            pull = self.latest_pull()
            if pull and self.research.pull_request_state(repository, pull["url"]) == "OPEN":
                return (
                    f"昨夜のPRがまだマージされていません：{pull['url']}\n"
                    "今夜のTaskはmainの上で実装するため、このままでは昨夜の変更を含みません。\n\n"
                    "- 昨夜の変更を引き継ぐ：「マージ」→「登録」\n"
                    "- 昨夜の変更を使わずに進める：「このまま登録」"
                )
        if proposal["status"] == "PROPOSED":
            job_id, existing = self.tonight()
            if existing is None:
                task_id, revision = None, 1
            elif existing["remote_status"] == "PENDING" and not existing["cancel_requested"]:
                # 同じ夜の別Taskへの差し替えは受付APIが拒否するため、登録済みTaskの訂正にする。
                task_id = existing["spec"]["task_id"]
                revision = existing["spec"]["task_revision"] + 1
            else:
                state = STATUS_LABELS.get(existing["remote_status"], existing["remote_status"])
                return f"今夜の枠（{job_id}）は「{state}」のため、新しいTaskを登録できません。"
            body = json.loads(proposal["body_json"])
            task_id, commit = self.research.push_task(repository, project, task_id, revision, body)
            with self.uow() as uow:
                uow.daily.mark_pushed(proposal["proposal_id"], task_id, revision, commit)
                uow.commit()
            proposal.update(task_id=task_id, task_revision=revision, commit_sha=commit)
        result = self.enqueue.execute(
            self.bridge_path,
            project,
            proposal["task_id"],
            commit=proposal["commit_sha"],
            start=self.config.night_start,
            deadline=self.config.night_deadline,
            fetch=False,
            current=self.clock(),
            client=self._intake(),
        )
        with self.uow() as uow:
            uow.daily.mark_registered(proposal["proposal_id"], result["job_id"])
            uow.commit()
        start = datetime.fromisoformat(result["not_before"]).astimezone(JST)
        end = datetime.fromisoformat(result["deadline"]).astimezone(JST)
        verb = "訂正" if result["action"] == "revise" else "登録"
        return (
            f"✅ 今夜の枠に{verb}しました\n\n"
            f"- Task：{proposal['task_id']} rev {proposal['task_revision']}\n"
            f"- 予定：{start:%m/%d %H:%M}〜{end:%H:%M}\n"
            f"- 研究リポジトリ main：{proposal['commit_sha'][:10]}\n\n"
            + local_note(self.refresh_local(force=True))
            + "\n\nやめる場合は「取消」と返信してください（取消後、同じ夜に別のTaskは登録できません）。"
        )

    def cancel(self):
        job_id, existing = self.tonight()
        if existing is None:
            return f"今夜の枠（{job_id}）には何も登録されていません。"
        result = self.manage.execute(
            "cancel", self.bridge_path, job_id=job_id, client=self._intake()
        )
        messages = {
            "CANCELLED": "取り消しました。",
            "STOP_REQUESTED": "実行中のため停止を依頼しました。停止の完了は朝の報告で確認してください。",
            "ALREADY_TERMINAL": "すでに終了しているため取り消していません。",
        }
        return f"今夜の枠（{job_id}）：{messages[result['cancel_effect']]}"

    # ---- 朝の報告 -----------------------------------------------------------

    def morning(self, *, publish_notion=None):
        """朝の時刻を過ぎたら、その日の報告を1回だけ投稿する。"""
        current = self.clock().astimezone(JST)
        day = current.date().isoformat()
        if current.time() < self.config.morning_time:
            return None
        if self.ledger.morning_posted(self.config.project_id, day):
            return None
        jobs = [
            j
            for j in (job.to_dict() for job in self.jobs.find_all())
            if j["project_id"] == self.config.project_id and j["scheduled_date"] == day
        ]
        job = jobs[-1] if jobs else None
        if job and (job["status"] in ACTIVE or job["status"] == "PENDING"):
            # 期限（06:00）後も終わっていなければ、昼まで待ってから状態だけ報告する。
            if current.time() < MORNING_GIVE_UP:
                return None
        notion_url = None
        if job and publish_notion and job["status"] not in ACTIVE | {"PENDING"}:
            try:
                notion_url = publish_notion(job["job_id"])
            except Exception:
                notion_url = None
        pull, pr_error = None, None
        if job and job["status"] == "COMPLETED":
            try:
                pull = self.pull_request(job)
            except ResearchError as exc:
                pr_error = str(exc)
        text = morning_text(day, job, notion_url, pull=pull, pr_error=pr_error)
        ts = self._post(text, mention=True)
        self._remember(ts, ts, "assistant", text)
        with self.uow() as uow:
            uow.daily.record_morning(
                self.config.project_id, day, ts, job["job_id"] if job else None
            )
            uow.commit()
        if job and pull and pull.get("html"):
            self.attach_report(ts, pull["html"], job["job_id"])
        return ts

    def pull_request(self, job):
        """夜間の変更のPRを1回だけ作り、以後は記録したものを返す。変更がなければNone。"""
        recorded = self.ledger.find_pull_request(job["job_id"])
        if recorded:
            pull = {key: recorded[key] for key in ("branch", "commit", "url")}
        else:
            pull = self.research.open_pull_request(self.repository(), job)
            if pull is None:
                return None
            with self.uow() as uow:
                uow.daily.record_pull_request(
                    job["job_id"], pull["branch"], pull["commit"], pull["url"]
                )
                uow.commit()
        html = self.branch.saved_report(job["result"].get("directory"))
        return {**pull, "html": str(html) if html else None}

    def attach_report(self, thread, path, job_id):
        """実装レポートのHTMLを朝の報告のスレッドに添付する。失敗しても報告は止めない。"""
        try:
            self.slack.upload(
                self.config.channel_id,
                path,
                thread_ts=thread,
                title=f"実装レポート（{job_id}）",
            )
        except SlackError as exc:
            if exc.code == "missing_scope":
                note = (
                    "HTMLレポートを添付できませんでした。Slack Appにfiles:writeの権限が必要です。"
                )
            else:
                note = f"HTMLレポートを添付できませんでした（{exc.code or '通信失敗'}）。"
            self._say(thread, note + "PRのファイルから確認してください。", mention=False)
