"""Settings for stage time limits and the Indic worker (10.17)."""

from smriti_backend.settings import Settings


def make(**env: str) -> Settings:
    return Settings(postgres_password="x", jwt_secret="y" * 32, **env)  # type: ignore[arg-type]


def test_stage_time_limits_parse_per_stage_with_a_default() -> None:
    s = make(job_stage_max_seconds="transcribe=21600, diarize=7200", job_max_runtime_seconds="3600")
    assert s.stage_max_seconds("transcribe") == 21600
    assert s.stage_max_seconds("diarize") == 7200
    assert s.stage_max_seconds("summarize") == 3600


def test_selectable_providers_are_the_chain_plus_extras() -> None:
    s = make(asr_providers="indic_worker,faster_whisper", asr_extra_providers="sarvam")
    assert s.asr_chain == ("indic_worker", "faster_whisper")
    assert s.asr_selectable == ("indic_worker", "faster_whisper", "sarvam")
