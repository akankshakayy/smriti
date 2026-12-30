"""Central configuration for all Smriti Python services.

Values come from environment variables, falling back to a `.env` file in the
working directory. Every variable here must also appear in `.env.example`.
"""

import os
import uuid
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# LLM_CLAUDE_MODEL_<STAGE> (plan 10.34): setting suffix -> LLM purpose prefix it routes.
CLAUDE_MODEL_STAGES = {
    "summarize": "summarize.",
    "summary_evaluate": "summary.evaluate",
    "actions_extract": "actions.extract",
    "actions_verify": "actions.verify",
    "follow_up": "actions.follow_up",
    "follow_up_verify": "actions.follow_up_verify",
    "qa": "qa.",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["dev", "test", "prod"] = "dev"
    # Where this install runs (CLAUDE.md rule 1). Only "development" may use a cloud
    # provider, and only for CLOUD_ALLOWED_RECORDINGS. Missing = production (fail closed).
    environment: Literal["development", "pilot", "production"] = "production"
    # Conversation ids the project lead approved for cloud providers (development
    # only), comma-separated. Everything else stays on premises.
    cloud_allowed_recordings: Annotated[frozenset[uuid.UUID], NoDecode] = frozenset()
    # Also allowed (development only, the operator organization's meetings only): every
    # meeting created at or after this time (ISO 8601 with offset), as approved by the
    # project lead. Unset = only the listed ids.
    cloud_allowed_from: datetime | None = None
    # The operator organization's default for "cloud LLM for all meetings" (10.35,
    # development only, the product owner's temporary decision until the on-prem LLM
    # worker exists): Claude may run the LLM steps of every meeting of the organization
    # without listing each one. Speech-to-text is not affected (on premises).
    # Operator admins change it per organization on the Organization page.
    cloud_llm_all_meetings: bool = False
    log_level: str = "INFO"

    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "smriti"
    postgres_user: str = "smriti"
    postgres_password: SecretStr
    # Throwaway databases (tests, bake-off) under their own role with no rights on
    # the development database (plan 3.11, `make db-scratch-setup`; local only).
    scratch_postgres_user: str = "smriti_scratch"
    scratch_postgres_password: SecretStr | None = None

    # Signs access tokens. Generate one with:
    #   python -c "import secrets; print(secrets.token_urlsafe(48))"
    jwt_secret: SecretStr = Field(min_length=32)
    # One-time set-password links for invited colleagues (or a forgotten password):
    # valid this many hours, used once.
    password_setup_link_hours: int = Field(default=72, ge=1, le=720)
    access_token_ttl_minutes: int = Field(default=15, gt=0)
    # A sign-in lasts at most this long (plan 3.10): refreshing stops at the end and the
    # person signs in again. Access tokens never outlive it.
    session_max_hours: float = Field(default=8, gt=0, le=24 * 30)
    # Google sign-in (plan 3.10, OpenID Connect, authorization code + PKCE). Configured
    # when the client id, secret and PUBLIC_BASE_URL are set. Only accounts of the
    # Workspace domain GOOGLE_ALLOWED_DOMAIN (the ID token's `hd`) with a verified
    # e-mail get in. The id and secret come only from eko-deploy secrets / .env.
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    google_allowed_domain: str = "eko.co.in"
    google_discovery_url: str = "https://accounts.google.com/.well-known/openid-configuration"
    google_http_timeout_seconds: float = Field(default=10.0, gt=0)
    # The address people open Smriti at, without a trailing slash (e.g.
    # https://indev.eko.in/smriti). The Google redirect URI is
    # <PUBLIC_BASE_URL>/api/auth/google/callback.
    public_base_url: str | None = None
    # Comma-separated e-mails that become admins the first time they sign in with
    # Google (a server secret, never in code). Everyone else starts as a member.
    initial_admin_emails: Annotated[frozenset[str], NoDecode] = frozenset()
    # Password sign-in. Empty = on only while Google sign-in is not configured; set
    # true/false to force it. When off, only BREAK_GLASS_ADMIN_EMAIL's account (an
    # active admin) may still use a password; every such sign-in is audited and
    # listed on the Status page.
    password_login_enabled: bool | None = None
    break_glass_admin_email: str | None = None
    # Daily meeting e-mail (plan 18.6): the owner approves each meeting and picks
    # recipients; approved meetings go out once a day at MEETING_EMAIL_TIME (local
    # time, HH:MM) through SMTP. Off until MEETING_EMAIL_ENABLED=true; with it on but
    # no SMTP server set, e-mails wait (the app says so).
    meeting_email_enabled: bool = False
    meeting_email_time: str = Field(default="21:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    # Recipient addresses must be in one of these domains (comma-separated). Empty =
    # the organization's sign-in domain; none at all = no recipient can be added.
    meeting_email_domains: Annotated[frozenset[str], NoDecode] = frozenset()
    # The mail server (e.g. smtp.gmail.com, 587, STARTTLS, a Google app password).
    # SMTP_PASSWORD is a secret: .env or eko-deploy secret, never in code.
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    # The From address; empty = SMTP_USERNAME.
    smtp_from: str | None = None
    smtp_starttls: bool = True
    smtp_timeout_seconds: float = Field(default=30.0, gt=0)
    # Whom to ask about an e-mail (its footer); empty = the meeting's owner.
    meeting_email_contact: str | None = None
    # One-time: send one test e-mail (no meeting content) to this address at start-up
    # (ops/mail_test.py; once per address and sending account, audited).
    ops_test_email: str | None = None
    # One-off, asked for by the meeting's owner (ops/one_meeting.py): send one approved
    # meeting now; save a meeting's true speaker count (`<id>=<n>`).
    ops_send_meeting_email: str | None = None
    ops_expected_speakers: str | None = None
    # Maker-checker for making someone an admin: a different admin approves the
    # request. Off until a second approver is named.
    admin_grant_requires_approval: bool = False
    # Break-glass: how long an admin's read access to one conversation lasts.
    break_glass_minutes: int = Field(default=120, ge=1, le=24 * 60)
    # Maker-checker for break-glass: a second admin must approve before access starts.
    # Off until a second approver is named (plan 0.6).
    break_glass_requires_approval: bool = False
    # Maker-checker for deleting a meeting: the owner's request waits until a
    # different person (an admin) approves it. Off until a second approver exists.
    meeting_deletion_requires_approval: bool = False
    # Agent limits (plan 6.5): per run, steps (LLM + tool calls), wall-clock seconds and
    # tokens (prompt + completion, all LLM calls); per user, runs per rolling hour. A run
    # that hits one stops with status "stopped" and the limit as its reason.
    agent_max_steps: int = Field(default=8, ge=1)
    agent_max_seconds: float = Field(default=120.0, gt=0)
    agent_max_tokens: int = Field(default=30000, ge=1)
    agent_runs_per_user_per_hour: int = Field(default=30, ge=1)
    # Run again (10.62): requests per person per rolling hour (429 above).
    run_again_per_user_per_hour: int = Field(default=6, ge=1)
    # Smriti Assistant messages per person per hour (plan 11.7).
    assistant_messages_per_user_per_hour: int = Field(default=60, ge=1)
    # Changes the assistant may propose per person per hour (each still confirmed; 11.8).
    assistant_actions_per_user_per_hour: int = Field(default=20, ge=1)
    refresh_token_ttl_days: int = Field(default=7, gt=0)

    # Relative paths resolve against the working directory (the repo root via make).
    storage_dir: Path = Path("data/storage")
    # Deployment (`smriti_backend.serve`): the built web app to serve at / (empty: API
    # only, as in development where Vite serves the web app).
    web_dist_dir: Path | None = None
    # Who people contact for help with Smriti, shown on the sign-in page and under
    # Settings > Help > About (14.18). Unset: no contact is shown.
    support_email: str | None = None
    # Strict-Transport-Security max-age on every response (plan 17.7); 0 = no header.
    # Browsers ignore it over plain HTTP (development).
    security_hsts_seconds: int = Field(default=31_536_000, ge=0)
    # First start of a deployment: create this admin if no user has the name. The
    # password comes only from a write-only secret typed at a hidden prompt; an
    # existing user is never changed. Remove both once the admin exists.
    admin_bootstrap_username: str | None = None
    admin_bootstrap_password: SecretStr | None = None
    # Give that existing admin this e-mail (once, audited) so their first Google
    # sign-in links to it. Never overwrites an e-mail; changes nothing when another
    # account already has this one (the start-up log reports it instead).
    admin_bootstrap_email: str | None = None
    # Backups (deployment): nightly Postgres dump + storage copy into BACKUP_DIR at
    # BACKUP_HOUR (LOCAL_TIMEZONE), kept BACKUP_KEEP_DAYS, each dump restore-tested
    # into a scratch database. Empty BACKUP_DIR: no backups (development).
    backup_dir: Path | None = None
    backup_hour: int = Field(default=2, ge=0, le=23)
    backup_keep_days: int = Field(default=14, ge=1)
    # The deployment's own /health check: seconds between checks (failures are logged).
    health_check_interval_seconds: float = Field(default=300.0, gt=0)
    # Largest accepted audio track upload. A 3-hour 48 kHz stereo WAV is about 2 GiB.
    max_upload_bytes: int = Field(default=4 * 1024**3, gt=0)

    # Speech recognition (faster-whisper). Model: a faster-whisper size name such as
    # "large-v3" or "large-v3-turbo", or a path to a converted model.
    asr_model: str = "large-v3-turbo"
    asr_device: Literal["cpu", "cuda", "auto"] = "cpu"
    # int8 on CPU; float16 (or int8_float16) on GPU.
    asr_compute_type: str = "int8"
    # Force one language ("hi", "en"); empty means detect it per segment (Hinglish).
    asr_language: str | None = None
    # Which speech recognizer the transcribe stage uses. faster_whisper: local (above).
    # sarvam: Sarvam's Saaras through its batch API, a CLOUD service, development only
    # and only for CLOUD_ALLOWED_RECORDINGS (CLAUDE.md rule 1).
    # indic_worker: Indic-Transcribe core on the R730 host (on premises), reached as a
    # remote worker (`remote_asr`); faster_whisper takes over while it is down.
    asr_provider: Literal["faster_whisper", "sarvam", "indic_worker"] = "faster_whisper"
    # An ordered chain (plan 4.11), e.g. "sarvam,faster_whisper": the first provider
    # that can transcribe the meeting does. A later one takes over when an earlier
    # one is unavailable (credits exhausted, rate limits that persist after retries,
    # an outage longer than SARVAM_FALLBACK_AFTER_SECONDS) or not allowed for the
    # meeting (rule 1). A rejected key never falls back: the job fails and admins
    # are told. Empty: just ASR_PROVIDER.
    asr_providers: Annotated[
        tuple[Literal["faster_whisper", "sarvam", "indic_worker"], ...], NoDecode
    ] = ()
    # Providers people may also choose (restart a stage, re-transcribe) that are not
    # in the default chain, e.g. "sarvam".
    asr_extra_providers: Annotated[
        tuple[Literal["faster_whisper", "sarvam", "indic_worker"], ...], NoDecode
    ] = ()

    # The Indic worker (remote_asr). The token is a SECRET (eko-deploy / .env only):
    # the app stores only its SHA-256 as the operator organization's service token.
    indic_worker_token: SecretStr | None = None
    # The worker counts as alive while it called in within this many seconds.
    # The Roman view (10.29): ask the Indic worker for IndicXlit candidates (its host
    # needs the separate IndicXlit environment, `scripts/indic_worker_host.py xlit`).
    transliteration_worker: bool = False
    # On the host: the Python of the IndicXlit environment (empty: no transliteration).
    xlit_python: str = ""
    indic_worker_alive_seconds: float = Field(default=120.0, gt=0)
    # Voice commands (plans 18.8-18.13): short command audio goes only to the on-prem
    # recognizer on the Indic worker's host (`python -m smriti_worker voice-commands`),
    # in memory, never stored. Off: the API refuses commands and the app hides the mic.
    voice_commands: bool = True
    voice_command_max_seconds: float = Field(default=10.0, gt=0, le=30)
    # How long a person's request waits for the recognizer's text.
    voice_command_timeout_seconds: float = Field(default=8.0, gt=0, le=30)
    # The recognizer holds a claim this long when nothing is waiting.
    voice_command_claim_wait_seconds: float = Field(default=20.0, gt=0, le=60)
    # The recognizer counts as available if it asked for work this recently.
    voice_recognizer_alive_seconds: float = Field(default=60.0, gt=0)
    voice_commands_per_user_per_hour: int = Field(default=200, gt=0)
    # On the recognizer's host: which model ("indic_core", or "faster_whisper:<size>",
    # chosen by measurement, 18.8) and how many CPU threads.
    voice_command_model: str = "indic_core"
    voice_command_threads: int = Field(default=8, gt=0)
    # A remote job nobody claimed for this long while no worker is alive goes to the
    # fallback providers (worker_down).
    indic_worker_fallback_after_seconds: float = Field(default=600.0, gt=0)
    indic_worker_max_attempts: int = Field(default=2, ge=1)
    # What happens to a meeting while the Indic worker is down or failed it (10.61):
    # "wait" (default): it waits for the worker and its page offers another model now;
    # "auto": the old behaviour, handed to the fallback providers on its own.
    asr_fallback_mode: Literal["wait", "auto"] = "wait"
    # On the worker host: the app's address and how often to ask for work; cuts per
    # speaker turn (same speaker merged across gaps up to MERGE_GAP, padded, at most
    # MAX_CUT seconds including the padding).
    indic_worker_app_url: str = "http://127.0.0.1:8000"
    # Cuts the Indic worker transcribes at once (10.23), for uploads and live meetings.
    worker_parallel: int = Field(default=2, ge=1, le=8)
    # Live transcription (10.23): while a meeting is recorded in the browser, the Indic
    # worker transcribes each track every LIVE_WINDOW_SECONDS of new audio, up to the
    # last pause at least LIVE_MARGIN_SECONDS before the newest audio; at the end the
    # live pieces are clustered into speakers (cosine similarity >= the threshold).
    live_transcription: bool = False
    live_window_seconds: float = Field(default=60.0, ge=10)
    live_margin_seconds: float = Field(default=3.0, ge=0)
    live_poll_seconds: float = Field(default=5.0, gt=0)
    live_cluster_threshold: float = Field(default=0.5, ge=-1, le=1)
    # 10.70: the embedding model that tells people apart in live meetings (on the worker
    # host: WeSpeaker CAM++-LM; the threshold is on its scale). The voiceprint model
    # (DIARIZATION_EMBEDDING_MODEL) scores different people 0.5-0.7 alike and merges them.
    live_cluster_model: Path | None = None
    indic_worker_poll_seconds: float = Field(default=10.0, gt=0)
    indic_worker_pad_ms: int = Field(default=200, ge=0, le=2000)
    indic_worker_merge_gap_ms: int = Field(default=1000, ge=0)
    indic_worker_max_cut_seconds: float = Field(default=29.5, ge=5, le=45)
    # Faint voices (10.21): each turn is brought to this loudness (dBFS) before it is
    # transcribed, by at most INDIC_WORKER_MAX_GAIN_DB and never past 0.95 of full
    # scale; empty = off. Speech enhancement before transcription: none (default) or
    # deepfilternet (only if the evaluation shows it helps).
    indic_worker_loudness_target_dbfs: float | None = Field(default=-20.0, le=0)
    indic_worker_max_gain_db: float = Field(default=20.0, ge=0, le=40)
    speech_enhancement: Literal["none", "deepfilternet"] = "none"
    # A line quieter than this (dBFS, its louder 70% of 50 ms frames) is flagged
    # "low audio, please check" in the transcript view.
    low_audio_dbfs: float = Field(default=-40.0, le=0)
    # A line whose recognizer confidence (geometric mean of its token probabilities,
    # 10.37) is below this shows "[unclear]" and is never evidence for summaries or
    # action points, nor used for voice matching [decide].
    unclear_line_confidence: float = Field(default=0.5, ge=0, le=1)
    # One-time operations at start-up (development, operator only): a JSON request,
    # e.g. {"title": "...", "owner": "...", "providers": ["indic_worker"]}: the one
    # meeting with exactly that title and owner has its pipeline cancelled and is
    # re-transcribed. Done once per request (audited); nothing if not exactly one match.
    ops_retranscribe: str | None = None
    # One-time: queue failed or cancelled stages of one meeting again, e.g.
    # {"conversation_id": "...", "stages": ["summarize"]} (once, audited).
    ops_run_stages: str | None = None
    # One-time voice checks at start-up (ops/voice_check.py; numbers only in the log):
    # 10.41: one in-app re-record notice to everyone who tried to enroll and never got an
    # accepted voiceprint (once, audited); 10.40: re-run voice matching on the operator's
    # meetings since this day (once per day, audited), with a report before and after;
    # 10.42: the meeting with this title (operator organization): its speakers, and
    # Re-identify with its saved speaker count if that has not run since it was saved.
    ops_voice_rerecord_notice: bool = False
    # 10.73: once per voice model, make voiceprints for it from answer keys and
    # confirmed names (nobody records again).
    ops_rebuild_voiceprints: bool = False
    # 10.76: at start-up, score every way of separating speakers on all labelled blocks
    # (`separation_set` stage; numbers only, `SEPARATION TEST SET …`), once per value of
    # this label and set of answer keys: give a new label with every change.
    ops_separation_test_set: str | None = None
    ops_rerun_voice_matching_since: date | None = None
    ops_reidentify_meeting: str | None = None
    # 10.43: the answer key of these meetings (titles, comma-separated; operator
    # organization): speakers labelled enrolled / not enrolled / unknown / unlabelled,
    # logged as ANSWER KEY at every start (numbers only).
    ops_answer_key_meetings: str | None = None
    # 10.43-10.46: queue the open-set voice matching eval once per release at start-up
    # (`voice_eval` stage; numbers only, `VOICE EVAL …` log lines and an eval run).
    ops_voice_eval: bool = False
    # 10.49-10.50: meetings (titles, comma-separated; operator organization) whose
    # speaker separation is measured against their corrected lines at start-up
    # (`diar_eval` stage; numbers only, `DIAR EVAL …` log lines and an eval run).
    ops_diar_eval_meetings: str | None = None
    # 10.58: titles whose new speaker version (pyannote on the R730 host) is queued at
    # start-up, once (the long voice / separation measurements are stopped meanwhile).
    ops_speaker_version_meetings: str | None = None
    # 10.70: at start-up, log speaker counts of the operator organization's meetings of
    # the last N days (found vs expected; `SPEAKER COUNT …`) and which 5-minute blocks of
    # these answer keys (conversation ids) to label next (`KEY BLOCKS …`); numbers only.
    ops_speaker_count_days: int | None = Field(default=None, ge=1, le=366)
    ops_key_blocks_meetings: str | None = None
    # 10.66: joint speaker naming. Every diarizer's new speaker version gets a joint
    # companion (one person per voice, enrolled voices split and merge speakers).
    speaker_joint_versions: bool = True
    # Titles (comma-separated) and/or "latest:N" (the N newest finished meetings of the
    # operator organization) whose joint speaker version is made at start-up, once per
    # meeting: from its newest ready diarizer version, else a new pyannote one first.
    ops_joint_speaker_meetings: str | None = None
    # 10.66: joint naming becomes the production default only when this is true AND the
    # newest answer-key score of a joint version has at most SPEAKER_JOINT_MAX_WRONG_RATE
    # wrong names (refused and logged otherwise).
    speaker_joint_default: bool = False
    speaker_joint_max_wrong_rate: float = Field(default=0.02, ge=0, le=1)
    # 10.59: titles whose voice matching is diagnosed at start-up (`voice_diag` stage:
    # voiceprint sanity, enrollment-only vs learned, centering and AS-norm, room-mic
    # dereverberation and in-room enrollment, stronger models; numbers only, `VOICE
    # DIAG …` log lines), then matched again with the best combination as another new
    # speaker version (never overwriting one). Once per meeting.
    ops_voice_diag_meetings: str | None = None
    # The eval's cache (candidate models, public cohort embeddings: no meeting data),
    # CPU threads, time per model, and the wrong-name rate thresholds are calibrated for.
    voice_eval_dir: Path = Path("data/voice-eval")
    voice_eval_threads: int = Field(default=4, ge=1)
    voice_eval_model_seconds: float = Field(default=5400.0, gt=0)
    voice_target_wrong_rate: float = Field(default=0.02, gt=0, lt=1)
    # 10.60: voice_eval / voice_diag run their voice models on the R730 host
    # (`python -m smriti_worker voice-host`, service token of scope `voice` from
    # VOICE_HOST_TOKEN), never in the app. The host's embeddings are temporary working
    # data: AES-256-GCM sealed with VOICE_EMBED_KEY (32 bytes of base64, NOT the
    # voiceprint key) until the scoring stage reads them, then deleted; deleted too on
    # failure, cancel, start-up, meeting deletion and after VOICE_EMBED_MAX_HOURS
    # whatever happens.
    voice_host_token: SecretStr | None = None
    # 10.80: short excerpts of real recordings the release check tries every change to
    # transcription on: "<meeting id>@<start ms>-<end ms>", comma-separated, a "!" behind
    # a window that once stopped the separation library. Sealed with TEST_EXCERPT_KEY (32
    # bytes of base64), deleted with their meeting, its retention or this list; read only
    # with RELEASE_CHECK_TOKEN (service token of scope `release_check`).
    ops_test_excerpts: str | None = None
    # At start-up, read every stored recording once and compare it with its upload
    # checksum (ops/recordings_check.py): "true", or "<bytes>:<sha256 prefix>" items to
    # also say which recording a leftover copy elsewhere belongs to. Read-only.
    ops_verify_recordings: str | None = None
    test_excerpt_key: SecretStr | None = None
    release_check_token: SecretStr | None = None
    voice_embed_key: SecretStr | None = None
    voice_embed_max_hours: float = Field(default=24.0, gt=0, le=24.0)
    # The host runner: the app's URL, threads per model, models measured per run.
    voice_host_app_url: str = ""
    voice_host_threads: int = Field(default=8, ge=1)
    # Seconds after start-up before it runs (the previous release is gone by then).
    ops_delay_seconds: float = Field(default=300.0, ge=0)
    # sarvam: the API key (git-ignored .env, like every secret), base URL, model and
    # mode (codemix: English words in Roman, Hindi in Devanagari), language code
    # ("unknown" = detect), seconds between status polls, the most seconds one track
    # may take end to end, and seconds per HTTP request.
    sarvam_api_key: SecretStr | None = None
    sarvam_base_url: str = "https://api.sarvam.ai"
    sarvam_model: str = "saaras:v4"
    sarvam_mode: Literal["transcribe", "translate", "verbatim", "translit", "codemix"] = "codemix"
    sarvam_language_code: str = "unknown"
    sarvam_poll_seconds: float = Field(default=5.0, gt=0)
    sarvam_job_timeout_seconds: float = Field(default=3600.0, gt=0)
    sarvam_http_timeout_seconds: float = Field(default=120.0, gt=0)
    # Fallback (plan 4.11): an outage (5xx, network) shorter than this is retried in
    # place; longer, the next provider in ASR_PROVIDERS takes over. Rate limits (429)
    # are retried this many times with exponential backoff (1 s doubling, 60 s cap,
    # as Sarvam's docs advise) before falling back.
    sarvam_fallback_after_seconds: float = Field(default=600.0, gt=0)
    sarvam_rate_limit_retries: int = Field(default=5, ge=0)
    # Credit meter: Sarvam audio hours per month; admins are told at 80% and 100%.
    # Empty or 0: usage is still counted, no alerts.
    sarvam_monthly_budget_hours: float | None = Field(default=None, ge=0)
    # Cost rates for the performance dashboard (plan 16.7), in rupees. Sarvam: per billed
    # audio hour; on premises: per compute hour (ASR, diarization and LLM time). Empty:
    # the dashboard shows the time and says the rate is not set. USD_TO_INR converts
    # Claude CLI's reported total_cost_usd into an API-equivalent estimate (the
    # subscription is not charged per call, so it is never part of the total).
    sarvam_inr_per_audio_hour: float | None = Field(default=None, ge=0)
    onprem_inr_per_compute_hour: float | None = Field(default=None, ge=0)
    usd_to_inr: float | None = Field(default=None, gt=0)
    asr_beam_size: int = Field(default=5, ge=1)
    # Seconds of audio per Whisper decoding window. The model emits at most 224 tokens per
    # window and fast Hindi needs ~19 a second, so 30 s windows get cut off. Padded to 30 s.
    asr_chunk_length_seconds: int = Field(default=10, ge=5, le=30)
    # Long tracks are transcribed in pieces of about this many seconds (cut at a quiet
    # moment), so memory does not grow with the meeting's length: faster-whisper holds
    # the whole waveform and spectrogram. 0 = the whole track at once.
    asr_piece_seconds: float = Field(default=600.0, ge=0)
    # Feed the previous window's text to Whisper as a prompt.
    asr_condition_on_previous_text: bool = False
    # 0 lets CTranslate2 decide.
    asr_cpu_threads: int = Field(default=0, ge=0)
    # Downloaded models are cached here; relative to the working directory.
    asr_model_dir: Path = Path("data/models")

    # Open-source speech-to-text candidates under evaluation (plan 4.13; eval and golden
    # drafts only, not the transcribe stage). All run on premises: weights are
    # downloaded once from Hugging Face at a pinned revision into CANDIDATE_MODEL_DIR,
    # no audio leaves the machine. Extra packages: scripts/stt_candidates/requirements.txt.
    candidate_model_dir: Path = Path("data/models/candidates")
    candidate_device: Literal["cpu", "cuda"] = "cpu"
    # float32 on CPU; bfloat16 / float16 on GPU (what the model cards measure).
    candidate_dtype: Literal["float32", "bfloat16", "float16"] = "float32"
    # torch threads; 0 = torch's default.
    candidate_threads: int = Field(default=0, ge=0)
    # Language passed to every candidate ("hi" for Hindi / Hinglish).
    candidate_language: str = "hi"
    # Longest audio one decode hears: all candidates are trained on <=30 s clips.
    candidate_max_window_seconds: float = Field(default=29.5, ge=5, le=30)
    # Gated repositories (Indic-Transcribe) need a token; from the git-ignored .env.
    hf_token: SecretStr | None = None
    tara_model: str = "Trelis/tara"
    tara_revision: str = "4dd4782d65ed8c9690b52478e4419d577fff40be"
    tiron_model: str = "Trelis/tiron"
    tiron_revision: str = "90bc0a4d198cd5cf6679b0e478375ba3a0040575"
    indic_transcribe_core_model: str = "bodhan-ai/indic-transcribe-core"
    indic_transcribe_core_revision: str = "e083ab7dfeeddcb5c0b4a2d7df53f53e7b0f1537"
    indic_transcribe_flex_model: str = "bodhan-ai/indic-transcribe-flex"
    indic_transcribe_flex_revision: str = "ecba9bac9013c0340fe814b336897ee51ed80be9"
    # flex output: native | mixed (Hindi in Devanagari, English and digits in Latin) |
    # romanized.
    indic_transcribe_flex_mode: Literal["native", "mixed", "romanized"] = "mixed"
    # Shrinking Indic-Transcribe on CPU (4.13): none | int8_dynamic (int8 weights of
    # every linear layer, torch dynamic quantization; needs float32) |
    # onnx_int8_encoder (the encoder exported to ONNX and int8-quantized, run by
    # onnxruntime; the decoder stays in torch) | int8_encoder_ff (int8 only for the
    # encoder's feed-forward layers; attention and the decoder stay float32; the shrunk
    # model is saved once and loaded directly). Drafts get a suffix (_bf16, _int8, ...).
    candidate_quantization: Literal[
        "none", "int8_dynamic", "onnx_int8_encoder", "int8_encoder_ff"
    ] = "none"
    # AI4Bharat IndicConformer (MIT, gated: the HF_TOKEN account must accept its
    # conditions). Multilingual 600M (22 Indian languages, no English); ctc or rnnt.
    indic_conformer_model: str = "ai4bharat/indic-conformer-600m-multilingual"
    indic_conformer_revision: str = "2a77d305038dfc502fd9464e7d028b90381976cb"
    indic_conformer_decoder: Literal["ctc", "rnnt"] = "rnnt"

    # Speaker diarization (sherpa-onnx: pyannote segmentation + a speaker-embedding
    # model, both ONNX files; fetch them with `make diarization-models`).
    diarization_segmentation_model: Path = Path(
        "data/models/diarization/sherpa-onnx-pyannote-segmentation-3-0/model.onnx"
    )
    diarization_embedding_model: Path = Path(
        "data/models/diarization/wespeaker_en_voxceleb_resnet34_LM_norm.onnx"
    )
    diarization_device: Literal["cpu", "cuda"] = "cpu"
    diarization_num_threads: int = Field(default=2, ge=1)
    # Whole recordings (uploads, Re-identify): "whole" = sherpa-onnx clusters the recording
    # in one go; "windowed" (10.73) = as live meetings, needs LIVE_CLUSTER_MODEL.
    diarization_method: Literal["whole", "windowed"] = "whole"
    # Cosine-distance cut for merging voices into one speaker: higher means fewer speakers.
    diarization_cluster_threshold: float = Field(default=0.5, gt=0, lt=2)
    # Online meetings: drop mic speech that is echo of the system track (speakers, no
    # headphones) from the diarized version. Threshold: envelope correlation (0-1).
    echo_removal_enabled: bool = True
    echo_threshold: float = Field(default=0.8, gt=0, le=1)
    echo_max_delay_ms: int = Field(default=500, ge=0, le=2000)
    echo_window_ms: int = Field(default=1000, ge=250, le=5000)

    # Speaker identification (plans 10.11-10.15): opt-in voiceprints from the
    # diarization embedding model (DIARIZATION_EMBEDDING_MODEL), compared only with a
    # meeting's enrolled attendees. Everything on premises; no voiceprint leaves.
    # 32 random bytes, base64 (AES-256-GCM key for voiceprints and enrollment audio at
    # rest). Unset: enrollment is switched off. A secret: eko-deploy / the .env only.
    voiceprint_key: SecretStr | None = None
    # A speaker gets a suggested name only at or above this cosine similarity [decide].
    speaker_match_threshold: float = Field(default=0.5, gt=0, le=1)
    # A meeting with no attendees besides its owner is compared with everyone enrolled
    # in its organization (10.30): more people to confuse, so a stricter bar [decide].
    speaker_match_threshold_no_attendees: float = Field(default=0.65, gt=0, le=1)
    # Speech used per speaker for matching and learning (all of it, up to this cap).
    speaker_match_max_seconds: float = Field(default=600, ge=5)
    # Less speech than this: not embedded at all (the Indic worker's per-speaker cut).
    speaker_match_min_seconds: float = Field(default=3, ge=0.5)
    # Suggest only when clear (10.36): unknown is better than wrong.
    # The best enrolled person must beat the second best by at least this much [decide].
    speaker_match_margin: float = Field(default=0.1, ge=0, le=1)
    # Clean speech needed for a suggestion: low-audio and overlapping lines (and, from
    # 10.37, unclear lines) do not count.
    speaker_match_min_speech: float = Field(default=10, ge=1)
    # The speech is checked in sub-segments of this length: each is matched on its own.
    speaker_match_piece_seconds: float = Field(default=4, ge=1)
    # At most this many sub-segments per speaker (spread over the speech).
    speaker_match_max_pieces: int = Field(default=24, ge=2)
    # A sub-segment agrees when its best person is the suggested one at or above this
    # score (short pieces score lower than all the speech together) [decide].
    speaker_match_piece_min_score: float = Field(default=0.3, ge=0, le=1)
    # 10.45: open-set score normalization. "asnorm": every score is normalized against
    # a cohort (public LibriSpeech voices cached by the voice eval in VOICE_EVAL_DIR, plus
    # the not-enrolled speakers of up to SPEAKER_MATCH_COHORT_MEETINGS other recent
    # meetings, embedded in memory for that run only, never stored) and judged by the
    # normalized threshold and margin below (learned per-person bars do not apply).
    speaker_match_score_norm: Literal["none", "asnorm"] = "none"
    speaker_match_norm_top_k: int = Field(default=50, ge=1)
    speaker_match_norm_threshold: float = 3.0
    speaker_match_norm_margin: float = Field(default=0.5, ge=0)
    speaker_match_cohort_meetings: int = Field(default=5, ge=0)
    # 10.59: match against the voiceprint learned from confirmed meetings (10.38), or
    # (false, the default until learning is shown not to hurt) only against the
    # enrollment part (the anchor). Learning still records what it would add.
    speaker_match_use_learned: bool = False
    # Share of the sub-segments' speech that must agree; less = "mixed voices" [decide].
    speaker_match_consistency: float = Field(default=0.8, gt=0, le=1)
    # An enrollment recording is free speech: it must hold at least this much detected
    # speech (voice activity detection; silences and noise do not count), and people
    # are asked to aim for the target. Recordings are cut at the maximum.
    voice_enroll_min_speech_seconds: float = Field(default=30, ge=3)
    voice_enroll_target_speech_seconds: float = Field(default=40, ge=3)
    voice_enroll_max_seconds: float = Field(default=120, ge=10)
    # A voiceprint may average this many recordings (the first, plus an optional one
    # on another device, e.g. a phone or a meeting-room laptop).
    voice_max_recordings: int = Field(default=2, ge=1, le=5)
    voice_enroll_max_bytes: int = Field(default=20_000_000, ge=100_000)
    # Enrollment quality checks (10.12 follow-up), on the detected speech: quieter
    # than this loudness (dBFS) = "too quiet"; more than this share of speech samples
    # at full scale = "too loud" (clipping, distorted); speech less than this many dB
    # above the background noise floor = "too noisy".
    voice_quality_min_level_dbfs: float = Field(default=-40.0, le=0)
    voice_quality_max_clipping: float = Field(default=0.01, gt=0, le=1)
    voice_quality_min_snr_db: float = Field(default=15.0, ge=0)
    # Version of the consent text the person agreed to [decide: compliance].
    voice_consent_version: str = "2026-11-draft"
    # Learning from every meeting (10.38). A confirmed meeting refines an enrolled
    # person's voiceprint only from clean speech (at least SPEAKER_MATCH_MIN_SPEECH),
    # weighted by its seconds up to this cap, so a long meeting counts like a short one.
    voice_learn_seconds_cap: float = Field(default=60, ge=5)
    # The enrollment recordings stay at least this share of the voiceprint (the
    # anchor), and no single meeting gets more than VOICE_LEARN_MAX_MEETING_SHARE [decide].
    voice_anchor_min_share: float = Field(default=0.5, ge=0.1, le=1)
    voice_learn_max_meeting_share: float = Field(default=0.2, gt=0, le=0.5)
    # A meeting whose speech scores below this against the voiceprint is not learned
    # from (probably a wrong name) [decide].
    voice_learn_min_score: float = Field(default=0.3, ge=0, le=1)
    # A wrong suggestion raises the bar: the suggested person's threshold (nobody else
    # named) or the margin for the pair (someone else named) goes this far beyond the
    # wrong score, up to the caps [decide].
    voice_negative_step: float = Field(default=0.05, gt=0, le=0.5)
    voice_negative_max_threshold: float = Field(default=0.85, gt=0, le=1)
    voice_negative_max_margin: float = Field(default=0.3, ge=0, le=1)
    # Weekly recalibration: the lowest threshold whose suggestions would have been
    # right at least this often, from at least this many settled speakers, within
    # these bounds [decide].
    voice_target_precision: float = Field(default=0.98, gt=0.5, le=1)
    voice_calibration_min_examples: int = Field(default=20, ge=1)
    voice_calibration_min_threshold: float = Field(default=0.4, gt=0, le=1)
    voice_calibration_max_threshold: float = Field(default=0.9, gt=0, le=1)
    # Someone named in this many meetings without a voiceprint is invited to enroll.
    enroll_invite_after_meetings: int = Field(default=3, ge=1)

    # LLM for summaries and answers: any OpenAI-compatible endpoint on premises
    # (Ollama in dev, vLLM in production). Never a cloud API (CLAUDE.md rule 1).
    llm_base_url: str = "http://127.0.0.1:11434/v1"
    llm_model: str = "qwen2.5:7b"
    # Only if the endpoint wants one (vLLM --api-key); Ollama ignores it.
    llm_api_key: SecretStr | None = None
    llm_timeout_seconds: float = Field(default=600.0, gt=0)
    llm_temperature: float = Field(default=0.0, ge=0, le=2)
    # Which LLM the gateway uses. ollama / vllm: the OpenAI-compatible endpoint above
    # (on premises). claude_cli: the locally installed Claude Code in headless mode,
    # a cloud model, development only and only for CLOUD_ALLOWED_RECORDINGS.
    llm_provider: Literal["ollama", "vllm", "claude_cli", "ollama_relay"] = "ollama"
    # claude_cli: the command, the model (an alias such as "sonnet" or a full name),
    # seconds per call, agentic turns per call (structured output takes 2), and
    # whose credentials: "login" = your Claude Code login (ANTHROPIC_API_KEY and
    # ANTHROPIC_AUTH_TOKEN are removed from its environment), "env" = keep them.
    llm_claude_command: str = "claude"
    llm_claude_model: str = "sonnet"
    llm_claude_timeout_seconds: float = Field(default=300.0, gt=0)
    llm_claude_max_turns: int = Field(default=4, ge=2)
    llm_claude_auth: Literal["login", "env"] = "login"
    # Per-step LLM (plan 10.25): "<purpose prefix>=<provider>[:<model>]", comma-separated,
    # e.g. "summary.evaluate=claude_cli:haiku,actions.verify=claude_cli:haiku" for a
    # faster model on the verification steps. The longest matching prefix wins; other
    # purposes use LLM_PROVIDER. Rule 1 applies to every route (llm.routes).
    llm_routes: str = ""
    # A Claude model per stage (plan 10.34), e.g. LLM_CLAUDE_MODEL_SUMMARY_EVALUATE=haiku:
    # shorthand for an LLM_ROUTES entry "<purpose>=claude_cli:<model>" (it wins over an
    # LLM_ROUTES entry for the same purpose). Empty = LLM_CLAUDE_MODEL / LLM_ROUTES.
    llm_claude_model_summarize: str = ""
    llm_claude_model_summary_evaluate: str = ""
    llm_claude_model_actions_extract: str = ""
    llm_claude_model_actions_verify: str = ""
    llm_claude_model_follow_up: str = ""
    llm_claude_model_follow_up_verify: str = ""
    llm_claude_model_qa: str = ""
    # On-prem LLM for meetings a cloud LLM may not see (plan 10.24). With a cloud
    # LLM_PROVIDER, a call whose meetings are not all allowed goes here instead of being
    # refused: "ollama_relay" = the relay on the host (the containers cannot reach
    # Ollama), "ollama" / "vllm" = LLM_BASE_URL. Empty: refused as before.
    llm_onprem_provider: Literal["", "ollama", "vllm", "ollama_relay"] = ""
    # The relay (llm.relay): the model it runs on the host's Ollama, how long a call
    # may wait for it, and when it counts as down (no claim for this long).
    llm_relay_model: str = "qwen2.5:7b"
    llm_relay_timeout_seconds: float = Field(default=1800.0, gt=0)
    llm_relay_alive_seconds: int = Field(default=120, ge=10)
    # The relay's service token (scope llm): the app registers it at start-up; the host
    # process sends it. The host also needs the app's URL.
    llm_relay_token: SecretStr | None = None
    llm_relay_app_url: str = ""
    llm_relay_poll_seconds: float = Field(default=2.0, gt=0)
    # Embeddings for search: an OpenAI-compatible /embeddings endpoint on premises (the
    # server's Ollama through `make llm-tunnel`). Empty base URL: the LLM's.
    embedding_base_url: str | None = None
    # openai_compatible: the endpoint above (bge-m3 on Ollama). none: no embedding model
    # (e.g. a deployment that cannot reach Ollama): chunks are indexed without vectors
    # and search uses keyword matching only (full-text, typos, glossary spellings).
    embedding_provider: Literal["openai_compatible", "none"] = "openai_compatible"
    embedding_model: str = "bge-m3"
    # Must match the model and the search_chunks.embedding column (bge-m3: 1024).
    embedding_dimensions: int = Field(default=1024, ge=1)
    embedding_timeout_seconds: float = Field(default=300.0, gt=0)
    embedding_batch_size: int = Field(default=16, ge=1)
    # Search: chunks are speaker turns, cut at about this length.
    search_chunk_max_seconds: float = Field(default=60.0, gt=0)
    search_chunk_min_seconds: float = Field(default=30.0, ge=0)
    # Candidates per path before reciprocal rank fusion, and its constant k.
    search_candidates: int = Field(default=50, ge=1)
    search_rrf_k: int = Field(default=60, ge=1)
    # Vector hits below this cosine similarity are dropped (vector search always has
    # nearest neighbours, related or not). bge-m3: related ~0.65+, unrelated ~0.35-0.45.
    search_vector_min_similarity: float = Field(default=0.5, ge=0, le=1)
    # Transcript text sent to the LLM per call; longer meetings are summarized in
    # parts, then merged. Keep it well inside the model's context window.
    summary_chunk_chars: int = Field(default=12000, ge=1000)
    # Parts of a long meeting summarized at once (plan 10.25).
    summary_parallel: int = Field(default=3, ge=1, le=8)
    # The LLM's tokenizer (Hugging Face tokenizer.json, `make llm-tokenizer`): exact token
    # counts for context budgets. Missing: a conservative estimate.
    llm_tokenizer_path: Path | None = Path("data/models/tokenizers/qwen2.5/tokenizer.json")
    # Context engine: token budget per layer (CLAUDE.md, "Context engineering").
    context_global_tokens: int = Field(default=600, ge=0)
    context_workspace_tokens: int = Field(default=1000, ge=0)
    context_session_tokens: int = Field(default=10000, ge=100)
    # Hierarchical summaries of long meetings: transcript tokens per chunk, chunks per section.
    context_chunk_tokens: int = Field(default=1500, ge=100)
    context_section_chunks: int = Field(default=4, ge=2)
    # Build summarization prompts through the context assembler (summary.extract@3).
    # Off until the summary golden set can show it does not make summaries worse.
    context_engine_for_summaries: bool = False
    # Language the summary is written in (quotes stay as spoken).
    summary_language: str = "English"
    # Words the recognizer was less sure of than this are highlighted (plan 14.1).
    asr_low_confidence_threshold: float = Field(default=0.5, ge=0, le=1)
    # The organization's time zone: "by Friday", "today" and overdue are judged in it.
    local_timezone: str = "Asia/Kolkata"
    # Plan 10.5: when a meeting states no deadline, Smriti sets one this many days after
    # the meeting, labelled "set by Smriti" and pending until the assignee accepts it.
    # [decide] with the requester (docs/agent-scope.md).
    default_deadline_days: int = Field(default=7, ge=1, le=365)
    # Plan 10.6: open action points a new meeting is checked against, at most.
    follow_up_max_action_points: int = Field(default=8, ge=1, le=50)
    # Questions about past meetings (smriti_backend.qa): searches the planner may run,
    # passages kept per search, passages given to the answer prompt in all, and claims.
    qa_max_searches: int = Field(default=3, ge=1, le=10)
    qa_results_per_search: int = Field(default=8, ge=1, le=50)
    qa_max_passages: int = Field(default=12, ge=1, le=50)
    qa_max_claims: int = Field(default=6, ge=1, le=20)
    # Language answers are written in (quotes stay as spoken).
    qa_language: str = "English"

    worker_poll_interval_seconds: float = Field(default=3.0, gt=0)
    # Jobs run at once (10.25), e.g. a meeting's summary next to its action points.
    # Heavy stages (transcription, diarization, voice) still run one at a time.
    worker_slots: int = Field(default=1, ge=1, le=8)
    job_max_attempts: int = Field(default=3, ge=1)
    # Delay before retry n is job_retry_backoff_seconds * 2**(n-1).
    job_retry_backoff_seconds: float = Field(default=10.0, ge=0)
    # A running job's lease: the worker renews it every job_heartbeat_seconds; if it
    # is not renewed for job_lease_seconds (worker died), the job is claimed again.
    job_lease_seconds: float = Field(default=120.0, gt=0)
    job_heartbeat_seconds: float = Field(default=30.0, gt=0)
    # Hard time limit of a stage: a job running longer is stopped and fails (no
    # retry; it can be queued again by hand). JOB_STAGE_MAX_SECONDS overrides it per
    # stage, e.g. "transcribe=21600,diarize=7200,transcribe_indic=21600".
    job_max_runtime_seconds: float = Field(default=6 * 3600.0, gt=0)
    job_stage_max_seconds: Annotated[dict[str, float], NoDecode] = Field(default_factory=dict)
    # How often a running job is checked for cancellation (the process is stopped
    # within about this long after someone cancels it).
    job_cancel_check_seconds: float = Field(default=2.0, gt=0)
    # Run each job in its own process, so a hung or crashing stage can be stopped.
    worker_isolate_jobs: bool = True
    # Telemetry is buffered in memory and written by a background thread.
    telemetry_flush_seconds: float = Field(default=1.0, gt=0)
    telemetry_batch_size: int = Field(default=200, ge=1)
    # Events beyond this while the database is unreachable are dropped, never waited for.
    telemetry_max_buffer: int = Field(default=10_000, ge=1)

    @property
    def voice_model_name(self) -> str:
        """The voice model in use, as stored with voiceprints and scores. Those of
        another model are never compared with it (10.73)."""
        return f"sherpa-onnx:{self.diarization_embedding_model.stem}"

    @property
    def asr_chain(self) -> tuple[str, ...]:
        """The ASR providers in order (ASR_PROVIDERS, else just ASR_PROVIDER)."""
        return self.asr_providers or (self.asr_provider,)

    @property
    def asr_selectable(self) -> tuple[str, ...]:
        """Providers a person may pick: the chain plus ASR_EXTRA_PROVIDERS."""
        return tuple(dict.fromkeys((*self.asr_chain, *self.asr_extra_providers)))

    @field_validator("job_stage_max_seconds", mode="before")
    @classmethod
    def _stage_limits(cls, value: object) -> object:
        if isinstance(value, str):
            limits: dict[str, float] = {}
            for part in value.split(","):
                if part.strip():
                    stage, _, seconds = part.partition("=")
                    limits[stage.strip()] = float(seconds)
            return limits
        return value

    def stage_max_seconds(self, stage: str) -> float:
        """The hard time limit of one stage (JOB_STAGE_MAX_SECONDS, else the default)."""
        return self.job_stage_max_seconds.get(stage, self.job_max_runtime_seconds)

    @field_validator("asr_providers", "asr_extra_providers", mode="before")
    @classmethod
    def _comma_separated_providers(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(v.strip() for v in value.split(",") if v.strip())
        return value

    @field_validator("cloud_allowed_recordings", mode="before")
    @classmethod
    def _comma_separated_ids(cls, value: object) -> object:
        if isinstance(value, str):
            return frozenset(uuid.UUID(v.strip()) for v in value.split(",") if v.strip())
        return value

    @field_validator("cloud_allowed_from", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("cloud_allowed_from")
    @classmethod
    def _needs_offset(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("CLOUD_ALLOWED_FROM needs a UTC offset, e.g. 2026-12-02T00:00+05:30")
        return value

    @field_validator("initial_admin_emails", "meeting_email_domains", mode="before")
    @classmethod
    def _comma_separated_emails(cls, value: object) -> object:
        if isinstance(value, str):
            return frozenset(v.strip().lower() for v in value.split(",") if v.strip())
        return value

    @field_validator("public_base_url", mode="after")
    @classmethod
    def _no_trailing_slash(cls, value: str | None) -> str | None:
        return value.rstrip("/") if value else value

    @property
    def smtp_configured(self) -> bool:
        return bool(self.smtp_host and (self.smtp_from or self.smtp_username))

    @property
    def google_configured(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret and self.public_base_url)

    @property
    def google_redirect_uri(self) -> str | None:
        return f"{self.public_base_url}/api/auth/google/callback" if self.public_base_url else None

    @property
    def password_login_on(self) -> bool:
        if self.password_login_enabled is not None:
            return self.password_login_enabled
        return not self.google_configured

    @model_validator(mode="after")
    def _claude_models_per_stage(self) -> "Settings":
        """LLM_CLAUDE_MODEL_<STAGE> become LLM_ROUTES entries (10.34), before rule 1 is
        checked on the routes."""
        per_stage = {
            purpose: getattr(self, f"llm_claude_model_{field}").strip()
            for field, purpose in CLAUDE_MODEL_STAGES.items()
        }
        per_stage = {p: m for p, m in per_stage.items() if m}
        if per_stage:
            kept = [
                e.strip()
                for e in self.llm_routes.split(",")
                if e.strip() and e.split("=", 1)[0].strip() not in per_stage
            ]
            added = [f"{p}=claude_cli:{m}" for p, m in per_stage.items()]
            self.llm_routes = ",".join(added + kept)
        return self

    @model_validator(mode="after")
    def _cloud_providers_only_in_development(self) -> "Settings":
        if self.llm_provider == "claude_cli" and self.environment != "development":
            raise ValueError(
                "LLM_PROVIDER=claude_cli is a cloud provider: allowed only with "
                "ENVIRONMENT=development (CLAUDE.md rule 1)"
            )
        if "=claude_cli" in self.llm_routes.replace(" ", "") and self.environment != "development":
            raise ValueError(
                "LLM_ROUTES names claude_cli, a cloud provider: allowed only with "
                "ENVIRONMENT=development (CLAUDE.md rule 1)"
            )
        if "sarvam" in self.asr_chain and self.environment != "development":
            raise ValueError(
                "ASR_PROVIDER=sarvam is a cloud provider: allowed only with "
                "ENVIRONMENT=development (CLAUDE.md rule 1)"
            )
        return self

    @field_validator("asr_language", mode="before")
    @classmethod
    def _empty_means_detect(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("embedding_base_url", mode="before")
    @classmethod
    def _empty_means_llm_endpoint(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator(
        "llm_api_key",
        "sarvam_api_key",
        "admin_bootstrap_password",
        "web_dist_dir",
        "backup_dir",
        "admin_bootstrap_username",
        "admin_bootstrap_email",
        "sarvam_monthly_budget_hours",
        "sarvam_inr_per_audio_hour",
        "onprem_inr_per_compute_hour",
        "usd_to_inr",
        "google_client_id",
        "google_client_secret",
        "public_base_url",
        "password_login_enabled",
        "break_glass_admin_email",
        "smtp_host",
        "smtp_username",
        "smtp_password",
        "smtp_from",
        "meeting_email_contact",
        "ops_test_email",
        "ops_send_meeting_email",
        "ops_expected_speakers",
        mode="before",
    )
    @classmethod
    def _empty_means_no_key(cls, value: object) -> object:
        return None if value == "" else value

    @model_validator(mode="after")
    def _heartbeat_inside_lease(self) -> "Settings":
        if self.job_heartbeat_seconds >= self.job_lease_seconds:
            raise ValueError("JOB_HEARTBEAT_SECONDS must be shorter than JOB_LEASE_SECONDS")
        return self

    @model_validator(mode="after")
    def _no_placeholder_secrets_in_prod(self) -> "Settings":
        if self.app_env == "prod" and self.jwt_secret.get_secret_value().startswith("change-me"):
            raise ValueError("JWT_SECRET is still the .env.example placeholder")
        return self

    @property
    def database_url(self) -> str:
        password = self.postgres_password.get_secret_value()
        return (
            f"postgresql+psycopg://{self.postgres_user}:{password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # required fields come from the environment


class SettingsAlreadyReadError(RuntimeError):
    """The environment was to change after settings had been read and cached."""


def set_env_before_settings(key: str, value: str) -> None:
    """The only way code outside tests changes the environment (plan 3.11): refused
    once get_settings() has run, because everything built from the cached settings
    (engine, storage, gateway) would keep the old values. A script that needs other
    settings (another database) builds its own `Settings(...)` instead.
    backend/tests/test_no_environ_writes.py checks no other code writes os.environ."""
    if get_settings.cache_info().currsize:
        raise SettingsAlreadyReadError(
            f"{key} must be set before settings are read; build a Settings(...) instead"
        )
    os.environ[key] = value
